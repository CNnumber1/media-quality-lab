"""W6：medium(x265) 训练的 SI/TI -> RD 曲线模型，在 SVT-AV1 网格上外推。

评估代码直接复用 W5 的度量口径（``v4.evaluate``），只把「质量-码率真值网格」
从 x265 换成 AV1。AV1 的 6 个 CRF 点在码率-质量空间里与 x265 的 6 个点位置不同，
因此按 CRF 序号顺序映射成 v4 的 6 个伪索引（18/23/28/33/36/40），仅用于取点，
不参与任何计算——比较发生在「质量@码率」曲面上，与 CRF 数值无关。
"""

from __future__ import annotations

import csv
import json
import math
import statistics
import sys
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = PROJECT_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import run_w5_curve_prediction_v4 as v4  # noqa: E402

GRID_CSV = PROJECT_ROOT / "data" / "experiments" / "crf_gop_grid_v1" / "crf_gop_points.csv"
AV1_CSV = PROJECT_ROOT / "data" / "experiments" / "w6_codec_extrapolation_v1" / "codec_points.csv"
EXP_DIR = PROJECT_ROOT / "data" / "experiments" / "w6_codec_extrapolation_v1"

TRAIN_CONFIG = "g250_medium"
EVAL_CONFIG = "av1_p6_g250"
# 采集侧实测 8 个 AV1 CRF（20~62），评估侧取其中 6 点，使质量区间与训练侧 x265 18~40 对齐：
# x265 18~40 每源最低 VMAF 中位 63.0，AV1 20~50 是 84.1（低端覆盖不足），AV1 26~62 是 67.0。
AV1_CRF_EVAL = [26, 32, 38, 44, 56, 62]
PSEUDO_CRF = dict(zip(AV1_CRF_EVAL, v4.CRF_POINTS, strict=True))
PSEUDO_ORDER = list(v4.CRF_POINTS)


def load_x265_grid(config: str) -> dict[str, dict[int, tuple[float, float]]]:
    per_source: dict[str, dict[int, tuple[float, float]]] = {}
    with GRID_CSV.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row.get("config") != config or row.get("status") != "SUCCESS":
                continue
            crf = int(row["crf"])
            if crf not in v4.CRF_POINTS:
                continue
            per_source.setdefault(row["source_id"], {})[crf] = (
                float(row["bitrate_kbps"]),
                float(row["vmaf_v1_10bit_mean"]),
            )
    return {sid: pts for sid, pts in per_source.items() if len(pts) == len(v4.CRF_POINTS)}


def load_av1_grid() -> dict[str, dict[int, tuple[float, float]]]:
    per_source: dict[str, dict[int, tuple[float, float]]] = {}
    with AV1_CSV.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row.get("status") != "SUCCESS":
                continue
            crf = int(row["crf"])
            if crf not in PSEUDO_CRF:
                continue
            per_source.setdefault(row["source_id"], {})[PSEUDO_CRF[crf]] = (
                float(row["bitrate_kbps"]),
                float(row["vmaf_v1_10bit_mean"]),
            )
    return {sid: pts for sid, pts in per_source.items() if len(pts) == len(PSEUDO_ORDER)}


def build_matrix(sources, features, columns, tag):
    x = np.array([[features[sid][col] for col in columns] for sid in sources], dtype=float)
    if not np.isfinite(x).all():
        medians = np.nanmedian(x, axis=0)
        rows, cols = np.where(~np.isfinite(x))
        print(f"[warn] {tag} 缺失 {len(rows)} 个值，按列中位数补齐")
        for r, c in zip(rows, cols, strict=False):
            x[r, c] = medians[c]
    return x


def main() -> int:
    require_coverage = "--strict-coverage" in sys.argv
    suffix = "_strict" if require_coverage else ""
    alpha = 1.0
    grid_train = load_x265_grid(TRAIN_CONFIG)
    grid_eval = load_av1_grid()
    features = v4.load_features()
    targets = v4.load_targets()

    sources = sorted(set(grid_train) & set(features))
    eval_sources = [sid for sid in sources if sid in grid_eval]
    print(f"训练源 {len(sources)}（{TRAIN_CONFIG}）；评估源 {len(eval_sources)}（{EVAL_CONFIG}）")
    if not eval_sources:
        print("评估集为空，先跑 run_w6_codec_grid.py")
        return 1

    y_train = np.array(
        [
            [math.log(grid_train[sid][crf][0]) for crf in v4.CRF_POINTS]
            + [grid_train[sid][crf][1] for crf in v4.CRF_POINTS]
            for sid in sources
        ],
        dtype=float,
    )
    truth_pairs = {sid: [grid_eval[sid][crf] for crf in PSEUDO_ORDER] for sid in eval_sources}
    truth_curves = {sid: v4.as_curve(sid, truth_pairs[sid]) for sid in eval_sources}

    summary: list[dict] = []
    target_rows: list[dict] = []

    def add(arm: dict) -> None:
        summary.append(arm)
        target_rows.extend(arm.pop("per_target"))

    # 不用模型的对照：固定只扫 AV1 网格的 3 个点（对应伪索引 18/28/40）
    fixed = {
        sid: v4.as_curve(sid, [grid_eval[sid][crf] for crf in (18, 28, 40)])
        for sid in eval_sources
    }
    # 扫描成本分母：AV1 网格的实测点数（8），不是训练侧的 6
    budget = len(PSEUDO_ORDER)
    add(v4.evaluate("S1b_fixed_3pt", "固定只扫 3 个 CRF（3/6，不用模型）", "-",
                    3 / budget, fixed, truth_pairs, truth_curves, targets,
                    require_coverage=require_coverage))

    guided_choice: dict[str, list[int]] = {}
    for group_name, columns in v4.FEATURE_GROUPS.items():
        x = build_matrix(sources, features, columns, group_name)
        buckets: dict[str, dict[str, object]] = {
            "S2_ridge_0pt": {}, "S3_ridge_1pt": {}, "S4_ridge_2pt": {}, "S1d_guided_3pt": {},
        }
        for index, sid in enumerate(sources):
            if sid not in grid_eval:
                continue
            log_b, vmaf = v4.fit_predict(x, y_train, index, alpha)
            buckets["S2_ridge_0pt"][sid] = v4.as_curve(
                sid, [(math.exp(b), q) for b, q in zip(log_b, vmaf, strict=False)]
            )
            for arm, calib in (("S3_ridge_1pt", [28]), ("S4_ridge_2pt", [23, 33])):
                cal_b, cal_v = v4.apply_calibration(log_b, vmaf, grid_eval[sid], list(calib))
                buckets[arm][sid] = v4.as_curve(
                    sid, [(math.exp(b), q) for b, q in zip(cal_b, cal_v, strict=False)]
                )
            chosen = v4.pick_crfs_by_prediction(log_b, vmaf, targets, k=3)
            guided_choice[sid] = chosen
            buckets["S1d_guided_3pt"][sid] = v4.as_curve(
                sid, [grid_eval[sid][crf] for crf in chosen]
            )

        for arm, label, cost in (
            ("S2_ridge_0pt", f"零扫描 Ridge 预测（{group_name}）", 0.0),
            ("S3_ridge_1pt", f"预测 + 单点校准（{group_name}）", 1 / budget),
            ("S4_ridge_2pt", f"预测 + 双点校准（{group_name}）", 2 / budget),
            ("S1d_guided_3pt", f"预测引导选 3 点（{group_name}）", 3 / budget),
        ):
            add(v4.evaluate(arm, label, group_name, cost, buckets[arm],
                            truth_pairs, truth_curves, targets,
                            require_coverage=require_coverage))

    EXP_DIR.mkdir(parents=True, exist_ok=True)
    report = {
        "experiment": "W6：x265 medium 训练的 SI/TI -> RD 曲线模型在 SVT-AV1 网格上的外推",
        "train_config": TRAIN_CONFIG,
        "eval_config": EVAL_CONFIG,
        "note": (
            "训练侧码率-质量真值来自 x265 medium 网格，评估侧来自 SVT-AV1 preset6 实测网格；"
            "源、分辨率（960x540）、帧率、参考（FFV1）、GOP=250、VMAF v1.0.16_3d0h@yuv420p10le 全部相同，"
            "因此差异只能归因于编码器本身。AV1 的 6 个 CRF 点通过顺序映射成伪索引，仅用于取点。"
        ),
        "train_source_count": len(sources),
        "eval_source_count": len(eval_sources),
        "av1_crf_points": AV1_CRF_EVAL,
        "av1_measured_points_total": 8,
        "ridge_alpha": alpha,
        "require_grid_coverage": require_coverage,
        "schemes": summary,
        "guided_crf_choice": {sid: guided_choice[sid] for sid in eval_sources if sid in guided_choice},
    }
    (EXP_DIR / f"w6_report{suffix}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if target_rows:
        with (EXP_DIR / f"w6_scheme_targets{suffix}.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(target_rows[0]))
            writer.writeheader()
            writer.writerows(target_rows)

    print(f"\n=== x265 medium -> SVT-AV1 外推代价表（require_coverage={require_coverage}）===")
    print(f"{'方案|特征组':<40}{'成本':>6}{'源数':>5}{'总loss中位%':>12}{'|dev|中位%':>11}{'P90%':>8}{'违约%':>8}{'缺口P90':>9}")
    for item in summary:
        med = item["rate_loss_total_median_pct"]
        dev = item["source_dev_abs_median_pct"]
        p90 = item["source_dev_abs_p90_pct"]
        vio = item["quality_violation_pct_median"]
        gap = item["quality_shortfall_p90"]
        name = f"{item['arm']}|{item['feature_group']}"
        compared_median = statistics.median(
            row["sources_compared"] for row in target_rows
            if row["arm"] == item["arm"] and row["feature_group"] == item["feature_group"]
        )
        print(
            f"{name:<40}{item['encode_cost_per_source']:>6.2f}{compared_median:>5.0f}"
            f"{(med if med is not None else float('nan')):>12.2f}"
            f"{(dev if dev is not None else float('nan')):>11.2f}"
            f"{(p90 if p90 is not None else float('nan')):>8.2f}"
            f"{(vio if vio is not None else float('nan')):>8.2f}"
            f"{(gap if gap is not None else float('nan')):>9.3f}"
        )
    print(f"\n报告已写入 {EXP_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
