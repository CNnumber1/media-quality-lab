from pathlib import Path
import json
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.video_analyzer import analyze_video


FFMPEG_PATH = Path(
    r"D:\test\ffmpeg-2025-05-15-git-12b853530a-essentials_build\ffmpeg-2025-05-15-git-12b853530a-essentials_build\bin\ffmpeg.exe"
)

VIDEO_FILES = [
    PROJECT_ROOT / "data" / "input" / "11月23日.mp4",
    PROJECT_ROOT / "data" / "input" / "081b8939626d92d46e1d6de44a71e690.mov",
]

OUTPUT_PATH = (
    PROJECT_ROOT
    / "data"
    / "inspection_samples"
    / "bitrate_audit"
    / "video_analysis_report.json"
)


def main():
    if not FFMPEG_PATH.is_file():
        raise FileNotFoundError(f"FFmpeg 不存在：{FFMPEG_PATH}")

    results = []

    for index, video_path in enumerate(VIDEO_FILES, start=1):
        print(f"\n[{index}/{len(VIDEO_FILES)}] 分析：{video_path.name}")

        if not video_path.is_file():
            print(f"文件不存在：{video_path}")
            results.append({
                "filename": video_path.name,
                "analysis_status": "FAILED",
                "error": "视频文件不存在",
            })
            continue

        try:
            result = analyze_video(
                video_path=video_path,
                ffmpeg_path=FFMPEG_PATH,
                timeout=600.0,
            )
            results.append(result)

            print("分析成功")
            print("黑屏事件：", result["black_screen"]["event_count"])
            print("冻结事件：", result["freeze"]["event_count"])
            print("模糊抽样帧数：", result["blur"]["sampled_frames"])
            print("信号统计帧数：", result["signal_stats"]["sampled_frames"])

        except Exception as error:
            print(f"分析失败：{type(error).__name__}: {error}")
            results.append({
                "filename": video_path.name,
                "analysis_status": "FAILED",
                "error": f"{type(error).__name__}: {error}",
            })

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)

    OUTPUT_PATH.write_text(
        json.dumps(results, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n========== 分析汇总 ==========")

    for result in results:
        print(f"\n文件：{result['filename']}")

        if result["analysis_status"] != "SUCCESS":
            print("状态：FAILED")
            print("原因：", result.get("error"))
            continue

        print(json.dumps({
            "analysis_status": result["analysis_status"],
            "black_screen": result["black_screen"],
            "freeze": result["freeze"],
            "blur": result["blur"],
            "signal_stats": result["signal_stats"],
        }, ensure_ascii=False, indent=2))

    print("\n分析报告已保存：")
    print(OUTPUT_PATH)


if __name__ == "__main__":
    main()
