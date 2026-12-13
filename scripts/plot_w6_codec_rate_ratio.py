"""W6 附录图：SVT-AV1 相对 x265 的同质量码率比（不作编码器选型结论）。

口径：
* 两侧都在 960x540、25fps、GOP 250、VMAF v1.0.16_3d0h@yuv420p10le 上实测。
* x265 侧用 W2 的 ``g250_medium`` 网格（CRF 18/23/28/33/36/40，31 源）；
  AV1 侧用 W6 采集的 ``av1_p6_g250`` 网格里的 6 个评估 CRF 点（26/32/38/44/56/62），
  与报告正文的数字口径一致。
* 同一目标 VMAF 下，两条曲线各自按 VMAF 在码率轴线性插值，取码率比。
* 只在「两条曲线都覆盖该目标」的源上统计（严格覆盖口径），源数随目标变化。

用法：
    python scripts/plot_w6_codec_rate_ratio.py
"""

from __future__ import annotations

import csv
import json
import statistics
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[1]
X265_CSV = PROJECT_ROOT / "data" / "experiments" / "crf_gop_grid_v1" / "crf_gop_points.csv"
AV1_CSV = PROJECT_ROOT / "data" / "experiments" / "w6_codec_extrapolation_v1" / "codec_points.csv"
CHART_DIR = PROJECT_ROOT / "data" / "experiments" / "w6_codec_extrapolation_v1" / "charts"
SUMMARY_JSON = PROJECT_ROOT / "data" / "experiments" / "w6_codec_extrapolation_v1" / "codec_rate_ratio.json"

TARGETS = [75.0, 80.0, 85.0]
LABELS = ["VMAF 75", "VMAF 80", "VMAF 85"]
TRAIN_CONFIG = "g250_medium"
EVAL_CONFIG = "av1_p6_g250"
# AV1 侧只取 W6 曲线外推用的 6 个评估 CRF 点，和报告正文的数字口径一致。
EVAL_CRF = {26, 32, 38, 44, 56, 62}


def load_grid(path: Path, config: str, keep_crf: set[int] | None = None) -> dict[str, list[tuple[float, float]]]:
    per_source: dict[str, list[tuple[float, float]]] = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row.get("config") != config or row.get("status") != "SUCCESS":
                continue
            try:
                crf = int(float(row["crf"]))
                bitrate = float(row["bitrate_kbps"])
                vmaf = float(row["vmaf_v1_10bit_mean"])
            except (TypeError, ValueError):
                continue
            if keep_crf is not None and crf not in keep_crf:
                continue
            if bitrate <= 0:
                continue
            per_source.setdefault(row["source_id"], []).append((vmaf, bitrate))
    return {
        sid: sorted(points) for sid, points in per_source.items() if len(points) >= 2
    }


def bitrate_at(curve: list[tuple[float, float]], target: float) -> float | None:
    """在 (VMAF 升序, 码率) 曲线上，按 VMAF 在码率轴线性插值求目标 VMAF 的码率。"""
    for (v_lo, b_lo), (v_hi, b_hi) in zip(curve, curve[1:], strict=False):
        if v_lo <= target <= v_hi and v_hi > v_lo:
            ratio = (target - v_lo) / (v_hi - v_lo)
            return b_lo + ratio * (b_hi - b_lo)
    return None


def main() -> int:
    x265 = load_grid(X265_CSV, TRAIN_CONFIG)
    av1 = load_grid(AV1_CSV, EVAL_CONFIG, EVAL_CRF)
    sources = sorted(set(x265) & set(av1))
    print(f"x265 源 {len(x265)}，AV1 源 {len(av1)}，交集 {len(sources)}")

    ratios: dict[float, dict[str, float]] = {target: {} for target in TARGETS}
    for sid in sources:
        for target in TARGETS:
            b_x265 = bitrate_at(x265[sid], target)
            b_av1 = bitrate_at(av1[sid], target)
            if b_x265 and b_av1:
                ratios[target][sid] = b_av1 / b_x265

    stats: dict[str, dict] = {}
    for target, label in zip(TARGETS, LABELS, strict=True):
        values = sorted(ratios[target].values())
        if not values:
            continue
        stats[label] = {
            "target_vmaf": target,
            "sources": len(values),
            "median": round(float(np.median(values)), 4),
            "q1": round(float(np.percentile(values, 25)), 4),
            "q3": round(float(np.percentile(values, 75)), 4),
            "p10": round(float(np.percentile(values, 10)), 4),
            "p90": round(float(np.percentile(values, 90)), 4),
            "saving_median_pct": round(float((1 - np.median(values)) * 100), 2),
        }
        print(f"{label}: n={len(values)} 中位比值 {stats[label]['median']:.3f} "
              f"(IQR {stats[label]['q1']:.3f}~{stats[label]['q3']:.3f}) "
              f"→ AV1 省码率 {stats[label]['saving_median_pct']:.1f}%")

    CHART_DIR.mkdir(parents=True, exist_ok=True)
    fig, axes = plt.subplots(1, 2, figsize=(13.0, 5.2))

    # 左：两侧 RD 曲线（每源一条细线，log 横轴）
    ax = axes[0]
    for sid in sources:
        xs = [p[0] for p in x265[sid]]
        ys = [p[1] for p in x265[sid]]
        ax.plot(ys, xs, color="#4C72B0", alpha=0.28, linewidth=0.9)
        xs = [p[0] for p in av1[sid]]
        ys = [p[1] for p in av1[sid]]
        ax.plot(ys, xs, color="#DD8452", alpha=0.28, linewidth=0.9)
    ax.plot([], [], color="#4C72B0", label=f"x265 medium / {TRAIN_CONFIG} ({len(x265)} src)")
    ax.plot([], [], color="#DD8452", label=f"SVT-AV1 p6 / {EVAL_CONFIG} ({len(av1)} src)")
    for target in TARGETS:
        ax.axhline(target, color="gray", linestyle=":", linewidth=0.8)
    ax.set_xscale("log")
    ax.set_xlabel("Bitrate (kbps, log scale)")
    ax.set_ylabel("VMAF (v1.0.16_3d0h)")
    ax.set_title("RD curves: same sources, same GOP 250, 960x540")
    ax.grid(alpha=0.25, which="both")
    ax.legend(loc="upper left", fontsize=7.5, framealpha=0.9)

    # 右：每源码率比分布
    ax = axes[1]
    rng = np.random.default_rng(20261213)
    positions = np.arange(1, len(TARGETS) + 1)
    for position, target in zip(positions, TARGETS, strict=True):
        values = np.array(sorted(ratios[target].values()))
        if values.size == 0:
            continue
        ax.scatter(
            position + rng.uniform(-0.12, 0.12, values.size), values,
            s=16, alpha=0.55, color="#55A868", edgecolors="none",
        )
        median = float(np.median(values))
        ax.plot([position - 0.22, position + 0.22], [median, median],
                color="#C44E52", linewidth=2.0)
        ax.annotate(
            f"med {median:.3f}", xy=(position + 0.24, median),
            xytext=(6, 0), textcoords="offset points",
            va="center", ha="left", fontsize=8, color="#C44E52",
        )
    ax.axhline(1.0, color="gray", linestyle="--", linewidth=1.0)
    ax.set_xlim(0.5, len(TARGETS) + 1.05)
    ax.set_xticks(positions)
    ax.set_xticklabels([f"{label}\n(n={len(ratios[target])})" for label, target in zip(LABELS, TARGETS, strict=True)])
    ax.set_ylabel("Bitrate ratio AV1 / x265 at equal VMAF")
    ax.set_title("Rate ratio at matched quality (lower = AV1 needs less bitrate)")
    ax.set_ylim(0.2, 1.15)
    ax.grid(alpha=0.25, axis="y")

    fig.suptitle(
        "W6 appendix: equal-VMAF bitrate ratio (measurement only, not a codec selection claim)",
        fontsize=11,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    chart = CHART_DIR / "w6_av1_vs_x265_rate_ratio.png"
    fig.savefig(chart, dpi=160)
    plt.close(fig)
    print(f"图已写入 {chart}")

    SUMMARY_JSON.write_text(
        json.dumps(
            {
                "experiment": "W6 附录：SVT-AV1 / x265 同质量码率比",
                "x265_config": TRAIN_CONFIG,
                "av1_config": EVAL_CONFIG,
                "x265_sources": len(x265),
                "av1_sources": len(av1),
                "common_sources": len(sources),
                "interpolation": "按 VMAF 在码率轴线性插值；只统计两条曲线都覆盖目标的源",
                "targets": stats,
                "chart": str(chart.relative_to(PROJECT_ROOT).as_posix()),
                "limitation": (
                    "仅为 960x540、GOP 250、x265 medium vs SVT-AV1 preset 6 这一组合的区间差异证据；"
                    "无主观评测、无其他 preset/硬件编码器对照，不得作为编码器选型结论。"
                ),
                "per_source_ratio": {
                    label: {sid: round(value, 4) for sid, value in sorted(ratios[target].items())}
                    for label, target in zip(LABELS, TARGETS, strict=True)
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"统计已写入 {SUMMARY_JSON}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
