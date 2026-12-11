"""Tests for C-⑤ mem4 doctor — read-only component health + idle warnings."""

import json
import time
from datetime import datetime, timezone, timedelta

from mem4.doctor import collect, format_report
from mem4.recall import RecallStore


def _home(tmp_path):
    (tmp_path / "memories").mkdir(parents=True, exist_ok=True)
    (tmp_path / "mem4").mkdir(parents=True, exist_ok=True)
    return tmp_path


def _write_dream_state(tmp_path, **kw):
    (tmp_path / "mem4" / ".dream_state.json").write_text(
        json.dumps(kw), encoding="utf-8")


def test_empty_home_does_not_crash(tmp_path):
    _home(tmp_path)
    rep = collect(tmp_path)
    assert rep["components"]["recall"]["docs"] == 0
    assert rep["components"]["dream"]["consolidation_count"] == 0
    # signals_since_last defaults 0 → no dream warning on a truly empty home
    assert not any("Dream" in w for w in rep["warnings"])
    assert "mem4 doctor" in format_report(rep)


def test_dream_never_ran_with_pending_signals_warns(tmp_path):
    _home(tmp_path)
    _write_dream_state(tmp_path, consolidation_count=0, signals_since_last=5)
    rep = collect(tmp_path)
    assert any("Dream 從未觸發" in w for w in rep["warnings"])


def test_dream_stale_warns(tmp_path):
    _home(tmp_path)
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    _write_dream_state(tmp_path, consolidation_count=3,
                       last_consolidation_at=old, signals_since_last=4)
    rep = collect(tmp_path)
    assert rep["components"]["dream"]["last_consolidation_age_days"] > 14
    assert any("停滯" in w for w in rep["warnings"])


def test_refine_aggressive_zone_without_apply_warns(tmp_path):
    _home(tmp_path)
    (tmp_path / "memories" / "MEMORY.md").write_text("x" * 200, encoding="utf-8")
    rep = collect(tmp_path, char_limit=200)          # fill = 100% ≥ 0.80
    assert rep["components"]["refine"]["aggressive_zone"] is True
    assert any("refine 從未套用" in w for w in rep["warnings"])


def test_refine_aggressive_but_applied_no_warn(tmp_path):
    _home(tmp_path)
    (tmp_path / "memories" / "MEMORY.md").write_text("x" * 200, encoding="utf-8")
    (tmp_path / "mem4" / "_refine_state.json").write_text(
        json.dumps({"last_applied_hash": "abc"}), encoding="utf-8")
    rep = collect(tmp_path, char_limit=200)
    assert rep["components"]["refine"]["ever_applied"] is True
    assert not any("refine 從未套用" in w for w in rep["warnings"])


def test_recall_counts_and_healthy_home_no_warnings(tmp_path):
    _home(tmp_path)
    # a populated recall store
    rs = RecallStore(tmp_path / "mem4" / "recall.db")
    rs.index("turn:1", "峇里島 記帳 匯率", "turn", time.time())
    rs.index("microfile:sys", "host toothless", "microfile", time.time())
    rs.close()
    # small hot zone (low fill) + refine applied + dream recently ran, no pending
    (tmp_path / "memories" / "MEMORY.md").write_text("short", encoding="utf-8")
    _write_dream_state(tmp_path, consolidation_count=2,
                       last_consolidation_at=datetime.now(timezone.utc).isoformat(),
                       signals_since_last=0)
    rep = collect(tmp_path, char_limit=2200)
    assert rep["components"]["recall"]["docs"] == 2
    assert rep["components"]["recall"]["turns"] == 1
    assert rep["components"]["recall"]["microfiles"] == 1
    assert rep["warnings"] == []
    assert "✓ 無退化告警" in format_report(rep)


# -- session import (history backfill) progress ------------------------------

def _state_db(tmp_path, n_user, short=0):
    import sqlite3
    con = sqlite3.connect(tmp_path / "state.db")
    con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, "
                "role TEXT, content TEXT, timestamp REAL, active INTEGER)")
    for i in range(n_user):
        con.execute("INSERT INTO messages (session_id, role, content, timestamp, active) "
                    "VALUES ('s', 'user', ?, 0, 1)", (f"question number {i}",))
        con.execute("INSERT INTO messages (session_id, role, content, timestamp, active) "
                    "VALUES ('s', 'assistant', 'answer', 0, 1)")
    for _ in range(short):  # below the min-length filter: never imported
        con.execute("INSERT INTO messages (session_id, role, content, timestamp, active) "
                    "VALUES ('s', 'user', 'hi', 0, 1)")
    con.commit()
    con.close()


def _write_mem4_state(tmp_path, **kw):
    (tmp_path / "mem4" / ".mem4_state.json").write_text(json.dumps(kw), encoding="utf-8")


def test_backfill_progress_in_progress_warns(tmp_path):
    _home(tmp_path)
    _state_db(tmp_path, n_user=4, short=2)   # user ids 1,3,5,7 eligible
    _write_mem4_state(tmp_path, schema_version=1, backfill_cursor=3,
                      backfill_complete=False)
    rep = collect(tmp_path)
    bf = rep["components"]["backfill"]
    assert (bf["imported"], bf["total"]) == (2, 4)
    assert any("session 匯入尚未完成" in w for w in rep["warnings"])
    assert "已匯入 2 / 4 則" in format_report(rep)


def test_backfill_complete_no_warning(tmp_path):
    _home(tmp_path)
    _state_db(tmp_path, n_user=3)
    _write_mem4_state(tmp_path, schema_version=1, backfill_cursor=5,
                      backfill_complete=True)
    rep = collect(tmp_path)
    bf = rep["components"]["backfill"]
    assert (bf["imported"], bf["total"], bf["complete"]) == (3, 3, True)
    assert not any("session 匯入" in w for w in rep["warnings"])
    assert "完成" in format_report(rep)


def test_backfill_without_state_db(tmp_path):
    _home(tmp_path)
    rep = collect(tmp_path)
    bf = rep["components"]["backfill"]
    assert bf["total"] is None and bf["source_exists"] is False
    assert "找不到 state.db" in format_report(rep)


def test_backfill_complete_stays_100pct_as_new_turns_arrive(tmp_path):
    # Cursor froze at completion; later turns were indexed live by sync_turn.
    _home(tmp_path)
    _state_db(tmp_path, n_user=5)            # user ids 1,3,5,7,9
    _write_mem4_state(tmp_path, schema_version=1, backfill_cursor=3,
                      backfill_complete=True)
    bf = collect(tmp_path)["components"]["backfill"]
    assert (bf["imported"], bf["total"], bf["pct"]) == (5, 5, 1.0)


def test_hotzone_nearly_full_warns_even_after_refine_applied(tmp_path):
    _home(tmp_path)
    (tmp_path / "memories" / "MEMORY.md").write_text("x" * 190, encoding="utf-8")
    (tmp_path / "mem4" / "_refine_state.json").write_text(
        json.dumps({"last_applied_hash": "abc"}), encoding="utf-8")
    rep = collect(tmp_path, char_limit=200)          # 95%
    assert any("接近上限" in w for w in rep["warnings"])


def test_hotzone_below_threshold_no_fill_warning(tmp_path):
    _home(tmp_path)
    (tmp_path / "memories" / "MEMORY.md").write_text("x" * 100, encoding="utf-8")
    rep = collect(tmp_path, char_limit=200)          # 50%
    assert not any("接近上限" in w for w in rep["warnings"])


def test_doctor_shows_7d_uptake(tmp_path):
    from mem4.audit import Auditor
    _home(tmp_path)
    a = Auditor(tmp_path / "mem4" / "audit.db", enabled=True, session_id="s")
    a.record_uptake("q long enough here", used=True, overlap=4, novel=8, injected_chars=50)
    a.record_uptake("q long enough here", used=False, overlap=0, novel=8, injected_chars=50)
    rep = collect(tmp_path)
    assert rep["components"]["prefetch"]["uptake_7d"] == 2
    assert "採用(7d)" in format_report(rep) and "50%" in format_report(rep)
