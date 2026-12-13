"""W5：SI/TI 预测 RD 曲线，量化「少扫 CRF 点」在 Ladder 总码率与质量上的代价。

背景：W3 的结论是「求解器不是瓶颈，曲线获取成本才是瓶颈」——每源 6 个 CRF 点
实测约 24.9s（编码 4.16s/点 + 测量，x265 medium，VMAF v1）。W5 直接测这个问题：
少扫点、甚至不扫点，Ladder 决策会付出多少代价。

评估口径（与 W3 E1 对齐）
------------------------
* 真值：每源 6 个实测 CRF 点（18/23/28/33/36/40）。
* 代理曲线用更廉价方式获得，然后回答同一个问题：目标质量 t 下，
  每源取最便宜的达标码率，全部源加总需要多少码率。
* 目标质量沿用 W3 ``ladder_opt_report.json`` 的 14 个 target_quality；
  本脚本只做测量，不设阈值判定。

四个指标必须一起读
------------------
1. ``rate_loss_total_median_pct``：总码率偏差。**负数不代表更优**，源间误差会互相抵消。
2. ``source_dev_abs_median_pct`` / ``_p90``：单源绝对值偏差，不会被抵消的口径。
3. ``default_rate_pct``：代理曲线达不到目标的源占比（业务上只能回退全扫描）。
4. ``quality_shortfall``：按代理曲线选的码率，回真值曲线查实际质量，低于目标的缺口。

交叉验证：留一源（LOSO），每个源都在「没见过它」的模型下被预测一次。
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import statistics
import sys
from pathlib import Path

import numpy as np
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from media_quality_lab.ladder.solver import QualityPoint, SourceCurve  # noqa: E402

GRID_CSV = PROJECT_ROOT / "data" / "experiments" / "crf_gop_grid_v1" / "crf_gop_points.csv"
FEATURE_CSV = PROJECT_ROOT / "data" / "experiments" / "content_features_v1" / "content_features.csv"
LADDER_REPORT = PROJECT_ROOT / "data" / "experiments" / "ladder_opt_v1" / "ladder_opt_report.json"
GRID_REPORT = PROJECT_ROOT / "data" / "experiments" / "crf_gop_grid_v1" / "crf_gop_report.json"
EXP_DIR = PROJECT_ROOT / "data" / "experiments" / "w5_crf_prediction_v1"

CONFIG = "g250_medium"
CRF_POINTS = [18, 23, 28, 33, 36, 40]

FEATURE_GROUPS = {
    "G0_min": ["si_max", "ti_max", "log_source_bitrate"],
    "G1_content": [
        "si_max", "si_mean", "si_std",
        "ti_max", "ti_mean", "ti_std",
        "motion_ratio", "edge_density", "spatial_entropy", "luma_mean", "luma_std",
    ],
    "G2_content_meta": [
        "si_max", "si_mean", "si_std",
        "ti_max", "ti_mean", "ti_std",
        "motion_ratio", "edge_density", "spatial_entropy", "luma_mean", "luma_std",
        "log_source_bitrate", "fps",
    ],
}


def quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 4)
    pos = (len(ordered) - 1) * q
    low = int(math.floor(pos))
    high = min(low + 1, len(ordered) - 1)
    frac = pos - low
    return round(ordered[low] * (1 - frac) + ordered[high] * frac, 4)


def load_grid() -> dict[str, dict[int, tuple[float, float]]]:
    per_source: dict[str, dict[int, tuple[float, float]]] = {}
    with GRID_CSV.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row.get("config") != CONFIG or row.get("status") != "SUCCESS":
                continue
            crf = int(row["crf"])
            if crf not in CRF_POINTS:
                continue
            per_source.setdefault(row["source_id"], {})[crf] = (
                float(row["bitrate_kbps"]),
                float(row["vmaf_v1_10bit_mean"]),
            )
    return {sid: pts for sid, pts in per_source.items() if len(pts) == len(CRF_POINTS)}


def load_features(csv_path: Path | None = None) -> dict[str, dict[str, float]]:
    features: dict[str, dict[str, float]] = {}
    with (csv_path or FEATURE_CSV).open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            record: dict[str, float] = {}
            for key, value in row.items():
                if key == "source_id":
                    continue
                try:
                    record[key] = float(value)
                except (TypeError, ValueError):
                    record[key] = float("nan")
            bitrate = record.get("source_bitrate_kbps", 0.0)
            record["log_source_bitrate"] = math.log(bitrate) if bitrate > 0 else float("nan")
            features[row["source_id"]] = record
    return features


def load_targets() -> list[float]:
    data = json.loads(LADDER_REPORT.read_text(encoding="utf-8"))
    return [float(item["target_quality"]) for item in data["e1_quality_sweep"]]


def as_curve(source_id: str, pairs: list[tuple[float, float]]) -> SourceCurve:
    return SourceCurve(
        source_id=source_id,
        points=tuple(
            QualityPoint(rate_kbps=max(rate, 1e-6), quality=quality, label="proxy")
            for rate, quality in pairs
        ),
    )


def quality_at_rate(pairs: list[tuple[float, float]], rate: float) -> float:
    """在真值曲线上按码率反查质量（线性插值，端点截断）。"""
    ordered = sorted(pairs, key=lambda item: item[0])
    rates = [item[0] for item in ordered]
    quals = [item[1] for item in ordered]
    if rate <= rates[0]:
        return quals[0]
    if rate >= rates[-1]:
        return quals[-1]
    return float(np.interp(rate, rates, quals))


def enforce_monotone(vm: list[float], lb: list[float]) -> list[float]:
    """把逐点独立回归的曲线修正成物理上可能的形状。

    模型对每个 CRF 点独立回归，没有机制保证「CRF 越大码率越低、质量越低」。
    这里按 CRF 升序对 log 码率与 VMAF 同时做单调递减投影，宁可牺牲拟合，
    也不把非物理曲线喂给求解器。
    """
    out_lb = list(lb)
    out_vm = list(vm)
    for i in range(1, len(out_lb)):
        out_lb[i] = min(out_lb[i], out_lb[i - 1])
        out_vm[i] = min(out_vm[i], out_vm[i - 1])
    for i in range(len(out_lb) - 1):
        if out_lb[i + 1] <= out_lb[i]:
            out_vm[i + 1] = min(out_vm[i + 1], out_vm[i])
        else:
            out_vm[i + 1] = max(out_vm[i + 1], out_vm[i])
    return [min(max(v, 0.0), 100.0) for v in out_vm]


def fit_predict(x: np.ndarray, y: np.ndarray, index: int, alpha: float) -> tuple[list[float], list[float]]:
    """留一源训练，返回该源 6 个 CRF 点的 (log 码率, VMAF) 预测。"""
    train_idx = [j for j in range(x.shape[0]) if j != index]
    x_train, y_train = x[train_idx], y[train_idx]
    y_mean = y_train.mean(axis=0)
    y_scale = y_train.std(axis=0)
    y_scale[y_scale == 0] = 1.0
    model = make_pipeline(StandardScaler(), Ridge(alpha=alpha))
    model.fit(x_train, (y_train - y_mean) / y_scale)
    raw = model.predict(x[index].reshape(1, -1))[0] * y_scale + y_mean
    n = len(CRF_POINTS)
    log_bitrates = [float(v) for v in raw[:n]]
    vmaf = enforce_monotone([float(v) for v in raw[n:]], log_bitrates)
    return log_bitrates, vmaf


def apply_calibration(
    log_bitrates: list[float],
    vmaf: list[float],
    measured: dict[int, tuple[float, float]],
    calib_crfs: list[int],
) -> tuple[list[float], list[float]]:
    """用 k 个实测点校正预测曲线的源级系统偏移。

    偏移在 log 码率域按 CRF 插值、端点取最近端值：小偏移近似等价于
    「整条码率轴按同一倍率缩放」，这正是内容难度差异的主要表现形式。
    """
    delta_b = [(crf, math.log(measured[crf][0]) - log_bitrates[CRF_POINTS.index(crf)]) for crf in calib_crfs]
    delta_v = [(crf, measured[crf][1] - vmaf[CRF_POINTS.index(crf)]) for crf in calib_crfs]

    def _interp(pairs: list[tuple[int, float]], crf: int) -> float:
        if len(pairs) == 1:
            return pairs[0][1]
        xs = np.array([item[0] for item in pairs], dtype=float)
        ys = np.array([item[1] for item in pairs], dtype=float)
        return float(np.interp(crf, xs, ys))

    out_b = [value + _interp(delta_b, crf) for value, crf in zip(log_bitrates, CRF_POINTS, strict=False)]
    out_v = [
        min(max(value + _interp(delta_v, crf), 0.0), 100.0)
        for value, crf in zip(vmaf, CRF_POINTS, strict=False)
    ]
    return out_b, out_v


def pick_crfs_by_prediction(
    log_bitrates: list[float], vmaf: list[float], targets: list[float], k: int = 3
) -> list[int]:
    """用预测曲线挑 k 个最值得实测的 CRF。

    准则：这 k 个点插值出来的曲线，在目标质量区间内的码率误差最小，
    等价于「把有限的扫描预算花在预测认为最不确定的区段」。
    """
    pred_curve = as_curve("probe", list(zip([math.exp(b) for b in log_bitrates], vmaf, strict=False)))
    best: tuple[float, tuple[int, ...]] | None = None
    for combo in itertools.combinations(range(len(CRF_POINTS)), k):
        probe = as_curve("probe", [(math.exp(log_bitrates[i]), vmaf[i]) for i in combo])
        error = 0.0
        counted = 0
        for target in targets:
            ref = pred_curve.min_rate_for_quality(target)
            if ref is None:
                continue
            got = probe.min_rate_for_quality(target)
            counted += 1
            error += abs(math.log(got.rate_kbps / ref.rate_kbps)) if got else 1.0
        if counted == 0:
            continue
        score = error / counted
        if best is None or score < best[0]:
            best = (score, combo)
    combo = best[1] if best else (0, 2, 5)
    return [CRF_POINTS[i] for i in combo]


def evaluate(
    arm: str,
    label: str,
    group: str,
    cost: float,
    curves: dict[str, SourceCurve],
    truth_pairs: dict[str, list[tuple[float, float]]],
    truth_curves: dict[str, SourceCurve],
    targets: list[float],
    require_coverage: bool = False,
) -> dict:
    """``require_coverage=True`` 时只统计真值网格严格覆盖目标质量的源。

    默认 False，保持 W5 原口径不变（目标落在网格下方时按端点截断）。
    跨编码器/跨 preset 外推时，不同网格覆盖的质量区间不同，截断源会让
    「总码率偏差」变成网格几何的产物，因此 W6 用 True 复核。
    """
    per_target = []
    total_losses: list[float] = []
    devs_all: list[float] = []
    shortfalls_all: list[float] = []

    for target in targets:
        proxy_total = 0.0
        truth_total = 0.0
        compared = 0
        proxy_miss = 0
        extrapolated = 0
        devs: list[float] = []
        shortfalls: list[float] = []
        for sid, curve in curves.items():
            if require_coverage:
                truth_quality = [point[1] for point in truth_pairs[sid]]
                if not (min(truth_quality) <= target <= max(truth_quality)):
                    continue
            truth_hit = truth_curves[sid].min_rate_for_quality(target)
            if truth_hit is None:
                continue
            proxy_hit = curve.min_rate_for_quality(target)
            if proxy_hit is None:
                proxy_miss += 1
                continue
            compared += 1
            proxy_total += proxy_hit.rate_kbps
            truth_total += truth_hit.rate_kbps
            devs.append((proxy_hit.rate_kbps - truth_hit.rate_kbps) / truth_hit.rate_kbps * 100.0)
            actual = quality_at_rate(truth_pairs[sid], proxy_hit.rate_kbps)
            extrapolated += int(proxy_hit.rate_kbps > max(p[0] for p in truth_pairs[sid]))
            shortfalls.append(target - actual)
        if compared == 0:
            continue
        loss = (proxy_total - truth_total) / truth_total * 100.0
        total_losses.append(loss)
        devs_all.extend(devs)
        shortfalls_all.extend(shortfalls)
        per_target.append(
            {
                "arm": arm,
                "feature_group": group,
                "target_quality": target,
                "sources_compared": compared,
                "proxy_miss_sources": proxy_miss,
                "truth_total_kbps": round(truth_total, 3),
                "proxy_total_kbps": round(proxy_total, 3),
                "rate_loss_pct": round(loss, 4),
                "source_dev_abs_median_pct": quantile([abs(d) for d in devs], 0.5),
                "source_dev_abs_p90_pct": quantile([abs(d) for d in devs], 0.9),
                "quality_shortfall_p50": quantile(shortfalls, 0.5),
                "quality_shortfall_p90": quantile(shortfalls, 0.9),
                "quality_violation_pct": round(sum(1 for s in shortfalls if s > 0) / len(shortfalls) * 100.0, 3),
                "extrapolated_points": extrapolated,
            }
        )

    abs_devs = [abs(d) for d in devs_all]
    return {
        "arm": arm,
        "label": label,
        "feature_group": group,
        "encode_cost_per_source": round(cost, 4),
        "targets_evaluated": len(per_target),
        "rate_loss_total_median_pct": round(statistics.median(total_losses), 4) if total_losses else None,
        "rate_loss_total_mean_pct": round(statistics.fmean(total_losses), 4) if total_losses else None,
        "rate_loss_total_worst_pct": round(max(total_losses), 4) if total_losses else None,
        "source_dev_median_pct": quantile(devs_all, 0.5),
        "source_dev_abs_median_pct": quantile(abs_devs, 0.5),
        "source_dev_abs_p90_pct": quantile(abs_devs, 0.9),
        "source_dev_worst_pct": round(max(devs_all), 4) if devs_all else None,
        "source_dev_best_pct": round(min(devs_all), 4) if devs_all else None,
        "default_rate_pct_median": round(
            statistics.median(
                item["proxy_miss_sources"] / max(item["proxy_miss_sources"] + item["sources_compared"], 1) * 100.0
                for item in per_target
            ), 3
        ) if per_target else None,
        "quality_violation_pct_median": round(
            statistics.median(item["quality_violation_pct"] for item in per_target), 3
        ) if per_target else None,
        "quality_shortfall_p50": quantile(shortfalls_all, 0.5),
        "quality_shortfall_p90": quantile(shortfalls_all, 0.9),
        "quality_shortfall_max": round(max(shortfalls_all), 4) if shortfalls_all else None,
        "extrapolated_points_total": sum(item["extrapolated_points"] for item in per_target),
        "per_target": per_target,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="W5：SI/TI 预测 RD 曲线并量化码率与质量代价")
    parser.add_argument("--alpha", type=float, default=1.0, help="Ridge 正则强度（标准化后）")
    parser.add_argument("--alphas", default="0.1,0.3,1.0,3.0,10.0", help="敏感性分析 alpha 网格")
    args = parser.parse_args(argv)

    grid = load_grid()
    features = load_features()
    targets = load_targets()
    sources = sorted(set(grid) & set(features))
    print(f"可用源 {len(sources)}；目标质量（W3 E1 原网格）：{targets}")

    y = np.array(
        [[math.log(grid[sid][crf][0]) for crf in CRF_POINTS] + [grid[sid][crf][1] for crf in CRF_POINTS]
         for sid in sources],
        dtype=float,
    )
    truth_pairs = {sid: [grid[sid][crf] for crf in CRF_POINTS] for sid in sources}
    truth_curves = {sid: as_curve(sid, truth_pairs[sid]) for sid in sources}

    summary: list[dict] = []
    target_rows: list[dict] = []

    def add(arm: dict) -> None:
        summary.append(arm)
        target_rows.extend(arm.pop("per_target"))

    # ---------- S1：固定少扫点 + 插值 ----------
    for scheme, used, label in (
        ("S1a_fixed_2pt", [18, 40], "固定只扫 CRF18/40（2/6）"),
        ("S1b_fixed_3pt", [18, 28, 40], "固定只扫 CRF18/28/40（3/6）"),
        ("S1c_fixed_3pt_mid", [23, 33, 36], "固定只扫中段 CRF23/33/36（3/6）"),
    ):
        curves = {sid: as_curve(sid, [grid[sid][crf] for crf in used]) for sid in sources}
        add(evaluate(scheme, label, "-", len(used) / len(CRF_POINTS), curves, truth_pairs, truth_curves, targets))

    # ---------- S2/S3/S4/S1d：留一源预测 ----------
    guided_choice: dict[str, list[int]] = {}
    for group_name, columns in FEATURE_GROUPS.items():
        x = np.array([[features[sid][col] for col in columns] for sid in sources], dtype=float)
        if not np.isfinite(x).all():
            col_medians = np.nanmedian(x, axis=0)
            bad = np.where(~np.isfinite(x))
            print(f"[warn] {group_name} 缺失 {len(bad[0])} 个值，按列中位数补齐")
            for r, c in zip(*bad, strict=False):
                x[r, c] = col_medians[c]

        buckets: dict[str, dict[str, SourceCurve]] = {
            "S2_ridge_0pt": {},
            "S3_ridge_1pt": {},
            "S4_ridge_2pt": {},
            "S1d_guided_3pt": {},
        }
        for index, sid in enumerate(sources):
            log_b, vmaf = fit_predict(x, y, index, args.alpha)
            buckets["S2_ridge_0pt"][sid] = as_curve(
                sid, [(math.exp(b), q) for b, q in zip(log_b, vmaf, strict=False)]
            )
            for arm, calib in (("S3_ridge_1pt", [28]), ("S4_ridge_2pt", [23, 33])):
                cal_b, cal_v = apply_calibration(log_b, vmaf, grid[sid], list(calib))
                buckets[arm][sid] = as_curve(
                    sid, [(math.exp(b), q) for b, q in zip(cal_b, cal_v, strict=False)]
                )
            chosen = pick_crfs_by_prediction(log_b, vmaf, targets, k=3)
            guided_choice[sid] = chosen
            buckets["S1d_guided_3pt"][sid] = as_curve(sid, [grid[sid][crf] for crf in chosen])

        add(evaluate("S2_ridge_0pt", f"零扫描 Ridge 预测（{group_name}）", group_name, 0.0,
                     buckets["S2_ridge_0pt"], truth_pairs, truth_curves, targets))
        add(evaluate("S3_ridge_1pt", f"预测 + CRF28 单点校准（{group_name}）", group_name, 1 / 6,
                     buckets["S3_ridge_1pt"], truth_pairs, truth_curves, targets))
        add(evaluate("S4_ridge_2pt", f"预测 + CRF23/33 双点校准（{group_name}）", group_name, 2 / 6,
                     buckets["S4_ridge_2pt"], truth_pairs, truth_curves, targets))
        add(evaluate("S1d_guided_3pt", f"预测引导选 3 点（{group_name}）", group_name, 3 / 6,
                     buckets["S1d_guided_3pt"], truth_pairs, truth_curves, targets))

    # ---------- S5：零扫描但不用特征（训练集平均曲线），证明特征本身的价值 ----------
    mean_curves: dict[str, SourceCurve] = {}
    for index, sid in enumerate(sources):
        train_idx = [j for j in range(len(sources)) if j != index]
        y_mean = y[train_idx].mean(axis=0)
        mean_curves[sid] = as_curve(
            sid,
            list(zip([math.exp(b) for b in y_mean[: len(CRF_POINTS)]], y_mean[len(CRF_POINTS):], strict=False)),
        )
    add(evaluate("S5_mean_curve", "零扫描、不用特征：训练集平均曲线（对照）", "-", 0.0,
                 mean_curves, truth_pairs, truth_curves, targets))

    # ---------- alpha 敏感性 ----------
    sensitivity = []
    for group_name, columns in FEATURE_GROUPS.items():
        x = np.array([[features[sid][col] for col in columns] for sid in sources], dtype=float)
        for alpha in [float(v) for v in args.alphas.split(",") if v.strip()]:
            curves = {}
            for index, sid in enumerate(sources):
                log_b, vmaf = fit_predict(x, y, index, alpha)
                curves[sid] = as_curve(sid, [(math.exp(b), q) for b, q in zip(log_b, vmaf, strict=False)])
            arm = evaluate(f"alpha_{alpha:g}", "", group_name, 0.0, curves, truth_pairs, truth_curves, targets)
            sensitivity.append(
                {
                    "feature_group": group_name,
                    "alpha": alpha,
                    "rate_loss_total_median_pct": arm["rate_loss_total_median_pct"],
                    "source_dev_abs_median_pct": arm["source_dev_abs_median_pct"],
                    "source_dev_abs_p90_pct": arm["source_dev_abs_p90_pct"],
                    "quality_violation_pct_median": arm["quality_violation_pct_median"],
                    "quality_shortfall_p90": arm["quality_shortfall_p90"],
                }
            )

    # ---------- 实测成本 ----------
    cost_per_point = None
    try:
        rows = json.loads(GRID_REPORT.read_text(encoding="utf-8"))["rows"]
        medium = [r for r in rows if r.get("config") == CONFIG and r.get("status") == "SUCCESS"]
        total = sum(float(r.get("encode_seconds", 0)) + float(r.get("measure_seconds", 0)) for r in medium)
        cost_per_point = round(total / len(medium), 3) if medium else None
    except Exception as exc:  # pragma: no cover - 报告缺失时不影响主结论
        print(f"[warn] 成本统计失败：{exc}")
    cost_per_source = round(cost_per_point * len(CRF_POINTS), 3) if cost_per_point else None

    EXP_DIR.mkdir(parents=True, exist_ok=True)
    report = {
        "experiment": "W5 SI/TI -> RD curve prediction (leave-one-source-out)",
        "metric": "vmaf_v1.0.16_3d0h @ yuv420p10le, x265 medium, keyint 250",
        "note": (
            "代理曲线与全扫描曲线回答同一个问题：目标质量 t 下每源取最便宜达标码率之和。"
            "rate_loss_total_median_pct 为总和口径，源间误差会互相抵消，必须与 source_dev_abs_* 一起读。"
            "quality_violation_pct 与 quality_shortfall 是把「省下的码率」换算回质量代价。"
            "本实验只测量，不设阈值判定。"
        ),
        "source_count": len(sources),
        "sources": sources,
        "crf_points": CRF_POINTS,
        "feature_groups": FEATURE_GROUPS,
        "ridge_alpha": args.alpha,
        "seconds_per_point": cost_per_point,
        "seconds_per_source_6pts": cost_per_source,
        "schemes": summary,
        "alpha_sensitivity": sensitivity,
    }
    (EXP_DIR / "w5_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    with (EXP_DIR / "w5_scheme_targets.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(target_rows[0]))
        writer.writeheader()
        writer.writerows(target_rows)
    with (EXP_DIR / "w5_guided_crf_choice.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["source_id", "crf_1", "crf_2", "crf_3"])
        for sid in sources:
            writer.writerow([sid] + guided_choice.get(sid, []))

    print(f"\n每点 {cost_per_point}s，每源 6 点 {cost_per_source}s")
    print("\n=== 代价总表（loss<0 需配合违约率读）===")
    print(f"{'方案|特征组':<38}{'成本':>6}{'总loss中位%':>12}{'|dev|中位%':>11}{'P90%':>8}{'违约%':>8}{'缺口P90':>9}")
    for item in summary:
        print(
            f"{item['arm'] + '|' + item['feature_group']:<38}"
            f"{item['encode_cost_per_source']:>6.2f}"
            f"{item['rate_loss_total_median_pct']:>12.2f}"
            f"{item['source_dev_abs_median_pct']:>11.2f}"
            f"{item['source_dev_abs_p90_pct']:>8.2f}"
            f"{item['quality_violation_pct_median']:>8.1f}"
            f"{item['quality_shortfall_p90']:>9.2f}"
        )
    print("\n=== alpha 敏感性 ===")
    for item in sensitivity:
        print(
            f"{item['feature_group']:<18} alpha={item['alpha']:<5} 总loss {item['rate_loss_total_median_pct']:>7.2f}%  "
            f"|dev| {item['source_dev_abs_median_pct']:>6.2f}%  P90 {item['source_dev_abs_p90_pct']:>6.2f}%  "
            f"违约 {item['quality_violation_pct_median']:>6.1f}%"
        )
    print(f"\n写出 {EXP_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
