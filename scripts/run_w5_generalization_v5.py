"""W5-G：把 medium preset 上训练的 SI/TI -> RD 曲线模型搬到未见过的 preset 上验证外推。

为什么做这个
------------
W5 v4 的结论全部是「留一源（LOSO）」得来的：每个源都在没见过的内容上被预测，
但**编码器参数始终是同一个 preset / keyint / 分辨率**。审稿式的追问是：
换一个 preset，这条预测链条还成立吗？本脚本回答这一个问题。

设计（与 v4 严格同口径）
------------------------
* 训练集：``g250_medium`` 的源 x 6 CRF，与 v4 完全同一份数据。
* 评估集：``g250_slow`` 的同名源 x 6 CRF，模型从未见过 ``preset=slow``。
  源的 SI/TI 特征不变（同一素材同一帧），因此变的是「特征到曲线的映射」，
  而不是模型输入——这正是外推能力的检验点。
* 预测仍是 LOSO：预测某源时排除该源自身，特征侧无泄漏。
* 四个指标沿用 v4（总码率偏差 / 单源绝对偏差 / 回退比例 / 质量缺口），
  v4 中相关函数直接复用，避免口径漂移。
* 附带 ``S1b_fixed_3pt``（固定扫 CRF18/28/40）作为「不用模型」的对照，
  用于说明引导选点相对固定少扫点是否仍有价值。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = PROJECT_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import run_w5_curve_prediction_v4 as v4  # noqa: E402

EXP_DIR = PROJECT_ROOT / "data" / "experiments" / "w5_generalization_v1"
TRAIN_CONFIG = "g250_medium"
EVAL_CONFIG = "g250_slow"


def load_grid_for(config: str) -> dict[str, dict[int, tuple[float, float]]]:
    """按指定 config 载入网格（v4.load_grid 用模块级 CONFIG）。"""

    original = v4.CONFIG
    v4.CONFIG = config
    try:
        return v4.load_grid()
    finally:
        v4.CONFIG = original


def build_matrix(
    sources: list[str], features: dict[str, dict[str, float]], columns: list[str], tag: str
) -> np.ndarray:
    x = np.array([[features[sid][col] for col in columns] for sid in sources], dtype=float)
    if not np.isfinite(x).all():
        medians = np.nanmedian(x, axis=0)
        bad = np.where(~np.isfinite(x))
        print(f"[warn] {tag} 缺失 {len(bad[0])} 个值，按列中位数补齐")
        for r, c in zip(*bad, strict=False):
            x[r, c] = medians[c]
    return x


def summarize(result: dict) -> dict:
    keys = (
        "arm",
        "label",
        "feature_group",
        "encode_cost_per_source",
        "targets_evaluated",
        "rate_loss_total_median_pct",
        "rate_loss_total_worst_pct",
        "source_dev_abs_median_pct",
        "source_dev_abs_p90_pct",
        "default_rate_pct_median",
        "quality_violation_pct_median",
        "quality_shortfall_p50",
        "quality_shortfall_p90",
        "quality_shortfall_max",
    )
    return {key: result.get(key) for key in keys}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="W5-G：medium -> slow preset 外推验证")
    parser.add_argument("--alpha", type=float, default=1.0, help="Ridge 正则强度，与 v4 默认一致")
    args = parser.parse_args(argv)

    grid_train = load_grid_for(TRAIN_CONFIG)
    grid_eval = load_grid_for(EVAL_CONFIG)
    features = v4.load_features()
    targets = v4.load_targets()

    sources = sorted(set(grid_train) & set(features))
    eval_sources = [sid for sid in sources if sid in grid_eval]
    print(f"训练源 {len(sources)}（{TRAIN_CONFIG}）；评估源 {len(eval_sources)}（{EVAL_CONFIG}）")
    if not eval_sources:
        print("评估集为空，先跑 run_crf_gop_grid.py 补齐 slow 配置")
        return 1

    y_train = np.array(
        [
            [math.log(grid_train[sid][crf][0]) for crf in v4.CRF_POINTS]
            + [grid_train[sid][crf][1] for crf in v4.CRF_POINTS]
            for sid in sources
        ],
        dtype=float,
    )

    truth_pairs = {sid: [grid_eval[sid][crf] for crf in v4.CRF_POINTS] for sid in eval_sources}
    truth_curves = {sid: v4.as_curve(sid, truth_pairs[sid]) for sid in eval_sources}

    summary: list[dict] = []
    target_rows: list[dict] = []

    def add(arm: dict) -> None:
        summary.append(arm)
        target_rows.extend(arm.pop("per_target"))

    # ---------- 不用模型的对照：固定扫 3 点 ----------
    fixed = {sid: v4.as_curve(sid, [grid_eval[sid][crf] for crf in (18, 28, 40)]) for sid in eval_sources}
    add(
        v4.evaluate(
            "S1b_fixed_3pt",
            "固定只扫 CRF18/28/40（3/6，不用模型）",
            "-",
            3 / len(v4.CRF_POINTS),
            fixed,
            truth_pairs,
            truth_curves,
            targets,
        )
    )

    guided_choice: dict[str, list[int]] = {}
    for group_name, columns in v4.FEATURE_GROUPS.items():
        x = build_matrix(sources, features, columns, group_name)
        buckets: dict[str, dict[str, object]] = {
            "S2_ridge_0pt": {},
            "S3_ridge_1pt": {},
            "S4_ridge_2pt": {},
            "S1d_guided_3pt": {},
        }
        for index, sid in enumerate(sources):
            if sid not in grid_eval:
                continue
            log_b, vmaf = v4.fit_predict(x, y_train, index, args.alpha)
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
            buckets["S1d_guided_3pt"][sid] = v4.as_curve(sid, [grid_eval[sid][crf] for crf in chosen])

        for arm, label, cost in (
            ("S2_ridge_0pt", f"零扫描 Ridge 预测（{group_name}）", 0.0),
            ("S3_ridge_1pt", f"预测 + CRF28 单点校准（{group_name}）", 1 / 6),
            ("S4_ridge_2pt", f"预测 + CRF23/33 双点校准（{group_name}）", 2 / 6),
            ("S1d_guided_3pt", f"预测引导选 3 点（{group_name}）", 3 / 6),
        ):
            add(
                v4.evaluate(
                    arm,
                    label,
                    group_name,
                    cost,
                    buckets[arm],
                    truth_pairs,
                    truth_curves,
                    targets,
                )
            )

    EXP_DIR.mkdir(parents=True, exist_ok=True)
    report = {
        "experiment": "W5-G：medium 训练的 SI/TI -> RD 曲线模型在 slow preset 上的外推",
        "train_config": TRAIN_CONFIG,
        "eval_config": EVAL_CONFIG,
        "note": (
            "训练与评估使用不同编码器 preset，源与特征相同；因此本实验检验的是"
            "「特征到曲线的映射」能否跨 preset 迁移，而不是跨内容泛化（后者由 v4 的 LOSO 覆盖）。"
            "所有预测源的码率与质量真值均来自 slow 实测网格。"
        ),
        "train_source_count": len(sources),
        "eval_source_count": len(eval_sources),
        "eval_sources": eval_sources,
        "crf_points": v4.CRF_POINTS,
        "ridge_alpha": args.alpha,
        "schemes": summary,
        "guided_crf_choice": {sid: guided_choice[sid] for sid in eval_sources if sid in guided_choice},
    }
    (EXP_DIR / "w5g_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if target_rows:
        with (EXP_DIR / "w5g_scheme_targets.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(target_rows[0]))
            writer.writeheader()
            writer.writerows(target_rows)

    print("\n=== medium -> slow 外推代价表 ===")
    header = f"{'方案|特征组':<40}{'成本':>6}{'总loss中位%':>12}{'|dev|中位%':>11}{'P90%':>8}{'违约%':>8}{'缺口P90':>9}"
    print(header)
    for item in summary:
        name = f"{item['arm']}|{item['feature_group']}"
        print(
            f"{name:<40}{item['encode_cost_per_source']:>6.2f}"
            f"{item['rate_loss_total_median_pct'] if item['rate_loss_total_median_pct'] is not None else float('nan'):>12.2f}"
            f"{item['source_dev_abs_median_pct'] if item['source_dev_abs_median_pct'] is not None else float('nan'):>11.2f}"
            f"{item['source_dev_abs_p90_pct'] if item['source_dev_abs_p90_pct'] is not None else float('nan'):>8.2f}"
            f"{item['quality_violation_pct_median'] if item['quality_violation_pct_median'] is not None else float('nan'):>8.2f}"
            f"{item['quality_shortfall_p90'] if item['quality_shortfall_p90'] is not None else float('nan'):>9.3f}"
        )
    print(f"\n报告已写入 {EXP_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
