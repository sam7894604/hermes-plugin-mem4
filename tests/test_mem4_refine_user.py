"""Tests for refine USER.md target (2026-07-27).

USER.md 原本沒有任何瘦身管道;refine 參數化 target 後與 MEMORY.md 共用
抽取/備份/冪等/還原機制,但來源、上限、備份前綴、state key 各自獨立。
"""

import json

from mem4.refine import RefinePlanner

LONG_A = "叔鼠的技術偏好詳細紀錄:" + "偏好CLI工具、精簡回應、先查已知資料。" * 8
LONG_B = "Cloudflare gateway 設定細節:" + "BYOK、AI Gateway proxy、provider-native。" * 8
SHORT = "偏好語音溝通"


def _mk_home(tmp_path, user_entries, memory_entries=None):
    mems = tmp_path / "memories"
    mems.mkdir(parents=True, exist_ok=True)
    (mems / "USER.md").write_text("\n§\n".join(user_entries), encoding="utf-8")
    if memory_entries is not None:
        (mems / "MEMORY.md").write_text("\n§\n".join(memory_entries), encoding="utf-8")
    return tmp_path


def test_user_target_aggressive_promotes_and_shrinks(tmp_path):
    home = _mk_home(tmp_path, [LONG_A, SHORT, LONG_B], memory_entries=["memkeep"])
    before = (home / "memories" / "USER.md").read_text(encoding="utf-8")
    # char_limit 設成讓填充率 >80% → 積極模式
    p = RefinePlanner(home, target="user", char_limit=len(before) + 10)
    plan = p.plan()
    assert plan.aggressive is True
    result = p.apply(plan)
    assert result["applied"] is True
    after = (home / "memories" / "USER.md").read_text(encoding="utf-8")
    assert len(after) < len(before)              # 永不變大
    assert "⟪mem4⟫" in after                     # 指標已入 USER.md
    assert SHORT in after                        # 短條目原樣保留
    # 微檔存在且可讀
    codes = plan.promoted
    assert codes and (home / "mem4" / f"{codes[0]}.md").is_file()
    # MEMORY.md 完全未被動到
    assert (home / "memories" / "MEMORY.md").read_text(encoding="utf-8") == "memkeep"


def test_state_keys_are_independent(tmp_path):
    home = _mk_home(tmp_path, [LONG_A, LONG_B], memory_entries=[LONG_A, LONG_B])
    pm = RefinePlanner(home, target="memory", char_limit=100)
    pu = RefinePlanner(home, target="user", char_limit=100)
    assert pm.apply()["applied"] and pu.apply()["applied"]
    state = json.loads((home / "mem4" / "_refine_state.json").read_text(encoding="utf-8"))
    assert "last_applied_hash" in state and "user_last_applied_hash" in state
    assert state["last_applied_hash"] != ""      # user 的寫入沒蓋掉 memory 的


def test_user_backups_are_separated_and_restorable(tmp_path):
    home = _mk_home(tmp_path, [LONG_A, LONG_B], memory_entries=[LONG_A, LONG_B])
    before_user = (home / "memories" / "USER.md").read_text(encoding="utf-8")
    pm = RefinePlanner(home, target="memory", char_limit=100)
    pu = RefinePlanner(home, target="user", char_limit=100)
    assert pm.apply()["applied"] and pu.apply()["applied"]
    # 備份前綴各自獨立
    mem_backups = [p.name for p in pm.list_backups()]
    user_backups = [p.name for p in pu.list_backups()]
    assert all(n.startswith("MEMORY-") for n in mem_backups) and mem_backups
    assert all(n.startswith("USER-") for n in user_backups) and user_backups
    # restore 還原 USER.md,不動 MEMORY.md
    mem_now = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    r = pu.restore()
    assert r["restored"] is True
    assert (home / "memories" / "USER.md").read_text(encoding="utf-8") == before_user
    assert (home / "memories" / "MEMORY.md").read_text(encoding="utf-8") == mem_now


def test_apply_if_changed_idempotent_per_target(tmp_path):
    home = _mk_home(tmp_path, [LONG_A, LONG_B])
    pu = RefinePlanner(home, target="user", char_limit=100)
    first = pu.apply_if_changed()
    assert first["applied"] is True
    second = RefinePlanner(home, target="user", char_limit=100).apply_if_changed()
    assert second["applied"] is False            # hash-gate 冪等
    assert second["reason"] == "unchanged since last refine"


def test_default_target_stays_memory(tmp_path):
    p = RefinePlanner(tmp_path)
    assert p.target == "memory" and p.source_name == "MEMORY.md"
    assert p.memory_path.name == "MEMORY.md"
