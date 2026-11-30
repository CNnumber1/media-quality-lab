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
VIDEO_PATH = OUTPUT_DIR / "synthetic_anomaly_test.mp4"
REPORT_PATH = OUTPUT_DIR / "synthetic_anomaly_test_report.json"


def create_synthetic_video():
    if VIDEO_PATH.exists():
        raise FileExistsError(
            f"测试视频已存在，为避免覆盖，停止执行：{VIDEO_PATH}"
        )

    command = [
        str(FFMPEG),
        "-hide_banner",
        "-loglevel", "error",
        "-y",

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
        "-c:v", "mpeg4",
        "-q:v", "3",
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
            "合成测试视频失败：\n" + (result.stderr or "")
        )

    print("人工测试视频创建成功：", VIDEO_PATH)


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    if not FFMPEG.is_file():
        raise FileNotFoundError(f"FFmpeg 不存在：{FFMPEG}")

    create_synthetic_video()

    print("\n开始分析人工异常视频……")

    result = analyze_video(
        video_path=VIDEO_PATH,
        ffmpeg_path=FFMPEG,
        timeout=600.0,
    )

    black_events = result["black_screen"]["events"]
    freeze_events = result["freeze"]["events"]

    # 黑屏预期区间：4～7 秒
    black_detected = any(
        event["end_seconds"] is not None
        and abs(event["start_seconds"] - 4.0) <= 0.20
        and abs(event["end_seconds"] - 7.0) <= 0.20
        for event in black_events
    )

    # 冻结预期区间：11～14 秒
    freeze_detected = any(
        event["end_seconds"] is not None
        and abs(event["start_seconds"] - 11.0) <= 0.20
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
            "black_interval_4_to_7_seconds": black_detected,
            "freeze_interval_11_to_14_seconds": freeze_detected,
        },
    }

    REPORT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n========== 人工异常检测结果 ==========")
    print("黑屏事件：")
    print(json.dumps(black_events, ensure_ascii=False, indent=2))

    print("\n冻结事件：")
    print(json.dumps(freeze_events, ensure_ascii=False, indent=2))

    print("\n========== 预期区间核验 ==========")
    print("4～7 秒黑屏检测：", "通过" if black_detected else "未通过")
    print("11～14 秒冻结检测：", "通过" if freeze_detected else "未通过")

    print("\n报告保存位置：", REPORT_PATH)

    if not black_detected or not freeze_detected:
        raise SystemExit("人工异常检测未完全通过，需要进一步排查。")

    print("\n人工异常检测全部通过。")


if __name__ == "__main__":
    main()
