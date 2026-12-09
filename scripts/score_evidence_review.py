"""统计感知类证据包的人工复核结果。

``scripts/build_perception_evidence_pack.py`` 把可疑案例切成截图 / 波形，
``cases.csv`` 的 ``human_verdict`` 列留给人工填写。这个脚本是闭环的最后一
步：把填好的结论汇总成"每条规则的确认率 + 95% 置信区间"。

为什么用 Wilson 区间而不是 ``p ± 1.96·sqrt(p(1-p)/n)``：样本量小（有的规则
只有 1 条案例）、比例接近 0 或 1 时，正态近似会给出负数下界或超过 1 的上界。
Wilson 区间在小样本和极端比例下仍然给出合理区间。

口径
----
- ``CONFIRMED``：报告指出的现象成立（事件真实存在 / 画面确实糊）。
- ``REJECTED``：报告指出的现象不成立，即该条属于误报。
- ``UNCERTAIN``：看图和听音都无法判断，计入"未决"，不进分子也不进分母。
- 空值：尚未复核。

因此 ``precision = CONFIRMED / (CONFIRMED + REJECTED)``。把 UNCERTAIN 算进分母
会把"没看清"混同于"判错了"。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_CASES = (
    PROJECT_ROOT
    / "data"
    / "output"
    / "konvid1k_s1_baseline_v1_2_0"
    / "review_pack"
    / "cases.csv"
)

VERDICT_CONFIRMED = "CONFIRMED"

VERDICT_REJECTED = "REJECTED"

VERDICT_UNCERTAIN = "UNCERTAIN"

KNOWN_VERDICTS = (VERDICT_CONFIRMED, VERDICT_REJECTED, VERDICT_UNCERTAIN)

Z_95 = 1.959963984540054


def wilson_interval(successes: int, total: int, z: float = Z_95) -> tuple[float, float] | None:
    """Wilson score 区间。``total`` 为 0 时返回 ``None``（无样本，不谈区间）。"""

    if total <= 0:
        return None
    phat = successes / total
    denominator = 1 + z * z / total
    center = (phat + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(phat * (1 - phat) / total + z * z / (4 * total * total)) / denominator
    lower = max(0.0, center - margin)
    upper = min(1.0, center + margin)
    return lower, upper


def _normalize_verdict(raw: str | None) -> str:
    if raw is None:
        return ""
    return raw.strip().upper()


def summarize(rows: list[dict[str, str]]) -> dict[str, Any]:
    """按 ``rule_id`` 汇总复核结论。"""

    by_rule: dict[str, dict[str, int]] = {}
    invalid: list[dict[str, str]] = []
    total = 0

    for row in rows:
        rule_id = (row.get("rule_id") or "").strip()
        if not rule_id:
            continue
        total += 1
        bucket = by_rule.setdefault(
            rule_id,
            {
                "total": 0,
                "confirmed": 0,
                "rejected": 0,
                "uncertain": 0,
                "unreviewed": 0,
            },
        )
        bucket["total"] += 1
        verdict = _normalize_verdict(row.get("human_verdict"))
        if verdict == VERDICT_CONFIRMED:
            bucket["confirmed"] += 1
        elif verdict == VERDICT_REJECTED:
            bucket["rejected"] += 1
        elif verdict == VERDICT_UNCERTAIN:
            bucket["uncertain"] += 1
        elif verdict == "":
            bucket["unreviewed"] += 1
        else:
            invalid.append({"case_id": row.get("case_id") or "", "human_verdict": verdict})

    rules: list[dict[str, Any]] = []
    for rule_id, bucket in sorted(by_rule.items()):
        decided = bucket["confirmed"] + bucket["rejected"]
        interval = wilson_interval(bucket["confirmed"], decided)
        rules.append(
            {
                "rule_id": rule_id,
                **bucket,
                "decided": decided,
                "precision": (bucket["confirmed"] / decided) if decided else None,
                "precision_ci95": list(interval) if interval else None,
            }
        )

    decided_total = sum(rule["decided"] for rule in rules)
    confirmed_total = sum(rule["confirmed"] for rule in rules)
    overall_interval = wilson_interval(confirmed_total, decided_total)

    return {
        "cases_total": total,
        "reviewed_total": total - sum(rule["unreviewed"] for rule in rules),
        "unreviewed_total": sum(rule["unreviewed"] for rule in rules),
        "decided_total": decided_total,
        "confirmed_total": confirmed_total,
        "rejected_total": sum(rule["rejected"] for rule in rules),
        "uncertain_total": sum(rule["uncertain"] for rule in rules),
        "overall_precision": (confirmed_total / decided_total) if decided_total else None,
        "overall_precision_ci95": list(overall_interval) if overall_interval else None,
        "invalid_verdicts": invalid,
        "rules": rules,
    }


def _format_rate(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2%}"


def _format_interval(interval: list[float] | None) -> str:
    if not interval:
        return "n/a"
    return f"[{interval[0]:.2%}, {interval[1]:.2%}]"


def render_markdown(summary: dict[str, Any], cases_path: Path) -> str:
    lines: list[str] = []
    lines.append("# 感知类人工复核统计")
    lines.append("")
    lines.append(f"- 结论文件：`{cases_path}`")
    lines.append(f"- 案例总数：{summary['cases_total']}")
    lines.append(f"- 已复核：{summary['reviewed_total']}（其中已定论 {summary['decided_total']}）")
    lines.append(f"- 未复核：{summary['unreviewed_total']}")
    lines.append("")

    if summary["decided_total"] == 0:
        lines.append("## 结论")
        lines.append("")
        lines.append(
            "**当前没有已定论的复核记录，因此无法计算确认率。** 这是预期状态："
            "证据包刚生成时 `human_verdict` 全部为空。填完 `cases.csv` 后重跑本脚本即可。"
        )
        lines.append("")
        lines.append(
            "在没有任何人工结论的情况下，任何\"感知类测量已经过独立复核\"的说法都不成立。"
        )
        lines.append("")
        return "\n".join(lines)

    lines.append("## 总体")
    lines.append("")
    lines.append("| 项 | 数值 |")
    lines.append("| --- | ---: |")
    lines.append(f"| 已定论 | {summary['decided_total']} |")
    lines.append(f"| 确认成立 | {summary['confirmed_total']} |")
    lines.append(f"| 判为误报 | {summary['rejected_total']} |")
    lines.append(f"| 无法判断 | {summary['uncertain_total']} |")
    lines.append(f"| 确认率 | {_format_rate(summary['overall_precision'])} |")
    lines.append(f"| 确认率 95% 区间 | {_format_interval(summary['overall_precision_ci95'])} |")
    lines.append("")
    lines.append("## 按规则")
    lines.append("")
    lines.append("| 规则 | 案例 | 已定论 | 确认 | 误报 | 无法判断 | 未复核 | 确认率 | 95% 区间 |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for rule in summary["rules"]:
        lines.append(
            f"| `{rule['rule_id']}` | {rule['total']} | {rule['decided']} | "
            f"{rule['confirmed']} | {rule['rejected']} | {rule['uncertain']} | "
            f"{rule['unreviewed']} | {_format_rate(rule['precision'])} | "
            f"{_format_interval(rule['precision_ci95'])} |"
        )
    lines.append("")

    if summary["invalid_verdicts"]:
        lines.append("## 非法取值")
        lines.append("")
        lines.append("以下行的 `human_verdict` 不在允许值内，未被计入统计：")
        lines.append("")
        for item in summary["invalid_verdicts"]:
            lines.append(f"- `{item['case_id']}`：`{item['human_verdict']}`")
        lines.append("")

    lines.append("## 怎么读这个确认率")
    lines.append("")
    lines.append(
        "- 确认率的分母是**已定论**案例，`UNCERTAIN` 和空白都不进分母。"
    )
    lines.append(
        "- 案例数很少时区间会很宽。区间跨过 50% 就不该说\"这条规则基本可信\"。"
    )
    lines.append(
        "- 这是**人工抽样复核**，不是全量标注，不能当作规则的普适准确率。"
    )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="统计感知类证据包的人工复核结论")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="cases.csv 路径")
    parser.add_argument("--json", type=Path, default=None, help="可选：把统计结果写成 JSON")
    parser.add_argument("--markdown", type=Path, default=None, help="可选：把统计结果写成 Markdown")
    args = parser.parse_args(argv)

    path: Path = args.cases
    if not path.exists():
        print(f"结论文件不存在：{path}", file=sys.stderr)
        return 2

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))

    summary = summarize(rows)
    markdown = render_markdown(summary, path)

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(markdown, encoding="utf-8")

    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
