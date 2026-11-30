from pathlib import Path
import json
import re
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.toolchain import load_toolchain


REFERENCE = (
    PROJECT_ROOT
    / "data"
    / "reference"
    / "reference_720p_ffv1.mkv"
)

DISTORTED = (
    PROJECT_ROOT
    / "data"
    / "experiments"
    / "hevc_500k.mp4"
)

MANIFEST = (
    PROJECT_ROOT
    / "data"
    / "experiments"
    / "hevc_ladder_manifest.json"
)

OUTPUT_DIR = (
    PROJECT_ROOT
    / "data"
    / "experiments"
    / "quality_metrics"
    / "pilot_hevc_500k"
)

MODEL = "version=vmaf_v0.6.1"
TIMEOUT = 900


def probe_video(ffprobe, path):
    command = [
        str(ffprobe),
        "-v", "error",
        "-count_frames",
        "-select_streams", "v:0",
        "-show_entries",
        (
            "stream=codec_name,width,height,pix_fmt,"
            "avg_frame_rate,nb_read_frames"
        ),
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
        "container_bitrate": int(fmt["bit_rate"])
        if fmt.get("bit_rate") else None,
    }


def validate_inputs(reference_info, distorted_info):
    keys = [
        "width",
        "height",
        "pixel_format",
        "fps",
        "frames",
    ]

    for key in keys:
        if reference_info[key] != distorted_info[key]:
            raise RuntimeError(
                f"参考与失真视频不一致：{key} | "
                f"{reference_info[key]} vs {distorted_info[key]}"
            )

    if abs(
        reference_info["duration"] - distorted_info["duration"]
    ) > 0.05:
        raise RuntimeError("参考视频与失真视频时长不一致")


def run_metric(ffmpeg, name, filter_expression, output_log):
    relative_log = output_log.relative_to(
        PROJECT_ROOT
    ).as_posix()

    filter_graph = (
        "[0:v]settb=AVTB,setpts=PTS-STARTPTS[dist];"
        "[1:v]settb=AVTB,setpts=PTS-STARTPTS[ref];"
        f"[dist][ref]{filter_expression(relative_log)}[out]"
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
        "-f", "null",
        "-",
    ]

    print(f"\n开始计算 {name}……")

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
        detail = "计算超时"
        output_log.write_text(detail, encoding="utf-8")
        return {
            "status": "FAILED",
            "error": detail,
        }

    combined_log = (
        (result.stdout or "")
        + "\n"
        + (result.stderr or "")
    )

    output_log.write_text(
        combined_log,
        encoding="utf-8",
    )

    if result.returncode != 0:
        return {
            "status": "FAILED",
            "error": (
                f"FFmpeg 退出码 {result.returncode}，"
                f"详细日志：{output_log}"
            ),
        }

    return {
        "status": "SUCCESS",
        "summary_log": str(output_log),
        "log_text": combined_log,
    }


def extract_number(pattern, text):
    match = re.search(pattern, text, re.IGNORECASE)

    if not match:
        return None

    return float(match.group(1))


def main():
    if not REFERENCE.is_file():
        raise FileNotFoundError(f"参考视频不存在：{REFERENCE}")

    if not DISTORTED.is_file():
        raise FileNotFoundError(f"失真视频不存在：{DISTORTED}")

    if not MANIFEST.is_file():
        raise FileNotFoundError(f"实验清单不存在：{MANIFEST}")

    if OUTPUT_DIR.exists() and any(OUTPUT_DIR.iterdir()):
        raise FileExistsError(
            f"试验输出目录非空，为避免覆盖：{OUTPUT_DIR}"
        )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    tools = load_toolchain()

    manifest = json.loads(
        MANIFEST.read_text(encoding="utf-8")
    )

    if not any(
        item.get("filename") == DISTORTED.name
        for item in manifest.get("samples", [])
    ):
        raise RuntimeError("500 kbps 样本未登记在实验清单中")

    reference_info = probe_video(
        tools.ffprobe_path,
        REFERENCE,
    )

    distorted_info = probe_video(
        tools.ffprobe_path,
        DISTORTED,
    )

    validate_inputs(reference_info, distorted_info)

    print("========== 输入视频对齐检查 ==========")
    print(json.dumps({
        "reference": reference_info,
        "distorted": distorted_info,
        "alignment": "PASS",
    }, ensure_ascii=False, indent=2))

    metrics = {}

    # PSNR
    psnr_log = OUTPUT_DIR / "psnr_frames.log"

    psnr_result = run_metric(
        tools.ffmpeg_path,
        "PSNR",
        lambda path: (
            f"psnr=stats_file={path}:stats_version=2"
        ),
        psnr_log,
    )

    if psnr_result["status"] == "SUCCESS":
        metrics["psnr"] = {
            "status": "SUCCESS",
            "average_db": extract_number(
                r"average:([-+]?(?:\d+(?:\.\d*)?|\.\d+))",
                psnr_result["log_text"],
            ),
            "stats_file": str(psnr_log),
            "summary_log": psnr_result["summary_log"],
        }
    else:
        metrics["psnr"] = psnr_result

    # SSIM
    ssim_log = OUTPUT_DIR / "ssim_frames.log"

    ssim_result = run_metric(
        tools.ffmpeg_path,
        "SSIM",
        lambda path: f"ssim=stats_file={path}",
        ssim_log,
    )

    if ssim_result["status"] == "SUCCESS":
        metrics["ssim"] = {
            "status": "SUCCESS",
            "all": extract_number(
                r"All:([-+]?(?:\d+(?:\.\d*)?|\.\d+))",
                ssim_result["log_text"],
            ),
            "summary_log": ssim_result["summary_log"],
        }
    else:
        metrics["ssim"] = ssim_result

    # VMAF
    vmaf_log = OUTPUT_DIR / "vmaf.json"
    vmaf_summary_log = OUTPUT_DIR / "vmaf_summary.log"

    vmaf_result = run_metric(
        tools.ffmpeg_path,
        "VMAF",
        lambda path: (
            f"libvmaf=log_fmt=json:"
            f"log_path={path}:"
            f"model={MODEL}:"
            "n_threads=2"
        ),
        vmaf_summary_log,
    )

    if vmaf_result["status"] == "SUCCESS":
        if not vmaf_log.is_file():
            metrics["vmaf"] = {
                "status": "FAILED",
                "error": "FFmpeg 成功结束，但没有生成 VMAF JSON",
                "summary_log": str(vmaf_summary_log),
            }
        else:
            vmaf_data = json.loads(
                vmaf_log.read_text(encoding="utf-8")
            )

            pooled = vmaf_data.get(
                "pooled_metrics", {}
            ).get("vmaf", {})

            metrics["vmaf"] = {
                "status": "SUCCESS",
                "model": MODEL,
                "mean": pooled.get("mean"),
                "min": pooled.get("min"),
                "max": pooled.get("max"),
                "log_json": str(vmaf_log),
                "summary_log": str(vmaf_summary_log),
            }
    else:
        metrics["vmaf"] = vmaf_result

    report = {
        "experiment": "HEVC 500 kbps quality pilot",
        "reference_file": REFERENCE.name,
        "distorted_file": DISTORTED.name,
        "reference_info": reference_info,
        "distorted_info": distorted_info,
        "alignment": "PASS",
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

    print("\n实验报告：", report_path)

    print("\n========== 各指标状态 ==========")

    for name, result in metrics.items():
        print(f"{name}: {result['status']}")


if __name__ == "__main__":
    main()
