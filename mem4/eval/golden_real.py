"""Golden set from REAL traffic — build & replay against the LIVE recall store.

Build: pull real hit=1 prefetch queries from audit.db, search the live
recall.db, keep queries whose top-5 contains a microfile hit; that microfile's
ref becomes the item's gold_ref (identity match, no substring fragility).

Run: re-search the live store for every item; gold hit = gold_ref still in
top-5. This is the cold-recall coverage gauge (H2 safety metric): run it
BEFORE and AFTER a refine sink / char-limit cut — the delta is the fraction of
sunk knowledge the retrieval path can no longer recover.

Zero LLM, zero network. Usage (from ~/.hermes/plugins):
    python3 -m mem4.eval.golden_real build   # writes qa_fixture_real.json
    python3 -m mem4.eval.golden_real run     # replays, prints hit@5 + routes
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from pathlib import Path

from ..recall import RecallStore

HOME = Path.home() / ".hermes"
AUDIT = HOME / "mem4" / "audit.db"
RECALL = HOME / "mem4" / "recall.db"
FIXTURE = Path(__file__).with_name("qa_fixture_real.json")

N_ITEMS = 30
N_TURN = 10   # 圓桌修正:非微檔題,緩解「用系統整併產物考系統」的循環論證
TOP_K = 5
_PROBE = re.compile(r"deploy-verify|^EXP\b|smoke", re.I)


def _candidates(limit: int = 200):
    con = sqlite3.connect(AUDIT)
    try:
        rows = con.execute(
            "SELECT query, MAX(injected_tokens) tok FROM audit_events "
            "WHERE kind='prefetch' AND hit=1 AND LENGTH(query) >= 8 "
            "GROUP BY query ORDER BY tok DESC LIMIT ?", (limit,)).fetchall()
    finally:
        con.close()
    seen, out = set(), []
    for q, tok in rows:
        q = (q or "").strip()
        if not q or _PROBE.search(q):
            continue
        key = re.sub(r"\s+", "", q)[:14]  # near-duplicate prefix dedupe
        if key in seen:
            continue
        seen.add(key)
        out.append(q)
    return out


def build() -> None:
    store = RecallStore(RECALL)
    items = []
    turn_items = []
    try:
        for q in _candidates():
            hits = store.search(q, limit=TOP_K, now=time.time())
            micro = next((h for h in hits if h.kind == "microfile"), None)
            if micro is not None and len(items) < N_ITEMS:
                items.append({
                    "id": f"real-{len(items)+1}",
                    "query": q,
                    "gold_ref": micro.ref,
                    "gold_route": micro.route,
                    "built_at": time.strftime("%Y-%m-%d"),
                })
            elif micro is None and hits and hits[0].kind == "turn" \
                    and len(turn_items) < N_TURN:
                turn_items.append({
                    "id": f"turn-{len(turn_items)+1}",
                    "query": q,
                    "gold_ref": hits[0].ref,
                    "gold_snip": hits[0].snippet[:24],
                    "gold_route": hits[0].route,
                    "built_at": time.strftime("%Y-%m-%d"),
                })
            if len(items) >= N_ITEMS and len(turn_items) >= N_TURN:
                break
    finally:
        store.close()
    items = items + turn_items
    FIXTURE.write_text(json.dumps({
        "_about": ("Golden set sampled from real toothless traffic (audit.db "
                   "hit=1 prefetch queries whose live top-5 contained a "
                   "microfile). gold = identity of that microfile ref. "
                   "Regression gauge for cold-recall coverage."),
        "items": items,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"BUILT {len(items)} items -> {FIXTURE}")


def run() -> None:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))["items"]
    store = RecallStore(RECALL)
    ok, misses, routes = 0, [], {}
    try:
        for it in data:
            hits = store.search(it["query"], limit=TOP_K, now=time.time())
            snip = it.get("gold_snip")
            match = next((h for h in hits if h.ref == it["gold_ref"]
                          and (not snip or h.snippet[:24] == snip)), None)
            if match is not None:
                ok += 1
                routes[match.route] = routes.get(match.route, 0) + 1
            else:
                misses.append(it["id"] + " " + it["query"][:40])
    finally:
        store.close()
    n = len(data)
    print(f"cold-recall coverage: {ok}/{n} = {ok/n:.1%} (hit@{TOP_K})")
    print(f"gold routes: {routes}")
    if misses:
        print("misses:")
        for m in misses:
            print("  -", m)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    build() if cmd == "build" else run()
