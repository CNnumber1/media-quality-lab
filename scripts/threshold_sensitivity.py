"""算出"阈值取某个值时，会判掉多少条资产"。

背景
----
``profiles/default.yaml`` 里 `video.resolution.min_long_edge` 这类阈值是业务方
的裁决项，Agent 不代填（见 ``docs/decisions/``）。但业务方定值前要先知道影响面：
把 min_long_edge 定成 1280，这一批 960x540 的素材会全量判 fail。这个数字是可
计算的，不需要替谁做决定。

所以本脚本只回答"影响面"，不回答"该定多少"：

- 它不输出"建议阈值"；
- 它不写回 Profile；
- 它的候选值来自**观测分布的分位点**，不是行业惯例，也不是谁的偏好。

如果一个阈值键在报告里没有可用的数值测量（例如感知类规则只有 criteria 为空），
本脚本直接跳过，不猜。

为什么用分位点做网格
--------------------
用固定档位（720 / 1080 / 2000 kbps …）会同时混入"业务惯例"和"本数据集分布"两
个变量，读者分不清变幻来自哪里。按观测分位点扫描，每一行只表示"若阈值落在样本
的这个位置"，可解释性最强，也不暗示任何标准。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_REPORT = (
    PROJECT_ROOT / "data" / "output" / "konvid1k_s1_baseline_v1_2_0" / "run_report.json"
)

DEFAULT_OUT = (
    PROJECT_ROOT
    / "data"
    / "output"
    / "konvid1k_s1_baseline_v1_2_0"
    / "threshold_sensitivity"
)

#: 默认扫描多少个候选点。21 个点含 0% 与 100% 分位，间隔 5%，足以看出曲线拐点。
DEFAULT_GRID_POINTS = 21


class ThresholdSpec:
    """一条可扫描的阈值：它读哪个指标、往哪个方向判不合格。"""

    __slots__ = ("rule_id", "key", "metric", "direction", "unit")

    def __init__(self, rule_id: str, key: str, metric: str, direction: str, unit: str = "") -> None:
        if direction not in {"below", "above"}:
            raise ValueError(f"未知方向：{direction}")
        self.rule_id = rule_id
        self.key = key
        self.metric = metric
        self.direction = direction
        self.unit = unit


#: 只登记能从 run_report 的 measurement 里直接取到数值的阈值键。
#: `min_long_edge` / `min_short_edge` 读 width/height 计算，其余读同名指标。
SPECS = (
    ThresholdSpec("video.resolution", "min_long_edge", "long_edge", "below", "px"),
    ThresholdSpec("video.resolution", "min_short_edge", "short_edge", "below", "px"),
    ThresholdSpec("video.frame_rate", "min_fps", "frame_rate", "below", "fps"),
    ThresholdSpec("video.frame_rate", "max_fps", "frame_rate", "above", "fps"),
    ThresholdSpec("video.duration", "min_seconds", "duration_seconds", "below", "s"),
    ThresholdSpec("video.duration", "max_seconds", "duration_seconds", "above", "s"),
    ThresholdSpec("video.bitrate", "min_bps", "video_bitrate_bps", "below", "bit/s"),
    ThresholdSpec("video.bitrate", "max_bps", "video_bitrate_bps", "above", "bit/s"),
)


def _measurement_value(check: dict[str, Any], metric_name: str) -> float | None:
    for measurement in check.get("measurements") or []:
        if measurement.get("metric_name") != metric_name:
            continue
        value = measurement.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)
    return None


def collect_metrics(report: dict[str, Any]) -> dict[str, dict[str, float]]:
    """从报告里抽每条资产的数值指标。

    `long_edge` / `short_edge` 由 width / height 现算，与规则实现同口径：
    长边取较大者。这条口径必须和 `checks/probe_checks.py` 一致，否则影响面算错。
    """

    collected: dict[str, dict[str, float]] = {}
    for asset in report.get("assets") or []:
        asset_id = asset.get("asset_id")
        if not asset_id:
            continue
        values: dict[str, float] = {}
        for check in asset.get("checks") or []:
            rule_id = check.get("rule_id")
            if rule_id == "video.resolution":
                width = _measurement_value(check, "width")
                height = _measurement_value(check, "height")
                if width is not None and height is not None:
                    values["long_edge"] = max(width, height)
                    values["short_edge"] = min(width, height)
                continue
            metric_by_rule = {
                "video.frame_rate": "frame_rate",
                "video.duration": "duration_seconds",
                "video.bitrate": "video_bitrate_bps",
            }
            metric = metric_by_rule.get(rule_id)
            if metric is None:
                continue
            value = _measurement_value(check, metric)
            if value is not None:
                values[metric] = value
        collected[asset_id] = values
    return collected


def quantile(sorted_values: list[float], fraction: float) -> float:
    """线性插值分位数。空列表由调用方负责拦住。"""

    if not sorted_values:
        raise ValueError("空列表没有分位数")
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = fraction * (len(sorted_values) - 1)
    lower_index = int(position)
    upper_index = min(lower_index + 1, len(sorted_values) - 1)
    weight = position - lower_index
    return sorted_values[lower_index] * (1 - weight) + sorted_values[upper_index] * weight


def quantile_grid(values: list[float], points: int = DEFAULT_GRID_POINTS) -> list[float]:
    """把观测值压成 ``points`` 个候选阈值。

    去重后可能少于 ``points``——分辨率这类低基数指标本来就只有几个唯一值，
    强行补齐会产生一串重复行。
    """

    if not values:
        return []
    ordered = sorted(values)
    if points < 2:
        points = 2
    fractions = [index / (points - 1) for index in range(points)]
    grid = {round(quantile(ordered, fraction), 6) for fraction in fractions}
    return sorted(grid)


def count_failures(
    values: list[float], threshold: float, direction: str
) -> int:
    """阈值取 ``threshold`` 时判为不合格的资产数。"""

    if direction == "below":
        return sum(1 for value in values if value < threshold)
    return sum(1 for value in values if value > threshold)


def describe_distribution(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "min": ordered[0],
        "p05": quantile(ordered, 0.05),
        "p50": quantile(ordered, 0.50),
        "p95": quantile(ordered, 0.95),
        "max": ordered[-1],
        "distinct": len(set(ordered)),
    }


def scan_spec(
    spec: ThresholdSpec,
    metrics: dict[str, dict[str, float]],
    *,
    grid_points: int = DEFAULT_GRID_POINTS,
) -> dict[str, Any]:
    """扫一条阈值的候选值，产出"候选值 → 不合格数"表。"""

    available: list[float] = []
    unavailable = 0
    for values in metrics.values():
        value = values.get(spec.metric)
        if value is None:
            unavailable += 1
        else:
            available.append(value)

    grid = quantile_grid(available, grid_points)
    rows = []
    for threshold in grid:
        failures = count_failures(available, threshold, spec.direction)
        rows.append(
            {
                "threshold": threshold,
                "fail_count": failures,
                "fail_rate": (failures / len(available)) if available else None,
            }
        )

    return {
        "rule_id": spec.rule_id,
        "key": spec.key,
        "metric": spec.metric,
        "direction": spec.direction,
        "unit": spec.unit,
        "asset_total": len(metrics),
        "measured": len(available),
        "unavailable": unavailable,
        "distribution": describe_distribution(available),
        "grid_points": grid_points,
        "rows": rows,
    }


def _format_number(value: float | None, unit: str) -> str:
    if value is None:
        return "-"
    if unit in {"bit/s"}:
        if value >= 1_000_000:
            return f"{value / 1_000_000:.2f} Mbps"
        if value >= 1_000:
            return f"{value / 1_000:.0f} kbps"
        return f"{value:.0f} bit/s"
    if unit in {"px", "fps", "s"}:
        return f"{value:.3f}".rstrip("0").rstrip(".") + f" {unit}"
    return f"{value:.3f}"


def render_markdown(result: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# 阈值影响面扫描")
    lines.append("")
    lines.append(f"- 来源报告：`{result['report_path']}`")
    lines.append(f"- 资产数：{result['asset_total']}")
    lines.append(f"- 扫描点数：{result['grid_points']}（观测分位点，间隔约 5%）")
    lines.append("")
    lines.append("## 这份结果是什么、不是什么")
    lines.append("")
    lines.append(
        "**是**：某个阈值取某个值时，这一批资产里会有多少条被判不合格。用于业务方"
        "定值前评估影响面。"
    )
    lines.append("")
    lines.append(
        "**不是**：阈值建议。候选值只是把样本从最小到最大等分，不代表行业标准，"
        "也不代表本项目的偏好。业务阈值仍由业务方裁决，脚本不写回 Profile。"
    )
    lines.append("")

    missing = [item for item in result["thresholds"] if item["measured"] == 0]
    if missing:
        lines.append("## 无法扫描的阈值")
        lines.append("")
        lines.append("| 规则 | 阈值键 | 原因 |")
        lines.append("| --- | --- | --- |")
        for item in missing:
            lines.append(
                f"| `{item['rule_id']}` | `{item['key']}` | 报告中没有可用的 "
                f"`{item['metric']}` 测量 |"
            )
        lines.append("")

    for item in result["thresholds"]:
        if item["measured"] == 0:
            continue
        distribution = item["distribution"]
        lines.append(f"## `{item['rule_id']}.{item['key']}`")
        lines.append("")
        lines.append(
            f"判定方向：{'低于阈值即不合格' if item['direction'] == 'below' else '高于阈值即不合格'}"
            f" · 单位：{item['unit'] or '-'}"
        )
        lines.append("")
        lines.append(
            f"测得该指标的资产 {item['measured']} / {item['asset_total']} 条"
            + (f"，缺测量 {item['unavailable']} 条（不计入任何一行）" if item["unavailable"] else "")
        )
        lines.append("")
        lines.append(
            f"观测分布：最小 {_format_number(distribution['min'], item['unit'])} · "
            f"p5 {_format_number(distribution['p05'], item['unit'])} · "
            f"p50 {_format_number(distribution['p50'], item['unit'])} · "
            f"p95 {_format_number(distribution['p95'], item['unit'])} · "
            f"最大 {_format_number(distribution['max'], item['unit'])}"
            f"（唯一值 {distribution['distinct']} 个）"
        )
        lines.append("")
        lines.append("| 候选阈值 | 不合格资产数 | 不合格占比 |")
        lines.append("| ---: | ---: | ---: |")
        for row in item["rows"]:
            rate = "-" if row["fail_rate"] is None else f"{row['fail_rate']:.1%}"
            lines.append(
                f"| {_format_number(row['threshold'], item['unit'])} | "
                f"{row['fail_count']} | {rate} |"
            )
        lines.append("")
        if distribution["distinct"] == 1:
            lines.append(
                f"该指标在样本中只有 1 个唯一值（"
                f"{_format_number(distribution['min'], item['unit'])}），所有分位点重合，"
                "所以只有一行。"
            )
        else:
            lines.append(
                f"该指标在样本中有 {distribution['distinct']} 个唯一值，分位点去重后剩 "
                f"{len(item['rows'])} 个候选。"
            )
        lines.append("")
        if item["direction"] == "below":
            lines.append(
                f"边界：阈值高于观测最大值 "
                f"{_format_number(distribution['max'], item['unit'])} 时，"
                f"全部 {item['measured']} 条资产不合格。"
            )
        else:
            lines.append(
                f"边界：阈值低于观测最小值 "
                f"{_format_number(distribution['min'], item['unit'])} 时，"
                f"全部 {item['measured']} 条资产不合格。"
            )
        lines.append("")

    lines.append("## 怎么用")
    lines.append("")
    lines.append(
        "1. 先看\"观测分布\"一行，确认这批素材的实际位置。KoNViD-1k 全部 960x540，"
        "所以任何 `min_long_edge >= 1280` 的取值都会让全部资产不合格——这不是阈值"
        "不合理，是数据集本身不满足平台上传口径。"
    )
    lines.append(
        "2. 再看表里不合格数跳变的位置。跳变点说明样本在那里密集，阈值动一点影响"
        "一大片，定值时值得慎重。"
    )
    lines.append(
        "3. 最后回到 `docs/decisions/` 的裁决单填值。本脚本不写 Profile。"
    )
    lines.append("")
    return "\n".join(lines)


def build_result(
    report: dict[str, Any],
    *,
    report_path: Path,
    grid_points: int = DEFAULT_GRID_POINTS,
) -> dict[str, Any]:
    metrics = collect_metrics(report)
    thresholds = [scan_spec(spec, metrics, grid_points=grid_points) for spec in SPECS]
    return {
        "schema": "threshold_sensitivity/v1",
        "report_path": str(report_path),
        "asset_total": len(metrics),
        "grid_points": grid_points,
        "thresholds": thresholds,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="扫描数值阈值不同取值下的不合格资产数")
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT, help="run_report.json")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="输出目录")
    parser.add_argument("--grid-points", type=int, default=DEFAULT_GRID_POINTS)
    args = parser.parse_args(argv)

    report_path: Path = args.report
    if not report_path.exists():
        print(f"报告不存在：{report_path}", file=sys.stderr)
        return 2

    report = json.loads(report_path.read_text(encoding="utf-8"))
    result = build_result(report, report_path=report_path, grid_points=args.grid_points)

    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "sensitivity.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    markdown = render_markdown(result)
    (out_dir / "sensitivity.md").write_text(markdown, encoding="utf-8")

    scanned = [item for item in result["thresholds"] if item["measured"] > 0]
    print(f"资产 {result['asset_total']} 条，可扫描阈值 {len(scanned)} / {len(result['thresholds'])}")
    for item in result["thresholds"]:
        if item["measured"] == 0:
            print(f"  跳过 {item['rule_id']}.{item['key']}：无 {item['metric']} 测量")
            continue
        smallest = item["rows"][0]
        largest = item["rows"][-1]
        print(
            f"  {item['rule_id']}.{item['key']}：{len(item['rows'])} 个候选值，"
            f"不合格数 {smallest['fail_count']} → {largest['fail_count']}"
        )
    print(f"输出：{out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
