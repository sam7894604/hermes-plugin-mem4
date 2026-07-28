"""Tests for Phase 2 LLM 語意合併/重分類(fake LLM,驗證邏輯全確定性)。"""

import json

from mem4.llm_merge import LlmMergePlanner

MEM = ["Baserow JWT token 每次檢查年齡 >600s 重登",
       "Baserow 的 JWT 過期要用 .env 重新登入取得 token",
       "叔鼠膝蓋 Quadriceps Tendinopathy 熱敷有效",
       "§nas ⟪mem4⟫ NAS 資訊 · mem_route(nas)"]
USR = ["偏好語音溝通"]


def _mk(tmp_path, mem=MEM, usr=USR):
    d = tmp_path / "memories"
    d.mkdir(parents=True, exist_ok=True)
    (d / "MEMORY.md").write_text("\n§\n".join(mem), encoding="utf-8")
    (d / "USER.md").write_text("\n§\n".join(usr), encoding="utf-8")
    return tmp_path


def _llm(ops):
    return lambda messages: json.dumps({"ops": ops}, ensure_ascii=False)


def test_valid_merge_applies_and_backs_up(tmp_path):
    home = _mk(tmp_path)
    ops = [{"op": "merge", "target": "memory", "sources": [0, 1],
            "text": "Baserow JWT >600s 過期,用 .env 重登取得 token"}]
    p = LlmMergePlanner(home, llm=_llm(ops), memory_limit=4000, user_limit=2500)
    plan = p.plan()
    assert len(plan["ops"]) == 1 and not plan["rejected"]
    r = p.apply(plan)
    assert r["applied"] and r["merges"] == 1 and "MEMORY" in r["changed"]
    text = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    assert "重登取得 token" in text and text.count("Baserow") == 1
    assert list((home / "mem4" / "_refine_backups").glob("MEMORY-*.md"))


def test_hallucinated_token_rejected(tmp_path):
    home = _mk(tmp_path)
    ops = [{"op": "merge", "target": "memory", "sources": [0, 1],
            "text": "Baserow JWT 用 api-key-9999 重登"}]  # 9999 不在原文
    p = LlmMergePlanner(home, llm=_llm(ops), memory_limit=4000, user_limit=2500)
    plan = p.plan()
    assert not plan["ops"] and "hallucinated" in plan["rejected"][0][1]
    assert not p.apply(plan)["applied"]


def test_never_grow_rejected(tmp_path):
    home = _mk(tmp_path)
    long_text = MEM[0] + MEM[1] + "extra"
    ops = [{"op": "merge", "target": "memory", "sources": [0, 1], "text": long_text}]
    p = LlmMergePlanner(home, llm=_llm(ops), memory_limit=4000, user_limit=2500)
    plan = p.plan()
    assert not plan["ops"] and "never-grow" in plan["rejected"][0][1]


def test_move_verbatim_reclassify(tmp_path):
    home = _mk(tmp_path)
    ops = [{"op": "move", "from": "memory", "to": "user", "source": 2}]  # 膝蓋條目
    p = LlmMergePlanner(home, llm=_llm(ops), memory_limit=4000, user_limit=2500)
    r = p.apply()
    assert r["applied"] and r["moves"] == 1
    mem_text = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    usr_text = (home / "memories" / "USER.md").read_text(encoding="utf-8")
    assert "Quadriceps" not in mem_text
    assert MEM[2] in usr_text            # 逐字保留
    assert "偏好語音溝通" in usr_text    # 原條目不受影響


def test_pointer_entry_untouchable(tmp_path):
    home = _mk(tmp_path)
    ops = [{"op": "move", "from": "memory", "to": "user", "source": 3}]  # 指標條目
    p = LlmMergePlanner(home, llm=_llm(ops), memory_limit=4000, user_limit=2500)
    plan = p.plan()
    assert not plan["ops"] and "pointer" in plan["rejected"][0][1]


def test_cap_overflow_aborts_whole_batch(tmp_path):
    home = _mk(tmp_path)
    ops = [{"op": "move", "from": "memory", "to": "user", "source": 2}]
    p = LlmMergePlanner(home, llm=_llm(ops), memory_limit=4000, user_limit=30)
    r = p.apply()
    assert not r["applied"] and "char cap" in r["reason"]
    # 檔案零改動
    assert (home / "memories" / "USER.md").read_text(encoding="utf-8") == "\n§\n".join(USR)


def test_bad_json_is_safe_noop(tmp_path):
    home = _mk(tmp_path)
    p = LlmMergePlanner(home, llm=lambda m: "我覺得可以合併一些東西",
                        memory_limit=4000, user_limit=2500)
    plan = p.plan()
    assert not plan["ops"] and "invalid JSON" in plan["rejected"][0][1]
    assert not p.apply(plan)["applied"]


def test_no_llm_is_safe(tmp_path):
    home = _mk(tmp_path)
    p = LlmMergePlanner(home, llm=None, memory_limit=4000, user_limit=2500)
    assert p.plan()["error"] == "no llm"
    assert not p.apply()["applied"]


def test_write_proposal_creates_file(tmp_path):
    home = _mk(tmp_path)
    ops = [{"op": "move", "from": "memory", "to": "user", "source": 2}]
    p = LlmMergePlanner(home, llm=_llm(ops), memory_limit=4000, user_limit=2500)
    plan = p.plan()
    p.write_proposal(plan)
    text = p.proposal_path.read_text(encoding="utf-8")
    assert "move memory[2]" in text
    # 只寫提案檔,正本不動
    assert (home / "memories" / "MEMORY.md").read_text(encoding="utf-8") == "\n§\n".join(MEM)
