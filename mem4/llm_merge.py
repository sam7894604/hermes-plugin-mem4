"""Phase 2 — LLM 語意合併 + 重分類(2026-07-27)。

refine(確定性)只會依長度抽條目,不懂語意:合併重複短條目、把放錯桶的
USER 特質從 MEMORY 搬到 USER.md,都需要理解內容。本模組把這兩件事交給
host LLM **提案**,但落地與否由確定性硬驗證決定——弱模型輸出一律不可信:

  * merge:同清單多條合併成一條。驗證:輸出必須比輸入總和短(永不變大)、
    不得引入輸入沒有的 ASCII token / 數字(防幻覺,字面檢查)。
  * move:跨清單搬家。**逐字保留原文、不准改寫** → 零幻覺風險。
  * 指標條目(⟪mem4⟫,refine 的產物)一律不可動。
  * 套用後兩檔都必須 ≤ 各自 char cap,否則整批放棄。
  * 備份沿用 refine 的 ``_refine_backups/{MEMORY,USER}-<TS>.md`` —— 可直接用
    ``hermes mem4 refine [--user] --restore`` 還原,不另造還原路徑。

模式(memory.mem4.llm_merge.mode):``off``(預設)| ``dry-run``(Dream 後只寫
提案檔)| ``on``(Dream 後驗證通過即套用)。CLI ``hermes mem4 llm-merge``
不受 mode 限制(手動顯式操作)。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .refine import ENTRY_DELIMITER, _is_pointer

PROPOSAL_FILENAME = "_llm_merge_proposal.md"
BACKUP_DIRNAME = "_refine_backups"

SYSTEM_PROMPT = (
    "你是記憶整理器。輸入是兩份條目清單:MEMORY(工作/技術/專案事實)與 "
    "USER(使用者本人的特質、偏好、個人檔案)。只允許兩種操作:\n"
    "1) merge:把同一份清單內語意重複或高度相關的多條,合併成一條更短的條目。"
    "合併結果不得加入任何原文沒有的資訊,數字、代號、路徑必須原樣保留。\n"
    "2) move:把放錯清單的條目搬到另一份清單(例如 MEMORY 裡描述使用者本人"
    "偏好/健康/收入的條目應在 USER)。搬家逐字保留,不改寫。\n"
    "輸出嚴格 JSON,不要任何其他文字:\n"
    '{"ops":[{"op":"merge","target":"memory","sources":[0,2],"text":"..."},'
    '{"op":"move","from":"memory","to":"user","source":5}]}\n'
    "沒有值得做的操作就輸出 {\"ops\":[]}。寧可少做,不確定就不動。"
)

#: 幻覺字面檢查:輸出中的 ASCII token(≥3 字元)與數字串都必須出現在輸入裡。
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/\-]{2,}")


def _entries(text: str) -> List[str]:
    return [e.strip() for e in text.split(ENTRY_DELIMITER) if e.strip()]


def _join(entries: List[str]) -> str:
    return ENTRY_DELIMITER.join(entries)


class LlmMergePlanner:
    """LLM 提案 + 確定性驗證 + 備份套用。``llm``: callable(messages)->str。"""

    def __init__(self, hermes_home, *, llm: Optional[Callable] = None,
                 memory_limit: int = 0, user_limit: int = 0):
        self.home = Path(hermes_home)
        self.memory_path = self.home / "memories" / "MEMORY.md"
        self.user_path = self.home / "memories" / "USER.md"
        self.mem4_root = self.home / "mem4"
        self.backup_dir = self.mem4_root / BACKUP_DIRNAME
        self.proposal_path = self.mem4_root / PROPOSAL_FILENAME
        self.llm = llm
        if not memory_limit or not user_limit:
            from .refine import RefinePlanner
            memory_limit = memory_limit or RefinePlanner._resolve_char_limit("memory")
            user_limit = user_limit or RefinePlanner._resolve_char_limit("user")
        self.memory_limit = int(memory_limit)
        self.user_limit = int(user_limit)

    # -- 讀取與提示 ----------------------------------------------------------

    def _read(self, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8") if path.is_file() else ""
        except OSError:
            return ""

    def _build_messages(self, mem: List[str], usr: List[str]) -> List[dict]:
        def fmt(name, entries):
            lines = [f"## {name}"]
            for i, e in enumerate(entries):
                tag = "(指標,不可動)" if _is_pointer(e) else ""
                lines.append(f"[{i}]{tag} {e}")
            return "\n".join(lines)
        body = fmt("MEMORY", mem) + "\n\n" + fmt("USER", usr)
        return [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": body}]

    # -- 提案 ---------------------------------------------------------------

    def plan(self) -> dict:
        """呼叫 LLM 取得操作提案並逐一驗證。回傳
        {"ops":[驗證通過], "rejected":[(op,原因)], "mem":..., "usr":..., "raw":...}"""
        mem = _entries(self._read(self.memory_path))
        usr = _entries(self._read(self.user_path))
        if not mem and not usr:
            return {"ops": [], "rejected": [], "mem": mem, "usr": usr,
                    "raw": "", "error": "no entries"}
        if self.llm is None:
            return {"ops": [], "rejected": [], "mem": mem, "usr": usr,
                    "raw": "", "error": "no llm"}
        try:
            raw = self.llm(self._build_messages(mem, usr)) or ""
        except Exception as e:
            return {"ops": [], "rejected": [], "mem": mem, "usr": usr,
                    "raw": "", "error": f"llm failed: {e}"}
        ops, rejected = self._validate(raw, mem, usr)
        return {"ops": ops, "rejected": rejected, "mem": mem, "usr": usr,
                "raw": raw, "error": None}

    @staticmethod
    def _parse_json(raw: str) -> Optional[dict]:
        s = raw.strip()
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.MULTILINE).strip()
        m = re.search(r"\{.*\}", s, re.DOTALL)
        if not m:
            return None
        try:
            d = json.loads(m.group(0))
            return d if isinstance(d, dict) and isinstance(d.get("ops"), list) else None
        except ValueError:
            return None

    def _validate(self, raw: str, mem: List[str], usr: List[str]):
        """確定性硬驗證。回傳 (通過的 ops, [(op, 拒絕原因)])。"""
        data = self._parse_json(raw)
        if data is None:
            return [], [({"raw": raw[:200]}, "invalid JSON")]
        lists = {"memory": mem, "user": usr}
        ok: List[dict] = []
        rejected: List[tuple] = []
        used = {"memory": set(), "user": set()}

        def usable(side: str, idx) -> Optional[str]:
            if not isinstance(idx, int) or not (0 <= idx < len(lists[side])):
                return None
            if idx in used[side] or _is_pointer(lists[side][idx]):
                return None
            return lists[side][idx]

        for op in data["ops"]:
            if not isinstance(op, dict):
                rejected.append((op, "not a dict")); continue
            kind = op.get("op")
            if kind == "merge":
                side = op.get("target")
                srcs = op.get("sources") or []
                text = (op.get("text") or "").strip()
                if side not in lists or len(srcs) < 2 or not text:
                    rejected.append((op, "bad merge shape")); continue
                bodies = [usable(side, i) for i in srcs]
                if None in bodies or len(set(srcs)) != len(srcs):
                    rejected.append((op, "bad/pointer/reused source index")); continue
                if len(text) >= sum(len(b) for b in bodies):
                    rejected.append((op, "merged text not shorter (never-grow)")); continue
                blob = " ".join(bodies).lower()
                alien = [t for t in _TOKEN_RE.findall(text) if t.lower() not in blob]
                if alien:
                    rejected.append((op, f"hallucinated tokens: {alien[:5]}")); continue
                for i in srcs:
                    used[side].add(i)
                ok.append(op)
            elif kind == "move":
                src_side, dst_side = op.get("from"), op.get("to")
                idx = op.get("source")
                if src_side not in lists or dst_side not in lists or src_side == dst_side:
                    rejected.append((op, "bad move shape")); continue
                if usable(src_side, idx) is None:
                    rejected.append((op, "bad/pointer/reused source index")); continue
                used[src_side].add(idx)
                ok.append(op)
            else:
                rejected.append((op, f"unknown op {kind!r}"))
        return ok, rejected

    # -- 套用 ---------------------------------------------------------------

    def _apply_ops(self, ops: List[dict], mem: List[str], usr: List[str]):
        """純函式:回傳套用後的 (mem, usr)。merge 結果放首個來源位、move 附到目的尾。"""
        lists = {"memory": list(mem), "user": list(usr)}
        drop = {"memory": set(), "user": set()}
        replace: Dict[tuple, str] = {}
        append: Dict[str, List[str]] = {"memory": [], "user": []}
        for op in ops:
            if op["op"] == "merge":
                side, srcs = op["target"], sorted(set(op["sources"]))
                replace[(side, srcs[0])] = op["text"].strip()
                for i in srcs[1:]:
                    drop[side].add(i)
            else:  # move
                src_side, dst, idx = op["from"], op["to"], op["source"]
                append[dst].append(lists[src_side][idx])
                drop[src_side].add(idx)
        out = {}
        for side in ("memory", "user"):
            kept = []
            for i, e in enumerate(lists[side]):
                if i in drop[side]:
                    continue
                kept.append(replace.get((side, i), e))
            kept.extend(append[side])
            out[side] = kept
        return out["memory"], out["user"]

    def apply(self, plan: Optional[dict] = None) -> dict:
        plan = plan or self.plan()
        if plan.get("error"):
            return {"applied": False, "reason": plan["error"]}
        if not plan["ops"]:
            return {"applied": False, "reason": "no validated ops"}
        mem, usr = plan["mem"], plan["usr"]
        new_mem, new_usr = self._apply_ops(plan["ops"], mem, usr)
        mem_text, usr_text = _join(new_mem), _join(new_usr)
        # cap 守門:任一檔超過上限 → 整批放棄。
        if len(mem_text) > self.memory_limit or len(usr_text) > self.user_limit:
            return {"applied": False, "reason": "would exceed char cap"}

        from datetime import datetime, timezone
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        changed = []
        for name, path, old, new in (
                ("MEMORY", self.memory_path, _join(mem), mem_text),
                ("USER", self.user_path, _join(usr), usr_text)):
            if old == new:
                continue
            (self.backup_dir / f"{name}-{stamp}.md").write_text(old, encoding="utf-8")
            tmp = path.with_suffix(".md.llmmerge-tmp")
            try:
                tmp.write_text(new, encoding="utf-8")
                os.replace(str(tmp), str(path))
            except OSError as e:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return {"applied": False, "reason": f"atomic write failed: {e}",
                        "stamp": stamp}
            changed.append(name)
        n_merge = sum(1 for o in plan["ops"] if o["op"] == "merge")
        n_move = sum(1 for o in plan["ops"] if o["op"] == "move")
        return {"applied": True, "stamp": stamp, "changed": changed,
                "merges": n_merge, "moves": n_move,
                "memory_chars": (len(_join(mem)), len(mem_text)),
                "user_chars": (len(_join(usr)), len(usr_text))}

    # -- 呈現 ---------------------------------------------------------------

    def render(self, plan: dict) -> str:
        lines = ["", "mem4 llm-merge — 語意合併/重分類提案", "─" * 40]
        if plan.get("error"):
            lines += [f"  無提案:{plan['error']}", ""]
            return "\n".join(lines)
        if not plan["ops"] and not plan["rejected"]:
            lines += ["  LLM 判定無需操作(寧可少做)。", ""]
            return "\n".join(lines)
        for op in plan["ops"]:
            if op["op"] == "merge":
                lines.append(f"  ✓ merge {op['target']} {op['sources']} → "
                             f"「{op['text'][:60]}…」" if len(op['text']) > 60
                             else f"  ✓ merge {op['target']} {op['sources']} → 「{op['text']}」")
            else:
                lines.append(f"  ✓ move {op['from']}[{op['source']}] → {op['to']}")
        for op, why in plan["rejected"]:
            lines.append(f"  ✗ 拒絕 {str(op)[:70]} — {why}")
        lines.append("")
        return "\n".join(lines)

    def write_proposal(self, plan: dict) -> None:
        """把提案渲染結果寫入提案檔(CLI dry-run 與 Dream 路徑共用)。"""
        self.mem4_root.mkdir(parents=True, exist_ok=True)
        self.proposal_path.write_text(self.render(plan), encoding="utf-8")

    def refresh_proposal(self) -> Optional[dict]:
        """Dream dry-run 路徑:出提案寫檔,永不套用。"""
        try:
            plan = self.plan()
            self.write_proposal(plan)
            return plan
        except Exception:
            return None
