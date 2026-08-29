"""One-shot migration: slim fat pointer entries in MEMORY.md (P2 real-replace).

v3 finding: 17 pointer lines hold 3,016 of L0's 3,979 chars, some up to 416
chars — legacy fat summaries written before/despite _SUMMARY_CHARS=80, kept
forever because refine preserves existing pointers verbatim. This script:

  1. backs up MEMORY.md,
  2. for every pointer entry longer than THRESHOLD: appends its full summary
     into the mem_route TARGET's microfile (no information loss; containment-
     checked so re-runs are idempotent), preserving the original route target,
  3. rewrites the pointer with an 80-char summary,
  4. leaves everything else byte-identical.

Run from ~/.hermes/plugins:  python3 -m mem4.eval.slim_pointers [--apply]
Then:  hermes mem4 rebuild   (reindex recall from files)
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

from ..refine import _summarize
from ..backend import build_backend, normalize_code

HOME = Path.home() / ".hermes"
MEMORY = HOME / "memories" / "MEMORY.md"
THRESHOLD = 120  # pointer lines longer than this get slimmed
MARK = "⟪"  # ⟪
PTR = re.compile(
    r"^§(?P<code>[^\s⟪]+)\s+⟪mem4⟫\s*(?P<summary>.*?)"
    r"\s*·?\s*mem_route\((?P<target>[^)]*)\)\s*$", re.S)
# legacy pointer-marked entries with no mem_route() tail (e.g. §sub2api)
PTR2 = re.compile(r"^§(?P<code>[^\s⟪]+)\s+⟪mem4⟫\s*(?P<summary>.*)$", re.S)


def main(apply: bool) -> None:
    text = MEMORY.read_text(encoding="utf-8")
    entries = text.split("\n§\n")
    backend = build_backend("local-file", HOME / "mem4")
    changed, saved = 0, 0
    out = []
    for e in entries:
        line = e.strip()
        m = PTR.match(line) if MARK in line else None
        if m is None and MARK in line:
            m = PTR2.match(line)
        if not m or len(line) <= THRESHOLD:
            out.append(e)
            continue
        code = m.group("code")
        summary = m.group("summary")
        target = m.groupdict().get("target")
        tcode = normalize_code(target or "") or normalize_code(code) or code
        short = _summarize(summary)
        new_line = f"§{code} ⟪mem4⟫ {short} · mem_route({target or tcode})"
        if len(new_line) >= len(line):
            out.append(e)
            continue
        # preserve the fat summary into the route target's microfile
        probe = re.sub(r"\s+", "", summary)[:40]
        mf = backend.read_microfile(tcode)
        content = mf.content if mf else ""
        if probe and probe not in re.sub(r"\s+", "", content):
            merged = (content.rstrip() + "\n" + summary).strip() if content else summary
            if apply:
                backend.write_microfile(tcode, merged)
        changed += 1
        saved += len(line) - len(new_line)
        print(f"{'SLIM' if apply else 'would-slim'} §{code}: "
              f"{len(line)} -> {len(new_line)} chars (target {tcode})")
        out.append(new_line)
    new_text = "\n§\n".join(out)
    print(f"\nentries slimmed: {changed}; chars {len(text)} -> {len(new_text)} "
          f"(saved {saved})")
    if apply and changed:
        bak = MEMORY.with_name(f"MEMORY.md.bak-slim-{time.strftime('%Y%m%d-%H%M')}")
        bak.write_text(text, encoding="utf-8")
        MEMORY.write_text(new_text, encoding="utf-8")
        print(f"APPLIED. backup: {bak}")
    elif not apply:
        print("dry-run only; use --apply to write.")


if __name__ == "__main__":
    main("--apply" in sys.argv)
