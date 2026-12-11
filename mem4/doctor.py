"""C-⑤ mem4 doctor — read-only health check across every component.

The v2 verification (2026-07-15) found mem4's failure mode was *silent idling*:
Dream had never run, refine was 0%-idle, usermind produced garbage — all with no
error and no signal. ``doctor`` turns those into VISIBLE, warnable facts: for each
mechanism, is it firing, is it having an effect, or has it silently gone idle?

Pure local reads (recall.db / audit.db / state files + MEMORY.md size); never
writes, never a network call. Safe to run against a live deployment.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .backend import STATE_FILENAME as MEM4_STATE_FILENAME
from .dream import (
    DREAM_STATE_FILENAME, DEFAULT_THRESHOLD, DEFAULT_STALENESS_DAYS,
)
from .refine import DEFAULT_MEMORY_CHAR_LIMIT, REFINE_AGGRESSIVE_FILL

#: A component that hasn't fired within this many days (when it has pending work)
#: is flagged as stale.
STALE_AFTER_DAYS = 14

#: Mirrors ``mem4._MIN_INDEX_LEN`` (the backfill source's user-content filter).
#: Kept local so doctor never imports the provider module (host-only imports).
_BACKFILL_MIN_LEN = 12

#: Mirrors ``mem4.DEFAULT_HOTZONE_NUDGE_FILL``: warn once the hot zone is this full.
HOTZONE_WARN_FILL = 0.90


def _read_json(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _ro_conn(db: Path) -> Optional[sqlite3.Connection]:
    """Open a SQLite DB strictly read-only; None if it does not exist."""
    if not db.is_file():
        return None
    try:
        return sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    except sqlite3.Error:
        return None


def _iso(ts: Optional[float]) -> Optional[str]:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()
    except (ValueError, OSError):
        return None


def _age_days(iso_or_ts: Any) -> Optional[float]:
    """Age in days from an ISO string or a unix ts; None if unparseable."""
    if iso_or_ts is None:
        return None
    now = datetime.now(timezone.utc)
    try:
        if isinstance(iso_or_ts, (int, float)):
            then = datetime.fromtimestamp(float(iso_or_ts), tz=timezone.utc)
        else:
            then = datetime.fromisoformat(str(iso_or_ts))
            if then.tzinfo is None:
                then = then.replace(tzinfo=timezone.utc)
        return (now - then).total_seconds() / 86400.0
    except (ValueError, OSError):
        return None


def collect(home, *, char_limit: Optional[int] = None) -> Dict[str, Any]:
    """Gather health facts for every mem4 component. Read-only.

    Returns ``{"components": {name: {...}}, "warnings": [str, ...]}``.
    """
    home = Path(home)
    root = home / "mem4"
    if char_limit:
        limit = int(char_limit)
    else:
        # 2026-08-29 fix: doctor was reporting the stale 2200 fallback even
        # after memory_char_limit changed in config — resolve it properly.
        try:
            from .refine import RefinePlanner
            limit = RefinePlanner._resolve_char_limit("memory")
        except Exception:
            limit = DEFAULT_MEMORY_CHAR_LIMIT
    comp: Dict[str, Any] = {}
    warn: List[str] = []

    # -- ① recall store -----------------------------------------------------
    recall = {"db_exists": (root / "recall.db").is_file(), "docs": 0,
              "turns": 0, "microfiles": 0, "last_indexed": None}
    conn = _ro_conn(root / "recall.db")
    if conn is not None:
        try:
            recall["docs"] = conn.execute("SELECT count(*) FROM docs").fetchone()[0]
            for kind, n in conn.execute("SELECT kind, count(*) FROM docs GROUP BY kind"):
                if kind == "turn":
                    recall["turns"] = n
                elif kind == "microfile":
                    recall["microfiles"] = n
            mx = conn.execute("SELECT max(ts) FROM docs").fetchone()[0]
            recall["last_indexed"] = _iso(mx)
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    comp["recall"] = recall
    if recall["db_exists"] and recall["docs"] == 0:
        warn.append("recall 索引為空——冷記憶檢索無資料可召回(原則③受影響)。")

    # -- session import (① history backfill) --------------------------------
    # Progress of replaying the host's state.db sessions into recall: the
    # resumable cursor in .mem4_state.json vs the eligible user messages in
    # state.db (same filter as the default backfill source).
    st = _read_json(root / MEM4_STATE_FILENAME) or {}
    cursor = int(st.get("backfill_cursor") or 0)
    backfill = {"state_exists": (root / MEM4_STATE_FILENAME).is_file(),
                "complete": bool(st.get("backfill_complete", False)),
                "cursor": cursor, "source_exists": (home / "state.db").is_file(),
                "imported": None, "total": None, "pct": None}
    conn = _ro_conn(home / "state.db")
    if conn is not None:
        try:
            q = ("SELECT count(*) FROM messages WHERE role='user' AND active=1 "
                 "AND LENGTH(TRIM(COALESCE(content,''))) >= ?")
            total = conn.execute(q, (_BACKFILL_MIN_LEN,)).fetchone()[0]
            done = conn.execute(q + " AND id <= ?",
                                (_BACKFILL_MIN_LEN, cursor)).fetchone()[0]
            if backfill["complete"]:
                # Once complete, turns newer than the cursor are indexed live by
                # sync_turn, so the cursor stops moving: counting ids <= cursor
                # would make the % fall over time. Complete means everything.
                done = total
            backfill.update(imported=done, total=total,
                            pct=(done / total) if total else None)
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    comp["backfill"] = backfill
    # Only warn while incomplete: once complete, new turns are indexed live by
    # sync_turn, so imported < total afterwards is expected, not a fault.
    if (not backfill["complete"] and backfill["total"]
            and backfill["imported"] is not None
            and backfill["imported"] < backfill["total"]):
        warn.append(
            f"session 匯入尚未完成:已匯入 {backfill['imported']} / {backfill['total']} 則,"
            f"剩 {backfill['total'] - backfill['imported']} 則——下次啟動會從游標續跑;"
            "長期卡住可跑 `hermes mem4 rebuild`。")

    # -- prefetch (C-①), from audit ----------------------------------------
    prefetch = {"events": 0, "trigger_rate": None, "avg_injected_chars": None,
                "last_event": None, "uptake_7d": 0, "used_rate_7d": None}
    route = {"tool_calls": 0, "search_hit_rate": None, "route_hit_rate": None}
    conn = _ro_conn(root / "audit.db")
    if conn is not None:
        try:
            pf = conn.execute(
                "SELECT count(*), avg(CASE WHEN prefetch_triggered=1 THEN 1.0 ELSE 0.0 END),"
                " avg(injected_chars), max(ts) FROM audit_events WHERE kind='prefetch'"
            ).fetchone()
            if pf and pf[0]:
                prefetch.update(events=pf[0], trigger_rate=pf[1],
                                avg_injected_chars=(round(pf[2]) if pf[2] is not None else None),
                                last_event=_iso(pf[3]))
            up = conn.execute(
                "SELECT count(*), avg(CASE WHEN hit=1 THEN 1.0 ELSE 0.0 END) FROM audit_events "
                "WHERE kind='uptake' AND ts >= ?", (time.time() - 7 * 86400,)).fetchone()
            if up and up[0]:
                prefetch.update(uptake_7d=up[0], used_rate_7d=up[1])
            tc = conn.execute(
                "SELECT count(*) FROM audit_events WHERE tool_called IS NOT NULL "
                "AND tool_called <> ''").fetchone()
            route["tool_calls"] = tc[0] if tc else 0
            for kind, key in (("search", "search_hit_rate"), ("route", "route_hit_rate")):
                r = conn.execute(
                    "SELECT avg(CASE WHEN hit=1 THEN 1.0 ELSE 0.0 END) FROM audit_events "
                    "WHERE kind=?", (kind,)).fetchone()
                route[key] = r[0] if r else None
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    comp["prefetch"] = prefetch
    comp["route_tools"] = route

    # -- refine (C-②) -------------------------------------------------------
    mem_path = home / "memories" / "MEMORY.md"
    mem_chars = 0
    if mem_path.is_file():
        try:
            mem_chars = len(mem_path.read_text(encoding="utf-8"))
        except OSError:
            pass
    fill = (mem_chars / limit) if limit else 0.0
    microfiles_on_disk = sum(
        1 for p in root.glob("*.md")
        if not p.name.startswith("_") and p.name != "memory.md"
    ) if root.is_dir() else 0
    refine_state = _read_json(root / "_refine_state.json") or {}
    last_refine_ts = None
    conn = _ro_conn(root / "audit.db")
    if conn is not None:
        try:
            r = conn.execute(
                "SELECT max(ts) FROM audit_events WHERE kind='refine'").fetchone()
            last_refine_ts = _iso(r[0]) if r else None
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    refine = {
        "memory_chars": mem_chars, "char_limit": limit,
        "fill_ratio": round(fill, 3),
        "aggressive_zone": fill >= REFINE_AGGRESSIVE_FILL,
        "microfiles_on_disk": microfiles_on_disk,
        "ever_applied": bool(refine_state.get("last_applied_hash")),
        "last_refine_event": last_refine_ts,
    }
    comp["refine"] = refine
    if refine["aggressive_zone"] and not refine["ever_applied"]:
        warn.append(
            f"熱區填充 {fill:.0%} 已達積極區但 refine 從未套用——冷細節有被驅逐流失風險"
            "(原則②)。可 `hermes mem4 refine --apply`。")
    elif fill >= HOTZONE_WARN_FILL:
        warn.append(
            f"熱區已用 {mem_chars}/{limit} 字({fill:.0%}),接近上限——refine 已無可下沉內容時,"
            "需合併/移除條目騰出空間(mem4 會在系統提示提醒 agent);"
            "也可看 `hermes mem4 promote` 的降層提案。")

    # -- Dream (④) ----------------------------------------------------------
    ds = _read_json(root / DREAM_STATE_FILENAME) or {}
    last_consol = ds.get("last_consolidation_at")
    dream = {
        "consolidation_count": int(ds.get("consolidation_count", 0)),
        "last_consolidation_at": last_consol,
        "signals_since_last": int(ds.get("signals_since_last", 0)),
        "threshold": DEFAULT_THRESHOLD,
        "staleness_days": DEFAULT_STALENESS_DAYS,
        "last_consolidation_age_days": _age_days(last_consol),
    }
    comp["dream"] = dream
    if dream["consolidation_count"] == 0:
        if dream["signals_since_last"] > 0:
            warn.append(
                f"Dream 從未觸發(consolidation_count=0)但已累積 {dream['signals_since_last']} "
                "個訊號——定期做夢整理未運作(原則④)。")
    else:
        age = dream["last_consolidation_age_days"]
        if age is not None and age > STALE_AFTER_DAYS and dream["signals_since_last"] > 0:
            warn.append(
                f"Dream 上次整理已 {age:.0f} 天前且有 {dream['signals_since_last']} 個待整併"
                "訊號——可能停滯(原則④)。")

    # -- usermind ------------------------------------------------------------
    proposal = root / "_user_summary_proposal.md"
    usermind = {"proposal_exists": proposal.is_file(),
                "proposal_updated": _iso(proposal.stat().st_mtime) if proposal.is_file() else None}
    comp["usermind"] = usermind

    return {"components": comp, "warnings": warn,
            "generated_at": datetime.now(timezone.utc).isoformat()}


def _fmt_pct(x: Optional[float]) -> str:
    return f"{x:.0%}" if isinstance(x, (int, float)) else "—"


def format_report(rep: Dict[str, Any]) -> str:
    c = rep["components"]
    L: List[str] = ["", "mem4 doctor — 元件健康檢查", "─" * 40]

    rc = c["recall"]
    L.append(f"  ① recall    : {rc['docs']} docs (turn={rc['turns']} / microfile={rc['microfiles']})"
             f"  last={rc['last_indexed'] or '—'}")

    bf = c.get("backfill") or {}
    if bf.get("total") is not None:
        status = "完成" if bf["complete"] else "進行中"
        L.append(f"  session 匯入: 已匯入 {bf['imported']} / {bf['total']} 則"
                 f" ({_fmt_pct(bf['pct'])}·{status})  cursor={bf['cursor']}")
    elif bf:
        src = "找不到 state.db" if not bf.get("source_exists") else "state.db 無法讀取"
        L.append(f"  session 匯入: {'完成' if bf.get('complete') else '未完成'}"
                 f"  cursor={bf.get('cursor', 0)} ({src})")

    pf = c["prefetch"]
    L.append(f"  prefetch    : {pf['events']} events  trigger={_fmt_pct(pf['trigger_rate'])}"
             f"  avg_inject={pf['avg_injected_chars'] if pf['avg_injected_chars'] is not None else '—'} chars"
             f"  last={pf['last_event'] or '—'}")
    if pf.get("uptake_7d"):
        L.append(f"  採用(7d)    : 回覆用上注入內容 {_fmt_pct(pf['used_rate_7d'])}"
                 f" (n={pf['uptake_7d']},估計值)  明細:hermes mem4 audit --days 14")

    rt = c["route_tools"]
    L.append(f"  tools(route): model-initiated={rt['tool_calls']}  "
             f"search_hit={_fmt_pct(rt['search_hit_rate'])} route_hit={_fmt_pct(rt['route_hit_rate'])}")

    rf = c["refine"]
    zone = "積極" if rf["aggressive_zone"] else "被動"
    L.append(f"  ② refine    : 熱區 {rf['memory_chars']}/{rf['char_limit']} 字 "
             f"(填充 {rf['fill_ratio']:.0%}·{zone})  microfiles={rf['microfiles_on_disk']}"
             f"  ever_applied={rf['ever_applied']}  last={rf['last_refine_event'] or '—'}")

    dr = c["dream"]
    age = dr["last_consolidation_age_days"]
    age_s = f"{age:.0f}d ago" if age is not None else "never"
    L.append(f"  ④ dream     : consolidations={dr['consolidation_count']} ({age_s})  "
             f"signals={dr['signals_since_last']}/{dr['threshold']}")

    um = c["usermind"]
    L.append(f"  usermind    : proposal={'yes' if um['proposal_exists'] else 'no'}"
             f"{(' @' + um['proposal_updated']) if um['proposal_updated'] else ''}")

    L.append("")
    if rep["warnings"]:
        L.append("  ⚠ 建議：")
        for w in rep["warnings"]:
            L.append(f"    • {w}")
    else:
        L.append("  ✓ 無退化告警。")
    L.append("")
    return "\n".join(L)
