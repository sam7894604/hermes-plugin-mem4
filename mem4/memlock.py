"""Cross-writer lock for the built-in hot-zone files (MEMORY.md / USER.md).

Roundtable finding (2026-08-29): three writers touch MEMORY.md — the built-in
memory tool, refine's persist-on-dream, and promote --apply — with no
coordination; interleaved read-modify-write silently drops entries. This flock
serialises mem4's OWN writers (refine persist, promote apply, one-shot
migrations). The built-in tool is host-side and cannot be covered from here —
mem4 writers therefore also re-read inside the lock (plan-inside-lock = CAS).
"""
from __future__ import annotations

import fcntl
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def memory_write_lock(hermes_home):
    lock_path = Path(hermes_home) / "memories" / ".mem4.write.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    f = open(lock_path, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(f, fcntl.LOCK_UN)
        finally:
            f.close()
