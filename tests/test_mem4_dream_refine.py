"""Tests for ④ Dream → §3 refine follow-through (2026-07-27).

做夢真的跑完後,同一口氣 re-refine 熱區(persist_on_dream opt-in),
讓「做夢」不只整 mirror,也會縮 L0。覆蓋:session_end / pre_compress /
threshold 三條路徑都會 follow-through、沒做夢不 refine、旗標關閉不 refine。
"""

import json

from mem4 import Mem4MemoryProvider


def _mk_provider(tmp_path, *, persist=True, threshold=2):
    provider = Mem4MemoryProvider({
        "backend": "local-file",
        "dream": {"enabled": True, "threshold": threshold, "staleness_days": 7},
        "refine": {"persist_on_dream": persist},
        "audit": {"enabled": False},
    })
    provider.initialize("s1", hermes_home=str(tmp_path))
    return provider


def _patch_recorder(provider):
    calls = []
    provider._persist_refine = lambda home: calls.append(str(home))
    return calls


def _dream_state(tmp_path):
    return json.loads(
        (tmp_path / "mem4" / ".dream_state.json").read_text(encoding="utf-8"))


def test_session_end_dream_persists_refine(tmp_path):
    provider = _mk_provider(tmp_path, persist=True, threshold=2)
    calls = _patch_recorder(provider)
    provider.sync_turn("第一個對話輪次內容夠長可索引", "回覆一")
    provider.sync_turn("第二個對話輪次內容夠長可索引", "回覆二")
    provider.on_session_end([])
    assert _dream_state(tmp_path)["consolidation_count"] >= 1  # 做夢真的跑了
    assert calls == [str(tmp_path)]                            # 跟跑了 refine


def test_pre_compress_dream_persists_refine(tmp_path):
    provider = _mk_provider(tmp_path, persist=True, threshold=2)
    calls = _patch_recorder(provider)
    provider.sync_turn("第一個對話輪次內容夠長可索引", "回覆一")
    provider.sync_turn("第二個對話輪次內容夠長可索引", "回覆二")
    provider.on_pre_compress([])
    assert _dream_state(tmp_path)["consolidation_count"] >= 1
    assert calls == [str(tmp_path)]


def test_memory_write_threshold_dream_persists_refine(tmp_path):
    provider = _mk_provider(tmp_path, persist=True, threshold=2)
    calls = _patch_recorder(provider)
    provider.on_memory_write("add", "memory", "第一筆記憶內容")
    provider.on_memory_write("add", "memory", "第二筆記憶內容")
    assert _dream_state(tmp_path)["consolidation_count"] >= 1
    assert len(calls) == 1


def test_no_dream_run_no_refine(tmp_path):
    # idle(無 pending signal)→ 沒做夢 → 絕不 refine
    provider = _mk_provider(tmp_path, persist=True, threshold=3)
    calls = _patch_recorder(provider)
    provider.on_session_end([])
    assert not (tmp_path / "mem4" / ".dream_state.json").exists()
    assert calls == []


def test_below_threshold_no_refine(tmp_path):
    # 有 signal 但未達門檻、未過 staleness → 沒做夢 → 不 refine
    provider = _mk_provider(tmp_path, persist=True, threshold=10)
    calls = _patch_recorder(provider)
    provider.sync_turn("只有一輪的對話內容夠長可索引", "回覆")
    provider.on_session_end([])
    assert _dream_state(tmp_path)["consolidation_count"] == 0
    assert calls == []


def test_flag_off_dream_runs_but_no_refine(tmp_path):
    # persist_on_dream=False → 做夢照跑,但不 refine(維持提案制)
    provider = _mk_provider(tmp_path, persist=False, threshold=2)
    calls = _patch_recorder(provider)
    provider.sync_turn("第一個對話輪次內容夠長可索引", "回覆一")
    provider.sync_turn("第二個對話輪次內容夠長可索引", "回覆二")
    provider.on_session_end([])
    assert _dream_state(tmp_path)["consolidation_count"] >= 1
    assert calls == []


def test_persist_failure_is_nonfatal(tmp_path):
    # refine 爆掉不能炸到主路徑(non-fatal)
    provider = _mk_provider(tmp_path, persist=True, threshold=2)

    def _boom(home):
        raise RuntimeError("refine exploded")

    provider._persist_refine = _boom
    provider.sync_turn("第一個對話輪次內容夠長可索引", "回覆一")
    provider.sync_turn("第二個對話輪次內容夠長可索引", "回覆二")
    provider.on_session_end([])  # 不應 raise
    assert _dream_state(tmp_path)["consolidation_count"] >= 1
