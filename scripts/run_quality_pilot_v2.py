from pathlib import Path
import json
import re
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.toolchain import load_toolchain

REFERENCE = (
    PROJECT_ROOT / "data" / "reference"
    / "reference_720p_ffv1.mkv"
)

DISTORTED = (
    PROJECT_ROOT / "data" / "experiments"
    / "hevc_500k.mp4"
)

OUTPUT_DIR = (
    PROJECT_ROOT / "data" / "experiments"
    / "quality_metrics" / "pilot_hevc_500k_v2"
)

MODEL = "version=vmaf_v0.6.1"
EXPECTED_FRAMES = 969
FPS = 30
TIMEOUT = 900


def probe_video(ffprobe, path):
    command = [
        str(ffprobe),
        "-v", "error",
        "-count_frames",
        "-select_streams", "v:0",
        "-show_entries",
        "stream=codec_name,width,height,pix_fmt,avg_frame_rate,nb_read_frames",
        "-show_entries", "format=duration,size,bit_rate",
        "-of", "json",
        str(path),
    ]

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(result.stderr)

    data = json.loads(result.stdout)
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
        "container_bitrate": fmt.get("bit_rate"),
    }


def run_metric(
    ffmpeg,
    name,
    metric_path,
    execution_log_path,
    metric_expression,
):
    """
    分离两种文件：
    metric_path：滤镜自己生成的逐帧统计或 JSON。
    execution_log_path：FFmpeg 标准输出和错误日志。
    """
    metric_relative = metric_path.relative_to(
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
        "-i", str(DISTORTED),
        "-i", str(REFERENCE),
        "-filter_complex", filter_graph,
        "-map", "[out]",
        "-an",
        "-sn",
        "-fps_mode", "passthrough",
        "-f", "null",
        "-",
    ]

    print(f"\n开始计算 {name}……")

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

    combined_log = (
        (result.stdout or "")
        + "\n"
        + (result.stderr or "")
    )

    # 单独保存 FFmpeg 执行日志，绝不覆盖指标文件。
    execution_log_path.write_text(
        combined_log,
        encoding="utf-8",
    )

    if result.returncode != 0:
        return {
            "status": "FAILED",
            "error": f"FFmpeg 退出码：{result.returncode}",
            "execution_log": str(execution_log_path),
        }

    if not metric_path.is_file():
        return {
            "status": "FAILED",
            "error": "FFmpeg 结束后没有生成指标文件",
            "execution_log": str(execution_log_path),
        }

    if metric_path.stat().st_size == 0:
        return {
            "status": "FAILED",
            "error": "指标文件为空",
            "execution_log": str(execution_log_path),
        }

    return {
        "status": "SUCCESS",
        "metric_path": str(metric_path),
        "execution_log": str(execution_log_path),
        "log_text": combined_log,
    }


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


def main():
    if not REFERENCE.is_file():
        raise FileNotFoundError(REFERENCE)

    if not DISTORTED.is_file():
        raise FileNotFoundError(DISTORTED)

    if OUTPUT_DIR.exists() and any(OUTPUT_DIR.iterdir()):
        raise FileExistsError(
            f"输出目录非空：{OUTPUT_DIR}"
        )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    tools = load_toolchain()

    ref_info = probe_video(
        tools.ffprobe_path,
        REFERENCE,
    )

    dis_info = probe_video(
        tools.ffprobe_path,
        DISTORTED,
    )

    # 输入基本属性检查。
    for key in (
        "width",
        "height",
        "pixel_format",
        "fps",
        "frames",
    ):
        if ref_info[key] != dis_info[key]:
            raise RuntimeError(
                f"输入不一致：{key}："
                f"{ref_info[key]} vs {dis_info[key]}"
            )

    if ref_info["frames"] != EXPECTED_FRAMES:
        raise RuntimeError("参考视频帧数不是 969")

    if abs(ref_info["duration"] - dis_info["duration"]) > 0.05:
        raise RuntimeError("参考与失真视频时长不一致")

    print("========== 输入对齐检查 ==========")
    print(json.dumps({
        "reference": ref_info,
        "distorted": dis_info,
        "alignment": "PASS",
    }, ensure_ascii=False, indent=2))

    metrics = {}

    # PSNR
    psnr_path = OUTPUT_DIR / "psnr_frames.log"
    psnr_execution_log = OUTPUT_DIR / "psnr_ffmpeg.log"

    psnr = run_metric(
        tools.ffmpeg_path,
        "PSNR",
        psnr_path,
        psnr_execution_log,
        lambda path: (
            f"psnr=stats_file={path}:stats_version=2:"
            "shortest=1:repeatlast=0"
        ),
    )

    if psnr["status"] == "SUCCESS":
        metrics["psnr"] = {
            "status": "SUCCESS",
            "average_db": extract_float(
                r"average:([-+]?(?:\d+(?:\.\d*)?|\.\d+))",
                psnr["log_text"],
            ),
            "per_frame_count": count_stat_frames(psnr_path),
            "stats_file": str(psnr_path),
            "execution_log": str(psnr_execution_log),
        }
    else:
        metrics["psnr"] = psnr

    # SSIM
    ssim_path = OUTPUT_DIR / "ssim_frames.log"
    ssim_execution_log = OUTPUT_DIR / "ssim_ffmpeg.log"

    ssim = run_metric(
        tools.ffmpeg_path,
        "SSIM",
        ssim_path,
        ssim_execution_log,
        lambda path: (
            f"ssim=stats_file={path}:"
            "shortest=1:repeatlast=0"
        ),
    )

    if ssim["status"] == "SUCCESS":
        metrics["ssim"] = {
            "status": "SUCCESS",
            "all": extract_float(
                r"All:([-+]?(?:\d+(?:\.\d*)?|\.\d+))",
                ssim["log_text"],
            ),
            "per_frame_count": count_stat_frames(ssim_path),
            "stats_file": str(ssim_path),
            "execution_log": str(ssim_execution_log),
        }
    else:
        metrics["ssim"] = ssim

    # VMAF：JSON 和 FFmpeg 执行日志使用不同路径。
    vmaf_path = OUTPUT_DIR / "vmaf.json"
    vmaf_execution_log = OUTPUT_DIR / "vmaf_ffmpeg.log"

    vmaf = run_metric(
        tools.ffmpeg_path,
        "VMAF",
        vmaf_path,
        vmaf_execution_log,
        lambda path: (
            f"libvmaf=log_fmt=json:"
            f"log_path={path}:"
            f"model={MODEL}:"
            "n_threads=2:"
            "shortest=1:repeatlast=0"
        ),
    )

    if vmaf["status"] == "SUCCESS":
        vmaf_data = json.loads(
            vmaf_path.read_text(encoding="utf-8")
        )

        pooled = vmaf_data.get(
            "pooled_metrics", {}
        ).get("vmaf", {})

        frame_data = vmaf_data.get("frames", [])

        metrics["vmaf"] = {
            "status": "SUCCESS",
            "model": MODEL,
            "mean": pooled.get("mean"),
            "min": pooled.get("min"),
            "max": pooled.get("max"),
            "per_frame_count": len(frame_data),
            "json_file": str(vmaf_path),
            "execution_log": str(vmaf_execution_log),
        }
    else:
        metrics["vmaf"] = vmaf

    report = {
        "experiment": "HEVC 500 kbps quality pilot v2",
        "reference": ref_info,
        "distorted": dis_info,
        "alignment": "PASS",
        "expected_frames": EXPECTED_FRAMES,
        "metrics": metrics,
    }

    report_path = OUTPUT_DIR / "quality_pilot_report.json"

    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n========== 画质评价结果 ==========")
    print(json.dumps(
        metrics,
        ensure_ascii=False,
        indent=2,
    ))

    print("\n========== 输出文件 ==========")

    for path in sorted(OUTPUT_DIR.iterdir()):
        print(f"{path.name}: {path.stat().st_size:,} bytes")

    print("\n实验报告：", report_path)


if __name__ == "__main__":
    main()
