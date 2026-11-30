from pathlib import Path
import json
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.video_analyzer import analyze_video


FFMPEG = Path(
    r"D:\test\ffmpeg-2025-05-15-git-12b853530a-essentials_build\ffmpeg-2025-05-15-git-12b853530a-essentials_build\bin\ffmpeg.exe"
)

OUTPUT_DIR = PROJECT_ROOT / "data" / "inspection_samples" / "bitrate_audit"

VIDEO_PATH = OUTPUT_DIR / "synthetic_anomaly_test_lossless.mkv"

REPORT_PATH = (
    OUTPUT_DIR / "synthetic_anomaly_test_lossless_report.json"
)


def create_video():
    if VIDEO_PATH.exists():
        raise FileExistsError(f"文件已存在：{VIDEO_PATH}")

    command = [
        str(FFMPEG),
        "-hide_banner",
        "-loglevel", "error",

        "-f", "lavfi",
        "-i", "testsrc2=size=320x240:rate=25:duration=4",

        "-f", "lavfi",
        "-i", "color=c=black:s=320x240:r=25:d=3",

        "-f", "lavfi",
        "-i", "testsrc2=size=320x240:rate=25:duration=4",

        "-f", "lavfi",
        "-i", "testsrc2=size=320x240:rate=25:duration=3",

        "-filter_complex",
        (
            "[2:v]tpad=stop_mode=clone:stop_duration=3[freeze];"
            "[0:v][1:v][freeze][3:v]"
            "concat=n=4:v=1:a=0[outv]"
        ),

        "-map", "[outv]",
        "-an",
        "-c:v", "ffv1",
        "-level", "3",
        "-pix_fmt", "yuv420p",
        str(VIDEO_PATH),
    ]

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(
            "无损测试视频生成失败：\n" + (result.stderr or "")
        )

    print("无损测试视频创建成功：", VIDEO_PATH)


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    if not FFMPEG.is_file():
        raise FileNotFoundError(f"FFmpeg 不存在：{FFMPEG}")

    create_video()

    print("\n开始分析无损测试视频……")

    result = analyze_video(
        video_path=VIDEO_PATH,
        ffmpeg_path=FFMPEG,
        timeout=600.0,
    )

    black_events = result["black_screen"]["events"]
    freeze_events = result["freeze"]["events"]

    black_pass = any(
        event["end_seconds"] is not None
        and abs(event["start_seconds"] - 4.0) <= 0.20
        and abs(event["end_seconds"] - 7.0) <= 0.20
        for event in black_events
    )

    # tpad 克隆的是 4 秒动态片段的最后一帧。
    # 25 FPS 下最后一帧时间戳约为 10.96 秒。
    freeze_pass = any(
        event["end_seconds"] is not None
        and 10.76 <= event["start_seconds"] <= 11.16
        and abs(event["end_seconds"] - 14.0) <= 0.20
        for event in freeze_events
    )

    report = {
        "filename": VIDEO_PATH.name,
        "analysis_status": result["analysis_status"],
        "black_screen": result["black_screen"],
        "freeze": result["freeze"],
        "blur": result["blur"],
        "signal_stats": result["signal_stats"],
        "expected_checks": {
            "black_interval_4_to_7_seconds": black_pass,
            "freeze_interval_around_10_96_to_14_seconds": freeze_pass,
        },
    }

    REPORT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n========== 无损测试结果 ==========")
    print("黑屏事件：")
    print(json.dumps(black_events, ensure_ascii=False, indent=2))

    print("\n冻结事件：")
    print(json.dumps(freeze_events, ensure_ascii=False, indent=2))

    print("\n========== 预期区间核验 ==========")
    print("4～7 秒黑屏：", "通过" if black_pass else "未通过")
    print("约 10.96～14 秒冻结：", "通过" if freeze_pass else "未通过")

    print("\n报告保存位置：", REPORT_PATH)

    if not black_pass or not freeze_pass:
        raise SystemExit("无损测试未完全通过，需要继续排查。")

    print("\n无损测试全部通过。")


if __name__ == "__main__":
    main()
