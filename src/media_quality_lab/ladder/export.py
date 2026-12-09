"""Measure a HEVC bitrate ladder: real bitrate in, PSNR/SSIM/VMAF out.

This module is the library form of what used to live only in
``scripts/run_quality_ladder.py``. Nothing about the measurement changed - the
same FFmpeg filter graphs, the same frame-count validation, the same refusal to
overwrite - but the loop is now reachable from the CLI
(``media-quality-lab export-ladder``) so the experiment is reproducible by one
command instead of by remembering a script name.

Three rules drive the implementation:

* **Measured, not declared.** A rung's bitrate is what the container actually
  carries, computed from file size and duration. The encoder's target is kept
  alongside it as ``target_video_bitrate_kbps`` and never treated as the
  measured value.
* **Frame counts are proof.** A metric whose per-frame artifact does not cover
  every frame of the reference is ``FAILED_VALIDATION``, not a number to be
  quietly averaged over a shorter sequence.
* **Failures stay visible.** A failed rung keeps its row, its status and its
  error text in the report. Nothing is dropped to make the ladder look clean.

Measured values only. No quality threshold is applied: whether 250 kbps is
"good enough" is a product decision, and this module does not make it.
"""

from __future__ import annotations

import csv
import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..core.toolchain import Toolchain, load_toolchain
from ..paths import EXPERIMENTS_DIR, PROJECT_ROOT, REFERENCE_DIR

#: Encoded rungs plus the encoder settings they were produced with.
DEFAULT_MANIFEST = EXPERIMENTS_DIR / "hevc_ladder_manifest.json"

#: Lossless (FFV1) source every rung is compared against.
DEFAULT_REFERENCE = REFERENCE_DIR / "reference_720p_ffv1.mkv"

#: Where per-rung metric artifacts and the two reports are written.
DEFAULT_OUTPUT_DIR = EXPERIMENTS_DIR / "quality_metrics" / "hevc_ladder_v1"

#: Pinned so a re-run cannot silently change the quality axis.
DEFAULT_MODEL = "version=vmaf_v0.6.1"

#: VMAF over a full sequence takes minutes; this is a hang guard, not a budget.
METRIC_TIMEOUT = 1200

_LADDER_SUMMARY_NAME = "ladder_summary.json"

Progress = Callable[[str], None]


class LadderError(RuntimeError):
    """A rung cannot be measured, or the request cannot be honoured as written."""


def fps_expression(raw_fps: str) -> str:
    """Turn an FFprobe frame rate into an FFmpeg ``setpts`` divisor.

    Both timelines are rebuilt at a constant frame rate before a metric runs.
    That rate is read from the reference clip rather than pinned to one number,
    because real sources do not share a frame rate: the KoNViD sequences used
    here run at 24, 25 and 30000/1001 fps. A hard-coded 30 would silently
    retime every sequence that is not 30 fps, and the metric would still report
    a plausible-looking number for a comparison that never happened.
    """
    text = str(raw_fps).strip()
    numerator, separator, denominator = text.partition("/")

    if not separator:
        numerator, denominator = text, "1"

    try:
        numerator_value = int(numerator)
        denominator_value = int(denominator)
    except ValueError as error:
        raise LadderError(f"参考视频帧率无法解析：{raw_fps!r}") from error

    if numerator_value <= 0 or denominator_value <= 0:
        raise LadderError(f"参考视频帧率无效：{raw_fps!r}")

    return f"{numerator_value}/{denominator_value}"


def _relative_to_root(path: Path) -> str:
    """Express a path the way an FFmpeg filter graph needs it.

    FFmpeg filter option values use ``:`` as the separator, so an absolute
    Windows path (``D:\\...``) breaks the graph. Paths are therefore passed
    relative to the repository root with FFmpeg spawned there. Anything outside
    the repository is rejected rather than escaped, because guessing at quoting
    is how a report ends up measuring the wrong file.
    """
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError as error:
        raise LadderError(f"FFmpeg 滤镜只能引用项目内的文件，此路径在项目外：{path}") from error


def _display_path(path: Path) -> str:
    """Repository-relative when possible, absolute otherwise. Reports stay portable."""
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path)


def probe_video(ffprobe: Path, path: Path) -> dict[str, Any]:
    """Read the geometry a metric comparison depends on, counting frames for real."""
    command = [
        str(ffprobe),
        "-v",
        "error",
        "-count_frames",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_name,width,height,pix_fmt,avg_frame_rate,nb_read_frames,bit_rate",
        "-show_entries",
        "format=duration,size,bit_rate",
        "-of",
        "json",
        str(path),
    ]

    result = subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )

    if result.returncode != 0:
        raise LadderError(f"FFprobe 检查失败：{path}\n{result.stderr}")

    data = json.loads(result.stdout)

    if not data.get("streams"):
        raise LadderError(f"没有视频流：{path}")

    stream = data["streams"][0]
    fmt = data["format"]

    return {
        "codec": stream["codec_name"],
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "pixel_format": stream["pix_fmt"],
        "fps": stream["avg_frame_rate"],
        "frames": int(stream["nb_read_frames"]),
        "duration": float(fmt["duration"]),
        "size_bytes": int(fmt["size"]),
        "video_stream_bitrate": (int(stream["bit_rate"]) if stream.get("bit_rate") else None),
        "container_bitrate": (int(fmt["bit_rate"]) if fmt.get("bit_rate") else None),
    }


def validate_alignment(
    reference_info: dict[str, Any],
    distorted_info: dict[str, Any],
    *,
    expected_frames: int | None = None,
) -> None:
    """Refuse to compare two videos that are not frame-aligned.

    A metric averaged over misaligned sequences is not a slightly noisy number,
    it is a meaningless one, so every mismatch is a hard error.
    """
    for key in ("width", "height", "pixel_format", "fps", "frames"):
        if reference_info[key] != distorted_info[key]:
            raise LadderError(
                f"视频对齐失败：{key}：{reference_info[key]} vs {distorted_info[key]}"
            )

    if expected_frames is not None and reference_info["frames"] != expected_frames:
        raise LadderError(f"参考视频帧数为 {reference_info['frames']}，与清单声明的 {expected_frames} 不符")

    if abs(reference_info["duration"] - distorted_info["duration"]) > 0.05:
        raise LadderError("视频时长不一致")


def extract_float(pattern: str, text: str) -> float | None:
    """Pull a single summary value out of an FFmpeg log line, or nothing."""
    match = re.search(pattern, text, re.IGNORECASE)
    return float(match.group(1)) if match else None


def count_stat_frames(path: Path) -> int:
    """How many frames a ``stats_file`` actually covers."""
    count = 0

    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if re.match(r"^\s*n:\s*\d+", line):
            count += 1

    return count


def run_metric(
    ffmpeg: Path,
    name: str,
    distorted_path: Path,
    metric_path: Path,
    execution_log_path: Path,
    metric_expression: Callable[[str], str],
    *,
    reference_path: Path,
    fps_expr: str,
    progress: Progress,
) -> dict[str, Any]:
    """Run one full-reference metric and keep both its artifact and its log."""
    metric_relative = _relative_to_root(metric_path)
    distorted_relative = _relative_to_root(distorted_path)
    reference_relative = _relative_to_root(reference_path)

    filter_graph = (
        f"[0:v]settb=AVTB,setpts=N/({fps_expr}*TB)[dist];"
        f"[1:v]settb=AVTB,setpts=N/({fps_expr}*TB)[ref];"
        f"[dist][ref]{metric_expression(metric_relative)}[out]"
    )

    command = [
        str(ffmpeg),
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "info",
        "-i",
        distorted_relative,
        "-i",
        reference_relative,
        "-filter_complex",
        filter_graph,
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

    progress(f"  正在计算 {name}……")

    try:
        result = subprocess.run(
            command,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=METRIC_TIMEOUT,
            check=False,
        )

    except subprocess.TimeoutExpired as error:
        detail = error.stderr or error.stdout or "计算超时"

        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")

        execution_log_path.write_text(detail, encoding="utf-8")

        return {"status": "FAILED", "error": "FFmpeg 计算超时"}

    log_text = (result.stdout or "") + "\n" + (result.stderr or "")
    execution_log_path.write_text(log_text, encoding="utf-8")

    if result.returncode != 0:
        return {"status": "FAILED", "error": f"FFmpeg 退出码：{result.returncode}"}

    if not metric_path.is_file() or metric_path.stat().st_size == 0:
        return {"status": "FAILED", "error": "指标文件不存在或为空"}

    return {"status": "SUCCESS", "log_text": log_text}


def _collect_vmaf(vmaf_file: Path, expected_frames: int | None) -> dict[str, Any]:
    """Read pooled VMAF, and only trust it if per-frame coverage is complete."""
    try:
        vmaf_data = json.loads(vmaf_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, TypeError) as error:
        return {"status": "FAILED", "error": str(error)}

    pooled = vmaf_data.get("pooled_metrics", {}).get("vmaf", {})
    count = len(vmaf_data.get("frames", []))
    mean = pooled.get("mean")

    covered = mean is not None and (expected_frames is None or count == expected_frames)

    return {
        "status": "SUCCESS" if covered else "FAILED_VALIDATION",
        "model": None,
        "mean": mean,
        "min": pooled.get("min"),
        "max": pooled.get("max"),
        "per_frame_count": count,
    }


def evaluate_sample(
    ffmpeg: Path,
    ffprobe: Path,
    sample: dict[str, Any],
    reference_info: dict[str, Any],
    *,
    reference_path: Path,
    experiment_dir: Path,
    output_dir: Path,
    model: str,
    expected_frames: int | None,
    fps_expr: str,
    progress: Progress,
) -> dict[str, Any]:
    """Measure one rung. Returns both its report row and its full artifact map."""
    filename = sample["filename"]
    distorted_path = experiment_dir / filename

    if not distorted_path.is_file():
        raise LadderError(f"找不到该档位的编码文件：{distorted_path}")

    distorted_info = probe_video(ffprobe, distorted_path)
    validate_alignment(reference_info, distorted_info, expected_frames=expected_frames)

    sample_dir = output_dir / Path(filename).stem
    sample_dir.mkdir(parents=True, exist_ok=False)

    target_kbps = sample["target_video_bitrate_kbps"]

    progress(f"\n========== {filename} ==========")
    progress(f"目标码率：{target_kbps} kbps")
    progress(
        f"实测容器码率："
        f"{distorted_info['size_bytes'] * 8 / distorted_info['duration'] / 1000:.2f} kbps"
    )
    progress(f"视频帧数：{distorted_info['frames']}")

    metrics: dict[str, dict[str, Any]] = {}

    psnr_file = sample_dir / "psnr_frames.log"
    psnr_log = sample_dir / "psnr_ffmpeg.log"
    psnr = run_metric(
        ffmpeg,
        "PSNR",
        distorted_path,
        psnr_file,
        psnr_log,
        lambda path: f"psnr=stats_file={path}:stats_version=2:shortest=1:repeatlast=0",
        reference_path=reference_path,
        fps_expr=fps_expr,
        progress=progress,
    )

    if psnr["status"] == "SUCCESS":
        count = count_stat_frames(psnr_file)
        value = extract_float(r"average:([-+]?(?:\d+(?:\.\d*)?|\.\d+))", psnr["log_text"])
        metrics["psnr"] = {
            "status": (
                "SUCCESS"
                if value is not None and (expected_frames is None or count == expected_frames)
                else "FAILED_VALIDATION"
            ),
            "average_db": value,
            "per_frame_count": count,
            "stats_file": _relative_to_root(psnr_file),
            "execution_log": _relative_to_root(psnr_log),
        }
    else:
        metrics["psnr"] = psnr

    ssim_file = sample_dir / "ssim_frames.log"
    ssim_log = sample_dir / "ssim_ffmpeg.log"
    ssim = run_metric(
        ffmpeg,
        "SSIM",
        distorted_path,
        ssim_file,
        ssim_log,
        lambda path: f"ssim=stats_file={path}:shortest=1:repeatlast=0",
        reference_path=reference_path,
        fps_expr=fps_expr,
        progress=progress,
    )

    if ssim["status"] == "SUCCESS":
        count = count_stat_frames(ssim_file)
        value = extract_float(r"All:([-+]?(?:\d+(?:\.\d*)?|\.\d+))", ssim["log_text"])
        metrics["ssim"] = {
            "status": (
                "SUCCESS"
                if value is not None and (expected_frames is None or count == expected_frames)
                else "FAILED_VALIDATION"
            ),
            "all": value,
            "per_frame_count": count,
            "stats_file": _relative_to_root(ssim_file),
            "execution_log": _relative_to_root(ssim_log),
        }
    else:
        metrics["ssim"] = ssim

    vmaf_file = sample_dir / "vmaf.json"
    vmaf_log = sample_dir / "vmaf_ffmpeg.log"
    vmaf = run_metric(
        ffmpeg,
        "VMAF",
        distorted_path,
        vmaf_file,
        vmaf_log,
        lambda path: (
            f"libvmaf=log_fmt=json:log_path={path}:model={model}:"
            "n_threads=2:shortest=1:repeatlast=0"
        ),
        reference_path=reference_path,
        fps_expr=fps_expr,
        progress=progress,
    )

    if vmaf["status"] == "SUCCESS":
        metrics["vmaf"] = _collect_vmaf(vmaf_file, expected_frames)
        metrics["vmaf"]["model"] = model
        metrics["vmaf"]["json_file"] = _relative_to_root(vmaf_file)
        metrics["vmaf"]["execution_log"] = _relative_to_root(vmaf_log)
    else:
        metrics["vmaf"] = vmaf

    sample_status = (
        "SUCCESS"
        if all(metrics[name]["status"] == "SUCCESS" for name in ("psnr", "ssim", "vmaf"))
        else "FAILED"
    )

    actual_container_bitrate = (
        distorted_info["size_bytes"] * 8 / distorted_info["duration"] / 1000
    )

    row = {
        "filename": filename,
        "codec": distorted_info["codec"],
        "target_video_bitrate_kbps": target_kbps,
        "actual_container_bitrate_kbps": round(actual_container_bitrate, 3),
        "video_stream_bitrate_kbps": (
            round(distorted_info["video_stream_bitrate"] / 1000, 3)
            if distorted_info["video_stream_bitrate"]
            else None
        ),
        "file_size_bytes": distorted_info["size_bytes"],
        "file_size_mb": round(distorted_info["size_bytes"] / 1_000_000, 3),
        "duration_seconds": distorted_info["duration"],
        "frames": distorted_info["frames"],
        "psnr_status": metrics["psnr"]["status"],
        "psnr_average_db": metrics["psnr"].get("average_db"),
        "psnr_frames": metrics["psnr"].get("per_frame_count"),
        "ssim_status": metrics["ssim"]["status"],
        "ssim_all": metrics["ssim"].get("all"),
        "ssim_frames": metrics["ssim"].get("per_frame_count"),
        "vmaf_status": metrics["vmaf"]["status"],
        "vmaf_model": model,
        "vmaf_mean": metrics["vmaf"].get("mean"),
        "vmaf_min": metrics["vmaf"].get("min"),
        "vmaf_max": metrics["vmaf"].get("max"),
        "vmaf_frames": metrics["vmaf"].get("per_frame_count"),
        "sample_status": sample_status,
    }

    return {"sample": row, "metrics": metrics, "video_info": distorted_info}


def build_ladder_summary(report: dict[str, Any]) -> dict[str, Any]:
    """Condense a full report into the rung list a downstream experiment needs.

    Only measured quantities survive here. A failed rung is retained with
    ``sample_status`` set, because a ladder with a hole is information, whereas
    a ladder with the hole deleted is a false claim of coverage.
    """
    rungs = []

    for index, row in enumerate(report["summary"], start=1):
        rungs.append(
            {
                "level": index,
                "filename": row["filename"],
                "target_video_bitrate_kbps": row["target_video_bitrate_kbps"],
                "measured_video_bitrate_kbps": row["video_stream_bitrate_kbps"],
                "measured_container_bitrate_kbps": row["actual_container_bitrate_kbps"],
                "duration_seconds": row["duration_seconds"],
                "frames": row["frames"],
                "psnr_average_db": row["psnr_average_db"],
                "ssim_all": row["ssim_all"],
                "vmaf_mean": row["vmaf_mean"],
                "vmaf_min": row["vmaf_min"],
                "sample_status": row["sample_status"],
            }
        )

    return {
        "experiment": report["experiment"],
        "source_report": _display_path(
            Path(report["output_dir"]) / "quality_ladder_report.json"
        ),
        "vmaf_model": report["vmaf_model"],
        "expected_frames": report["expected_frames"],
        "reference": {
            "codec": report["reference"]["codec"],
            "width": report["reference"]["width"],
            "height": report["reference"]["height"],
            "fps": report["reference"]["fps"],
            "frames": report["reference"]["frames"],
        },
        "measurement_status": (
            "MEASURED"
            if all(rung["sample_status"] == "SUCCESS" for rung in rungs)
            else "PARTIAL"
        ),
        "rungs": rungs,
    }


def export_ladder(
    *,
    manifest_path: Path | None = None,
    reference_path: Path | None = None,
    output_dir: Path | None = None,
    model: str = DEFAULT_MODEL,
    expected_frames: int | None = None,
    toolchain: Toolchain | None = None,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """Measure every rung, write the reports, and return the full report dict.

    ``output_dir`` must be empty or absent: an existing run is never overwritten,
    because a silently replaced report destroys the only evidence a reviewer has
    that the numbers came from these files.
    """
    say = progress or (lambda _message: None)

    manifest_path = Path(manifest_path) if manifest_path else DEFAULT_MANIFEST
    reference_path = Path(reference_path) if reference_path else DEFAULT_REFERENCE
    output_dir = Path(output_dir) if output_dir else DEFAULT_OUTPUT_DIR

    if not reference_path.is_file():
        raise LadderError(f"找不到参考视频：{reference_path}")

    if not manifest_path.is_file():
        raise LadderError(f"找不到码率阶梯清单：{manifest_path}")

    if output_dir.exists() and any(output_dir.iterdir()):
        raise LadderError(f"输出目录非空，为避免覆盖已有报告：{output_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    samples = manifest.get("samples") or []

    if not samples:
        raise LadderError(f"清单里没有任何档位：{manifest_path}")

    if expected_frames is None:
        expected_frames = manifest.get("expected_frames")

    tools = toolchain or load_toolchain()

    reference_info = probe_video(tools.ffprobe_path, reference_path)

    if expected_frames is not None and reference_info["frames"] != expected_frames:
        raise LadderError(
            f"参考视频帧数为 {reference_info['frames']}，与清单声明的 {expected_frames} 不符"
        )

    expected_fps = manifest.get("expected_fps")

    if expected_fps is not None and reference_info["fps"] != expected_fps:
        raise LadderError(
            f"参考视频帧率为 {reference_info['fps']}，与清单声明的 {expected_fps} 不符"
        )

    fps_expr = fps_expression(reference_info["fps"])

    output_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    details: list[dict[str, Any]] = []

    for sample in samples:
        result = evaluate_sample(
            tools.ffmpeg_path,
            tools.ffprobe_path,
            sample,
            reference_info,
            reference_path=reference_path,
            experiment_dir=manifest_path.parent,
            output_dir=output_dir,
            model=model,
            expected_frames=expected_frames,
            fps_expr=fps_expr,
            progress=say,
        )

        rows.append(result["sample"])
        details.append(result)

        say("\n该档位三项指标状态：")

        for name, metric in result["metrics"].items():
            say(f"{name}: {metric['status']}")

    rows.sort(key=lambda item: item["target_video_bitrate_kbps"], reverse=True)

    csv_path = output_dir / "quality_ladder_report.csv"

    with csv_path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0].keys()), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    json_path = output_dir / "quality_ladder_report.json"

    report = {
        "experiment": "HEVC bitrate ladder quality assessment",
        "reference": reference_info,
        "vmaf_model": model,
        "expected_frames": expected_frames,
        "manifest": _display_path(manifest_path),
        "output_dir": str(output_dir),
        "samples": details,
        "summary": rows,
    }

    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = build_ladder_summary(report)
    (output_dir / _LADDER_SUMMARY_NAME).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    report["paths"] = {
        "csv": str(csv_path),
        "json": str(json_path),
        "ladder_summary": str(output_dir / _LADDER_SUMMARY_NAME),
    }

    return report


__all__ = [
    "DEFAULT_MANIFEST",
    "DEFAULT_MODEL",
    "DEFAULT_OUTPUT_DIR",
    "DEFAULT_REFERENCE",
    "LadderError",
    "build_ladder_summary",
    "evaluate_sample",
    "export_ladder",
    "fps_expression",
    "probe_video",
    "validate_alignment",
]
