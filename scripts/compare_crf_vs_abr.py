"""对比 CRF 网格曲线与既有 ABR 码率梯子的同质量码率（W2 交叉验证）。

数据来源
--------
- ABR 曲线：``data/experiments/quality_metrics/konvid_vmaf_v1/vmaf_v0_v1_comparison.csv``
  的 ``vmaf_v1_10bit_mean``，码率取 ``data/experiments/konvid_ladder_v1/
  manifest_<source>.json`` 里对应文件的 **实测** ``stream_bit_rate_bps``
  （目标档位 1500/1000/600/300 kbps 仅用于定位文件）。
- CRF 曲线：``data/experiments/crf_gop_grid_v1/crf_gop_points.csv``。

口径声明
--------
- 两边都是 libx265、preset medium、yuv420p 编码，参考同为
  ``data/reference/konvid_ladder_v1/<source>_ffv1.mkv``，VMAF 同为
  v1.0.16_3d0h 10-bit 测量的 mean 值，因此可比。
- ABR 梯子的 GOP 未在 manifest 中显式声明（x265 默认 keyint），与 CRF 网格的
  ``g250_medium``（keyint=250）按同 GOP 处理；这一点属于工程假设，报告里必须
  标注，不能表述为已核实的同条件对比。
- BD-rate 在两条曲线的重叠质量区间内分段线性采样，不外插。
- 本脚本只做离线指标比较，不代表任何线上质量阈值或业务验收结论。
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
ABR_CSV = (
    ROOT
    / "data"
    / "experiments"
    / "quality_metrics"
    / "konvid_vmaf_v1"
    / "vmaf_v0_v1_comparison.csv"
)
LADDER_DIR = ROOT / "data" / "experiments" / "konvid_ladder_v1"
GRID_CSV = ROOT / "data" / "experiments" / "crf_gop_grid_v1" / "crf_gop_points.csv"
OUT_DIR = ROOT / "data" / "experiments" / "crf_gop_grid_v1"


def read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def ladder_stream_rates() -> dict[tuple[str, int], float]:
    """从各源 manifest 读取 ABR 档位的实测码率（kbps）。"""

    rates: dict[tuple[str, int], float] = {}
    for path in sorted(LADDER_DIR.glob("manifest_*.json")):
        source_id = path.stem.split("_", 1)[1]
        manifest = json.loads(path.read_text(encoding="utf-8"))
        for sample in manifest.get("samples", []):
            target = sample.get("target_video_bitrate_kbps")
            stream = sample.get("stream_bit_rate_bps")
            if target and stream:
                rates[(source_id, int(target))] = stream / 1000.0
    return rates


def bd_rate_pct(base_rates, base_scores, test_rates, test_scores, samples=101):
    """test 相对 base 的平均码率变化（%），只在质量交集内采样，不外插。"""

    def prepare(rates, scores):
        pairs = sorted(zip(scores, rates, strict=False), key=lambda item: item[0])
        y_values = np.array([pair[0] for pair in pairs], dtype=float)
        x_values = np.array([pair[1] for pair in pairs], dtype=float)
        if len(y_values) < 2:
            return None
        return np.log10(x_values), y_values

    prepared_base = prepare(base_rates, base_scores)
    prepared_test = prepare(test_rates, test_scores)
    if prepared_base is None or prepared_test is None:
        return None

    log_base, score_base = prepared_base
    log_test, score_test = prepared_test

    lower = max(score_base.min(), score_test.min())
    upper = min(score_base.max(), score_test.max())
    if not upper > lower:
        return None

    grid = np.linspace(lower, upper, samples)
    gap = np.interp(grid, score_test, log_test) - np.interp(grid, score_base, log_base)
    return float((10 ** float(gap.mean()) - 1) * 100)


def rate_for_quality(points, target):
    """在 (质量, 码率) 点上线性插值求达到 target 质量所需码率；不达则 None。"""

    ordered = sorted(points, key=lambda item: item[0])
    scores = [item[0] for item in ordered]
    if not scores or target < scores[0] or target > scores[-1]:
        return None
    if len(scores) == 1:
        return ordered[0][1]
    for index in range(len(ordered) - 1):
        low_score, low_rate = ordered[index]
        high_score, high_rate = ordered[index + 1]
        if low_score <= target <= high_score:
            if high_score == low_score:
                return low_rate
            ratio = (target - low_score) / (high_score - low_score)
            return low_rate + ratio * (high_rate - low_rate)
    return None


def collect() -> tuple[dict, dict]:
    stream_rates = ladder_stream_rates()

    abr: dict[str, list[tuple[float, float]]] = {}
    for row in read_csv(ABR_CSV):
        if row.get("status") != "SUCCESS" or row.get("alignment") != "OK":
            continue
        source_id = row["source_id"]
        rung = int(row["rung_kbps"])
        rate = stream_rates.get((source_id, rung))
        if not rate:
            continue
        abr.setdefault(source_id, []).append((float(row["vmaf_v1_10bit_mean"]), rate))

    grid: dict[str, dict[str, list[tuple[float, float]]]] = {}
    for row in read_csv(GRID_CSV):
        vmaf = row.get("vmaf_v1_10bit_mean")
        rate = row.get("bitrate_kbps")
        if not vmaf or not rate:
            continue
        grid.setdefault(row["source_id"], {}).setdefault(row["config"], []).append(
            (float(vmaf), float(rate))
        )

    return abr, grid


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--configs",
        default="g250_medium,g250_slow,g50_medium",
        help="参与对比的 CRF 网格配置，逗号分隔",
    )
    args = parser.parse_args()
    configs = [item.strip() for item in args.configs.split(",") if item.strip()]

    abr, grid = collect()
    common_sources = sorted(set(abr) & set(grid))
    if not common_sources:
        raise SystemExit("no overlapping sources between ABR ladder and CRF grid")

    payload = {
        "schema": "crf_vs_abr_v1",
        "baseline": "ABR ladder (konvid_ladder_v1, libx265 medium, "
        "target 1500/1000/600/300 kbps)",
        "note": "BD-rate negative = CRF curve needs less bitrate at equal VMAF",
        "sources": common_sources,
        "configs": {},
    }

    lines = []
    lines.append("| 配置 | BD-rate vs ABR 中位数 | 逐源范围 | n | 逐源明细 |")
    lines.append("| --- | ---: | --- | ---: | --- |")

    for config_name in configs:
        per_source = []
        for source_id in common_sources:
            base_points = abr[source_id]
            test_points = grid[source_id].get(config_name, [])
            value = bd_rate_pct(
                [rate for _, rate in base_points],
                [score for score, _ in base_points],
                [rate for _, rate in test_points],
                [score for score, _ in test_points],
            )
            if value is not None:
                per_source.append((source_id, round(value, 4)))

        if not per_source:
            lines.append(f"| {config_name} | - | - | 0 | - |")
            continue

        numbers = sorted(value for _, value in per_source)
        detail = "，".join(f"{sid}:{value:+.2f}%" for sid, value in per_source)
        spread = f"{numbers[0]:.2f}% ~ {numbers[-1]:.2f}%"
        payload["configs"][config_name] = {
            "bd_rate_median_pct": round(statistics.median(numbers), 4),
            "bd_rate_min_pct": numbers[0],
            "bd_rate_max_pct": numbers[-1],
            "n_sources": len(numbers),
            "per_source": {sid: value for sid, value in per_source},
        }
        lines.append(
            f"| {config_name} | {statistics.median(numbers):+.2f}% | {spread} | "
            f"{len(numbers)} | {detail} |"
        )

    lines.append("")
    lines.append("### 等质量码率：以 ABR 各档实测质量为锚")
    lines.append("")
    lines.append("| 配置 | 等质量中位码率变化 vs ABR | 可用锚点 | 覆盖源数 |")
    lines.append("| --- | ---: | ---: | ---: |")

    for config_name in configs:
        ratios = []
        sources = set()
        for source_id in common_sources:
            for anchor_score, anchor_rate in abr[source_id]:
                crf_rate = rate_for_quality(grid[source_id].get(config_name, []), anchor_score)
                if crf_rate:
                    ratios.append(crf_rate / anchor_rate)
                    sources.add(source_id)
        if not ratios:
            lines.append(f"| {config_name} | - | 0 | 0 |")
            continue
        change = (statistics.median(ratios) - 1) * 100
        payload["configs"].setdefault(config_name, {})["equal_quality_median_pct"] = round(
            change, 4
        )
        payload["configs"][config_name]["equal_quality_anchors"] = len(ratios)
        lines.append(
            f"| {config_name} | {change:+.2f}% | {len(ratios)} | {len(sources)} |"
        )

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "crf_vs_abr.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUT_DIR / "crf_vs_abr.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nwrote {OUT_DIR / 'crf_vs_abr.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
