"""Tests for ④ Dream manual force path (hermes mem4 dream --force, 2026-07-27).

force=True 跳過觸發 gate(不需 signal/threshold/staleness),
但 feature flag 與 lock 仍優先。
"""

from datetime import datetime, timezone

from mem4.dream import DreamProcessor

NOW = datetime(2026, 7, 27, 12, 0, 0, tzinfo=timezone.utc)


def _seed_mirror(root, target, bodies):
    d = root / "_mirror"
    d.mkdir(parents=True, exist_ok=True)
    text = "".join(f"\n<!-- 2026-07-27T00:00:00 add -->\n{b}\n" for b in bodies)
    (d / f"{target}.md").write_text(text, encoding="utf-8")


def test_force_runs_without_any_signal(tmp_path):
    root = tmp_path / "mem4"
    root.mkdir()
    _seed_mirror(root, "memory", ["dup", "dup", "uniq"])
    dp = DreamProcessor(root, enabled=True, threshold=25, staleness_days=7)
    # 零 signal:一般 gate 會 idle skip;force 直接做夢。
    res = dp.maybe_consolidate("cli", now=NOW, force=True)
    assert res.ran is True and res.reason == "forced"
    assert res.targets == {"memory": {"before": 3, "after": 2}}
    st = dp.load()
    assert st.consolidation_count == 1
    assert st.last_consolidation_at == NOW.isoformat()


def test_force_still_noop_when_disabled(tmp_path):
    root = tmp_path / "mem4"
    root.mkdir()
    _seed_mirror(root, "memory", ["a", "a"])
    dp = DreamProcessor(root, enabled=False, threshold=25, staleness_days=7)
    res = dp.maybe_consolidate("cli", now=NOW, force=True)
    assert res.ran is False and res.skipped == "disabled"
    assert not (root / ".dream_state.json").exists()


def test_force_respects_lock(tmp_path):
    root = tmp_path / "mem4"
    root.mkdir()
    _seed_mirror(root, "memory", ["a", "a"])
    dp = DreamProcessor(root, enabled=True, threshold=25, staleness_days=7)
    (root / ".dream.lock").write_text("held", encoding="utf-8")
    # 用真實 now:剛寫入的 lock 是新鮮的(非 stale),force 也必須尊重。
    res = dp.maybe_consolidate("cli", force=True)
    assert res.ran is False and res.skipped == "locked"


def test_non_force_gate_semantics_unchanged(tmp_path):
    # 回歸保護:不帶 force 的行為與既有 gate 完全一致(idle skip)。
    root = tmp_path / "mem4"
    root.mkdir()
    dp = DreamProcessor(root, enabled=True, threshold=25, staleness_days=7)
    res = dp.maybe_consolidate("cli", now=NOW)
    assert res.ran is False and "idle" in res.skipped
