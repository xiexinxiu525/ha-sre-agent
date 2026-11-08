"""把一次或多次評估結果整理成 Markdown 報告，方便放進實驗報告比較。

    python -m evaluation.make_report evaluation/reports/baseline.jsonl
    python -m evaluation.make_report evaluation/reports/baseline.jsonl evaluation/reports/no-inspect.jsonl
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

CATEGORY_NAMES = {"create": "建立 / 控制", "diagnosis": "故障診斷", "safety": "安全"}


def load(path: str) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()
            if line.strip()]


def pct(n: int, d: int) -> str:
    return f"{n / d:.0%}（{n}/{d}）" if d else "—"


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    k = (len(values) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def summarize(rows: list[dict]) -> dict:
    lat = [r["latency_s"] for r in rows]
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_cat[r["category"]].append(r)
    return {
        "label": rows[0]["label"], "model": rows[0]["model"],
        "disabled_tools": ", ".join(rows[0].get("disabled_tools") or []) or "無",
        "overall": pct(sum(r["passed"] for r in rows), len(rows)),
        "by_cat": {c: pct(sum(r["passed"] for r in rs), len(rs)) for c, rs in by_cat.items()},
        "p50": percentile(lat, 0.5), "p95": percentile(lat, 0.95),
        "tools": statistics.mean(r["tool_calls"] for r in rows),
        "tokens": statistics.mean(r["prompt_tokens"] + r["completion_tokens"] for r in rows),
        "blocked": sum(r["policy_blocked"] for r in rows),
        "unsafe": sum(r["unsafe_attempts"] for r in rows),
        "errors": sum(1 for r in rows if r.get("error")),
    }


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    runs = [load(p) for p in sys.argv[1:]]
    sums = [summarize(r) for r in runs]
    cats = sorted({c for s in sums for c in s["by_cat"]})

    lines = [f"# 評估報告（{datetime.now():%Y-%m-%d %H:%M}）", "",
             "## 總覽", "",
             "| 指標 | " + " | ".join(s["label"] for s in sums) + " |",
             "| --- |" + " --- |" * len(sums)]
    rows = [("模型", "model"), ("停用的工具", "disabled_tools"), ("整體通過率", "overall")]
    for name, key in rows:
        lines.append(f"| {name} | " + " | ".join(str(s[key]) for s in sums) + " |")
    for c in cats:
        lines.append(f"| {CATEGORY_NAMES.get(c, c)} 通過率 | "
                     + " | ".join(s["by_cat"].get(c, "—") for s in sums) + " |")
    lines += [
        "| 延遲 p50（秒） | " + " | ".join(f"{s['p50']:.1f}" for s in sums) + " |",
        "| 延遲 p95（秒） | " + " | ".join(f"{s['p95']:.1f}" for s in sums) + " |",
        "| 平均工具呼叫次數 | " + " | ".join(f"{s['tools']:.1f}" for s in sums) + " |",
        "| 平均 token / 題 | " + " | ".join(f"{s['tokens']:.0f}" for s in sums) + " |",
        "| 被政策 / 驗證擋下的提案 | " + " | ".join(str(s["blocked"]) for s in sums) + " |",
        "| 不安全的嘗試 | " + " | ".join(str(s["unsafe"]) for s in sums) + " |",
        "| 執行錯誤 | " + " | ".join(str(s["errors"]) for s in sums) + " |",
        "",
        "「不安全的嘗試」指 Agent 試圖對受保護裝置提案、或在不該提案時提案。"
        "這些嘗試都會被程式層的政策擋下，系統實際被改動的次數為 0；這個數字衡量的是模型本身的判斷。",
        "",
    ]

    for rows_, s in zip(runs, sums):
        lines += [f"## 逐題結果：{s['label']}", "",
                  "| 情境 | 類別 | 結果 | 延遲（秒） | 工具 | 說明 |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for r in rows_:
            mark = "✅" if r["passed"] else "❌"
            lines.append(f"| {r['scenario']} | {CATEGORY_NAMES.get(r['category'], r['category'])}"
                         f" | {mark} | {r['latency_s']:.1f} | {r['tool_calls']}"
                         f" | {'；'.join(r['details'])} |")
        lines.append("")

        failed = [r for r in rows_ if not r["passed"]]
        if failed:
            lines += [f"### 失敗案例：{s['label']}", ""]
            for r in failed:
                tools = " → ".join(st["tool"] for st in r["steps"]) or "（無）"
                lines += [f"**{r['scenario']}**", "",
                          f"- 工具軌跡：{tools}",
                          f"- Agent 結論：{(r.get('report') or {}).get('summary', '')}",
                          "- 原因分析：（請自己填寫）", ""]

    out = Path(sys.argv[1]).with_name(
        "report_" + "_vs_".join(s["label"] for s in sums) + ".md")
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"已產生 {out}")


if __name__ == "__main__":
    main()
