"""Command-line entry point.

Two things live here, on purpose kept apart:

* the batch pipeline (``main``) - scans ``data/input`` (non-recursive), runs three
  independent pipelines for each video (metadata probing, rule-based quality
  inspection, anomaly analysis) and writes ``video_report.csv``,
  ``quality_report.csv`` and ``anomaly_report.csv`` into ``data/output``;
* the dispatcher (``cli``) - parses subcommands and routes them. Subcommands that
  only read configuration, such as ``profile validate``, live in
  ``media_quality_lab.commands`` and never touch FFmpeg.

Running the tool with no subcommand keeps the original batch behaviour, so
existing scripts and the recorded baseline console output keep working.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence

from .analysis.video_analyzer import analyze_video
from .commands.profile import EXIT_OK, run_validate
from .core.probe import probe_video
from .core.quality_analyzer import analyze_quality, load_quality_rules
from .core.scanner import scan_videos
from .core.toolchain import load_toolchain
from .paths import INPUT_DIR, OUTPUT_DIR
from .reporting.reporter import export_to_csv

VIDEO_REPORT_PATH = OUTPUT_DIR / "video_report.csv"
QUALITY_REPORT_PATH = OUTPUT_DIR / "quality_report.csv"
ANOMALY_REPORT_PATH = OUTPUT_DIR / "anomaly_report.csv"

ANALYSIS_TIMEOUT_SECONDS = 600.0

CHECK_NAMES = (
    "allowed_extensions",
    "video_stream",
    "resolution",
    "frame_rate",
    "duration",
    "audio_stream",
    "video_codec",
    "video_bitrate",
)


def csv_value(value):
    """将复杂值转换成适合 CSV 的字符串。"""
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False)
    return value


def flatten_quality_result(result):
    """将质量检测结果展开为 CSV 的一行。"""
    row = {
        "filename": result["filename"],
        "overall_status": result["overall_status"],
        "pass_count": result["pass_count"],
        "warning_count": result["warning_count"],
        "fail_count": result["fail_count"],
        "inspection_error": "",
    }

    checks = {
        item["check"]: item
        for item in result.get("checks", [])
    }

    for name in CHECK_NAMES:
        item = checks.get(name, {})

        row[f"{name}_status"] = item.get("status", "NOT_RUN")
        row[f"{name}_actual"] = csv_value(item.get("actual", ""))
        row[f"{name}_expected"] = csv_value(item.get("expected", ""))
        row[f"{name}_message"] = item.get("message", "未执行")

    return row


def make_failed_quality_row(filename, error):
    """媒体解析失败时生成明确的 FAIL 记录。"""
    row = {
        "filename": filename,
        "overall_status": "FAIL",
        "pass_count": 0,
        "warning_count": 0,
        "fail_count": 1,
        "inspection_error": f"媒体解析失败：{error}",
    }

    for name in CHECK_NAMES:
        row[f"{name}_status"] = "NOT_RUN"
        row[f"{name}_actual"] = ""
        row[f"{name}_expected"] = ""
        row[f"{name}_message"] = "媒体解析失败，未执行质检"

    return row


def make_quality_error_row(filename, error):
    """质量规则执行失败时，不误判成媒体解析失败。"""
    row = {
        "filename": filename,
        "overall_status": "NOT_EVALUATED",
        "pass_count": 0,
        "warning_count": 0,
        "fail_count": 0,
        "inspection_error": f"质检执行失败：{error}",
    }

    for name in CHECK_NAMES:
        row[f"{name}_status"] = "NOT_RUN"
        row[f"{name}_actual"] = ""
        row[f"{name}_expected"] = ""
        row[f"{name}_message"] = "质检引擎执行失败，未完成判定"

    return row


def flatten_anomaly_result(result):
    """将视频异常分析结果展开为 CSV 的一行。"""
    black = result.get("black_screen") or {}
    freeze = result.get("freeze") or {}
    blur = result.get("blur") or {}
    signal = result.get("signal_stats") or {}

    return {
        "filename": result["filename"],
        "analysis_status": result.get("analysis_status", "UNKNOWN"),

        "black_screen_detected": black.get("detected", False),
        "black_screen_event_count": black.get("event_count", 0),
        "black_screen_total_duration_seconds":
            black.get("total_duration_seconds", 0),
        "black_screen_events_json": json.dumps(
            black.get("events", []),
            ensure_ascii=False,
        ),

        "freeze_detected": freeze.get("detected", False),
        "freeze_event_count": freeze.get("event_count", 0),
        "freeze_total_duration_seconds":
            freeze.get("total_duration_seconds", 0),
        "freeze_events_json": json.dumps(
            freeze.get("events", []),
            ensure_ascii=False,
        ),

        "blur_sample_fps": blur.get("sample_fps"),
        "blur_sampled_frames": blur.get("sampled_frames", 0),
        "blur_score_mean": blur.get("score_mean"),
        "blur_score_min": blur.get("score_min"),
        "blur_score_max": blur.get("score_max"),
        "blur_metric": blur.get("metric", ""),

        "signal_sampled_frames": signal.get("sampled_frames", 0),
        "yavg_mean": signal.get("yavg_mean"),
        "ymin_min": signal.get("ymin_min"),
        "ymax_max": signal.get("ymax_max"),
        "uavg_mean": signal.get("uavg_mean"),
        "vavg_mean": signal.get("vavg_mean"),

        "analysis_error": "",
    }


def make_failed_anomaly_row(filename, error):
    """异常分析失败时生成一条独立记录。"""
    return {
        "filename": filename,
        "analysis_status": "FAILED",

        "black_screen_detected": False,
        "black_screen_event_count": 0,
        "black_screen_total_duration_seconds": 0,
        "black_screen_events_json": "[]",

        "freeze_detected": False,
        "freeze_event_count": 0,
        "freeze_total_duration_seconds": 0,
        "freeze_events_json": "[]",

        "blur_sample_fps": None,
        "blur_sampled_frames": 0,
        "blur_score_mean": None,
        "blur_score_min": None,
        "blur_score_max": None,
        "blur_metric": "",

        "signal_sampled_frames": 0,
        "yavg_mean": None,
        "ymin_min": None,
        "ymax_max": None,
        "uavg_mean": None,
        "vavg_mean": None,

        "analysis_error": str(error),
    }


def export_report(label, results, output_path):
    """安全导出一份 CSV 报告。"""
    if not results:
        print(f"{label}：没有可导出的记录")
        return False

    try:
        report_file = export_to_csv(results, output_path)
        print(f"{label}已生成：{report_file.resolve()}")
        return True
    except Exception as error:
        print(f"{label}导出失败：{error}")
        return False


def main():
    print("=" * 65)
    print("                     Media Quality Lab")
    print("                  短视频平台上传质检系统")
    print("=" * 65)

    # 1. 扫描输入目录
    try:
        videos = scan_videos(INPUT_DIR)
    except (FileNotFoundError, NotADirectoryError) as error:
        print(f"目录扫描失败：{error}")
        return

    if not videos:
        print("没有发现视频文件。")
        return

    print(f"\n发现 {len(videos)} 个视频。")
    print("开始媒体解析、规则质检和视频异常分析。\n")

    # 2. 加载规则
    try:
        rules_config = load_quality_rules()
    except Exception as error:
        print(f"质量规则加载失败：{error}")
        return

    # 3. 加载媒体工具链
    try:
        toolchain = load_toolchain()
    except Exception as error:
        print(f"媒体工具链加载失败：{error}")
        return

    print(f"FFmpeg：{toolchain.ffmpeg_path}")
    print(f"FFprobe：{toolchain.ffprobe_path}")

    metadata_results = []
    quality_results = []
    anomaly_results = []

    failed_files = []
    quality_errors = []
    anomaly_errors = []

    # 4. 逐个视频执行三条独立处理流程
    for index, video in enumerate(videos, start=1):
        print("\n" + "-" * 65)
        print(f"[{index}/{len(videos)}] 正在处理：{video.name}")

        metadata = None

        # 4.1 媒体元数据解析
        try:
            metadata = probe_video(
                video,
                ffprobe_path=toolchain.ffprobe_path,
            )

            metadata_results.append(metadata)

            print(
                f"  媒体解析成功 | "
                f"{metadata.get('video_codec')} | "
                f"{metadata.get('width')}x{metadata.get('height')} | "
                f"{metadata.get('fps')} FPS"
            )

        except Exception as error:
            failed_files.append({
                "filename": video.name,
                "error": str(error),
            })
            print(f"  媒体解析失败 | {error}")

        # 4.2 规则质检
        if metadata is not None:
            try:
                quality = analyze_quality(metadata, rules_config)
                quality_row = flatten_quality_result(quality)
                quality_results.append(quality_row)

                print(
                    f"  规则质检 | {quality['overall_status']} | "
                    f"PASS: {quality['pass_count']} | "
                    f"WARNING: {quality['warning_count']} | "
                    f"FAIL: {quality['fail_count']}"
                )

            except Exception as error:
                quality_results.append(
                    make_quality_error_row(video.name, error)
                )
                quality_errors.append({
                    "filename": video.name,
                    "error": str(error),
                })
                print(f"  规则质检执行失败 | {error}")

        else:
            quality_results.append(
                make_failed_quality_row(
                    video.name,
                    failed_files[-1]["error"],
                )
            )
            print("  规则质检 | FAIL（媒体解析失败，无法检查）")

        # 4.3 视频异常分析
        # 独立于 FFprobe，即使元数据解析失败也尝试执行。
        try:
            anomaly = analyze_video(
                video_path=video,
                ffmpeg_path=toolchain.ffmpeg_path,
                timeout=ANALYSIS_TIMEOUT_SECONDS,
            )

            anomaly_row = flatten_anomaly_result(anomaly)
            anomaly_results.append(anomaly_row)

            print(
                f"  异常分析成功 | "
                f"黑屏事件: {anomaly['black_screen']['event_count']} | "
                f"冻结事件: {anomaly['freeze']['event_count']} | "
                f"模糊抽样: {anomaly['blur']['sampled_frames']} 帧"
            )

        except Exception as error:
            anomaly_results.append(
                make_failed_anomaly_row(video.name, error)
            )
            anomaly_errors.append({
                "filename": video.name,
                "error": str(error),
            })
            print(f"  视频异常分析失败 | {error}")

    # 5. 导出三类报告
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("\n" + "=" * 65)
    print("                       报告导出")
    print("=" * 65)

    export_report(
        "媒体信息报告",
        metadata_results,
        VIDEO_REPORT_PATH,
    )

    export_report(
        "质量检测报告",
        quality_results,
        QUALITY_REPORT_PATH,
    )

    export_report(
        "视频异常分析报告",
        anomaly_results,
        ANOMALY_REPORT_PATH,
    )

    # 6. 汇总规则质检状态
    quality_status_counts = {
        "PASS": 0,
        "WARNING": 0,
        "FAIL": 0,
        "NOT_EVALUATED": 0,
    }

    for item in quality_results:
        status = item["overall_status"]
        if status in quality_status_counts:
            quality_status_counts[status] += 1

    anomaly_success = sum(
        1 for item in anomaly_results
        if item["analysis_status"] == "SUCCESS"
    )

    anomaly_failed = sum(
        1 for item in anomaly_results
        if item["analysis_status"] != "SUCCESS"
    )

    black_event_count = sum(
        item["black_screen_event_count"]
        for item in anomaly_results
    )

    freeze_event_count = sum(
        item["freeze_event_count"]
        for item in anomaly_results
    )

    # 7. 最终统计
    print("\n" + "=" * 65)
    print("                       批量处理完成")
    print("=" * 65)

    print(f"视频总数：{len(videos)}")

    print("\n【媒体解析】")
    print(f"解析成功：{len(metadata_results)}")
    print(f"解析失败：{len(failed_files)}")

    print("\n【规则质检】")
    print(f"PASS：{quality_status_counts['PASS']}")
    print(f"WARNING：{quality_status_counts['WARNING']}")
    print(f"FAIL：{quality_status_counts['FAIL']}")
    print(f"未完成判定：{quality_status_counts['NOT_EVALUATED']}")

    print("\n【视频异常分析】")
    print(f"分析成功：{anomaly_success}")
    print(f"分析失败：{anomaly_failed}")
    print(f"黑屏事件总数：{black_event_count}")
    print(f"冻结事件总数：{freeze_event_count}")

    print("\n报告输出目录：")
    print(OUTPUT_DIR)

    if failed_files:
        print("\n媒体解析失败列表：")
        for item in failed_files:
            print(f"- {item['filename']}: {item['error']}")

    if quality_errors:
        print("\n规则质检错误列表：")
        for item in quality_errors:
            print(f"- {item['filename']}: {item['error']}")

    if anomaly_errors:
        print("\n视频异常分析错误列表：")
        for item in anomaly_errors:
            print(f"- {item['filename']}: {item['error']}")


def build_parser() -> argparse.ArgumentParser:
    """The command surface, in one place so ``--help`` cannot drift from reality."""
    parser = argparse.ArgumentParser(
        prog="media-quality-lab",
        description=(
            "Batch inspection of upload-ready videos, plus configuration tooling "
            "that never decodes media."
        ),
        epilog=(
            "With no subcommand the batch pipeline runs over data/input, as before. "
            "Commands that only read configuration never invoke FFmpeg or FFprobe."
        ),
    )
    subcommands = parser.add_subparsers(dest="command", metavar="COMMAND")

    profile = subcommands.add_parser(
        "profile",
        help="work with quality profiles (configuration only, no media)",
    )
    profile_commands = profile.add_subparsers(
        dest="profile_command",
        metavar="COMMAND",
        required=True,
    )

    validate = profile_commands.add_parser(
        "validate",
        help="check that a profile can be executed, and show how it would run",
        description=(
            "Run the three profile loading stages (parse, schema, semantic) and print the "
            "resolved profile: which rules run, the effective parameters including registry "
            "defaults, the criteria and severity in force, and both hashes. Exit code 0 means "
            "the profile is executable as written; 2 means it is not."
        ),
    )
    validate.add_argument(
        "profile",
        metavar="PROFILE",
        help="path to a profile file (.yaml or .json)",
    )
    return parser


def cli(argv: Sequence[str] | None = None) -> int:
    """Parse subcommands and route them to their implementation.

    Returns the process exit code, so the console-script wrapper and
    ``python -m media_quality_lab`` both report it.
    """
    args = build_parser().parse_args(argv)

    if args.command == "profile":
        return run_validate(args.profile)

    main()
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(cli())
