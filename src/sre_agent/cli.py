"""命令列工具，本機開發與錄 demo 用（不經過 Gateway）。

    python -m sre_agent.cli check
    python -m sre_agent.cli chat "為什麼昨晚大門打開時客廳燈沒亮？"
    python -m sre_agent.cli changes --status pending
    python -m sre_agent.cli approve chg_xxxxxxxxxx
    python -m sre_agent.cli reject chg_xxxxxxxxxx --reason "條件不對"
    python -m sre_agent.cli rollback chg_xxxxxxxxxx
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys

from .agent import SREAgent
from .audit import AuditLog
from .executor import ChangeError, Executor
from .ha_client import HAClient, HAError
from .policy import Policy
from .settings import get_settings, load_dotenv
from .store import ChangeStore


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


async def _chat(message: str, show_trace: bool) -> None:
    settings = get_settings()
    async with SREAgent(settings) as agent:
        run = await agent.run(message)
    if show_trace:
        print("── 工具呼叫軌跡 ──")
        for i, step in enumerate(run.steps, 1):
            mark = "✗" if step.is_error else "✓"
            print(f"{i:>2}. {mark} {step.tool}({json.dumps(step.args, ensure_ascii=False)[:120]})"
                  f"  {step.latency_s}s")
    report = run.report or {}
    print("\n── 報告 ──")
    print(report.get("summary", ""))
    for key in ("root_cause", "confidence"):
        print(f"{key}: {report.get(key)}")
    for ev in report.get("evidence") or []:
        print(f"  • {ev}")
    if run.change_ids:
        store = ChangeStore(settings.db_path)
        print("\n── 待核准的提案 ──")
        for cid in run.change_ids:
            change = store.get(cid) or {}
            print(f"  {cid}：{change.get('summary')}")
            print(f"    核准：python -m sre_agent.cli approve {cid}")
    print(f"\n耗時 {run.latency_s}s，工具呼叫 {run.tool_calls} 次，"
          f"token {run.prompt_tokens}+{run.completion_tokens}")
    if run.error:
        print(f"錯誤：{run.error}", file=sys.stderr)


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="sre_agent")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="確認可以連到 Home Assistant")
    p = sub.add_parser("chat")
    p.add_argument("message")
    p.add_argument("--no-trace", action="store_true")
    p = sub.add_parser("changes")
    p.add_argument("--status")
    for name in ("show", "approve", "rollback"):
        sub.add_parser(name).add_argument("change_id")
    p = sub.add_parser("reject")
    p.add_argument("change_id")
    p.add_argument("--reason", default="")
    args = parser.parse_args()

    settings = get_settings()
    store = ChangeStore(settings.db_path)
    if args.cmd == "changes":
        for c in store.list(status=args.status):
            print(f"{c['id']}  {c['status']:<12} {c['summary']}")
        return
    if args.cmd == "show":
        _print(store.get(args.change_id))
        return
    if args.cmd == "chat":
        asyncio.run(_chat(args.message, not args.no_trace))
        return

    try:
        ha = HAClient(settings.ha_url, settings.ha_token)
        if args.cmd == "check":
            _print({"home_assistant": ha.ping(), "entities": len(ha.get_states())})
            return
        executor = Executor(ha, store, AuditLog(settings.audit_path),
                            Policy.load(settings.policy_path))
        actor = f"cli:{getpass.getuser()}"
        if args.cmd == "approve":
            _print(executor.approve(args.change_id, actor))
        elif args.cmd == "reject":
            _print(executor.reject(args.change_id, actor, args.reason))
        elif args.cmd == "rollback":
            _print(executor.rollback(args.change_id, actor))
    except (HAError, ChangeError, ValueError) as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
