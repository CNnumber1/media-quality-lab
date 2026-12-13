"""跑通 W3「约束下最优 Ladder」实验，产出对比固定 4 档的码率节省与求解代价。

数据来源
--------
- CRF 曲线：``data/experiments/crf_gop_grid_v1/rd_points_for_solver.json``，
  取 ``config=g250_medium`` 的 6 个 CRF 点（18/23/28/33/36/40），码率为实测
  ``bitrate_kbps``，质量为 ``vmaf_v1.0.16_3d0h`` on yuv420p10le。CRF 36/40 为
  补齐低质量端而追加，否则低质量目标区间无法比较。
- 固定 4 档（ABR 基线）：码率取 ``data/experiments/konvid_ladder_v1/
  manifest_<source>.json`` 的实测 ``stream_bit_rate_bps``（目标 1500/1000/600/300
  kbps 仅用于定位文件）；质量取 ``data/experiments/quality_metrics/
  konvid_vmaf_v1/vmaf_v0_v1_comparison.json`` 的 ``vmaf_v1_10bit_mean``。

三个实验
--------
- ``E1`` 质量约束扫描：对每个质量下界 Q，比较「固定 4 档：每源取满足 Q 的最便宜
  档位」与「per-clip：每源在 CRF 曲线上求满足 Q 的最小码率」的总码率。任一侧存在
  无法达标的源即记为不可行，不做插补。
- ``E2`` 预算约束 max-min：预算取 E1 中 Q=82 时固定阶梯的实测总码率，比较「固定
  阶梯」与「per-clip 二分求最大可达质量下界」下**最差源**的质量。固定阶梯给两个
  读法：全源同档（uniform，最保守）与逐源各挑一档（mixed，对基线最有利），主口径
  用 mixed，避免被质疑基线过弱。
- ``E3`` 码控差异折算：CRF 与 ABR 两条曲线的码控差异已在 W2 量化为中位 −3.32%
  （区间跨 0），这里把 per-clip 码率整体上调该比例，给出扣除该差异后的保守节省。

口径声明
--------
- 两边同为 libx265 / preset medium / yuv420p 编码输入，参考同为
  ``data/reference/konvid_ladder_v1/<source>_ffv1.mkv``，VMAF 同为
  v1.0.16_3d0h 10-bit mean，因此可比。ABR 阶梯 GOP 未在 manifest 显式声明，按
  x265 默认 keyint 与 CRF 网格的 keyint=250 同 GOP 处理，属工程假设。
- 所有质量目标、预算都是**外部传入的约束**，脚本不发明任何"够用"阈值。
- 本脚本只做离线计算，不涉及主观质量、真实用户 QoE 或线上验收。
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from media_quality_lab.ladder.solver import (  # noqa: E402
    FixedLadder,
    QualityPoint,
    SourceCurve,
    bitrate_saving_pct,
    fixed_ladder_best_mixed_min_quality,
    fixed_ladder_max_min_quality,
    fixed_ladder_min_rate,
    solve_max_min_quality,
    solve_max_min_quality_discrete,
    solve_min_rate,
    solve_min_rate_discrete,
)

SOLVER_JSON = ROOT / "data" / "experiments" / "crf_gop_grid_v1" / "rd_points_for_solver.json"
V1_JSON = (
    ROOT / "data" / "experiments" / "quality_metrics" / "konvid_vmaf_v1"
    / "vmaf_v0_v1_comparison.json"
)
LADDER_DIR = ROOT / "data" / "experiments" / "konvid_ladder_v1"
OUT_DIR = ROOT / "data" / "experiments" / "ladder_opt_v1"

#: 质量约束扫描点。下界取 CRF40 在难源上的实测质量，上界受固定阶梯最高档限制。
QUALITY_SWEEP = (60.0, 64.0, 68.0, 70.0, 72.0, 74.0, 76.0, 78.0, 80.0, 82.0, 84.0, 85.0, 86.0, 87.0)

#: 固定阶梯与 CRF 网格的档位对齐：ABR 目标码率。
RUNG_TARGETS = (1500, 1000, 600, 300)

#: 与固定 4 档同档位数的 CRF 档位，用于剥掉插值红利。
CRF4_LADDER_LABELS = ("crf18", "crf23", "crf28", "crf33")

#: W2 量化的 CRF vs ABR 码控差异（中位 BD-rate，负值表示 CRF 更省码率）。
CODEC_CONTROL_MEDIAN_PCT = -3.32

#: E2 使用的 E1 约束点。
BUDGET_SOURCE_QUALITY = 82.0


def load_curves() -> dict[str, SourceCurve]:
    """从 W2 求解器输入构造每源的 CRF 曲线（g250_medium）。"""

    payload = json.loads(SOLVER_JSON.read_text(encoding="utf-8"))
    grouped: dict[str, list[QualityPoint]] = {}

    for point in payload["points"]:
        if point["config"] != "g250_medium":
            continue
        grouped.setdefault(point["source_id"], []).append(
            QualityPoint(
                rate_kbps=float(point["bitrate_kbps"]),
                quality=float(point["vmaf"]),
                label=f"crf{point['crf']}",
            )
        )

    if not grouped:
        raise SystemExit("rd_points_for_solver.json 中没有 g250_medium 的点")

    return {
        source_id: SourceCurve(source_id, tuple(sorted(points, key=lambda p: p.rate_kbps)))
        for source_id, points in sorted(grouped.items())
    }


def load_fixed_ladder(source_ids: list[str]) -> FixedLadder:
    """构造固定 4 档基线：全源共用目标码率，实测码率与质量逐源读取。"""

    v1_payload = json.loads(V1_JSON.read_text(encoding="utf-8"))
    quality_lookup = {
        (row["source_id"], int(row["rung_kbps"])): float(row["vmaf_v1_10bit_mean"])
        for row in v1_payload["rows"]
    }

    rates: dict[str, tuple[float, ...]] = {}
    qualities: dict[str, tuple[float, ...]] = {}

    for source_id in source_ids:
        manifest_path = LADDER_DIR / f"manifest_{source_id}.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        streams = {
            int(item["target_video_bitrate_kbps"]): item
            for item in manifest.get("samples", [])
        }

        rate_row = []
        quality_row = []
        for target in RUNG_TARGETS:
            stream = streams[target]
            rate_row.append(float(stream["stream_bit_rate_bps"]) / 1000.0)
            quality_row.append(quality_lookup[(source_id, target)])

        rates[source_id] = tuple(rate_row)
        qualities[source_id] = tuple(quality_row)

    return FixedLadder(
        rung_kbps=tuple(float(target) for target in RUNG_TARGETS),
        rates=rates,
        qualities=qualities,
    )


def check_curves(curves: dict[str, SourceCurve], ladder: FixedLadder) -> None:
    """公布曲线单调性自检结果；非单调不静默放过，交给报告说明。"""

    offenders = [sid for sid, curve in curves.items() if not curve.monotonic_in_quality]
    if offenders:
        print(f"[warn] CRF 曲线非单调（质量随码率下降）：{offenders}")

    for index, target in enumerate(RUNG_TARGETS):
        column = [ladder.qualities[sid][index] for sid in ladder.sources]
        print(
            f"[check] 固定阶梯 {target}k 档实测质量 "
            f"{min(column):.2f}~{max(column):.2f}（跨度 {max(column) - min(column):.2f}）"
        )


def sweep_quality(
    curves: dict[str, SourceCurve], ladder: FixedLadder
) -> list[dict[str, Any]]:
    """E1：质量约束下，固定阶梯 vs per-clip 的总码率对照。

    同时给出 per-clip 的两个口径：``continuous`` 允许在 CRF 曲线两点之间插值，
    ``discrete`` 只用真正编码过的实测点。前者是模型答案，后者是编码器答案；两者
    之差就是「曲线采样更密」贡献的那部分收益，不能算到内容自适应头上。
    """

    source_ids = sorted(curves)
    rows: list[dict[str, Any]] = []

    # 同档位数对照：把 ABR 的 4 档换成每源自己的 4 个 CRF 点（crf18/23/28/33）。
    # 两边都是 4 档、都只用实测点、都不插值，剩下的唯一变量就是「每档码率跟不跟
    # 内容走」。这条线不含插值红利，也不含档位数红利，是最保守的收益读法。
    crf4_curves = {
        source_id: SourceCurve(
            source_id,
            tuple(point for point in curve.points if point.label in CRF4_LADDER_LABELS),
        )
        for source_id, curve in curves.items()
    }

    for target in QUALITY_SWEEP:
        baseline = fixed_ladder_min_rate(ladder, target)
        candidate = solve_min_rate([curves[sid] for sid in source_ids], target)
        discrete = solve_min_rate_discrete([curves[sid] for sid in source_ids], target)
        crf4 = solve_min_rate_discrete([crf4_curves[sid] for sid in source_ids], target)

        comparable = baseline.feasible and candidate.feasible
        saving = (
            bitrate_saving_pct(baseline.total_rate_kbps, candidate.total_rate_kbps)
            if comparable
            else None
        )
        discrete_comparable = baseline.feasible and discrete.feasible
        discrete_saving = (
            bitrate_saving_pct(baseline.total_rate_kbps, discrete.total_rate_kbps)
            if discrete_comparable
            else None
        )
        crf4_comparable = baseline.feasible and crf4.feasible
        crf4_saving = (
            bitrate_saving_pct(baseline.total_rate_kbps, crf4.total_rate_kbps)
            if crf4_comparable
            else None
        )

        per_source = []
        baseline_rates = {rung.source_id: rung for rung in baseline.rungs}
        for rung in candidate.rungs:
            base = baseline_rates.get(rung.source_id)
            per_source.append(
                {
                    "source_id": rung.source_id,
                    "baseline_rate_kbps": base.rate_kbps if base else None,
                    "per_title_rate_kbps": rung.rate_kbps,
                    "saving_pct": (
                        bitrate_saving_pct(base.rate_kbps, rung.rate_kbps) if base else None
                    ),
                    "interpolated": rung.interpolated,
                }
            )

        conservative = (
            [
                {
                    **item,
                    "saving_pct": item["saving_pct"] - abs(CODEC_CONTROL_MEDIAN_PCT),
                }
                for item in per_source
            ]
            if comparable
            else []
        )

        rows.append(
            {
                "target_quality": target,
                "baseline_total_kbps": baseline.total_rate_kbps,
                "per_title_total_kbps": candidate.total_rate_kbps,
                "baseline_feasible": baseline.feasible,
                "per_title_feasible": candidate.feasible,
                "baseline_unmet_sources": list(baseline.unmet_sources),
                "per_title_unmet_sources": list(candidate.unmet_sources),
                "comparable": comparable,
                "saving_pct": saving,
                "conservative_saving_pct": (
                    saving - abs(CODEC_CONTROL_MEDIAN_PCT) if saving is not None else None
                ),
                "baseline_min_quality": baseline.min_quality,
                "per_title_min_quality": candidate.min_quality,
                "per_source": per_source,
                "conservative_per_source": conservative,
                "baseline_iterations": baseline.iterations,
                "per_title_iterations": candidate.iterations,
                "baseline_elapsed_ms": baseline.elapsed_ms,
                "per_title_elapsed_ms": candidate.elapsed_ms,
                "per_title_discrete_total_kbps": discrete.total_rate_kbps,
                "per_title_discrete_feasible": discrete.feasible,
                "discrete_comparable": discrete_comparable,
                "discrete_saving_pct": discrete_saving,
                "discrete_conservative_saving_pct": (
                    discrete_saving - abs(CODEC_CONTROL_MEDIAN_PCT)
                    if discrete_saving is not None
                    else None
                ),
                "interpolation_credit_pct": (
                    discrete_saving - saving
                    if saving is not None and discrete_saving is not None
                    else None
                ),
                "crf4_total_kbps": crf4.total_rate_kbps,
                "crf4_feasible": crf4.feasible,
                "crf4_comparable": crf4_comparable,
                "crf4_saving_pct": crf4_saving,
                "crf4_conservative_saving_pct": (
                    crf4_saving - abs(CODEC_CONTROL_MEDIAN_PCT)
                    if crf4_saving is not None
                    else None
                ),
            }
        )

    return rows


def budget_experiment(
    curves: dict[str, SourceCurve], ladder: FixedLadder, budget_kbps: float
) -> dict[str, Any]:
    """E2：同一总码率预算下，两边各自能达到的最差源质量。

    固定阶梯这边给两个读法，因为「固定阶梯」并没有规定必须全源同档：

    * ``uniform``——全源共用一个档位，是最保守的理解；
    * ``mixed``——每源可以各挑一档，档位表仍是固定的一张，是对固定阶梯最
      有利的理解。收益如果只对着 uniform 报，会被质疑基线太弱，所以主口径
      用 mixed。
    """

    uniform = fixed_ladder_max_min_quality(ladder, budget_kbps)
    mixed = fixed_ladder_best_mixed_min_quality(ladder, budget_kbps)
    candidate = solve_max_min_quality([curves[sid] for sid in sorted(curves)], budget_kbps)
    # 下界：只允许选已编码过的点。per-title 想拿到上界那个最差质量，得给某些源
    # 换一个此前没编过的码率点，也就是要重编码；这条线量化的是「不重编码」的代价。
    discrete = solve_max_min_quality_discrete(
        [curves[sid] for sid in sorted(curves)], budget_kbps
    )

    def ladder_block(solution: Any) -> dict[str, Any]:
        return {
            "feasible": solution.feasible,
            "min_quality": solution.min_quality if solution.feasible else None,
            "total_rate_kbps": solution.total_rate_kbps,
            "elapsed_ms": solution.elapsed_ms,
            "rungs": {rung.source_id: rung.label for rung in solution.rungs},
        }

    return {
        "budget_kbps": budget_kbps,
        "fixed_ladder_uniform": ladder_block(uniform),
        "fixed_ladder_mixed": ladder_block(mixed),
        "per_title": {
            "feasible": candidate.feasible,
            "min_quality": candidate.target_quality,
            "total_rate_kbps": candidate.total_rate_kbps,
            "iterations": candidate.iterations,
            "elapsed_ms": candidate.elapsed_ms,
            "interpolated_count": candidate.interpolated_count,
        },
        "per_title_discrete": {
            "feasible": discrete.feasible,
            "min_quality": discrete.min_quality if discrete.feasible else None,
            "total_rate_kbps": discrete.total_rate_kbps,
            "iterations": discrete.iterations,
            "elapsed_ms": discrete.elapsed_ms,
            "rungs": {rung.source_id: rung.label for rung in discrete.rungs},
        },
        "min_quality_gain_vs_uniform": (
            candidate.target_quality - uniform.min_quality
            if candidate.feasible and uniform.feasible
            else None
        ),
        "min_quality_gain_vs_mixed": (
            candidate.target_quality - mixed.min_quality
            if candidate.feasible and mixed.feasible
            else None
        ),
        "discrete_min_quality_gain_vs_uniform": (
            discrete.min_quality - uniform.min_quality
            if discrete.feasible and uniform.feasible
            else None
        ),
        "discrete_min_quality_gain_vs_mixed": (
            discrete.min_quality - mixed.min_quality
            if discrete.feasible and mixed.feasible
            else None
        ),
    }


def write_outputs(
    curves: dict[str, SourceCurve],
    ladder: FixedLadder,
    sweep: list[dict[str, Any]],
    budget: dict[str, Any],
    out_dir: Path,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    comparable = [row for row in sweep if row["comparable"]]
    savings = [row["saving_pct"] for row in comparable]
    conservative_savings = [row["conservative_saving_pct"] for row in comparable]
    discrete_rows = [row for row in sweep if row.get("discrete_comparable")]
    discrete_savings = [row["discrete_saving_pct"] for row in discrete_rows]
    crf4_rows = [row for row in sweep if row.get("crf4_comparable")]
    crf4_savings = [row["crf4_saving_pct"] for row in crf4_rows]
    min_row = min(comparable, key=lambda row: row["saving_pct"]) if comparable else None
    max_row = max(comparable, key=lambda row: row["saving_pct"]) if comparable else None

    report = {
        "schema": "ladder_opt_v1",
        "stage": "W3",
        "metric": "vmaf_v1.0.16_3d0h@yuv420p10le",
        "sources": sorted(curves),
        "rung_targets_kbps": list(RUNG_TARGETS),
        "codec": {"codec": "libx265", "preset": "medium", "input": "yuv420p"},
        "note": "质量目标与预算均为外部约束，脚本不内置任何阈值",
        "curve_monotone": {sid: curve.monotonic_in_quality for sid, curve in curves.items()},
        "fixed_ladder_rungs": {
            str(target): {
                "rates_kbps": {sid: ladder.rates[sid][i] for sid in ladder.sources},
                "qualities": {sid: ladder.qualities[sid][i] for sid in ladder.sources},
                "quality_span": (
                    max(ladder.qualities[sid][i] for sid in ladder.sources)
                    - min(ladder.qualities[sid][i] for sid in ladder.sources)
                ),
            }
            for i, target in enumerate(RUNG_TARGETS)
        },
        "e1_quality_sweep": sweep,
        "e1_summary": {
            "comparable_points": len(comparable),
            "saving_median_pct": statistics.median(savings) if savings else None,
            "saving_min_pct": min_row["saving_pct"] if min_row else None,
            "saving_min_at_quality": min_row["target_quality"] if min_row else None,
            "saving_max_pct": max_row["saving_pct"] if max_row else None,
            "saving_max_at_quality": max_row["target_quality"] if max_row else None,
            "conservative_saving_median_pct": (
                statistics.median(conservative_savings) if conservative_savings else None
            ),
            "conservative_saving_min_pct": (
                min(conservative_savings) if conservative_savings else None
            ),
            "conservative_saving_max_pct": (
                max(conservative_savings) if conservative_savings else None
            ),
            "discrete_saving_median_pct": (
                statistics.median(discrete_savings) if discrete_savings else None
            ),
            "discrete_saving_min_pct": (
                min(discrete_savings) if discrete_savings else None
            ),
            "discrete_saving_max_pct": (
                max(discrete_savings) if discrete_savings else None
            ),
            "interpolation_credit_median_pct": (
                statistics.median(discrete_savings) - statistics.median(savings)
                if discrete_savings and savings
                else None
            ),
            "crf4_saving_median_pct": (
                statistics.median(crf4_savings) if crf4_savings else None
            ),
            "crf4_saving_min_pct": min(crf4_savings) if crf4_savings else None,
            "crf4_saving_max_pct": max(crf4_savings) if crf4_savings else None,
            "crf4_conservative_saving_median_pct": (
                statistics.median(crf4_savings) - abs(CODEC_CONTROL_MEDIAN_PCT)
                if crf4_savings
                else None
            ),
        },
        "e2_budget": budget,
        "limitations": [
            "6 条 960×540 短片、8-bit 编码输入，不足以外推到线上码率规模",
            "固定阶梯 GOP 为 x265 默认值，与 CRF 网格 keyint=250 按同 GOP 处理，属工程假设",
            "CRF 网格原为 18/23/28/33，低质量端不足；已补跑 CRF36/40 使扫描区间覆盖 60~87",
            "两边分别来自 ABR 与 CRF 两条码控曲线，差异已在 W2 量化为中位 −3.32% 并做保守折算",
            "全部为客观指标离线计算，不涉及主观质量、真实用户 QoE 或线上验收",
        ],
    }

    (out_dir / "ladder_opt_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    with (out_dir / "ladder_opt_sweep.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "target_quality",
                "baseline_total_kbps",
                "per_title_total_kbps",
                "comparable",
                "saving_pct",
                "conservative_saving_pct",
                "per_title_discrete_total_kbps",
                "discrete_saving_pct",
                "discrete_conservative_saving_pct",
                "interpolation_credit_pct",
                "crf4_total_kbps",
                "crf4_saving_pct",
                "crf4_conservative_saving_pct",
                "baseline_unmet_sources",
                "per_title_unmet_sources",
            ]
        )
        for row in sweep:
            writer.writerow(
                [
                    row["target_quality"],
                    round(row["baseline_total_kbps"], 3),
                    round(row["per_title_total_kbps"], 3),
                    row["comparable"],
                    None if row["saving_pct"] is None else round(row["saving_pct"], 4),
                    (
                        None
                        if row["conservative_saving_pct"] is None
                        else round(row["conservative_saving_pct"], 4)
                    ),
                    round(row["per_title_discrete_total_kbps"], 3),
                    (
                        None
                        if row["discrete_saving_pct"] is None
                        else round(row["discrete_saving_pct"], 4)
                    ),
                    (
                        None
                        if row["discrete_conservative_saving_pct"] is None
                        else round(row["discrete_conservative_saving_pct"], 4)
                    ),
                    (
                        None
                        if row["interpolation_credit_pct"] is None
                        else round(row["interpolation_credit_pct"], 4)
                    ),
                    round(row["crf4_total_kbps"], 3),
                    (
                        None
                        if row["crf4_saving_pct"] is None
                        else round(row["crf4_saving_pct"], 4)
                    ),
                    (
                        None
                        if row["crf4_conservative_saving_pct"] is None
                        else round(row["crf4_conservative_saving_pct"], 4)
                    ),
                    ";".join(row["baseline_unmet_sources"]),
                    ";".join(row["per_title_unmet_sources"]),
                ]
            )

    with (out_dir / "ladder_opt_per_source.csv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["target_quality", "source_id", "baseline_rate_kbps", "per_title_rate_kbps", "saving_pct"]
        )
        for row in sweep:
            for item in row["per_source"]:
                writer.writerow(
                    [
                        row["target_quality"],
                        item["source_id"],
                        round(item["baseline_rate_kbps"], 3)
                        if item["baseline_rate_kbps"] is not None
                        else None,
                        round(item["per_title_rate_kbps"], 3),
                        round(item["saving_pct"], 4) if item["saving_pct"] is not None else None,
                    ]
                )


def main() -> int:
    parser = argparse.ArgumentParser(description="W3 约束下最优 Ladder 实验")
    parser.add_argument(
        "--force", action="store_true", help="允许覆盖已存在的输出目录"
    )
    args = parser.parse_args()

    if OUT_DIR.exists() and any(OUT_DIR.iterdir()) and not args.force:
        print(f"{OUT_DIR} 已存在且非空；如确认重跑请加 --force", file=sys.stderr)
        return 2

    curves = load_curves()
    ladder = load_fixed_ladder(sorted(curves))
    check_curves(curves, ladder)

    sweep = sweep_quality(curves, ladder)
    budget_row = next(row for row in sweep if row["target_quality"] == BUDGET_SOURCE_QUALITY)
    budget = budget_experiment(curves, ladder, budget_row["baseline_total_kbps"])

    write_outputs(curves, ladder, sweep, budget, OUT_DIR)

    print(
        f"\n{'Q':>5} {'基线总码率':>12} {'per-clip':>10} {'节省':>8} {'保守':>8} "
        f"{'仅实测点':>10} {'离散节省':>9} {'CRF4档':>9} {'CRF4省':>8}  备注"
    )
    for row in sweep:
        saving = f"{row['saving_pct']:.2f}%" if row["saving_pct"] is not None else "—"
        conservative = (
            f"{row['conservative_saving_pct']:.2f}%"
            if row["conservative_saving_pct"] is not None
            else "—"
        )
        discrete = (
            f"{row['discrete_saving_pct']:.2f}%"
            if row["discrete_saving_pct"] is not None
            else "—"
        )
        crf4 = f"{row['crf4_saving_pct']:.2f}%" if row["crf4_saving_pct"] is not None else "—"
        note = ""
        if not row["baseline_feasible"]:
            note = f"基线不可行: {','.join(row['baseline_unmet_sources'])}"
        print(
            f"{row['target_quality']:>5.0f} {row['baseline_total_kbps']:>12.1f} "
            f"{row['per_title_total_kbps']:>10.1f} {saving:>8} {conservative:>8} "
            f"{row['per_title_discrete_total_kbps']:>10.1f} {discrete:>9} "
            f"{row['crf4_total_kbps']:>9.1f} {crf4:>8}  {note}"
        )

    uniform = budget["fixed_ladder_uniform"]
    mixed = budget["fixed_ladder_mixed"]
    per_title = budget["per_title"]
    discrete_budget = budget["per_title_discrete"]
    print(
        f"\nE2 预算 {budget['budget_kbps']:.1f} kbps，比较各方案能达到的最差源质量：\n"
        f"  固定阶梯（全源同档，uniform）: {uniform['min_quality']}\n"
        f"  固定阶梯（逐源选档，mixed）  : {mixed['min_quality']}\n"
        f"  per-clip（连续码率曲线）     : {per_title['min_quality']}\n"
        f"  per-clip（仅已编码点）       : {discrete_budget['min_quality']}\n"
        f"  提升 vs mixed（连续/仅实测）: {budget['min_quality_gain_vs_mixed']} / "
        f"{budget['discrete_min_quality_gain_vs_mixed']}\n"
        f"  提升 vs uniform（连续/仅实测）: {budget['min_quality_gain_vs_uniform']} / "
        f"{budget['discrete_min_quality_gain_vs_uniform']}"
    )
    print(f"输出目录：{OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
