"""CLI for the mem4 memory plugin: ``hermes mem4 rebuild``.

Exposes the "derived layers are always reconstructible" guarantee (Fable 5
review §5) as a command: rebuild mem4's FTS5 recall index from the
source-of-truth files (microfiles + mirror logs), never touching the built-in
MEMORY.md/USER.md.
"""

from __future__ import annotations


def _ensure_importable() -> None:
    """Make ``import mem4.*`` work whether mem4 is bundled or a user plugin.

    Bundled it imports as ``plugins.memory.mem4``; installed under
    ``$HERMES_HOME/plugins/`` it loads via a synthetic namespace, so the
    absolute path ``plugins.memory.mem4`` is NOT importable. Adding the
    directory that contains the ``mem4`` package to sys.path lets the harness
    and provider be imported as top-level ``mem4`` in both layouts.
    """
    import sys
    from pathlib import Path

    parent = str(Path(__file__).resolve().parent.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)


def cmd_rebuild(args) -> None:
    from hermes_constants import get_hermes_home
    _ensure_importable()
    from mem4 import Mem4MemoryProvider

    provider = Mem4MemoryProvider()
    provider.initialize("cli-rebuild", hermes_home=str(get_hermes_home()), platform="cli")
    if not provider._active:
        print("  mem4 is not active (check memory.mem4.backend). Nothing to rebuild.\n")
        return
    result = provider.rebuild()
    provider.shutdown()
    print("\nmem4 recall rebuild\n" + "─" * 32)
    print(f"  indexed (microfiles/mirror): {result.get('indexed', 0)}")
    print(f"  total recall docs:           {result.get('recall_docs', 0)}\n")


def cmd_eval(args) -> None:
    _ensure_importable()
    from mem4.eval.harness import run_all, format_full_report

    print(format_full_report(run_all()))


def cmd_audit(args) -> None:
    """Query the local SQLite audit store (② real-traffic measurement).

    Reads ``$HERMES_HOME/mem4/audit.db`` and prints the per-event rollup plus
    the paired counterfactual (Layer 2). This is the simple query interface over
    the audit store; for ad-hoc slicing use ``Auditor.query(sql)`` in Python.
    """
    from pathlib import Path
    from hermes_constants import get_hermes_home
    _ensure_importable()
    from mem4.audit import Auditor, AUDIT_DB_FILENAME
    from mem4.eval.harness import paired_counterfactual

    db = Path(get_hermes_home()) / "mem4" / AUDIT_DB_FILENAME
    events = Auditor(db).read_events()
    print("\nmem4 audit  (" + str(db) + ")\n" + "─" * 40)
    if not events:
        print("  no events yet (enable memory.mem4.audit.enabled: true)\n")
        return
    s = Auditor.summarize(events)
    print(f"  events:                {s['n_events']}  "
          f"(search={s['n_search']} route={s['n_route']} prefetch={s['n_prefetch']})")
    print(f"  model-initiated tools: {s['n_tool_calls']}  "
          f"(the model-decision path; prefetch is automatic)")
    print(f"  search / route hit:    {s['search_hit_rate']:.0%} / {s['route_hit_rate']:.0%}")
    print(f"  prefetch trigger rate: {s['prefetch_trigger_rate']:.0%}")
    print(f"  route distribution:    {s['route_distribution']}")
    print(f"  avg injected chars:    {s['avg_injected_chars']}")
    print(f"  median paired diff:    {s['median_paired_diff_tokens']} tokens "
          f"(baseline−mem4; counterfactual — see note)")
    paired = paired_counterfactual(events)
    if paired.get("n"):
        pd = paired["paired_diff_tokens"]
        print(f"  paired diff min/med/max: {pd['min']:.0f}/{pd['median']:.0f}/{pd['max']:.0f}  "
              f"(mem4 cheaper {paired['mem4_cheaper_fraction']:.0%} of queries)")
    days = int(getattr(args, "days", 0) or 0)
    if days > 0:
        print("\n" + format_daily_report(Auditor(db).daily_report(days), days), end="")
    print()


def format_daily_report(rows, days: int) -> str:
    """Render ``Auditor.daily_report`` as a fixed-width table."""
    def pct(x):
        return f"{x:.0%}" if isinstance(x, (int, float)) else "—"
    head = (f"  每日命中率(近 {days} 天)\n"
            "  date        prefetch  觸發   採用(n)       tools  search  route  nudge\n")
    if not rows:
        return head + "  (no events in range)\n"
    lines = []
    for r in rows:
        lines.append(
            f"  {r['date']}  {r['prefetch']:>8}  {pct(r['trigger_rate']):>4}  "
            f"{pct(r['used_rate']):>4}({r['uptake_measured']:>3})     "
            f"{r['tool_calls']:>5}  {pct(r['search_hit_rate']):>6}  "
            f"{pct(r['route_hit_rate']):>5}  {r['nudges']:>5}")
    note = ("  觸發 = prefetch 有注入的比例;採用 = 注入內容被回覆實際用上的比例"
            "(估計值:回覆重用 ≥3 個注入獨有詞);tools = 模型主動 mem_search/mem_route。\n")
    return head + "\n".join(lines) + "\n" + note


def cmd_refine(args) -> None:
    """§3 縮限式放寬 — 精煉 MEMORY.md 熱區。

    預設 dry-run 只出提案；``--apply`` 需顯式且會先備份、可 ``--restore`` 還原；
    自動路徑（bootstrap / Dream④）永不走這條 apply。
    """
    from pathlib import Path
    from hermes_constants import get_hermes_home
    _ensure_importable()
    from mem4.refine import RefinePlanner
    from mem4.audit import Auditor, AUDIT_DB_FILENAME

    home = get_hermes_home()
    auditor = Auditor(
        Path(home) / "mem4" / AUDIT_DB_FILENAME,
        enabled=True, arm="experiment", session_id="cli-refine",
    )
    target = "user" if getattr(args, "user", False) else "memory"
    planner = RefinePlanner(home, auditor=auditor, target=target)
    flag = "--user " if target == "user" else ""

    if getattr(args, "restore", False):
        result = planner.restore(getattr(args, "ts", None))
        print("\nmem4 refine --restore\n" + "─" * 32)
        if result.get("restored"):
            print(f"  已還原 {planner.source_name} ← {result['from']}\n")
        else:
            print(f"  未還原：{result.get('reason')}\n")
            backups = planner.list_backups()
            if backups:
                print("  可用備份：")
                for p in backups:
                    print(f"    {p.name}")
                print()
        return

    plan = planner.plan()
    print(planner.render_plan(plan))

    if getattr(args, "apply", False):
        result = planner.apply(plan)
        print("mem4 refine --apply\n" + "─" * 32)
        if result.get("applied"):
            print(f"  已改寫 {planner.source_name}（{result['before_bytes']} → "
                  f"{result['after_bytes']} bytes）")
            print(f"  微檔：{result['microfiles']}  "
                  f"（覆寫既有並備份：{result['overwritten_microfiles']}）")
            print(f"  備份：{result['backup']}")
            print(f"  還原：hermes mem4 refine {flag}--restore {result['stamp']}\n")
        else:
            print(f"  未套用：{result.get('reason')}\n")


def cmd_dream(args) -> None:
    """④ — 手動觸發 Dream 整併(mirror 去重 + 跟跑 refine persist)。

    預設仍走觸發 gate(idle/threshold/staleness,和自動路徑同語意);
    ``--force`` 跳過 gate 直接做夢(feature flag 與 lock 仍有效)。
    做夢真的跑了之後預設跟跑 refine persist(冪等、先備份、可
    ``hermes mem4 refine --restore`` 還原);``--no-refine`` 只整 mirror。
    """
    from pathlib import Path
    from hermes_constants import get_hermes_home
    _ensure_importable()
    from mem4.dream import DreamProcessor
    from mem4.refine import RefinePlanner

    home = get_hermes_home()
    dp = DreamProcessor(Path(home) / "mem4")
    res = dp.maybe_consolidate("cli", force=getattr(args, "force", False))
    print("\nmem4 dream\n" + "─" * 32)
    if not res.ran:
        print(f"  未做夢：{res.skipped}")
        if not getattr(args, "force", False):
            print("  （--force 可跳過觸發 gate 強制做夢）\n")
        else:
            print()
        return
    print(f"  已做夢（reason={res.reason}）")
    for name, t in (res.targets or {}).items():
        print(f"    {name}: {t['before']} → {t['after']} 條")
    if getattr(args, "no_refine", False):
        print("  （--no-refine：略過 refine 跟跑）\n")
        return
    for target, flag in (("memory", ""), ("user", "--user ")):
        planner = RefinePlanner(home, target=target)
        result = planner.apply_if_changed()
        if result.get("applied"):
            print(f"  refine 跟跑：{planner.source_name} {result['before_bytes']} → "
                  f"{result['after_bytes']} bytes（微檔 {result['microfiles']}）")
            print(f"  備份：{result['backup']}")
            print(f"  還原：hermes mem4 refine {flag}--restore {result['stamp']}")
        else:
            print(f"  refine 跟跑：{planner.source_name} 未套用"
                  f"（{result.get('reason', 'no change')}）")
    print()


def cmd_llm_merge(args) -> None:
    """Phase 2 — LLM 語意合併/重分類(merge 同清單重複、move 放錯桶的條目)。

    預設 dry-run 只出提案;``--apply`` 經確定性硬驗證後套用(先備份,可
    ``hermes mem4 refine [--user] --restore`` 還原)。
    """
    from hermes_constants import get_hermes_home
    _ensure_importable()
    from mem4.llm_merge import LlmMergePlanner
    from mem4.usermind import make_plugin_llm_adapter

    try:
        from agent.plugin_llm import PluginLlm
        llm = make_plugin_llm_adapter(
            PluginLlm(plugin_id="mem4"), purpose="mem4-llm-merge", max_tokens=800)
    except Exception as e:
        print(f"\n  ⚠️ 無法取得 host LLM（{e}）— 無法出提案。\n")
        return
    p = LlmMergePlanner(get_hermes_home(), llm=llm)
    plan = p.plan()
    print(p.render(plan))
    try:
        p.write_proposal(plan)
        print(f"  提案已寫入：{p.proposal_path}")
    except OSError:
        pass
    if getattr(args, "apply", False):
        result = p.apply(plan)
        print("mem4 llm-merge --apply\n" + "─" * 32)
        if result.get("applied"):
            mc, uc = result["memory_chars"], result["user_chars"]
            print(f"  已套用：merge {result['merges']} 筆、move {result['moves']} 筆")
            print(f"  MEMORY.md：{mc[0]} → {mc[1]} 字；USER.md：{uc[0]} → {uc[1]} 字")
            print(f"  備份 stamp：{result['stamp']}（還原：hermes mem4 refine "
                  f"[--user] --restore {result['stamp']}）\n")
        else:
            print(f"  未套用：{result.get('reason')}\n")
    else:
        print("  這是提案（dry-run），未改動任何檔案。--apply 經硬驗證後才套用"
              "（會先備份、可還原）。\n")


def cmd_doctor(args) -> None:
    """C-⑤ — read-only health check across every mem4 component.

    Surfaces silent-idle failure modes (Dream never fired, refine idle, empty
    recall) as visible, warnable facts. Never writes, never a network call.
    """
    from hermes_constants import get_hermes_home
    _ensure_importable()
    from mem4.doctor import collect, format_report

    print(format_report(collect(get_hermes_home())))


def cmd_usermind(args) -> None:
    """§11 — Dream USER 心智/偏好摘要(啟發式、零 LLM)。

    預設 dry-run 只出提案;``--apply`` 才寫進 USER.md 的受管區塊(先備份、原子、
    可 ``--restore`` 還原);自動路徑(Dream④)永不走這條 apply。
    """
    from pathlib import Path
    from hermes_constants import get_hermes_home
    _ensure_importable()
    from mem4.usermind import UserMindSummarizer, make_plugin_llm_adapter
    from mem4.recall import RecallStore

    home = get_hermes_home()

    # --restore reads backups only; it needs no recall store.
    if getattr(args, "restore", False):
        result = UserMindSummarizer(home).restore(getattr(args, "ts", None))
        print("\nmem4 usermind --restore\n" + "─" * 32)
        print(f"  已還原 USER.md ← {result['from']}\n" if result.get("restored")
              else f"  未還原：{result.get('reason')}\n")
        return

    # Resolve mode (--mode flag; default heuristic). In llm mode, build the
    # host-owned PluginLlm facade for plugin "mem4" (user's active model + auth,
    # no tools/skills/mcp, zero new key/service). Failure ⇒ degrade to heuristic.
    mode = (getattr(args, "mode", None) or "heuristic").lower()
    llm = None
    if mode == "llm":
        try:
            from agent.plugin_llm import PluginLlm
            llm = make_plugin_llm_adapter(PluginLlm(plugin_id="mem4"))
        except Exception as e:  # older host / no facade → heuristic
            print(f"\n  ⚠️ 無法取得 host LLM（{e}）— 降級啟發式。")
            mode = "heuristic"

    # Wire the recall store so the summarizer reads dialogue turns — the PRIMARY
    # source (the USER-write mirror alone is usually empty). Without this the CLI
    # would extract nothing even when the recall DB is full of turns.
    recall = None
    recall_db = Path(home) / "mem4" / "recall.db"
    if recall_db.is_file():
        recall = RecallStore(recall_db)
    try:
        smz = UserMindSummarizer(home, recall=recall, llm=llm, mode=mode)
        items, summary = smz.plan()
        print("\nmem4 usermind — USER 心智/偏好摘要 (dry-run)\n" + "─" * 44)
        print(f"  模式：要求={mode} · 實際={smz.last_effective_mode}")
        if not summary:
            print("  近期對話/鏡射中未抽到顯式偏好陳述 —— 無提案。\n")
            return
        print(f"  抽出偏好項：{len(items)}")
        print("  ┈┈┈ 提案內容 ┈┈┈")
        for line in summary.splitlines():
            print("  " + line)
        print("  ┈┈┈┈┈┈┈┈┈┈┈┈┈┈")

        if getattr(args, "apply", False):
            result = smz.apply()
            print("\nmem4 usermind --apply\n" + "─" * 32)
            if result.get("applied"):
                print(f"  已寫入 USER.md 受管區塊（{result['items']} 項）")
                print(f"  備份：{result['backup']}")
                print(f"  還原：hermes mem4 usermind --restore {result['stamp']}\n")
            else:
                print(f"  未套用：{result.get('reason')}\n")
        else:
            print("  這是提案（dry-run），未改動 USER.md。--apply 才寫入（會先備份、可 --restore）。\n")
    finally:
        if recall is not None:
            recall.close()



def cmd_promote(args) -> None:
    from hermes_constants import get_hermes_home
    _ensure_importable()
    from mem4.promote import PromotePlanner

    planner = PromotePlanner(get_hermes_home())
    if getattr(args, "apply", False):
        print("\n" + planner.apply() + "\n")
    else:
        print(planner.refresh_proposal())


def register_cli(subparser) -> None:
    """Add mem4 subcommands to the ``hermes mem4`` parser."""
    sub = subparser.add_subparsers(dest="mem4_cmd")
    rebuild_p = sub.add_parser(
        "rebuild",
        help="Rebuild mem4's FTS5 recall index from source files (non-destructive).",
    )
    rebuild_p.set_defaults(func=cmd_rebuild)
    eval_p = sub.add_parser(
        "eval",
        help="Run the recall A/B harness on the synthetic QA fixture (② measurement).",
    )
    eval_p.set_defaults(func=cmd_eval)
    audit_p = sub.add_parser(
        "audit",
        help="Query the local SQLite audit store (real-traffic measurement).",
    )
    audit_p.add_argument("--days", type=int, default=0,
                         help="Per-day hit-rate table for the last N days "
                              "(prefetch trigger / reply uptake / tool hits / nudges).")
    audit_p.set_defaults(func=cmd_audit)
    dream_p = sub.add_parser(
        "dream",
        help="Manually trigger a Dream consolidation (④); --force bypasses the gate.",
    )
    dream_p.add_argument("--force", action="store_true",
                         help="Bypass the trigger gate (threshold/staleness/idle).")
    dream_p.add_argument("--no-refine", action="store_true",
                         help="Skip the refine persist follow-through (mirror dedup only).")
    dream_p.set_defaults(func=cmd_dream)
    llm_merge_p = sub.add_parser(
        "llm-merge",
        help="LLM semantic merge / reclassify entries (Phase 2); proposal by default.",
    )
    llm_merge_p.add_argument("--apply", action="store_true",
                             help="Apply validated ops (backup first, restorable).")
    llm_merge_p.set_defaults(func=cmd_llm_merge)
    doctor_p = sub.add_parser(
        "doctor",
        help="Health check every component (recall/prefetch/refine/dream); warns on idle.",
    )
    doctor_p.set_defaults(func=cmd_doctor)
    refine_p = sub.add_parser(
        "refine",
        help="Refine (縮限式放寬) MEMORY.md: propose/apply hot-zone slimming.",
    )
    refine_p.add_argument("--dry-run", action="store_true",
                          help="Preview the proposal only (default).")
    refine_p.add_argument("--apply", action="store_true",
                          help="Apply: backup, extract microfiles, rewrite MEMORY.md.")
    refine_p.add_argument("--user", action="store_true",
                          help="Target USER.md instead of MEMORY.md.")
    refine_p.add_argument("--restore", action="store_true",
                          help="Restore the target file from a refine backup.")
    refine_p.add_argument("ts", nargs="?", default=None,
                          help="Optional backup timestamp for --restore (default: latest).")
    refine_p.set_defaults(func=cmd_refine)
    promote_p = sub.add_parser(
        "promote",
        help="Frequency-based memory metabolism: promote/demote L0 pointer lines (P3).",
    )
    promote_p.add_argument("--apply", action="store_true",
                           help="Apply the proposal (backup MEMORY.md first).")
    promote_p.set_defaults(func=cmd_promote)
    usermind_p = sub.add_parser(
        "usermind",
        help="Heuristic USER mind/preference summary from Dream (§11); proposal by default.",
    )
    usermind_p.add_argument("--dry-run", action="store_true",
                            help="Preview the summary proposal only (default).")
    usermind_p.add_argument("--apply", action="store_true",
                            help="Write the summary into USER.md's managed block (backup first).")
    usermind_p.add_argument("--restore", action="store_true",
                            help="Restore USER.md from a usermind backup.")
    usermind_p.add_argument("--mode", choices=["heuristic", "llm"], default=None,
                            help="heuristic (default) or llm (one bare completion via "
                                 "the host's active model; no tools/skills/mcp).")
    usermind_p.add_argument("ts", nargs="?", default=None,
                            help="Optional backup timestamp for --restore (default: latest).")
    usermind_p.set_defaults(func=cmd_usermind)


def mem4_command(args) -> None:
    """Default handler when ``hermes mem4`` is run with no subcommand."""
    if getattr(args, "mem4_cmd", None) is None:
        print("\nmem4 — four-tier routed memory provider\n")
        print("  hermes mem4 rebuild   Rebuild the FTS5 recall index from source files")
        print("  hermes mem4 eval      Run the recall A/B harness (synthetic fixture)")
        print("  hermes mem4 audit     Query the local SQLite audit store (real traffic)")
        print("  hermes mem4 dream     Manually trigger Dream consolidation (--force bypasses gate)")
        print("  hermes mem4 doctor    Health-check every component; warn on silent idle")
        print("  hermes mem4 refine    Propose/apply MEMORY.md hot-zone slimming (§3)")
        print("  hermes mem4 llm-merge LLM semantic merge / reclassify entries (Phase 2)")
        print("  hermes mem4 usermind  Propose/apply a USER mind/preference summary (§11)")
        print("  hermes mem4 promote   Frequency-based promote/demote of L0 pointer lines (P3)\n")
