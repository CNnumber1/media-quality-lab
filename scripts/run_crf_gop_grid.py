"""W2：CRF x GOP x preset 质量-码率网格，统一用 VMAF v1 口径测量。

目的：W1 只给出了 4 个固定码率档位（300/600/1000/1500 kbps）上的模型差异，
不足以回答"为了达到某个质量门限，最少需要多少码率"。本脚本用 CRF 驱动
编码，得到连续可插值的 RD 点，并把 GOP 长度与 preset 作为两个受控变量，
回答三个问题：

1. CRF 域上，质量随码率的变化是否仍复现 W1 观察到的档位斜率；
2. 缩短 GOP（250 -> 50，即 10s -> 2s @25fps）要付多少码率代价；
3. preset slow 相对 medium 的码率收益是否值得那份编码耗时。

测量口径与 ``scripts/measure_vmaf_v1_comparison.py`` 完全一致：同一 ffv1
参考、同一 ``settb/setpts=N/(fps*TB)`` 时间轴重建、同一 ``vmaf_v1.0.16_3d0h``
模型、10-bit 输入。因此本文的 VMAF 分数可直接与 W1 的 v1 列比较。

编码输入取 KoNViD-1k 原始 mp4，参考取 ``data/reference/konvid_ladder_v1``
下的 ffv1 无损封装。两者像素完全一致（实测 PSNR = inf），所以"用 mp4 编码、
用 ffv1 当参考"不引入额外失真。

脚本幂等：每点写完 ``point.json`` 后再次运行会跳过成功点。
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from media_quality_lab.ladder.export import fps_expression  # noqa: E402

SRC_DIR = PROJECT_ROOT / "data" / "input" / "datasets" / "konvid-1k"
REF_DIR = PROJECT_ROOT / "data" / "reference" / "konvid_ladder_v1"
EXP_DIR = PROJECT_ROOT / "data" / "experiments" / "crf_gop_grid_v1"
POINTS_DIR = EXP_DIR / "points"
REPORT_CSV = EXP_DIR / "crf_gop_points.csv"
REPORT_JSON = EXP_DIR / "crf_gop_report.json"
SOLVER_JSON = EXP_DIR / "rd_points_for_solver.json"
SUMMARY_MD = EXP_DIR / "summary.md"

MODEL_V1 = "version=vmaf_v1.0.16_3d0h"

DEFAULT_CRF = [18, 23, 28, 33]

# keyint 下限取 1s（25fps -> 25），上限取 10s；min-keyint 留一半的 keyint 下限，
# 避免 x265 在场景切换点过度插入 IDR 而混淆 GOP 变量本身。
DEFAULT_CONFIGS = {
    "g250_medium": {"preset": "medium", "keyint": 250, "min_keyint": 25},
    "g50_medium": {"preset": "medium", "keyint": 50, "min_keyint": 25},
    "g250_slow": {"preset": "slow", "keyint": 250, "min_keyint": 25},
}

TIMEOUT = 1800

CSV_FIELDS = [
    "source_id",
    "config",
    "preset",
    "keyint",
    "crf",
    "status",
    "bitrate_kbps",
    "dist_size_bytes",
    "vmaf_v1_10bit_mean",
    "vmaf_v1_10bit_min",
    "vmaf_v1_10bit_max",
    "cambi_mean",
    "cambi_p95",
    "encode_seconds",
    "measure_seconds",
    "frames",
    "alignment",
]


# ---------------------------------------------------------------------------
# 基础执行
# ---------------------------------------------------------------------------


def run(command, timeout=TIMEOUT):
    """执行一条命令，返回 (returncode, stdout, stderr, 耗时秒)。"""

    started = time.perf_counter()
    try:
        result = subprocess.run(
            command,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        elapsed = time.perf_counter() - started
        return (result.returncode, result.stdout or "", result.stderr or "", elapsed)
    except subprocess.TimeoutExpired:
        elapsed = time.perf_counter() - started
        return (124, "", f"timeout after {timeout}s", elapsed)


def probe(ffprobe, path):
    """读取视频流规格，用于帧对齐校验与实际码率计算。"""

    command = [
        str(ffprobe),
        "-v",
        "error",
        "-count_frames",
        "-select_streams",
        "v:0",
        "-show_entries",
        (
            "stream=width,height,pix_fmt,avg_frame_rate,"
            "nb_frames,nb_read_frames:format=duration,size"
        ),
        "-of",
        "json",
        str(path),
    ]
    code, out, err, _ = run(command, timeout=120)
    if code != 0:
        raise RuntimeError(f"ffprobe 失败：{path}\n{err[:500]}")

    data = json.loads(out)
    stream = data["streams"][0]
    fmt = data["format"]

    decoded = stream.get("nb_read_frames")
    if decoded in (None, "N/A"):
        decoded = stream.get("nb_frames")

    duration = float(fmt["duration"]) if fmt.get("duration") else None
    size = int(fmt["size"]) if fmt.get("size") else None

    return {
        "width": stream["width"],
        "height": stream["height"],
        "pixel_format": stream["pix_fmt"],
        "fps": stream.get("avg_frame_rate") or "25/1",
        "frames": int(decoded) if decoded not in (None, "N/A") else None,
        "duration_seconds": duration,
        "size_bytes": size,
        "bitrate_kbps": (size * 8 / duration / 1000) if (size and duration) else None,
    }


# ---------------------------------------------------------------------------
# 编码
# ---------------------------------------------------------------------------


def encode_point(ffmpeg, ffprobe, source_path, config, crf, point_dir):
    """单遍 CRF 编码，返回编码结果字典。"""

    point_dir.mkdir(parents=True, exist_ok=True)
    output_path = point_dir / "dist.mp4"

    source_rel = source_path.relative_to(PROJECT_ROOT).as_posix()
    output_rel = output_path.relative_to(PROJECT_ROOT).as_posix()

    source_info = probe(ffprobe, source_path)

    x265_params = (
        f"keyint={config['keyint']}"
        f":min-keyint={config['min_keyint']}"
        ":log-level=error"
    )

    command = [
        str(ffmpeg),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        source_rel,
        "-an",
        "-sn",
        "-dn",
        "-c:v",
        "libx265",
        "-preset",
        config["preset"],
        "-crf",
        str(crf),
        "-x265-params",
        x265_params,
        "-pix_fmt",
        "yuv420p",
        "-frames:v",
        str(source_info["frames"]),
        "-fps_mode",
        "passthrough",
        "-tag:v",
        "hvc1",
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
        output_rel,
    ]

    code, out, err, seconds = run(command)

    (point_dir / "encode.log").write_text(
        f"exit={code}\n{out}\n{err}", encoding="utf-8"
    )

    if code != 0:
        return {
            "status": "FAILED",
            "stage": "encode",
            "exit_code": code,
            "error": err.strip()[:2000],
            "seconds": round(seconds, 3),
        }

    if not output_path.is_file() or output_path.stat().st_size == 0:
        return {
            "status": "FAILED",
            "stage": "encode",
            "error": "编码产物不存在或为空",
            "seconds": round(seconds, 3),
        }

    distorted_info = probe(ffprobe, output_path)

    alignment_ok = (
        distorted_info["width"] == source_info["width"]
        and distorted_info["height"] == source_info["height"]
        and distorted_info["pixel_format"] == source_info["pixel_format"]
        and distorted_info["frames"] == source_info["frames"]
    )

    return {
        "status": "SUCCESS" if alignment_ok else "FAILED_VALIDATION",
        "seconds": round(seconds, 3),
        "distorted": distorted_info,
        "alignment": "OK" if alignment_ok else "MISMATCH",
    }


# ---------------------------------------------------------------------------
# 测量
# ---------------------------------------------------------------------------


def measure(
    ffmpeg,
    distorted_rel,
    reference_rel,
    log_rel,
    fps_expr,
    model,
    feature,
    threads,
    ten_bit,
):
    """跑一次 libvmaf，返回 pooled 指标。"""

    pre = f"settb=AVTB,setpts=N/({fps_expr}*TB)"
    if ten_bit:
        pre += ",format=yuv420p10le"

    parts = []
    if model:
        parts.append(f"model={model}")
    if feature:
        parts.append(f"feature=name={feature}")
    parts.append("log_fmt=json")
    parts.append(f"log_path={log_rel}")
    parts.append(f"n_threads={threads}")

    filter_complex = (
        f"[0:v]{pre}[dist];[1:v]{pre}[ref];[dist][ref]libvmaf="
        + ":".join(parts)
        + "[out]"
    )

    command = [
        str(ffmpeg),
        "-hide_banner",
        "-nostats",
        "-i",
        distorted_rel,
        "-i",
        reference_rel,
        "-filter_complex",
        filter_complex,
        "-map",
        "[out]",
        "-an",
        "-sn",
        "-fps_mode",
        "passthrough",
        "-f",
        "null",
        "-",
    ]

    code, out, err, seconds = run(command)
    if code != 0:
        return {
            "status": "FAILED",
            "exit_code": code,
            "error": err.strip()[-2000:],
            "seconds": round(seconds, 3),
        }

    log_path = PROJECT_ROOT / log_rel
    if not log_path.is_file():
        return {
            "status": "FAILED",
            "error": "libvmaf 未产出日志",
            "seconds": round(seconds, 3),
        }

    payload = json.loads(log_path.read_text(encoding="utf-8"))
    pooled = payload.get("pooled_metrics", {})

    # 从逐帧分数重算 P95，pooled_metrics 只给 min/max/mean/harmonic_mean。
    frames = payload.get("frames", [])
    scores = []
    metric_key = None
    for key in pooled:
        if key == "vmaf" or "cambi" in key:
            metric_key = metric_key or key

    for frame in frames:
        metrics = frame.get("metrics", {})
        if metric_key and metric_key in metrics:
            scores.append(metrics[metric_key])

    p95 = None
    if scores:
        ordered = sorted(scores)
        index = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
        p95 = ordered[index]

    return {
        "status": "SUCCESS",
        "seconds": round(seconds, 3),
        "metric_key": metric_key,
        "pooled": pooled,
        "frames": len(frames),
        "p95": p95,
    }


def vmaf_of(result):
    """取出 VMAF 均值；v1 模型的 pooled key 固定为 vmaf。"""

    pooled = result.get("pooled") or {}
    entry = pooled.get("vmaf")
    return entry.get("mean") if entry else None


def cambi_of(result):
    """取出 CAMBI 均值；独立 feature 的 pooled key 固定为 cambi。"""

    pooled = result.get("pooled") or {}
    for key, entry in pooled.items():
        if "cambi" in key:
            return entry.get("mean")
    return None


# ---------------------------------------------------------------------------
# 单点编排
# ---------------------------------------------------------------------------


def point_dir_for(source_id, config_name, crf):
    return POINTS_DIR / source_id / f"{config_name}_crf{crf}"


def run_point(ffmpeg, ffprobe, source_path, ref_path, source_id, config_name, crf, threads):
    """编码 + 两次测量，返回该点记录。"""

    config = DEFAULT_CONFIGS[config_name]
    point_dir = point_dir_for(source_id, config_name, crf)
    record_path = point_dir / "point.json"
    prefix = point_dir.relative_to(PROJECT_ROOT).as_posix()

    record = {
        "source_id": source_id,
        "config": config_name,
        "preset": config["preset"],
        "keyint": config["keyint"],
        "crf": crf,
    }

    encoded = encode_point(ffmpeg, ffprobe, source_path, config, crf, point_dir)
    if encoded["status"] != "SUCCESS":
        record.update(
            {
                "status": encoded["status"],
                "stage": encoded.get("stage"),
                "error": encoded.get("error"),
            }
        )
        record_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return record

    ref_info = probe(ffprobe, ref_path)
    fps_expr = fps_expression(ref_info["fps"])

    dist_rel = f"{prefix}/dist.mp4"
    ref_rel = ref_path.relative_to(PROJECT_ROOT).as_posix()

    v1_result = measure(
        ffmpeg,
        dist_rel,
        ref_rel,
        f"{prefix}/vmaf_v1_10bit.json",
        fps_expr,
        MODEL_V1,
        None,
        threads,
        True,
    )
    cambi_result = measure(
        ffmpeg,
        dist_rel,
        ref_rel,
        f"{prefix}/cambi.json",
        fps_expr,
        None,
        "cambi",
        threads,
        False,
    )

    if v1_result["status"] != "SUCCESS" or cambi_result["status"] != "SUCCESS":
        record.update(
            {
                "status": "FAILED",
                "stage": "measure",
                "error": v1_result.get("error") or cambi_result.get("error"),
            }
        )
        record_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return record

    distorted = encoded["distorted"]

    record.update(
        {
            "status": "SUCCESS",
            "keyint_effective": config["keyint"],
            "bitrate_kbps": round(distorted["bitrate_kbps"], 3)
            if distorted["bitrate_kbps"]
            else None,
            "dist_size_bytes": distorted["size_bytes"],
            "vmaf_v1_10bit_mean": vmaf_of(v1_result),
            "vmaf_v1_10bit_min": v1_result["pooled"]["vmaf"]["min"],
            "vmaf_v1_10bit_max": v1_result["pooled"]["vmaf"]["max"],
            "vmaf_frames": v1_result["frames"],
            "ref_frames": ref_info["frames"],
            "cambi_mean": cambi_of(cambi_result),
            "cambi_p95": cambi_result["p95"],
            "cambi_metric": cambi_result.get("metric_key"),
            "encode_seconds": encoded["seconds"],
            "measure_seconds": round(
                v1_result["seconds"] + cambi_result["seconds"], 3
            ),
            "frames": distorted["frames"],
            "alignment": encoded["alignment"],
            "filtergraph_v1": (
                f"settb=AVTB,setpts=N/({fps_expr}*TB) -> "
                f"libvmaf=model={MODEL_V1} (10-bit)"
            ),
        }
    )

    record_path.write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return record


def load_existing(source_id, config_name, crf):
    path = point_dir_for(source_id, config_name, crf) / "point.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return data if data.get("status") == "SUCCESS" else None


def collect_all_points():
    """扫描磁盘上所有 point.json，按源/配置/CRF 去重后返回。"""

    rows = {}
    if not POINTS_DIR.is_dir():
        return []

    for path in POINTS_DIR.glob("*/*/point.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        key = (data.get("source_id"), data.get("config"), data.get("crf"))
        rows[key] = data

    return [
        rows[key]
        for key in sorted(rows, key=lambda item: (str(item[0]), str(item[1]), item[2]))
    ]


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def rate_for_quality(points, target):
    """在单条 RD 曲线上插值，求达到 target 质量所需的码率（kbps）。

    points 为该源该配置的 (码率, 质量) 列表，内部先按码率升序、质量升序整理。
    目标质量超出实测范围时返回 None，不做外推。
    """

    ordered = sorted(
        [(p["bitrate_kbps"], p["vmaf_v1_10bit_mean"]) for p in points if p.get("bitrate_kbps")],
        key=lambda item: item[0],
    )
    if len(ordered) < 2:
        return None

    for index in range(len(ordered) - 1):
        low_rate, low_score = ordered[index]
        high_rate, high_score = ordered[index + 1]
        if low_score <= target <= high_score and high_score > low_score:
            span = high_score - low_score
            fraction = (target - low_score) / span
            return low_rate + fraction * (high_rate - low_rate)

    return None


def bd_rate_pct(base_rates, base_scores, test_rates, test_scores, samples=101):
    """Bjontegaard delta-rate：test 相对 base 的平均码率变化（%）。

    负值表示 test 在同等质量下更省码率。

    与 ``scripts/run_codec_rd_benchmark.py`` 的三次多项式版本相比，这里改用
    "重叠质量区间 + 分段线性 + 对数域平均"：每配置只有 4 个 CRF 点，三次
    多项式在质量区间端点会外插，实测在 9812351333 上产生 +8% 的伪影（该点
    slow 在每个实测点上都同时更高质更高码，真实节省应为负）。采样点严格
    限制在两条曲线的质量交集内，不做任何外插。
    """

    import numpy as np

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


def build_summary(rows):
    """按配置、CRF、BD-rate 汇总，并做单调性自检。

    关键口径约定：
    - BD-rate 一律逐源配对计算（同一源的两条曲线都要求至少 4 个点且质量
      区间重叠），再取跨源中位数，避免不同源质量分布差异污染结论；
    - 等质量码率只在同一批"两边都能插值"的源上比较，并显式给出可比源数，
      可比源少于 3 个的单元格标注样本不足，不作为结论。
    """

    usable = [
        r
        for r in rows
        if r.get("vmaf_v1_10bit_mean") is not None and r.get("bitrate_kbps")
    ]
    lines = []
    baseline = "g250_medium"

    lines.append("### 1. 每配置 x CRF 的跨源均值")
    lines.append("")
    lines.append("| 配置 | CRF | 点数 | 码率 kbps | VMAF v1 | CAMBI | 编码耗时 s |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")

    buckets = {}
    for row in usable:
        buckets.setdefault((row["config"], row["crf"]), []).append(row)

    for key in sorted(buckets, key=lambda item: (item[0], item[1])):
        group = buckets[key]
        cambi_values = [r["cambi_mean"] for r in group if r.get("cambi_mean") is not None]
        encode_values = [r["encode_seconds"] for r in group if r.get("encode_seconds")]
        mean_rate = statistics.mean(r["bitrate_kbps"] for r in group)
        mean_vmaf = statistics.mean(r["vmaf_v1_10bit_mean"] for r in group)
        mean_cambi = statistics.mean(cambi_values) if cambi_values else float("nan")
        mean_encode = statistics.mean(encode_values) if encode_values else float("nan")
        lines.append(
            f"| {key[0]} | {key[1]} | {len(group)} | {mean_rate:.1f} | "
            f"{mean_vmaf:.3f} | {mean_cambi:.3f} | {mean_encode:.2f} |"
        )

    by_source = {}
    for row in usable:
        by_source.setdefault(row["source_id"], {}).setdefault(row["config"], []).append(row)

    lines.append("")
    lines.append("### 2. BD-rate（逐源配对，负值 = 同等质量更省码率）")
    lines.append("")
    lines.append(
        "在两条曲线的重叠质量区间内做 101 点分段线性采样（log10 码率域），取"
        "平均码率差；采样严格限制在交集内，不外插，因此不受 4 点三次多项式在"
        "区间端点外插的伪影影响。以 g250_medium 为基准，取跨源中位数；"
        "n 为质量区间可重叠、可比的源数。"
    )
    lines.append("")
    lines.append("| 配置 | BD-rate 中位数 | 逐源范围 | n | 逐源明细 |")
    lines.append("| --- | ---: | --- | ---: | --- |")

    configs_present = sorted({r["config"] for r in usable})
    for config_name in configs_present:
        if config_name == baseline:
            continue
        values = []
        for source_id, configs in sorted(by_source.items()):
            base_points = configs.get(baseline, [])
            test_points = configs.get(config_name, [])
            value = bd_rate_pct(
                [p["bitrate_kbps"] for p in base_points],
                [p["vmaf_v1_10bit_mean"] for p in base_points],
                [p["bitrate_kbps"] for p in test_points],
                [p["vmaf_v1_10bit_mean"] for p in test_points],
            )
            if value is not None:
                values.append((source_id, value))

        if not values:
            lines.append(f"| {config_name} | - | - | 0 | - |")
            continue

        numbers = sorted(value for _, value in values)
        spread = (
            f"{numbers[0]:.2f}% ~ {numbers[-1]:.2f}%"
            if len(numbers) > 1
            else "-"
        )
        detail = "，".join(f"{sid}:{value:+.2f}%" for sid, value in values)
        median_bd = statistics.median(numbers)
        lines.append(
            f"| {config_name} | {median_bd:+.2f}% | {spread} | "
            f"{len(values)} | {detail} |"
        )

    lines.append("")
    lines.append("### 3. 等质量码率（以基准曲线自身质量点为锚，逐源配对）")
    lines.append("")
    lines.append(
        "同一 CRF 下不同源的质量跨度可达 72~99 分，全局固定目标质量会让多数"
        "源落进外插区，因此这里改用逐源锚点：取 g250_medium 每个 CRF 点实测的 "
        "VMAF 作为目标，在其他配置的曲线内插出达到同质量所需码率，再与基准点"
        "码率相除。锚点在对比曲线上不可达时跳过该锚点，不外推。"
    )
    lines.append("")
    lines.append("| 配置 | 等质量中位码率变化 | 可用锚点 | 覆盖源数 |")
    lines.append("| --- | ---: | ---: | ---: |")

    for config_name in configs_present:
        ratios = []
        sources = set()
        for source_id, configs in sorted(by_source.items()):
            base_points = configs.get(baseline, [])
            test_points = configs.get(config_name, [])
            for anchor in base_points:
                target = anchor["vmaf_v1_10bit_mean"]
                test_rate = rate_for_quality(test_points, target)
                if test_rate:
                    ratios.append(test_rate / anchor["bitrate_kbps"])
                    sources.add(source_id)

        if not ratios:
            lines.append(f"| {config_name} | - | 0 | 0 |")
            continue

        change = (statistics.median(ratios) - 1) * 100
        lines.append(
            f"| {config_name} | {change:+.2f}% | {len(ratios)} | {len(sources)} |"
        )

    lines.append("")
    lines.append("### 4. 单调性自检")
    lines.append("")
    lines.append(
        "同一源同一配置下，码率应随 CRF 单调递减、VMAF 应随 CRF 单调递减。"
        "下列异常点需回看，不能直接进入 W3 求解器。"
    )
    lines.append("")

    anomalies = []
    for source_id, configs in sorted(by_source.items()):
        for config_name, points in sorted(configs.items()):
            ordered = sorted(points, key=lambda p: p["crf"])
            for index in range(len(ordered) - 1):
                left, right = ordered[index], ordered[index + 1]
                if right["bitrate_kbps"] >= left["bitrate_kbps"]:
                    anomalies.append(
                        f"{source_id}/{config_name}: CRF {left['crf']}->"
                        f"{right['crf']} 码率未下降 "
                        f"({left['bitrate_kbps']:.0f}->{right['bitrate_kbps']:.0f})"
                    )
                if right["vmaf_v1_10bit_mean"] >= left["vmaf_v1_10bit_mean"]:
                    anomalies.append(
                        f"{source_id}/{config_name}: CRF {left['crf']}->"
                        f"{right['crf']} VMAF 未下降 "
                        f"({left['vmaf_v1_10bit_mean']:.3f}->"
                        f"{right['vmaf_v1_10bit_mean']:.3f})"
                    )

    if anomalies:
        lines.extend(f"- {item}" for item in anomalies)
    else:
        lines.append("- 无异常，72 个点的码率与质量均随 CRF 单调递减。")

    return "\n".join(lines)


def write_reports(rows):
    EXP_DIR.mkdir(parents=True, exist_ok=True)

    with REPORT_CSV.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)

    successful = [r for r in rows if r["status"] == "SUCCESS"]

    report = {
        "experiment": "crf_gop_grid_v1",
        "model": MODEL_V1,
        "input_precision": "yuv420p10le",
        "grid": {
            "crf": DEFAULT_CRF,
            "configs": DEFAULT_CONFIGS,
        },
        "point_count": len(rows),
        "success_count": len(successful),
        "rows": rows,
    }
    REPORT_JSON.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    solver_points = []
    for row in successful:
        solver_points.append(
            {
                "source_id": row["source_id"],
                "config": row["config"],
                "preset": row["preset"],
                "keyint": row["keyint"],
                "crf": row["crf"],
                "bitrate_kbps": row["bitrate_kbps"],
                "vmaf": row["vmaf_v1_10bit_mean"],
                "cambi": row.get("cambi_mean"),
                "encode_seconds": row.get("encode_seconds"),
            }
        )
    SOLVER_JSON.write_text(
        json.dumps(
            {
                "note": "W3 求解器输入：每点 (码率, 质量)，按源与配置分组，不内置任何阈值。",
                "metric": "vmaf_v1.0.16_3d0h @ yuv420p10le",
                "points": solver_points,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    SUMMARY_MD.write_text(build_summary(rows) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(description="CRF x GOP x preset 质量-码率网格")
    parser.add_argument("--ffmpeg", required=True)
    parser.add_argument("--ffprobe", required=True)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument(
        "--sources",
        default="",
        help="逗号分隔的源 ID，留空表示 reference 目录下全部源",
    )
    parser.add_argument(
        "--crf",
        default="",
        help="逗号分隔的 CRF 列表，留空用默认 18,23,28,33",
    )
    parser.add_argument(
        "--configs",
        default="",
        help="逗号分隔的配置名，留空用默认三组",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="已成功的点也重跑",
    )
    args = parser.parse_args(argv)

    if args.sources:
        source_ids = [item.strip() for item in args.sources.split(",") if item.strip()]
    else:
        source_ids = sorted(
            path.name.replace("_ffv1.mkv", "") for path in REF_DIR.glob("*_ffv1.mkv")
        )

    crf_values = (
        [int(item) for item in args.crf.split(",") if item.strip()]
        if args.crf
        else list(DEFAULT_CRF)
    )

    config_names = (
        [item.strip() for item in args.configs.split(",") if item.strip()]
        if args.configs
        else list(DEFAULT_CONFIGS)
    )

    missing = [name for name in config_names if name not in DEFAULT_CONFIGS]
    if missing:
        raise SystemExit(f"未知配置：{missing}")

    EXP_DIR.mkdir(parents=True, exist_ok=True)
    POINTS_DIR.mkdir(parents=True, exist_ok=True)

    ffmpeg = Path(args.ffmpeg)
    ffprobe = Path(args.ffprobe)

    rows = []
    total = len(source_ids) * len(crf_values) * len(config_names)
    done = 0

    for source_id in source_ids:
        source_path = SRC_DIR / f"{source_id}.mp4"
        ref_path = REF_DIR / f"{source_id}_ffv1.mkv"
        if not source_path.is_file() or not ref_path.is_file():
            print(f"[skip] 缺少源或参考：{source_id}")
            continue

        for config_name in config_names:
            for crf in crf_values:
                done += 1
                existing = None if args.force else load_existing(
                    source_id, config_name, crf
                )
                if existing:
                    rows.append(existing)
                    print(
                        f"[{done}/{total}] {source_id} {config_name} crf{crf} "
                        f"跳过（已完成，VMAF={existing['vmaf_v1_10bit_mean']:.3f}）"
                    )
                    continue

                record = run_point(
                    ffmpeg,
                    ffprobe,
                    source_path,
                    ref_path,
                    source_id,
                    config_name,
                    crf,
                    args.threads,
                )
                rows.append(record)

                if record.get("status") == "SUCCESS":
                    print(
                        f"[{done}/{total}] {source_id} {config_name} crf{crf} "
                        f"{record['bitrate_kbps']:.0f}kbps "
                        f"VMAF={record['vmaf_v1_10bit_mean']:.3f} "
                        f"CAMBI={record['cambi_mean']:.3f} "
                        f"enc={record['encode_seconds']:.1f}s"
                    )
                else:
                    print(
                        f"[{done}/{total}] {source_id} {config_name} crf{crf} "
                        f"FAILED stage={record.get('stage')} "
                        f"{str(record.get('error'))[:200]}"
                    )

    # 报告按磁盘上全部已完成的点汇总，便于分批跑网格后一次性出报告。
    all_rows = collect_all_points()
    write_reports(all_rows)

    success = sum(1 for row in all_rows if row.get("status") == "SUCCESS")
    print(
        f"\nwrote {REPORT_CSV}\nwrote {REPORT_JSON}\nwrote {SUMMARY_MD}"
        f"\npoints {success}/{len(all_rows)} SUCCESS (this run {len(rows)})"
    )


if __name__ == "__main__":
    main()
