"""H1 answer-level on/off eval — does recall injection change the answers?

For each golden item, ask the production model twice via the local skillclaw
OpenAI-compatible proxy (127.0.0.1:30000, upstream DeepSeek):

  on : system = L0 (MEMORY.md) + mem4 prefetch injection for this query
  off: system = L0 only

Deterministic scoring: distinctive tokens are auto-extracted from the gold
document's content (long ASCII tokens + CJK runs); an answer scores when it
contains at least one. Reports on/off correct counts + delta and saves every
answer to eval/_answer_eval_result.json for manual audit.

Usage (from ~/.hermes/plugins):  python3 -m mem4.eval.answer_eval [n_items]
Cost: ~2 short completions per item on deepseek — cents.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

HOME = Path.home() / ".hermes"
FIXTURE = Path(__file__).with_name("qa_fixture_real.json")
RESULT = Path(__file__).with_name("_answer_eval_result.json")
RECALL = HOME / "mem4" / "recall.db"
API_URL = "https://api.deepseek.com/v1/chat/completions"
MODEL = "deepseek-v4-flash"


def _api_key() -> str:
    """Upstream DeepSeek key — reuse skillclaw's configured key. Direct call
    bypasses the skillclaw proxy, whose skill-injection was contaminating the
    eval (model answered in tool-call DSML instead of prose)."""
    cfg = (Path.home() / ".skillclaw" / "config.yaml").read_text(encoding="utf-8")
    m = re.search(r"api_key:\s*['\"]?(sk-[A-Za-z0-9]+)", cfg)
    if not m:
        raise SystemExit("no upstream api key found in ~/.skillclaw/config.yaml")
    return m.group(1)

_STOP = {"https", "microfile", "assistant", "user", "mem_route", "mem4"}


def _gold_content(gold_ref: str, snip: str | None) -> str:
    con = sqlite3.connect(f"file:{RECALL}?mode=ro", uri=True)
    try:
        if snip:
            row = con.execute(
                "SELECT content FROM docs WHERE ref=? AND content LIKE ? LIMIT 1",
                (gold_ref, snip.replace("%", "").replace("_", "") + "%")).fetchone()
            if row is None:
                row = con.execute(
                    "SELECT content FROM docs WHERE ref=? LIMIT 1", (gold_ref,)).fetchone()
        else:
            row = con.execute(
                "SELECT content FROM docs WHERE ref=? ORDER BY LENGTH(content) DESC LIMIT 1",
                (gold_ref,)).fetchone()
        return row[0] if row else ""
    finally:
        con.close()


def _check_tokens(content: str, query: str):
    """Distinctive tokens from gold content, excluding ones already in the query
    (the model could echo those without knowing anything)."""
    qnorm = re.sub(r"\s+", "", query).lower()
    # v2 grader: URLs/paths/IDs are things a model paraphrases away — prefer
    # mid-length plain tokens and 3-6 char CJK runs it would naturally reuse.
    ascii_toks = [t for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-_]{3,17}", content)
                  if not re.search(r"[/\\.]", t)]
    cjk_toks = re.findall(r"[一-鿿]{3,6}", content)
    num_toks = re.findall(r"\d[\d,\.]{2,11}\d", content)
    toks = []
    seen = set()
    for t in cjk_toks + num_toks + ascii_toks:   # 出現順序優先,CJK 優先
        tl = t.lower()
        if tl in seen or tl in _STOP or tl in qnorm:
            continue
        seen.add(tl)
        toks.append(t)
        if len(toks) >= 10:
            break
    return toks


def _ask(system: str, question: str) -> str:
    body = json.dumps({
        "model": MODEL, "temperature": 0, "max_tokens": 400,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": question}],
    }).encode()
    req = urllib.request.Request(
        API_URL, data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + _api_key()})
    # bypass any HTTP(S)_PROXY env (known toothless pitfall)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=120) as r:
        data = json.loads(r.read().decode())
    return data["choices"][0]["message"]["content"] or ""


def main(n: int) -> None:
    l0 = (HOME / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    base_sys = ("你是個人助理,以下是你的常駐記憶(MEMORY.md):\n" + l0 +
                "\n請只用純文字直接回答問題,禁止呼叫任何工具、禁止輸出工具"
                "呼叫格式;根據記憶與提供的資料回答,盡量引用具體名稱與數字;"
                "不知道就說不知道,不要編造。")

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from mem4 import Mem4MemoryProvider
    provider = Mem4MemoryProvider()
    provider.initialize("answer-eval", hermes_home=str(HOME), platform="cli")
    provider._auditor = None  # 評測不污染 audit 統計

    items = json.loads(FIXTURE.read_text(encoding="utf-8"))["items"][:n]
    rows, on_ok, off_ok, skipped = [], 0, 0, 0
    for it in items:
        gold = _gold_content(it["gold_ref"], it.get("gold_snip"))
        toks = _check_tokens(gold, it["query"])
        if not toks:
            skipped += 1
            continue
        inj = provider.prefetch(it["query"], session_id="answer-eval")
        try:
            ans_on = _ask(base_sys + ("\n\n" + inj if inj else ""), it["query"])
            ans_off = _ask(base_sys, it["query"])
        except Exception as e:
            print(f"  ! {it['id']} LLM call failed: {e}")
            continue
        hit_on = any(t in ans_on for t in toks)
        hit_off = any(t in ans_off for t in toks)
        on_ok += hit_on
        off_ok += hit_off
        rows.append({"id": it["id"], "query": it["query"], "tokens": toks,
                     "injected_chars": len(inj), "on": hit_on, "off": hit_off,
                     "ans_on": ans_on[:600], "ans_off": ans_off[:600]})
        print(f"  {it['id']}: on={'O' if hit_on else 'x'} off={'O' if hit_off else 'x'}"
              f" (inj {len(inj)} chars)")
    provider.shutdown()

    n_run = len(rows)
    summary = {
        "ran_at": time.strftime("%Y-%m-%d %H:%M"),
        "items_run": n_run, "skipped_no_tokens": skipped,
        "on_correct": on_ok, "off_correct": off_ok,
        "delta": on_ok - off_ok,
    }
    RESULT.write_text(json.dumps({"summary": summary, "rows": rows},
                                 ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nH1 answer-level: on {on_ok}/{n_run} vs off {off_ok}/{n_run} "
          f"(delta +{on_ok - off_ok}); skipped {skipped}; -> {RESULT.name}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 40)
