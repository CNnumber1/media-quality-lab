import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from media_quality_lab.core.toolchain import load_toolchain

REFERENCE = (
    PROJECT_ROOT
    / "data"
    / "reference"
    / "reference_720p_ffv1.mkv"
)

EXPERIMENT_DIR = PROJECT_ROOT / "data" / "experiments"
OUTPUT_DIR = EXPERIMENT_DIR
PASS_LOG_DIR = EXPERIMENT_DIR / "passlogs"

TARGET_BITRATES_KBPS = [1000, 500, 250, 180]
EXPECTED_WIDTH = 1280
EXPECTED_HEIGHT = 720
EXPECTED_PIXEL_FORMAT = "yuv420p"
EXPECTED_FRAMES = 969
EXPECTED_FPS = "30/1"

PRESET = "medium"

MANIFEST_PATH = EXPERIMENT_DIR / "hevc_ladder_manifest.json"


def run_command(command, label):
    print(f"\n========== {label} ==========")

    result = subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"{label}失败，FFmpeg 退出码：{result.returncode}"
        )


def probe_video(ffprobe_path, video_path):
    command = [
        str(ffprobe_path),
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
        str(video_path),
    ]

    result = subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"FFprobe 检查失败：{video_path}\n{result.stderr}"
        )

    data = json.loads(result.stdout)

    if not data.get("streams"):
        raise RuntimeError(f"没有找到视频流：{video_path}")

    return data


def main():
    if not REFERENCE.is_file():
        raise FileNotFoundError(
            f"找不到参考母版：{REFERENCE}"
        )

    if MANIFEST_PATH.exists():
        raise FileExistsError(
            f"实验清单已存在，为避免覆盖：{MANIFEST_PATH}"
        )

    EXPERIMENT_DIR.mkdir(parents=True, exist_ok=True)
    PASS_LOG_DIR.mkdir(parents=True, exist_ok=True)

    tools = load_toolchain()

    print("FFmpeg：", tools.ffmpeg_path)
    print("FFprobe：", tools.ffprobe_path)
    print("参考视频：", REFERENCE)

    # 先核验参考视频。
    reference_info = probe_video(
        tools.ffprobe_path,
        REFERENCE,
    )

    reference_stream = reference_info["streams"][0]
    reference_format = reference_info["format"]

    reference_frames = int(
        reference_stream["nb_read_frames"]
    )

    reference_duration = float(
        reference_format["duration"]
    )

    if reference_frames != EXPECTED_FRAMES:
        raise RuntimeError(
            f"参考帧数与已核验结果不一致："
            f"{reference_frames}"
        )

    if reference_stream["width"] != EXPECTED_WIDTH:
        raise RuntimeError("参考视频宽度不是 1280")

    if reference_stream["height"] != EXPECTED_HEIGHT:
        raise RuntimeError("参考视频高度不是 720")

    if reference_stream["pix_fmt"] != EXPECTED_PIXEL_FORMAT:
        raise RuntimeError("参考视频像素格式不符合预期")

    if reference_stream["avg_frame_rate"] != EXPECTED_FPS:
        raise RuntimeError(
            f"参考视频帧率异常：{reference_stream['avg_frame_rate']}"
        )

    print("\n参考视频核验通过。")
    print(f"帧数：{reference_frames}")
    print(f"帧率：{reference_stream['avg_frame_rate']}")
    print(f"时长：{reference_duration:.3f} 秒")

    output_files = [
        OUTPUT_DIR / f"hevc_{rate}k.mp4"
        for rate in TARGET_BITRATES_KBPS
    ]

    # 事先检查所有输出，避免部分覆盖已有实验。
    for output_path in output_files:
        if output_path.exists():
            raise FileExistsError(
                f"输出文件已经存在：{output_path}"
            )

    manifest_items = []

    # Both sequences are built from TARGET_BITRATES_KBPS, so lengths always match.
    for rate, output_path in zip(
        TARGET_BITRATES_KBPS,
        output_files,
        strict=False,
    ):
        stats_path = (
            PASS_LOG_DIR / f"hevc_{rate}k.stats"
        )

        if list(PASS_LOG_DIR.glob(stats_path.name + "*")):
            raise FileExistsError(
                f"编码统计文件已经存在：{stats_path}"
            )

        stats_relative = stats_path.relative_to(
            PROJECT_ROOT
        ).as_posix()

        bitrate_option = f"{rate}k"

        common_options = [
            str(tools.ffmpeg_path),
            "-hide_banner",
            "-y",
            "-i", str(REFERENCE),
            "-map", "0:v:0",
            "-an",
            "-sn",
            "-c:v", "libx265",
            "-preset", PRESET,
            "-b:v", bitrate_option,
            "-pix_fmt", EXPECTED_PIXEL_FORMAT,
            "-frames:v", str(reference_frames),
            "-fps_mode", "passthrough",
        ]

        # 第一遍：统计视频复杂度和码率分配信息。
        pass1_command = common_options + [
            "-x265-params",
            f"pass=1:stats={stats_relative}",
            "-f", "null",
            "NUL",
        ]

        run_command(
            pass1_command,
            f"HEVC {rate} kbps 第一遍编码",
        )

        # 第二遍：根据第一遍统计结果生成视频。
        pass2_command = common_options + [
            "-x265-params",
            f"pass=2:stats={stats_relative}",
            "-tag:v", "hvc1",
            "-movflags", "+faststart",
            str(output_path),
        ]

        run_command(
            pass2_command,
            f"HEVC {rate} kbps 第二遍编码",
        )

        # 验证输出的视频流。
        output_info = probe_video(
            tools.ffprobe_path,
            output_path,
        )

        stream = output_info["streams"][0]
        fmt = output_info["format"]

        frames = int(stream["nb_read_frames"])
        duration = float(fmt["duration"])
        size_bytes = output_path.stat().st_size

        if stream["codec_name"] != "hevc":
            raise RuntimeError(
                f"{output_path.name} 编码格式不是 HEVC"
            )

        if stream["width"] != EXPECTED_WIDTH:
            raise RuntimeError(
                f"{output_path.name} 分辨率宽度不符合预期"
            )

        if stream["height"] != EXPECTED_HEIGHT:
            raise RuntimeError(
                f"{output_path.name} 分辨率高度不符合预期"
            )

        if stream["pix_fmt"] != EXPECTED_PIXEL_FORMAT:
            raise RuntimeError(
                f"{output_path.name} 像素格式不符合预期"
            )

        if stream["avg_frame_rate"] != EXPECTED_FPS:
            raise RuntimeError(
                f"{output_path.name} 帧率不符合预期："
                f"{stream['avg_frame_rate']}"
            )

        if frames != reference_frames:
            raise RuntimeError(
                f"{output_path.name} 帧数不一致："
                f"{frames} vs {reference_frames}"
            )

        if abs(duration - reference_duration) > 0.05:
            raise RuntimeError(
                f"{output_path.name} 时长不一致："
                f"{duration} vs {reference_duration}"
            )

        record = {
            "filename": output_path.name,
            "codec": stream["codec_name"],
            "target_video_bitrate_kbps": rate,
            "width": stream["width"],
            "height": stream["height"],
            "pixel_format": stream["pix_fmt"],
            "fps": stream["avg_frame_rate"],
            "frames": frames,
            "duration_seconds": duration,
            "size_bytes": size_bytes,
            "stream_bit_rate_bps": stream.get("bit_rate"),
            "container_bit_rate_bps": fmt.get("bit_rate"),
            "estimated_container_bitrate_bps": round(
                size_bytes * 8 / duration
            ),
        }

        manifest_items.append(record)

        print("\n样本验证成功：")
        print(json.dumps(
            record,
            ensure_ascii=False,
            indent=2,
        ))

    manifest = {
        "experiment": "HEVC bitrate ladder",
        "reference": REFERENCE.name,
        "encoder": "libx265",
        "preset": PRESET,
        "pixel_format": EXPECTED_PIXEL_FORMAT,
        "expected_frames": reference_frames,
        "expected_fps": EXPECTED_FPS,
        "samples": manifest_items,
    }

    MANIFEST_PATH.write_text(
        json.dumps(
            manifest,
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    print("\n========== HEVC 码率梯度生成完成 ==========")

    for item in manifest_items:
        print(
            f"{item['filename']} | "
            f"目标码率 {item['target_video_bitrate_kbps']} kbps | "
            f"文件大小 {item['size_bytes']:,} bytes | "
            f"帧数 {item['frames']}"
        )

    print("\n实验清单：", MANIFEST_PATH)


if __name__ == "__main__":
    main()
