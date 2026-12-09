"""H.264 / H.265 编码速率-失真（RD）基准实验。

目的：回答"同一批素材上，HEVC 相对 AVC 到底省多少码率"，并给出
可复现、可证伪的数值，而不是"感觉 HEVC 更好"。

与 ``scripts/generate_hevc_ladder.py`` + ``scripts/run_quality_ladder.py``
的区别：

- 前者针对**单一无损母版**做四档码率梯度，只能回答"质量随码率如何变化"；
- 本脚本针对**多条真实短视频**做 x264 / x265 平行梯度，除质量随码率
  的变化之外，还能回答"同等质量下谁更省码率"，并输出 BD-rate。

参考口径：konvid-1k 提供的源文件本身即参考（其本身是已压缩件，不是
无损母版）。这一取舍写在 ``docs/codec-rd-benchmark.md`` 的局限章节，
不隐藏。

执行模型：脚本是幂等的、可分段续跑的。每完成一个数据点就落盘
``point.json``，再次运行会跳过已成功且校验通过的点，因此可以按
``--time-budget`` 分多次跑完，不会重复编码。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from media_quality_lab.core.toolchain import load_toolchain

DATASET_DIR = PROJECT_ROOT / "data" / "input" / "datasets" / "konvid-1k"

EXPERIMENT_DIR = PROJECT_ROOT / "data" / "experiments" / "codec_rd_v1"

MANIFEST_PATH = EXPERIMENT_DIR / "manifest.json"

POINTS_DIR = EXPERIMENT_DIR / "points"

PASS_LOG_DIR = EXPERIMENT_DIR / "passlogs"

REPORT_CSV = EXPERIMENT_DIR / "codec_rd_points.csv"

REPORT_JSON = EXPERIMENT_DIR / "codec_rd_report.json"

BDRATE_JSON = EXPERIMENT_DIR / "bdrate.json"

CHART_DIR = EXPERIMENT_DIR / "charts"

DEFAULT_COUNT = 6

DEFAULT_BITRATES_KBPS = [1500, 1000, 600, 300]

DEFAULT_PRESET = "medium"

VMAF_MODEL = "version=vmaf_v0.6.1"

METRIC_NAMES = ("vmaf", "psnr", "ssim")

TIMEOUT = 1800


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def run_command(command, label, cwd=PROJECT_ROOT, timeout=TIMEOUT):
    """执行一条命令，返回 (returncode, stdout, stderr, 耗时秒)。"""

    started = time.perf_counter()

    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        elapsed = time.perf_counter() - started

        return (
            result.returncode,
            result.stdout or "",
            result.stderr or "",
            elapsed,
        )

    except subprocess.TimeoutExpired:
        elapsed = time.perf_counter() - started

        return (124, "", f"{label} 超时（{timeout}s）", elapsed)


def probe_video(ffprobe, path):
    """读取视频流的确定性规格，用于对齐校验。"""

    command = [
        str(ffprobe),
        "-v", "error",
        "-count_frames",
        "-select_streams", "v:0",
        "-show_entries",
        (
            "stream=codec_name,width,height,pix_fmt,"
            "avg_frame_rate,r_frame_rate,nb_read_frames,bit_rate"
        ),
        "-show_entries",
        "format=duration,size,bit_rate",
        "-of", "json",
        str(path),
    ]

    code, stdout, stderr, _ = run_command(
        command,
        "FFprobe",
        timeout=180,
    )

    if code != 0:
        raise RuntimeError(f"FFprobe 检查失败：{path}\n{stderr}")

    data = json.loads(stdout)

    streams = data.get("streams") or []

    if not streams:
        raise RuntimeError(f"没有视频流：{path}")

    stream = streams[0]
    fmt = data.get("format") or {}

    fps_raw = stream.get("avg_frame_rate") or stream.get(
        "r_frame_rate", "0/1"
    )

    numerator, _, denominator = fps_raw.partition("/")
    fps_num = int(numerator or 0)
    fps_den = int(denominator or 1) or 1

    if fps_num <= 0:
        raise RuntimeError(f"无法解析帧率：{path} ({fps_raw})")

    duration = float(fmt.get("duration") or 0.0)
    size_bytes = int(fmt.get("size") or 0)

    return {
        "codec": stream.get("codec_name"),
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "pixel_format": stream.get("pix_fmt"),
        "fps_raw": fps_raw,
        "fps_num": fps_num,
        "fps_den": fps_den,
        "frames": int(stream.get("nb_read_frames") or 0),
        "duration_seconds": duration,
        "size_bytes": size_bytes,
        "container_bitrate_bps": (
            int(size_bytes * 8 / duration) if duration > 0 else 0
        ),
        "video_stream_bitrate_bps": int(stream.get("bit_rate") or 0),
    }


def count_stat_frames(path):
    """统计 stats 文件里的逐帧行数。"""

    if not path.is_file():
        return 0

    count = 0

    for line in path.read_text(
        encoding="utf-8",
        errors="replace",
    ).splitlines():
        if re.match(r"^\s*n:\s*\d+", line):
            count += 1

    return count


def extract_float(pattern, text):
    match = re.search(pattern, text, re.IGNORECASE)

    return float(match.group(1)) if match else None


# ---------------------------------------------------------------------------
# 素材选择
# ---------------------------------------------------------------------------


def select_sequences(count):
    """在全集上等距抽样，保证可复现且覆盖内容分布。"""

    files = sorted(
        DATASET_DIR.rglob("*.mp4"),
        key=lambda item: item.as_posix(),
    )

    if not files:
        raise FileNotFoundError(f"数据集目录为空：{DATASET_DIR}")

    if count >= len(files):
        return files

    if count == 1:
        return [files[0]]

    step = (len(files) - 1) / (count - 1)

    picked = []

    for index in range(count):
        candidate = files[round(index * step)]

        if candidate not in picked:
            picked.append(candidate)

    return picked


# ---------------------------------------------------------------------------
# 编码
# ---------------------------------------------------------------------------


def encode_point(tools, sequence, codec, bitrate_kbps, preset, point_dir):
    """两遍编码一个数据点，返回编码结果字典。"""

    source_relative = sequence.relative_to(PROJECT_ROOT).as_posix()

    point_dir.mkdir(parents=True, exist_ok=True)

    PASS_LOG_DIR.mkdir(parents=True, exist_ok=True)

    stats_rel = (
        PASS_LOG_DIR
        / f"{sequence.stem}_{codec}_{bitrate_kbps}k_2pass.log"
    ).relative_to(PROJECT_ROOT).as_posix()

    stats_abs = PROJECT_ROOT / stats_rel

    output_path = point_dir / "dist.mp4"

    output_relative = output_path.relative_to(
        PROJECT_ROOT
    ).as_posix()

    source_info = probe_video(tools.ffprobe_path, sequence)

    common = [
        str(tools.ffmpeg_path),
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-i", source_relative,
        "-an",
        "-sn",
        "-dn",
        "-c:v", codec,
        "-preset", preset,
        "-b:v", f"{bitrate_kbps}k",
        "-pix_fmt", "yuv420p",
        "-frames:v", str(source_info["frames"]),
        "-fps_mode", "passthrough",
    ]

    if codec == "libx264":
        pass1_extra = [
            "-pass", "1",
            "-passlogfile", stats_rel,
            "-f", "null",
            "-",
        ]
        pass2_extra = [
            "-pass", "2",
            "-passlogfile", stats_rel,
            "-tag:v", "avc1",
            "-movflags", "+faststart",
            "-f", "mp4",
            output_relative,
        ]
    elif codec == "libx265":
        pass1_extra = [
            "-x265-params",
            f"pass=1:stats={stats_rel}:log-level=error",
            "-f", "null",
            "-",
        ]
        pass2_extra = [
            "-x265-params",
            f"pass=2:stats={stats_rel}:log-level=error",
            "-tag:v", "hvc1",
            "-movflags", "+faststart",
            "-f", "mp4",
            output_relative,
        ]
    else:
        raise ValueError(f"不支持的编码器：{codec}")

    if stats_abs.exists():
        stats_abs.unlink()

    code1, out1, err1, seconds1 = run_command(
        common + pass1_extra,
        f"{codec} pass1",
    )

    (point_dir / "encode_pass1.log").write_text(
        f"exit={code1}\n{out1}\n{err1}",
        encoding="utf-8",
    )

    if code1 != 0:
        return {
            "status": "FAILED",
            "stage": "pass1",
            "exit_code": code1,
            "error": err1.strip()[:2000],
        }

    code2, out2, err2, seconds2 = run_command(
        common + pass2_extra,
        f"{codec} pass2",
    )

    (point_dir / "encode_pass2.log").write_text(
        f"exit={code2}\n{out2}\n{err2}",
        encoding="utf-8",
    )

    if code2 != 0:
        return {
            "status": "FAILED",
            "stage": "pass2",
            "exit_code": code2,
            "error": err2.strip()[:2000],
        }

    if not output_path.is_file() or output_path.stat().st_size == 0:
        return {
            "status": "FAILED",
            "stage": "pass2",
            "error": "编码产物不存在或为空",
        }

    distorted_info = probe_video(tools.ffprobe_path, output_path)

    alignment_ok = (
        distorted_info["width"] == source_info["width"]
        and distorted_info["height"] == source_info["height"]
        and distorted_info["pixel_format"] == source_info["pixel_format"]
        and distorted_info["frames"] == source_info["frames"]
        and abs(
            distorted_info["duration_seconds"]
            - source_info["duration_seconds"]
        ) <= 0.05
    )

    return {
        "status": "SUCCESS" if alignment_ok else "FAILED_VALIDATION",
        "seconds": round(seconds1 + seconds2, 3),
        "seconds_pass1": round(seconds1, 3),
        "seconds_pass2": round(seconds2, 3),
        "distorted": distorted_info,
    }


# ---------------------------------------------------------------------------
# 客观指标
# ---------------------------------------------------------------------------


def run_metric(
    ffmpeg,
    distorted_path,
    reference_path,
    reference_info,
    metric_path,
    execution_log_path,
    metric_expression,
):
    """执行单指标计算，滤镜图对齐纪律与现有实验一致。

    指标文件一律以相对项目根目录的 POSIX 路径写进滤镜参数：绝对路径里的
    盘符冒号会被 ffmpeg 当成滤镜参数分隔符。
    """

    fps_num = reference_info["fps_num"]
    fps_den = reference_info["fps_den"]

    metric_relative = (
        metric_path.relative_to(PROJECT_ROOT).as_posix()
        if metric_path.is_absolute()
        else metric_path.as_posix()
    )

    reset = f"settb=AVTB,setpts=N*TB*{fps_den}/{fps_num}"

    filter_graph = (
        f"[0:v]{reset}[dist];"
        f"[1:v]{reset}[ref];"
        f"[dist][ref]{metric_expression(metric_relative)}[out]"
    )

    command = [
        str(ffmpeg),
        "-hide_banner",
        "-nostats",
        "-loglevel", "info",
        "-i", str(distorted_path),
        "-i", str(reference_path),
        "-filter_complex", filter_graph,
        "-map", "[out]",
        "-an",
        "-sn",
        "-fps_mode", "passthrough",
        "-f", "null",
        "-",
    ]

    code, stdout, stderr, _ = run_command(command, "metric")

    log_text = (stdout or "") + "\n" + (stderr or "")

    execution_log_path.write_text(log_text, encoding="utf-8")

    if code != 0:
        return {
            "status": "FAILED",
            "error": f"FFmpeg 退出码：{code}",
        }

    if not metric_path.is_file() or metric_path.stat().st_size == 0:
        return {"status": "FAILED", "error": "指标文件不存在或为空"}

    return {"status": "SUCCESS", "log_text": log_text}


def evaluate_metrics(tools, source_path, distorted_path, point_dir):
    """计算 VMAF / PSNR / SSIM，并逐项做帧数校验。"""

    reference_info = probe_video(tools.ffprobe_path, source_path)

    expected = reference_info["frames"]

    metrics = {}

    # PSNR
    psnr_frames = point_dir / "psnr_frames.log"

    psnr = run_metric(
        tools.ffmpeg_path,
        distorted_path,
        source_path,
        reference_info,
        psnr_frames,
        point_dir / "psnr_ffmpeg.log",
        lambda rel: (
            f"psnr=stats_file={rel}:"
            "stats_version=2:shortest=1:repeatlast=0"
        ),
    )

    if psnr["status"] == "SUCCESS":
        count = count_stat_frames(psnr_frames)
        value = extract_float(
            r"average:([-+]?(?:\d+(?:\.\d*)?|\.\d+))",
            psnr["log_text"],
        )
        metrics["psnr"] = {
            "status": (
                "SUCCESS"
                if count == expected and value is not None
                else "FAILED_VALIDATION"
            ),
            "average_db": value,
            "frames": count,
        }
    else:
        metrics["psnr"] = psnr

    # SSIM
    ssim_frames = point_dir / "ssim_frames.log"

    ssim = run_metric(
        tools.ffmpeg_path,
        distorted_path,
        source_path,
        reference_info,
        ssim_frames,
        point_dir / "ssim_ffmpeg.log",
        lambda rel: (
            f"ssim=stats_file={rel}:"
            "shortest=1:repeatlast=0"
        ),
    )

    if ssim["status"] == "SUCCESS":
        count = count_stat_frames(ssim_frames)
        value = extract_float(
            r"All:([-+]?(?:\d+(?:\.\d*)?|\.\d+))",
            ssim["log_text"],
        )
        metrics["ssim"] = {
            "status": (
                "SUCCESS"
                if count == expected and value is not None
                else "FAILED_VALIDATION"
            ),
            "all": value,
            "frames": count,
        }
    else:
        metrics["ssim"] = ssim

    # VMAF
    vmaf_json = point_dir / "vmaf.json"

    vmaf = run_metric(
        tools.ffmpeg_path,
        distorted_path,
        source_path,
        reference_info,
        vmaf_json,
        point_dir / "vmaf_ffmpeg.log",
        lambda rel: (
            f"libvmaf=log_fmt=json:"
            f"log_path={rel}:"
            f"model={VMAF_MODEL}:"
            "n_threads=2:shortest=1:repeatlast=0"
        ),
    )

    if vmaf["status"] == "SUCCESS":
        try:
            data = json.loads(vmaf_json.read_text(encoding="utf-8"))
            pooled = data.get("pooled_metrics", {}).get("vmaf", {})
            frames = data.get("frames", [])
            mean = pooled.get("mean")

            metrics["vmaf"] = {
                "status": (
                    "SUCCESS"
                    if len(frames) == expected and mean is not None
                    else "FAILED_VALIDATION"
                ),
                "mean": mean,
                "min": pooled.get("min"),
                "max": pooled.get("max"),
                "frames": len(frames),
                "model": VMAF_MODEL,
            }
        except (json.JSONDecodeError, OSError, TypeError) as error:
            metrics["vmaf"] = {"status": "FAILED", "error": str(error)}
    else:
        metrics["vmaf"] = vmaf

    return metrics


# ---------------------------------------------------------------------------
# 清单与数据点
# ---------------------------------------------------------------------------


def load_manifest():
    if not MANIFEST_PATH.is_file():
        return None

    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def build_manifest(tools, sequences, bitrates_kbps, preset):
    """构造实验清单，记录一切影响结果的参数。"""

    EXPERIMENT_DIR.mkdir(parents=True, exist_ok=True)

    selection = []

    for path in sequences:
        info = probe_video(tools.ffprobe_path, path)

        selection.append(
            {
                "filename": path.name,
                "path": path.relative_to(PROJECT_ROOT).as_posix(),
                "width": info["width"],
                "height": info["height"],
                "pixel_format": info["pixel_format"],
                "fps": info["fps_raw"],
                "frames": info["frames"],
                "duration_seconds": round(
                    info["duration_seconds"], 3
                ),
                "source_bitrate_kbps": round(
                    info["video_stream_bitrate_bps"] / 1000, 3
                ),
            }
        )

    versions = {}

    for name, executable in (
        ("ffmpeg", tools.ffmpeg_path),
        ("ffprobe", tools.ffprobe_path),
    ):
        code, stdout, stderr, _ = run_command(
            [str(executable), "-version"],
            f"{name} version",
            timeout=30,
        )
        line = (stdout or stderr).splitlines()
        versions[name] = {
            "path": str(executable),
            "version": line[0].strip() if line else "unknown",
        }

    manifest = {
        "experiment": "codec RD benchmark (x264 vs x265)",
        "dataset": DATASET_DIR.relative_to(PROJECT_ROOT).as_posix(),
        "reference_policy": (
            "konvid-1k 源文件本身作为参考（已压缩件，非无损母版）"
        ),
        "selection_rule": (
            "按相对路径排序后等距抽样，见 selection"
        ),
        "selection_count": len(selection),
        "selection": selection,
        "codecs": ["libx264", "libx265"],
        "bitrates_kbps": list(bitrates_kbps),
        "preset": preset,
        "pixel_format": "yuv420p",
        "vmaf_model": VMAF_MODEL,
        "two_pass": True,
        "toolchain": versions,
        "points": [],
    }

    MANIFEST_PATH.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    return manifest


def point_key(sequence_stem, codec, bitrate_kbps):
    return f"{sequence_stem}__{codec}__{bitrate_kbps}k"


def point_dir_for(sequence_stem, codec, bitrate_kbps):
    return POINTS_DIR / sequence_stem / f"{codec}_{bitrate_kbps}k"


def load_point(sequence_stem, codec, bitrate_kbps):
    path = point_dir_for(sequence_stem, codec, bitrate_kbps) / "point.json"

    if not path.is_file():
        return None

    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def run_point(tools, sequence, entry, codec, bitrate_kbps, preset):
    """完整处理一个数据点：编码 -> 指标 -> 落盘。"""

    stem = Path(entry["filename"]).stem

    directory = point_dir_for(stem, codec, bitrate_kbps)

    directory.mkdir(parents=True, exist_ok=True)

    print(
        f"  -> {entry['filename']} | {codec} | "
        f"{bitrate_kbps} kbps",
        flush=True,
    )

    encode = encode_point(
        tools,
        sequence,
        codec,
        bitrate_kbps,
        preset,
        directory,
    )

    if encode["status"] != "SUCCESS":
        point = {
            "key": point_key(stem, codec, bitrate_kbps),
            "sequence": entry["filename"],
            "codec": codec,
            "target_bitrate_kbps": bitrate_kbps,
            "status": encode["status"],
            "encode": encode,
        }

        (directory / "point.json").write_text(
            json.dumps(point, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        return point

    metrics = evaluate_metrics(
        tools,
        sequence,
        directory / "dist.mp4",
        directory,
    )

    distorted = encode["distorted"]

    metrics_ok = all(
        metrics[name]["status"] == "SUCCESS" for name in METRIC_NAMES
    )

    point = {
        "key": point_key(stem, codec, bitrate_kbps),
        "sequence": entry["filename"],
        "codec": codec,
        "target_bitrate_kbps": bitrate_kbps,
        "status": "SUCCESS" if metrics_ok else "FAILED",
        "actual_container_bitrate_kbps": round(
            distorted["container_bitrate_bps"] / 1000, 3
        ),
        "video_stream_bitrate_kbps": round(
            distorted["video_stream_bitrate_bps"] / 1000, 3
        ),
        "file_size_bytes": distorted["size_bytes"],
        "file_size_mb": round(
            distorted["size_bytes"] / (1024 * 1024), 3
        ),
        "frames": distorted["frames"],
        "width": distorted["width"],
        "height": distorted["height"],
        "fps": distorted["fps_raw"],
        "encode_seconds": encode["seconds"],
        "encode_seconds_pass1": encode["seconds_pass1"],
        "encode_seconds_pass2": encode["seconds_pass2"],
        "metrics": metrics,
    }

    (directory / "point.json").write_text(
        json.dumps(point, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    return point


# ---------------------------------------------------------------------------
# BD-rate
# ---------------------------------------------------------------------------


def bd_rate(rate_reference, metric_reference, rate_test, metric_test):
    """Bjontegaard delta-rate：test 相对 reference 的平均码率变化（%）。

    负值表示 test 在同等质量下更省码率。使用三次多项式在 log10(码率)
    与指标的重叠区间上积分。
    """

    import numpy as np

    def _prepare(rates, metrics):
        pairs = sorted(
            zip(metrics, rates, strict=True),
            key=lambda item: item[0],
        )
        ys = np.array([pair[0] for pair in pairs], dtype=float)
        xs = np.array([pair[1] for pair in pairs], dtype=float)

        if len(ys) < 4:
            return None

        return xs, ys

    prepared_reference = _prepare(rate_reference, metric_reference)
    prepared_test = _prepare(rate_test, metric_test)

    if prepared_reference is None or prepared_test is None:
        return None

    xs_ref, ys_ref = prepared_reference
    xs_test, ys_test = prepared_test

    log_ref = np.log10(xs_ref)
    log_test = np.log10(xs_test)

    poly_ref = np.polyfit(ys_ref, log_ref, 3)
    poly_test = np.polyfit(ys_test, log_test, 3)

    lower = max(ys_ref.min(), ys_test.min())
    upper = min(ys_ref.max(), ys_test.max())

    if not upper > lower:
        return None

    integral_ref = np.polyint(poly_ref)
    integral_test = np.polyint(poly_test)

    def _integral(poly, low, high):
        return np.polyval(poly, high) - np.polyval(poly, low)

    average_gap = (
        _integral(integral_test, lower, upper)
        - _integral(integral_ref, lower, upper)
    ) / (upper - lower)

    return float((10**average_gap - 1) * 100)


def compute_bdrate(points):
    """按序列、按指标计算 x265 相对 x264 的 BD-rate。"""

    by_sequence = {}

    for point in points:
        if point.get("status") != "SUCCESS":
            continue

        by_sequence.setdefault(point["sequence"], {}).setdefault(
            point["codec"], []
        ).append(point)

    results = {"per_sequence": {}, "summary": {}}

    metric_field = {
        "vmaf": lambda m: m.get("mean"),
        "psnr": lambda m: m.get("average_db"),
        "ssim": lambda m: m.get("all"),
    }

    collected = {name: [] for name in METRIC_NAMES}

    for sequence, codecs in sorted(by_sequence.items()):
        avc = codecs.get("libx264") or []
        hevc = codecs.get("libx265") or []

        if len(avc) < 4 or len(hevc) < 4:
            continue

        avc_rate = [p["video_stream_bitrate_kbps"] for p in avc]
        hevc_rate = [p["video_stream_bitrate_kbps"] for p in hevc]

        sequence_result = {}

        for name in METRIC_NAMES:
            accessor = metric_field[name]

            avc_metric = [accessor(p["metrics"].get(name, {})) for p in avc]
            hevc_metric = [
                accessor(p["metrics"].get(name, {})) for p in hevc
            ]

            if any(value is None for value in avc_metric + hevc_metric):
                sequence_result[name] = None
                continue

            value = bd_rate(avc_rate, avc_metric, hevc_rate, hevc_metric)

            sequence_result[name] = (
                round(value, 4) if value is not None else None
            )

            if value is not None:
                collected[name].append(value)

        results["per_sequence"][sequence] = sequence_result

    for name, values in collected.items():
        if not values:
            results["summary"][name] = None
            continue

        ordered = sorted(values)
        middle = len(ordered) // 2

        median = (
            ordered[middle]
            if len(ordered) % 2 == 1
            else (ordered[middle - 1] + ordered[middle]) / 2
        )

        results["summary"][name] = {
            "sequences": len(ordered),
            "mean_bdrate_percent": round(
                sum(ordered) / len(ordered), 4
            ),
            "median_bdrate_percent": round(median, 4),
            "min_bdrate_percent": round(ordered[0], 4),
            "max_bdrate_percent": round(ordered[-1], 4),
        }

    results["comparison"] = "libx265 vs libx264"
    results["negative_means_test_uses_less_bitrate"] = True

    return results


# ---------------------------------------------------------------------------
# 汇总与图表
# ---------------------------------------------------------------------------


def write_reports(points, bdrate):
    """输出点级 CSV / JSON 与 BD-rate JSON。"""

    import csv

    header = [
        "sequence",
        "codec",
        "target_bitrate_kbps",
        "video_stream_bitrate_kbps",
        "actual_container_bitrate_kbps",
        "file_size_mb",
        "frames",
        "encode_seconds",
        "psnr_db",
        "ssim",
        "vmaf_mean",
        "vmaf_min",
        "status",
    ]

    rows = []

    for point in sorted(
        points,
        key=lambda item: (
            item["sequence"],
            item["codec"],
            item["target_bitrate_kbps"],
        ),
    ):
        metrics = point.get("metrics", {})

        rows.append(
            [
                point["sequence"],
                point["codec"],
                point["target_bitrate_kbps"],
                point.get("video_stream_bitrate_kbps"),
                point.get("actual_container_bitrate_kbps"),
                point.get("file_size_mb"),
                point.get("frames"),
                point.get("encode_seconds"),
                metrics.get("psnr", {}).get("average_db"),
                metrics.get("ssim", {}).get("all"),
                metrics.get("vmaf", {}).get("mean"),
                metrics.get("vmaf", {}).get("min"),
                point.get("status"),
            ]
        )

    with REPORT_CSV.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)

    successful = [p for p in points if p.get("status") == "SUCCESS"]
    failed = [p for p in points if p.get("status") != "SUCCESS"]

    REPORT_JSON.write_text(
        json.dumps(
            {
                "points_total": len(points),
                "points_success": len(successful),
                "points_failed": len(failed),
                "failed_keys": [p["key"] for p in failed],
                "points": successful,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    BDRATE_JSON.write_text(
        json.dumps(bdrate, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def plot_charts(points):
    """绘制逐序列表的 RD 曲线与 BD-rate 对比图。"""

    import matplotlib

    matplotlib.use("Agg")

    import matplotlib.pyplot as plt

    CHART_DIR.mkdir(parents=True, exist_ok=True)

    successful = [p for p in points if p.get("status") == "SUCCESS"]

    if not successful:
        return []

    metric_specs = [
        ("vmaf", "mean", "VMAF", "vmaf_vs_bitrate.png"),
        ("psnr", "average_db", "PSNR (dB)", "psnr_vs_bitrate.png"),
        ("ssim", "all", "SSIM", "ssim_vs_bitrate.png"),
    ]

    written = []

    for metric_name, field, axis_label, filename in metric_specs:
        figure, axes = plt.subplots(figsize=(7.2, 5.0))

        for codec, color, marker in (
            ("libx264", "#1f77b4", "o"),
            ("libx265", "#d62728", "s"),
        ):
            buckets = {}

            for point in successful:
                if point["codec"] != codec:
                    continue

                value = point["metrics"].get(metric_name, {}).get(field)

                if value is None:
                    continue

                buckets.setdefault(
                    point["target_bitrate_kbps"], []
                ).append((point["video_stream_bitrate_kbps"], value))

            if not buckets:
                continue

            rates = []
            means = []
            lows = []
            highs = []

            for target in sorted(buckets):
                entries = buckets[target]

                rates.append(
                    sum(entry[0] for entry in entries) / len(entries)
                )
                values = sorted(entry[1] for entry in entries)

                means.append(sum(values) / len(values))
                lows.append(values[0])
                highs.append(values[-1])

            axes.errorbar(
                rates,
                means,
                yerr=[
                    [mean - low for mean, low in zip(means, lows, strict=True)],
                    [high - mean for mean, high in zip(means, highs, strict=True)],
                ],
                marker=marker,
                color=color,
                linewidth=1.8,
                capsize=3,
                label=codec,
            )

        axes.set_xlabel("Video stream bitrate (kbps)")
        axes.set_ylabel(axis_label)
        axes.set_title(
            f"Rate-quality curve: {axis_label} vs bitrate "
            "(error bars = min/max across sequences)"
        )
        axes.grid(True, alpha=0.3)
        axes.legend()

        figure.tight_layout()

        target = CHART_DIR / filename

        figure.savefig(target, dpi=300)

        plt.close(figure)

        written.append(target)

    return written


def plot_bdrate(bdrate):
    """绘制各序列的 BD-rate 分组条形图。"""

    import matplotlib

    matplotlib.use("Agg")

    import matplotlib.pyplot as plt
    import numpy as np

    per_sequence = bdrate.get("per_sequence") or {}

    sequences = [
        name
        for name, values in per_sequence.items()
        if any(value is not None for value in values.values())
    ]

    if not sequences:
        return None

    CHART_DIR.mkdir(parents=True, exist_ok=True)

    metric_labels = [
        ("vmaf", "VMAF"),
        ("psnr", "PSNR"),
        ("ssim", "SSIM"),
    ]

    positions = np.arange(len(sequences))

    width = 0.8 / len(metric_labels)

    figure, axes = plt.subplots(figsize=(9.0, 5.2))

    for index, (name, label) in enumerate(metric_labels):
        values = [
            per_sequence[sequence].get(name) or 0.0
            for sequence in sequences
        ]

        axes.bar(
            positions + index * width,
            values,
            width,
            label=label,
        )

    axes.axhline(0, color="black", linewidth=0.8)
    axes.set_xticks(positions + width)
    axes.set_xticklabels(
        [Path(name).stem for name in sequences],
        rotation=30,
        ha="right",
    )
    axes.set_ylabel("BD-rate / % (libx265 vs libx264)")
    axes.set_title(
        "BD-rate of HEVC relative to AVC "
        "(negative = fewer bits at equal quality)"
    )
    axes.grid(True, axis="y", alpha=0.3)
    axes.legend()

    figure.tight_layout()

    target = CHART_DIR / "bdrate_by_sequence.png"

    figure.savefig(target, dpi=300)

    plt.close(figure)

    return target


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def collect_points(manifest):
    """从磁盘回收全部点结果（用于续跑与报告阶段）。"""

    points = []

    for entry in manifest["selection"]:
        stem = Path(entry["filename"]).stem

        for codec in manifest["codecs"]:
            for bitrate in manifest["bitrates_kbps"]:
                point = load_point(stem, codec, bitrate)

                if point is not None:
                    points.append(point)

    return points


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="H.264 / H.265 编码 RD 基准实验",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=DEFAULT_COUNT,
        help="抽样序列数量",
    )
    parser.add_argument(
        "--bitrates",
        type=str,
        default=",".join(
            str(rate) for rate in DEFAULT_BITRATES_KBPS
        ),
        help="目标码率列表（kbps，逗号分隔）",
    )
    parser.add_argument(
        "--preset",
        type=str,
        default=DEFAULT_PRESET,
        help="x264 / x265 preset",
    )
    parser.add_argument(
        "--time-budget",
        type=float,
        default=0.0,
        help="本轮最长执行秒数，0 表示不限",
    )
    parser.add_argument(
        "--point-limit",
        type=int,
        default=0,
        help="本轮最多新跑的数据点数，0 表示不限",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="只做汇总与绘图，不做编码",
    )

    arguments = parser.parse_args(argv)

    bitrates_kbps = [
        int(value.strip())
        for value in arguments.bitrates.split(",")
        if value.strip()
    ]

    tools = load_toolchain()

    print(f"FFmpeg：{tools.ffmpeg_path}")
    print(f"FFprobe：{tools.ffprobe_path}")

    manifest = load_manifest()

    if manifest is None:
        if arguments.report_only:
            raise FileNotFoundError(
                f"清单不存在，无法只做汇总：{MANIFEST_PATH}"
            )

        sequences = select_sequences(arguments.count)

        print(f"抽样序列数：{len(sequences)}")

        manifest = build_manifest(
            tools,
            sequences,
            bitrates_kbps,
            arguments.preset,
        )

        print(f"清单已写入：{MANIFEST_PATH.relative_to(PROJECT_ROOT)}")

    else:
        print(
            f"复用已有清单：{MANIFEST_PATH.relative_to(PROJECT_ROOT)}"
        )

        if (
            manifest["bitrates_kbps"] != bitrates_kbps
            or manifest["preset"] != arguments.preset
        ):
            raise RuntimeError(
                "清单参数与本次命令行不一致，拒绝混跑："
                f"清单={manifest['bitrates_kbps']}/"
                f"{manifest['preset']}，"
                f"命令行={bitrates_kbps}/{arguments.preset}"
            )

    lookup = {
        entry["filename"]: entry for entry in manifest["selection"]
    }

    started = time.perf_counter()

    completed = 0
    skipped = 0

    if not arguments.report_only:
        for entry in manifest["selection"]:
            sequence = PROJECT_ROOT / entry["path"]

            for codec in manifest["codecs"]:
                for bitrate in manifest["bitrates_kbps"]:
                    existing = load_point(
                        Path(entry["filename"]).stem,
                        codec,
                        bitrate,
                    )

                    if existing and existing.get("status") == "SUCCESS":
                        skipped += 1
                        continue

                    if (
                        arguments.time_budget > 0
                        and time.perf_counter() - started
                        > arguments.time_budget
                    ):
                        print(
                            "达到本轮时间预算，提前退出，稍后继续。"
                        )

                        return 0

                    if (
                        arguments.point_limit > 0
                        and completed >= arguments.point_limit
                    ):
                        print(
                            f"达到本轮点数上限 "
                            f"({arguments.point_limit})，提前退出。"
                        )

                        return 0

                    run_point(
                        tools,
                        sequence,
                        lookup[entry["filename"]],
                        codec,
                        bitrate,
                        arguments.preset,
                    )

                    completed += 1

    points = collect_points(manifest)

    expected = (
        len(manifest["selection"])
        * len(manifest["codecs"])
        * len(manifest["bitrates_kbps"])
    )

    successful = [p for p in points if p.get("status") == "SUCCESS"]

    print(
        f"\n数据点：预期 {expected}，已落盘 {len(points)}，"
        f"成功 {len(successful)}，本轮新跑 {completed}，跳过 {skipped}"
    )

    if len(successful) == expected:
        bdrate = compute_bdrate(successful)

        write_reports(points, bdrate)

        charts = plot_charts(points)

        bdrate_chart = plot_bdrate(bdrate)

        if bdrate_chart is not None:
            charts.append(bdrate_chart)

        print(f"报告：{REPORT_CSV.relative_to(PROJECT_ROOT)}")

        print(f"BD-rate：{BDRATE_JSON.relative_to(PROJECT_ROOT)}")

        for chart in charts:
            print(f"图：{chart.relative_to(PROJECT_ROOT)}")

        summary = bdrate.get("summary", {})

        for name in METRIC_NAMES:
            value = summary.get(name)

            if value:
                print(
                    f"BD-rate[{name}] 均值 "
                    f"{value['mean_bdrate_percent']}% "
                    f"中位数 {value['median_bdrate_percent']}% "
                    f"（n={value['sequences']}）"
                )
    else:
        print("数据点尚未跑全，本次不生成报告。")

    return 0


if __name__ == "__main__":
    sys.exit(main())
