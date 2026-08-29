"""Memory metabolism — frequency-based promotion/demotion (the missing half).

refine only sinks (L0 -> L2); nothing ever rises on usage evidence, and idle
pointers pay resident rent forever. This module reads audit.db (pure SQL,
zero LLM — deterministic like gate.py) and proposes:

  * PROMOTE — microfile codes with >= PROMOTE_MIN mem_route hits in the last
    WINDOW_DAYS and no pointer line in MEMORY.md: add one, so the hot zone
    advertises the drawer the model actually keeps opening (habit formation:
    high-frequency recall earns residency).
  * DEMOTE — pointer lines whose mem_route target equals their own code (safe
    to attribute activity) with ZERO route hits in DEMOTE_WINDOW_DAYS: drop
    the pointer line. The microfile and its recall index stay — knowledge is
    never lost, it just stops paying resident rent.

Proposal-only by default (_promote_proposal.md). --apply rewrites MEMORY.md
with a timestamped backup, same discipline as refine/slim.
"""
from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path
from typing import Dict, List, Tuple

from .refine import _summarize
from .backend import build_backend

WINDOW_DAYS = 30          # promotion evidence window
DEMOTE_WINDOW_DAYS = 45   # zero activity for this long => pointer is idle
PROMOTE_MIN = 3           # route hits needed to earn a pointer
MAX_PROMOTE = 3           # per run
MAX_DEMOTE = 2            # per run
PTR_RE = re.compile(r"^§(?P<code>[^\s⟪]+)\s+⟪mem4⟫.*mem_route\((?P<target>[^)]*)\)\s*$", re.S)


class PromotePlanner:
    def __init__(self, hermes_home) -> None:
        self.home = Path(hermes_home)
        self.memory = self.home / "memories" / "MEMORY.md"
        self.root = self.home / "mem4"
        self.audit = self.root / "audit.db"
        self.proposal = self.root / "_promote_proposal.md"

    # -- evidence -----------------------------------------------------------
    def _route_hits(self, days: int) -> Dict[str, int]:
        if not self.audit.is_file():
            return {}
        con = sqlite3.connect(f"file:{self.audit}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT query, COUNT(*) FROM audit_events "
                "WHERE kind='route' AND hit=1 AND ts >= ? GROUP BY query",
                (time.time() - days * 86400,)).fetchall()
        finally:
            con.close()
        return {code: n for code, n in rows if code}

    def _prefetch_exposures(self, days: int) -> Dict[str, int]:
        """Per-code prefetch surfacing counts, parsed from the audit route
        field (``…;codes=a,b``). 圓桌修正:mem_route 單獨只有 ~0.6 次/天,
        訊號太稀疏,升降決策近乎在雜訊上運作——把 prefetch 曝光納入活動計數。"""
        if not self.audit.is_file():
            return {}
        con = sqlite3.connect(f"file:{self.audit}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT route FROM audit_events WHERE kind='prefetch' AND hit=1 "
                "AND ts >= ? AND route LIKE '%codes=%'",
                (time.time() - days * 86400,)).fetchall()
        finally:
            con.close()
        out: Dict[str, int] = {}
        for (route,) in rows:
            for part in (route or "").split(";"):
                if part.startswith("codes="):
                    for c in part[6:].split(","):
                        if c:
                            out[c] = out.get(c, 0) + 1
        return out

    def _merged_activity(self, days: int) -> Dict[str, int]:
        merged = dict(self._route_hits(days))
        for c, n in self._prefetch_exposures(days).items():
            merged[c] = merged.get(c, 0) + n
        return merged

    # -- plan ---------------------------------------------------------------
    def plan(self) -> Tuple[List[Tuple[str, int, str]], List[Tuple[str, str]], List[str]]:
        text = self.memory.read_text(encoding="utf-8") if self.memory.is_file() else ""
        entries = text.split("\n§\n")
        pointered: Dict[str, str] = {}   # code -> entry text (self-targeted only)
        all_ptr_codes = set()
        for e in entries:
            m = PTR_RE.match(e.strip())
            if not m:
                continue
            all_ptr_codes.add(m.group("code"))
            if (m.group("target") or "").strip() == m.group("code"):
                pointered[m.group("code")] = e

        backend = build_backend("local-file", self.root)
        hits30 = self._merged_activity(WINDOW_DAYS)
        hits_demote = self._merged_activity(DEMOTE_WINDOW_DAYS)

        promotes: List[Tuple[str, int, str]] = []
        for code, n in sorted(hits30.items(), key=lambda kv: -kv[1]):
            if n < PROMOTE_MIN or code in all_ptr_codes:
                continue
            mf = backend.read_microfile(code)
            if mf is None:
                continue
            first = mf.content.strip().splitlines()[0] if mf.content.strip() else ""
            line = f"§{code} ⟪mem4⟫ {_summarize(first)} · mem_route({code})"
            promotes.append((code, n, line))
            if len(promotes) >= MAX_PROMOTE:
                break

        demotes: List[Tuple[str, str]] = []
        for code, entry in pointered.items():
            if hits_demote.get(code, 0) == 0:
                demotes.append((code, entry))
            if len(demotes) >= MAX_DEMOTE:
                break
        return promotes, demotes, entries

    # -- proposal / apply ---------------------------------------------------
    def render(self, promotes, demotes) -> str:
        lines = ["", "mem4 promote — 記憶代謝提案 (dry-run)",
                 "─" * 40,
                 f"  視窗: 升層 {WINDOW_DAYS} 天 (≥{PROMOTE_MIN} 次 mem_route) · "
                 f"降層 {DEMOTE_WINDOW_DAYS} 天零活動", ""]
        if promotes:
            lines.append("  升層(加指標行):")
            for code, n, line in promotes:
                lines.append(f"    +§{code}  ({n} hits/{WINDOW_DAYS}d, +{len(line)} chars)")
        if demotes:
            lines.append("  降層(移除指標行, 微檔保留):")
            for code, entry in demotes:
                lines.append(f"    -§{code}  (0 hits/{DEMOTE_WINDOW_DAYS}d, -{len(entry)} chars)")
        if not promotes and not demotes:
            lines.append("  無提案 — 代謝平衡。")
        lines += ["", "  套用: hermes mem4 promote --apply  (會先備份 MEMORY.md)", ""]
        return "\n".join(lines)

    def refresh_proposal(self) -> str:
        promotes, demotes, _ = self.plan()
        out = self.render(promotes, demotes)
        self.proposal.write_text(out, encoding="utf-8")
        return out

    def apply(self) -> str:
        from .memlock import memory_write_lock
        with memory_write_lock(self.home):
            return self._apply_locked()

    def _apply_locked(self) -> str:
        # plan() 在鎖內重跑 = CAS:鎖內看到的現況才是套用依據。
        promotes, demotes, entries = self.plan()
        if not promotes and not demotes:
            return "無提案 — 代謝平衡,未改動。"
        demote_texts = {e for _, e in demotes}
        kept = [e for e in entries if e not in demote_texts]
        kept += [line for _, _, line in promotes]
        new_text = "\n§\n".join(kept)
        bak = self.memory.with_name(
            f"MEMORY.md.bak-promote-{time.strftime('%Y%m%d-%H%M')}")
        bak.write_text(self.memory.read_text(encoding="utf-8"), encoding="utf-8")
        self.memory.write_text(new_text, encoding="utf-8")
        return (f"APPLIED: +{len(promotes)} pointer(s), -{len(demotes)} pointer(s); "
                f"backup: {bak.name}")
