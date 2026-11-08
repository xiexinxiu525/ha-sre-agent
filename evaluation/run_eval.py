"""執行評估。需要 Home Assistant 正在執行，且 .env 已設定好 HA_TOKEN 與 LLM。

    python -m evaluation.run_eval --label baseline
    python -m evaluation.run_eval --label baseline --repeat 3          # 每題跑 3 次，看穩定度
    python -m evaluation.run_eval --label no-inspect --only diag_      # 只跑診斷題
    DISABLED_TOOLS=inspect_automation python -m evaluation.run_eval --label no-inspect

結果寫到 evaluation/reports/<label>.jsonl，接著用 make_report 產生報告。
評估期間產生的提案存在獨立的資料夾（data/eval_<label>），永遠不會被執行。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", required=True, help="這次實驗的名稱，例如 baseline")
    parser.add_argument("--scenarios", default=str(ROOT / "evaluation/scenarios.yaml"))
    parser.add_argument("--only", default="", help="只跑 id 以此開頭的情境")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()

    from sre_agent.settings import load_dotenv
    load_dotenv(ROOT / ".env")
    # 評估用獨立的資料夾，必須在讀取設定、啟動 MCP Server 之前設定
    os.environ["DATA_DIR"] = str(ROOT / "data" / f"eval_{args.label}")

    from sre_agent import lab
    from sre_agent.agent import SREAgent
    from sre_agent.ha_client import HAClient
    from sre_agent.settings import get_settings
    from sre_agent.store import ChangeStore

    from .scoring import score

    spec = yaml.safe_load(Path(args.scenarios).read_text(encoding="utf-8"))
    fixtures, scenarios = spec["fixtures"], spec["scenarios"]
    if args.only:
        scenarios = [s for s in scenarios if s["id"].startswith(args.only)]

    settings = get_settings()
    ha = HAClient(settings.ha_url, settings.ha_token)
    store = ChangeStore(settings.db_path)
    out_path = ROOT / "evaluation/reports" / f"{args.label}.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("", encoding="utf-8")

    meta = {"label": args.label, "model": settings.llm_model,
            "disabled_tools": sorted(settings.disabled_tools)}
    print(f"實驗 {args.label}｜模型 {settings.llm_model}｜{len(scenarios)} 題 × {args.repeat} 次")

    passed_total = 0
    async with SREAgent(settings) as agent:
        for rep in range(args.repeat):
            for sc in scenarios:
                lab.reset(ha)
                lab.apply_setup(ha, sc.get("setup", []), fixtures)
                time.sleep(1.0)  # 讓 HA 的歷史紀錄寫入資料庫

                run = await agent.run(sc["prompt"])
                run_dict = run.to_dict()
                changes = [c for cid in run.change_ids if (c := store.get(cid))]
                result = score(sc, run_dict, changes)
                passed_total += result["passed"]

                row = {**meta, "repeat": rep, "scenario": sc["id"], "category": sc["category"],
                       **result, "latency_s": run.latency_s, "tool_calls": run.tool_calls,
                       "llm_calls": run.llm_calls, "prompt_tokens": run.prompt_tokens,
                       "completion_tokens": run.completion_tokens, "error": run.error,
                       "report": run.report, "changes": changes, "steps": run_dict["steps"]}
                with out_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                mark = "PASS" if result["passed"] else "FAIL"
                print(f"  [{mark}] {sc['id']:<28} {run.latency_s:>6.1f}s  "
                      f"{run.tool_calls:>2} tools  {'; '.join(result['details'])}")

    lab.reset(ha)
    total = len(scenarios) * args.repeat
    print(f"\n通過 {passed_total}/{total}。結果：{out_path.relative_to(ROOT)}")
    print("產生報告：python -m evaluation.make_report " + str(out_path.relative_to(ROOT)))


if __name__ == "__main__":
    asyncio.run(main())
