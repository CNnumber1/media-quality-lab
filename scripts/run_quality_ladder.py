import csv
import json
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from media_quality_lab.core.toolchain import load_toolchain

REFERENCE = (
    PROJECT_ROOT / "data" / "reference"
    / "reference_720p_ffv1.mkv"
)

EXPERIMENT_DIR = PROJECT_ROOT / "data" / "experiments"

MANIFEST_PATH = EXPERIMENT_DIR / "hevc_ladder_manifest.json"

OUTPUT_DIR = (
    PROJECT_ROOT / "data" / "experiments"
    / "quality_metrics" / "hevc_ladder_v1"
)

MODEL = "version=vmaf_v0.6.1"
EXPECTED_FRAMES = 969
FPS = 30
TIMEOUT = 1200


def probe_video(ffprobe, path):
    command = [
        str(ffprobe),
        "-v", "error",
        "-count_frames",
        "-select_streams", "v:0",
        "-show_entries",
        (
            "stream=codec_name,width,height,pix_fmt,"
            "avg_frame_rate,nb_read_frames,bit_rate"
        ),
        "-show_entries",
        "format=duration,size,bit_rate",
        "-of", "json",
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
        raise RuntimeError(
            f"FFprobe 检查失败：{path}\n{result.stderr}"
        )

    data = json.loads(result.stdout)

    if not data.get("streams"):
        raise RuntimeError(f"没有视频流：{path}")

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
        "video_stream_bitrate": (
            int(stream["bit_rate"])
            if stream.get("bit_rate")
            else None
        ),
        "container_bitrate": (
            int(fmt["bit_rate"])
            if fmt.get("bit_rate")
            else None
        ),
    }


def validate_alignment(reference_info, distorted_info):
    keys = (
        "width",
        "height",
        "pixel_format",
        "fps",
        "frames",
    )

    for key in keys:
        if reference_info[key] != distorted_info[key]:
            raise RuntimeError(
                f"视频对齐失败：{key}："
                f"{reference_info[key]} vs {distorted_info[key]}"
            )

    if reference_info["frames"] != EXPECTED_FRAMES:
        raise RuntimeError("参考视频帧数不是 969")

    if abs(
        reference_info["duration"] - distorted_info["duration"]
    ) > 0.05:
        raise RuntimeError("视频时长不一致")


def extract_float(pattern, text):
    match = re.search(pattern, text, re.IGNORECASE)
    return float(match.group(1)) if match else None


def count_stat_frames(path):
    count = 0

    for line in path.read_text(
        encoding="utf-8",
        errors="replace",
    ).splitlines():
        if re.match(r"^\s*n:\s*\d+", line):
            count += 1

    return count


def run_metric(
    ffmpeg,
    name,
    distorted_path,
    metric_path,
    execution_log_path,
    metric_expression,
):
    metric_relative = metric_path.relative_to(
        PROJECT_ROOT
    ).as_posix()

    distorted_relative = distorted_path.relative_to(
        PROJECT_ROOT
    ).as_posix()

    reference_relative = REFERENCE.relative_to(
        PROJECT_ROOT
    ).as_posix()

    filter_graph = (
        f"[0:v]settb=AVTB,setpts=N/({FPS}*TB)[dist];"
        f"[1:v]settb=AVTB,setpts=N/({FPS}*TB)[ref];"
        f"[dist][ref]{metric_expression(metric_relative)}[out]"
    )

    command = [
        str(ffmpeg),
        "-hide_banner",
        "-nostats",
        "-loglevel", "info",
        "-i", distorted_relative,
        "-i", reference_relative,
        "-filter_complex", filter_graph,
        "-map", "[out]",
        "-an",
        "-sn",
        "-fps_mode", "passthrough",
        "-f", "null",
        "-",
    ]

    print(f"  正在计算 {name}……")

    try:
        result = subprocess.run(
            command,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT,
            check=False,
        )

    except subprocess.TimeoutExpired as error:
        detail = error.stderr or error.stdout or "计算超时"

        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")

        execution_log_path.write_text(
            detail,
            encoding="utf-8",
        )

        return {
            "status": "FAILED",
            "error": "FFmpeg 计算超时",
        }

    log_text = (
        (result.stdout or "")
        + "\n"
        + (result.stderr or "")
    )

    execution_log_path.write_text(
        log_text,
        encoding="utf-8",
    )

    if result.returncode != 0:
        return {
            "status": "FAILED",
            "error": f"FFmpeg 退出码：{result.returncode}",
        }

    if not metric_path.is_file() or metric_path.stat().st_size == 0:
        return {
            "status": "FAILED",
            "error": "指标文件不存在或为空",
        }

    return {
        "status": "SUCCESS",
        "log_text": log_text,
    }


def evaluate_sample(ffmpeg, ffprobe, sample, reference_info):
    filename = sample["filename"]
    distorted_path = EXPERIMENT_DIR / filename

    if not distorted_path.is_file():
        raise FileNotFoundError(distorted_path)

    distorted_info = probe_video(
        ffprobe,
        distorted_path,
    )

    validate_alignment(reference_info, distorted_info)

    sample_dir = OUTPUT_DIR / Path(filename).stem
    sample_dir.mkdir(parents=True, exist_ok=False)

    print(f"\n========== {filename} ==========")
    print(
        f"目标码率：{sample['target_video_bitrate_kbps']} kbps"
    )
    print(
        f"实际容器码率："
        f"{distorted_info['size_bytes'] * 8 / distorted_info['duration'] / 1000:.2f} kbps"
    )
    print(f"视频帧数：{distorted_info['frames']}")

    metrics = {}

    # PSNR
    psnr_file = sample_dir / "psnr_frames.log"
    psnr_log = sample_dir / "psnr_ffmpeg.log"

    psnr = run_metric(
        ffmpeg,
        "PSNR",
        distorted_path,
        psnr_file,
        psnr_log,
        lambda path: (
            f"psnr=stats_file={path}:stats_version=2:"
            "shortest=1:repeatlast=0"
        ),
    )

    if psnr["status"] == "SUCCESS":
        count = count_stat_frames(psnr_file)
        value = extract_float(
            r"average:([-+]?(?:\d+(?:\.\d*)?|\.\d+))",
            psnr["log_text"],
        )

        metrics["psnr"] = {
            "status": (
                "SUCCESS"
                if count == EXPECTED_FRAMES and value is not None
                else "FAILED_VALIDATION"
            ),
            "average_db": value,
            "per_frame_count": count,
            "stats_file": psnr_file.relative_to(
                PROJECT_ROOT
            ).as_posix(),
            "execution_log": psnr_log.relative_to(
                PROJECT_ROOT
            ).as_posix(),
        }
    else:
        metrics["psnr"] = psnr

    # SSIM
    ssim_file = sample_dir / "ssim_frames.log"
    ssim_log = sample_dir / "ssim_ffmpeg.log"

    ssim = run_metric(
        ffmpeg,
        "SSIM",
        distorted_path,
        ssim_file,
        ssim_log,
        lambda path: (
            f"ssim=stats_file={path}:"
            "shortest=1:repeatlast=0"
        ),
    )

    if ssim["status"] == "SUCCESS":
        count = count_stat_frames(ssim_file)
        value = extract_float(
            r"All:([-+]?(?:\d+(?:\.\d*)?|\.\d+))",
            ssim["log_text"],
        )

        metrics["ssim"] = {
            "status": (
                "SUCCESS"
                if count == EXPECTED_FRAMES and value is not None
                else "FAILED_VALIDATION"
            ),
            "all": value,
            "per_frame_count": count,
            "stats_file": ssim_file.relative_to(
                PROJECT_ROOT
            ).as_posix(),
            "execution_log": ssim_log.relative_to(
                PROJECT_ROOT
            ).as_posix(),
        }
    else:
        metrics["ssim"] = ssim

    # VMAF
    vmaf_file = sample_dir / "vmaf.json"
    vmaf_log = sample_dir / "vmaf_ffmpeg.log"

    vmaf = run_metric(
        ffmpeg,
        "VMAF",
        distorted_path,
        vmaf_file,
        vmaf_log,
        lambda path: (
            f"libvmaf=log_fmt=json:"
            f"log_path={path}:"
            f"model={MODEL}:"
            "n_threads=2:"
            "shortest=1:repeatlast=0"
        ),
    )

    if vmaf["status"] == "SUCCESS":
        try:
            vmaf_data = json.loads(
                vmaf_file.read_text(encoding="utf-8")
            )

            pooled = vmaf_data.get(
                "pooled_metrics", {}
            ).get("vmaf", {})

            frames = vmaf_data.get("frames", [])
            count = len(frames)
            mean = pooled.get("mean")

            status = (
                "SUCCESS"
                if count == EXPECTED_FRAMES and mean is not None
                else "FAILED_VALIDATION"
            )

            metrics["vmaf"] = {
                "status": status,
                "model": MODEL,
                "mean": mean,
                "min": pooled.get("min"),
                "max": pooled.get("max"),
                "per_frame_count": count,
                "json_file": vmaf_file.relative_to(
                    PROJECT_ROOT
                ).as_posix(),
                "execution_log": vmaf_log.relative_to(
                    PROJECT_ROOT
                ).as_posix(),
            }

        except (json.JSONDecodeError, OSError, TypeError) as error:
            metrics["vmaf"] = {
                "status": "FAILED",
                "error": str(error),
            }
    else:
        metrics["vmaf"] = vmaf

    sample_status = (
        "SUCCESS"
        if all(
            metrics[name]["status"] == "SUCCESS"
            for name in ("psnr", "ssim", "vmaf")
        )
        else "FAILED"
    )

    actual_container_bitrate = (
        distorted_info["size_bytes"] * 8
        / distorted_info["duration"] / 1000
    )

    row = {
        "filename": filename,
        "codec": distorted_info["codec"],
        "target_video_bitrate_kbps":
            sample["target_video_bitrate_kbps"],
        "actual_container_bitrate_kbps":
            round(actual_container_bitrate, 3),
        "video_stream_bitrate_kbps": (
            round(
                distorted_info["video_stream_bitrate"] / 1000,
                3,
            )
            if distorted_info["video_stream_bitrate"]
            else None
        ),
        "file_size_bytes": distorted_info["size_bytes"],
        "file_size_mb": round(
            distorted_info["size_bytes"] / 1_000_000,
            3,
        ),
        "duration_seconds": distorted_info["duration"],
        "frames": distorted_info["frames"],
        "psnr_status": metrics["psnr"]["status"],
        "psnr_average_db": metrics["psnr"].get("average_db"),
        "psnr_frames": metrics["psnr"].get("per_frame_count"),
        "ssim_status": metrics["ssim"]["status"],
        "ssim_all": metrics["ssim"].get("all"),
        "ssim_frames": metrics["ssim"].get("per_frame_count"),
        "vmaf_status": metrics["vmaf"]["status"],
        "vmaf_model": MODEL,
        "vmaf_mean": metrics["vmaf"].get("mean"),
        "vmaf_min": metrics["vmaf"].get("min"),
        "vmaf_max": metrics["vmaf"].get("max"),
        "vmaf_frames": metrics["vmaf"].get("per_frame_count"),
        "sample_status": sample_status,
    }

    return {
        "sample": row,
        "metrics": metrics,
        "video_info": distorted_info,
    }


def main():
    if not REFERENCE.is_file():
        raise FileNotFoundError(REFERENCE)

    if not MANIFEST_PATH.is_file():
        raise FileNotFoundError(MANIFEST_PATH)

    if OUTPUT_DIR.exists() and any(OUTPUT_DIR.iterdir()):
        raise FileExistsError(
            f"输出目录非空，为避免覆盖：{OUTPUT_DIR}"
        )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    tools = load_toolchain()

    manifest = json.loads(
        MANIFEST_PATH.read_text(encoding="utf-8")
    )

    reference_info = probe_video(
        tools.ffprobe_path,
        REFERENCE,
    )

    if reference_info["frames"] != EXPECTED_FRAMES:
        raise RuntimeError("参考视频帧数不正确")

    rows = []

    details = []

    # 四档样本逐一计算。
    for sample in manifest["samples"]:
        result = evaluate_sample(
            tools.ffmpeg_path,
            tools.ffprobe_path,
            sample,
            reference_info,
        )

        rows.append(result["sample"])
        details.append(result)

        print("\n该样本三项指标状态：")

        for name, metric in result["metrics"].items():
            print(f"{name}: {metric['status']}")

    # 按目标码率从高到低排序。
    rows.sort(
        key=lambda item: item["target_video_bitrate_kbps"],
        reverse=True,
    )

    fields = list(rows[0].keys())

    csv_path = OUTPUT_DIR / "quality_ladder_report.csv"

    with csv_path.open(
        "w",
        newline="",
        encoding="utf-8-sig",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fields,
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)

    json_path = OUTPUT_DIR / "quality_ladder_report.json"

    report = {
        "experiment": "HEVC bitrate ladder quality assessment",
        "reference": reference_info,
        "vmaf_model": MODEL,
        "expected_frames": EXPECTED_FRAMES,
        "samples": details,
        "summary": rows,
    }

    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n========== 四档码率实验汇总 ==========")

    for row in rows:
        print(
            f"{row['filename']} | "
            f"目标 {row['target_video_bitrate_kbps']} kbps | "
            f"实际容器码率 {row['actual_container_bitrate_kbps']} kbps | "
            f"PSNR {row['psnr_average_db']} dB | "
            f"SSIM {row['ssim_all']} | "
            f"VMAF {row['vmaf_mean']} | "
            f"状态 {row['sample_status']}"
        )

    print("\nCSV 报告：", csv_path)
    print("JSON 报告：", json_path)


if __name__ == "__main__":
    main()
