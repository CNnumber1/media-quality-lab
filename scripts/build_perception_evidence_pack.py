"""把感知类（事件 / 模糊）的测量结果切成可视化证据包，供人工复核。

为什么需要这个脚本
------------------
``scripts/independent_recheck.py`` 只能复核**元数据类**规则，因为它换一条
ffprobe 读取路径就能拿到同样的客观量。感知类规则（黑屏 / 冻结 / 模糊 /
静音）做不到：换一套算法实现不叫独立复核，只能引入第二种口径。这类规则的
正确复核方式是**人眼看**。

所以本脚本不"复核"，它只做三件事：

1. 从 ``run_report.json`` 里挑出需要人看的案例（事件区间、低模糊分资产）；
2. 用 FFmpeg 把每个案例对应的时间位置抽成截图 / 波形图，落到同一个目录里；
3. 生成一张带空结论列的表（``cases.csv``）和一份可逐案例翻看的
   ``evidence.md``。

``human_verdict`` / ``human_note`` 两列**由人填写**，脚本不猜、不预填。
填完之后用 ``scripts/score_evidence_review.py`` 统计确认率。

诚实边界
--------
- 黑屏 ``sub_threshold`` 事件只有计数、没有逐段区间落盘，因此无法切片。
  这是报告契约的已知缺口，写在 ``docs/review/independent-review.md`` 里，
  不在这里补造数据。
- 模糊只有 ``blur_score_mean`` / ``blur_score_min``，没有"最低分出现在哪
  一刻"，所以只能按时间均匀抽帧供人判断，不能精确定位。
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from media_quality_lab.core.toolchain import load_toolchain

DEFAULT_REPORT = PROJECT_ROOT / "data" / "output" / "konvid1k_s1_baseline_v1_2_0" / "run_report.json"

DEFAULT_INPUT = PROJECT_ROOT / "data" / "input" / "datasets" / "konvid-1k"

DEFAULT_OUT = PROJECT_ROOT / "data" / "output" / "konvid1k_s1_baseline_v1_2_0" / "review_pack"

# 参与证据包的感知类规则。元数据类规则不在这里，它们走 independent_recheck。
EVENT_RULE_IDS = ("video.black_screen", "video.freeze", "audio.silence")

# 音频事件抽波形而不是抽画面，人对"这段没有声音"的判断只能靠听，波形只是定位辅助。
AUDIO_RULES = ("audio.silence",)

# 模糊案例默认取最低分的多少条。取 10 是因为 p5 附近已经能看到明显糊的画面，
# 再多就是在同一段内容上重复确认。
DEFAULT_BLUR_CASES = 10

# 每个案例抽几帧。事件类要能看出"区间内是否真的不变"，两帧就够；
# 模糊类没有精确时刻，三点采样才能给出"整段都糊"还是"某处糊"的判断依据。
EVENT_FRAME_COUNT = 2

BLUR_FRAME_COUNT = 3

WAVEFORM_WIDTH = 900

WAVEFORM_HEIGHT = 220

FFMPEG_TIMEOUT = 120

CSV_COLUMNS = (
    "case_id",
    "category",
    "asset_id",
    "display_name",
    "rule_id",
    "metric_name",
    "measured_value",
    "unit",
    "start_seconds",
    "end_seconds",
    "source_file",
    "frames",
    "human_verdict",
    "human_note",
)

# human_verdict 只允许这三个值。写进文档时同步，避免各人各写一套。
VERDICT_VALUES = ("CONFIRMED", "REJECTED", "UNCERTAIN")


def _iter_interval_measurements(report: dict[str, Any]) -> Iterable[dict[str, Any]]:
    """遍历报告里所有带时间区间的事件 measurement。"""

    for asset in report.get("assets") or []:
        for check in asset.get("checks") or []:
            rule_id = check.get("rule_id")
            if rule_id not in EVENT_RULE_IDS:
                continue
            for measurement in check.get("measurements") or []:
                if measurement.get("scope") != "interval":
                    continue
                time_range = measurement.get("time_range") or {}
                if time_range.get("start_seconds") is None or time_range.get("end_seconds") is None:
                    continue
                yield {
                    "asset_id": asset.get("asset_id"),
                    "display_name": asset.get("display_name"),
                    "rule_id": rule_id,
                    "metric_name": measurement.get("metric_name"),
                    "measured_value": measurement.get("value"),
                    "unit": measurement.get("unit"),
                    "start_seconds": time_range.get("start_seconds"),
                    "end_seconds": time_range.get("end_seconds"),
                    "details": measurement.get("details") or {},
                }


def _collect_blur_scores(report: dict[str, Any]) -> list[dict[str, Any]]:
    """收集每条资产的 ``blur_score_min``，用于挑最低分的案例。"""

    rows: list[dict[str, Any]] = []
    for asset in report.get("assets") or []:
        for check in asset.get("checks") or []:
            if check.get("rule_id") != "video.blur":
                continue
            min_score = None
            min_unit = None
            mean_score = None
            for measurement in check.get("measurements") or []:
                if measurement.get("metric_name") == "blur_score_min":
                    min_score = measurement.get("value")
                    min_unit = measurement.get("unit")
                elif measurement.get("metric_name") == "blur_score_mean":
                    mean_score = measurement.get("value")
            if min_score is None:
                continue
            rows.append(
                {
                    "asset_id": asset.get("asset_id"),
                    "display_name": asset.get("display_name"),
                    "rule_id": "video.blur",
                    "metric_name": "blur_score_min",
                    "measured_value": min_score,
                    "mean_score": mean_score,
                    "unit": min_unit,
                    "start_seconds": None,
                    "end_seconds": None,
                    "details": {},
                }
            )
    return rows


def select_cases(
    report: dict[str, Any],
    *,
    max_event_cases: int | None = None,
    max_blur_cases: int = DEFAULT_BLUR_CASES,
) -> list[dict[str, Any]]:
    """挑出需要人看的案例。

    事件类按时间顺序全取（基线里只有 8 条，没有取舍压力），模糊类按
    ``blur_score_min`` 升序取前 N 条——分越低越可疑，这是唯一能排序的依据。
    """

    cases: list[dict[str, Any]] = []

    events = list(_iter_interval_measurements(report))
    if max_event_cases is not None:
        events = events[:max_event_cases]
    for event in events:
        case = dict(event)
        case["category"] = "event_interval"
        cases.append(case)

    blur_rows = sorted(_collect_blur_scores(report), key=lambda row: float(row["measured_value"]))
    for row in blur_rows[: max(0, max_blur_cases)]:
        case = dict(row)
        case["category"] = "low_blur_score"
        cases.append(case)

    for index, case in enumerate(cases, start=1):
        case["case_id"] = _build_case_id(case, index)
    return cases


def _build_case_id(case: dict[str, Any], index: int) -> str:
    """案例 ID 要能一眼看出是哪条资产的哪类问题，所以不只用序号。"""

    asset_id = case.get("asset_id") or "unknown"
    rule_id = (case.get("rule_id") or "rule").split(".")[-1]
    if case.get("category") == "event_interval":
        details = case.get("details") or {}
        event_index = details.get("event_index")
        suffix = f"-e{event_index}" if event_index is not None else ""
        return f"{asset_id}-{rule_id}{suffix}"
    return f"{asset_id}-{rule_id}-{index:02d}"


def probe_duration(ffprobe_path: Path, source: Path) -> float | None:
    """读媒体时长。模糊案例要按时长比例抽帧，报告里的时长字段不总是可用。"""

    command = [
        str(ffprobe_path),
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(source),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=FFMPEG_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    try:
        return float(completed.stdout.strip())
    except ValueError:
        return None


def _extract_single_frame(ffmpeg_path: Path, source: Path, timestamp: float, target: Path) -> bool:
    command = [
        str(ffmpeg_path),
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-y",
        "-ss",
        f"{max(0.0, timestamp):.3f}",
        "-i",
        str(source),
        "-frames:v",
        "1",
        "-vf",
        "scale=480:-2",
        str(target),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=FFMPEG_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0 and target.exists() and target.stat().st_size > 0


def _extract_waveform(ffmpeg_path: Path, source: Path, target: Path) -> bool:
    """整段波形图。用于音频事件：人看图定位区间，再回听原文件。"""

    command = [
        str(ffmpeg_path),
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-filter_complex",
        f"showwavespic=s={WAVEFORM_WIDTH}x{WAVEFORM_HEIGHT}:colors=#3d7eff",
        "-frames:v",
        "1",
        str(target),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=FFMPEG_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0 and target.exists() and target.stat().st_size > 0


def _event_timestamps(start: float, end: float) -> list[float]:
    """事件区间的两帧：起点略后、终点略前，避免抽到区间外的相邻帧。"""

    span = max(0.0, end - start)
    margin = min(0.05, span / 4) if span > 0 else 0.0
    first = start + margin
    second = end - margin if end - margin > first else first
    return [first, second]


def _blur_timestamps(duration: float | None) -> list[float]:
    """模糊案例没有精确时刻，按 10% / 50% / 90% 三点采样。"""

    if not duration or duration <= 0:
        return []
    return [duration * 0.1, duration * 0.5, duration * 0.9]


def _parse_psnr_average(stderr: str) -> float | None:
    """从 FFmpeg 的 psnr 滤镜输出里取 average。两帧完全一致时是 inf。"""

    for line in stderr.splitlines():
        if "average:" not in line:
            continue
        for chunk in line.replace("|", " ").split():
            if chunk.startswith("average:"):
                raw = chunk.split(":", 1)[1]
                if raw.startswith("inf"):
                    return float("inf")
                try:
                    return float(raw)
                except ValueError:
                    return None
    return None


def frame_psnr(ffmpeg_path: Path, first: Path, second: Path) -> float | None:
    """量两帧之间的 PSNR，作为"画面是否真的不变"的客观辅助。

    这不是判定：冻结规则有自己的口径（FFmpeg freezedetect）。这里只是把
    "截图看起来一样"变成可核对的数字，避免人眼被缩略图骗。
    ``inf`` 表示两帧逐像素完全相同。
    """

    command = [
        str(ffmpeg_path),
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "info",
        "-i",
        str(first),
        "-i",
        str(second),
        "-lavfi",
        "[0:v][1:v]psnr",
        "-f",
        "null",
        "-",
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=FFMPEG_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return _parse_psnr_average(completed.stderr)


def build_media_assets(
    case: dict[str, Any],
    *,
    input_dir: Path,
    frames_dir: Path,
    ffmpeg_path: Path,
    ffprobe_path: Path,
) -> dict[str, Any]:
    """给一个案例抽图。

    返回 ``{"frames": [...], "frame_psnr": float | None}``。``frame_psnr`` 只在
    视频事件类里给值（两帧之间的客观差异），其余情况为 ``None``。
    """

    result: dict[str, Any] = {"frames": [], "frame_psnr": None}

    display_name = case.get("display_name")
    if not display_name:
        return result
    source = input_dir / display_name
    if not source.exists():
        return result

    asset_id = case.get("asset_id") or "unknown"
    outputs: list[str] = result["frames"]

    if case.get("category") == "event_interval" and case.get("rule_id") in AUDIO_RULES:
        target = frames_dir / f"{asset_id}-{case['rule_id'].split('.')[-1]}-waveform.png"
        if _extract_waveform(ffmpeg_path, source, target):
            outputs.append(target.name)
        start = case.get("start_seconds")
        end = case.get("end_seconds")
        if start is not None and end is not None:
            midpoint = (float(start) + float(end)) / 2
            frame = frames_dir / f"{asset_id}-{case['rule_id'].split('.')[-1]}-mid.png"
            if _extract_single_frame(ffmpeg_path, source, midpoint, frame):
                outputs.append(frame.name)
        return result

    if case.get("category") == "event_interval":
        start = float(case.get("start_seconds") or 0.0)
        end = float(case.get("end_seconds") or 0.0)
        frame_paths: list[Path] = []
        for offset, timestamp in enumerate(_event_timestamps(start, end), start=1):
            frame = frames_dir / f"{asset_id}-{case['rule_id'].split('.')[-1]}-f{offset}.png"
            if _extract_single_frame(ffmpeg_path, source, timestamp, frame):
                outputs.append(frame.name)
                frame_paths.append(frame)
        if len(frame_paths) >= 2:
            result["frame_psnr"] = frame_psnr(ffmpeg_path, frame_paths[0], frame_paths[1])
        return result

    duration = probe_duration(ffprobe_path, source)
    for offset, timestamp in enumerate(_blur_timestamps(duration), start=1):
        frame = frames_dir / f"{asset_id}-blur-f{offset}.png"
        if _extract_single_frame(ffmpeg_path, source, timestamp, frame):
            outputs.append(frame.name)
    return result


def write_cases_csv(cases: list[dict[str, Any]], path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for case in cases:
            writer.writerow(
                {
                    "case_id": case["case_id"],
                    "category": case["category"],
                    "asset_id": case.get("asset_id"),
                    "display_name": case.get("display_name"),
                    "rule_id": case.get("rule_id"),
                    "metric_name": case.get("metric_name"),
                    "measured_value": case.get("measured_value"),
                    "unit": case.get("unit") or "",
                    "start_seconds": case.get("start_seconds"),
                    "end_seconds": case.get("end_seconds"),
                    "source_file": case.get("source_file") or "",
                    "frames": ";".join(case.get("frames") or []),
                    "human_verdict": "",
                    "human_note": "",
                }
            )


def _format_seconds(value: Any) -> str:
    if value is None:
        return "-"
    return f"{float(value):.3f} s"


def _format_psnr(value: Any) -> str:
    if value is None:
        return "n/a"
    if value == float("inf"):
        return "inf（逐像素相同）"
    return f"{float(value):.2f} dB"


def write_evidence_markdown(
    cases: list[dict[str, Any]],
    *,
    report_path: Path,
    input_dir: Path,
    out_dir: Path,
    summary: dict[str, Any],
) -> str:
    lines: list[str] = []
    lines.append("# 感知类证据包（人工复核工作单）")
    lines.append("")
    lines.append(f"- 来源报告：`{report_path}`")
    lines.append(f"- 素材目录：`{input_dir}`")
    lines.append(f"- 证据目录：`{out_dir}`")
    lines.append(f"- 案例数：{len(cases)}")
    lines.append("")
    lines.append("## 怎么用这份工作单")
    lines.append("")
    lines.append(
        "1. 按下面的顺序逐个看案例的截图 / 波形，必要时回原文件听一遍。"
    )
    lines.append(
        "2. 在 `cases.csv` 里把 `human_verdict` 填成 "
        + " / ".join(f"`{value}`" for value in VERDICT_VALUES)
        + " 三者之一，`human_note` 写一句理由。"
    )
    lines.append(
        "3. 填完运行 `python scripts/score_evidence_review.py --cases cases.csv`，"
        "得到每条规则的确认率与 95% 区间。"
    )
    lines.append("")
    lines.append(
        "**这份工作单不预设结论。**脚本只负责把可疑位置切出来，不替人判断"
        "\"这段是不是真的糊\"、\"这段静音是否可接受\"。"
    )
    lines.append("")
    lines.append("## 汇总")
    lines.append("")
    lines.append("| 类别 | 案例数 | 说明 |")
    lines.append("| --- | ---: | --- |")
    lines.append(
        f"| 事件区间 | {summary['event_case_count']} | 已落盘的事件 measurement，带精确区间 |"
    )
    lines.append(
        f"| 低模糊分 | {summary['blur_case_count']} | 按 `blur_score_min` 升序取前 "
        f"{summary['blur_case_limit']} 条 |"
    )
    lines.append(f"| 抽图失败 | {summary['frames_missing_count']} | 见每案例\"抽图\"一栏 |")
    lines.append("")
    lines.append("## 案例清单")
    lines.append("")

    for case in cases:
        lines.append(f"### `{case['case_id']}`")
        lines.append("")
        lines.append(f"- 资产：`{case.get('asset_id')}` / `{case.get('display_name')}`")
        lines.append(f"- 规则：`{case.get('rule_id')}`")
        if case.get("category") == "event_interval":
            lines.append(
                f"- 事件区间：{_format_seconds(case.get('start_seconds'))} → "
                f"{_format_seconds(case.get('end_seconds'))}"
            )
            details = case.get("details") or {}
            if details:
                detail_text = ", ".join(f"`{key}`={value}" for key, value in details.items())
                lines.append(f"- 事件细节：{detail_text}")
        if case.get("category") == "low_blur_score" and case.get("mean_score") is not None:
            lines.append(f"- 该资产 `blur_score_mean`：{case['mean_score']}")
        lines.append(
            f"- 报告读数：`{case.get('metric_name')}` = {case.get('measured_value')} "
            f"{case.get('unit') or ''}".rstrip()
        )
        frames = case.get("frames") or []
        if case.get("frame_psnr") is not None:
            lines.append(
                f"- 区间首尾两帧 PSNR：{_format_psnr(case['frame_psnr'])}"
                "（只作\"画面是否真的不变\"的客观辅助，判定仍以规则口径为准）"
            )
        if frames:
            lines.append("- 抽图：")
            for frame in frames:
                lines.append(f"  - `frames/{frame}`")
                lines.append(f"    ![{frame}](frames/{frame})")
        else:
            lines.append("- 抽图：**未生成**（源文件缺失或 FFmpeg 抽帧失败）")
        lines.append("- 人工结论：`（待填：CONFIRMED / REJECTED / UNCERTAIN）`")
        lines.append("- 备注：`（待填）`")
        lines.append("")

    lines.append("## 不在本证据包范围内")
    lines.append("")
    lines.append("| 项 | 原因 |")
    lines.append("| --- | --- |")
    lines.append(
        "| 黑屏 `sub_threshold` 事件 | 报告只落盘计数，没有逐段区间，无法定位切片 |"
    )
    lines.append(
        "| 模糊最小分所在时刻 | 报告只有 mean / min 聚合值，没有 argmin 时间点，"
        "只能按比例采样 |"
    )
    lines.append("| 响度 / 峰值 / 削波 | 需要专业听感与仪器口径，截图无法承载 |")
    lines.append("| 阈值是否合理 | 业务裁决，见 `docs/decisions/` |")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成感知类测量的可视化证据包与人工复核工作单")
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT, help="run_report.json 路径")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="素材目录")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="证据包输出目录")
    parser.add_argument(
        "--max-blur-cases",
        type=int,
        default=DEFAULT_BLUR_CASES,
        help=f"模糊案例条数，默认 {DEFAULT_BLUR_CASES}",
    )
    parser.add_argument(
        "--max-event-cases",
        type=int,
        default=None,
        help="事件案例条数上限，默认不设限",
    )
    parser.add_argument(
        "--skip-media",
        action="store_true",
        help="只生成表格不抽图，用于快速检查选取逻辑",
    )
    args = parser.parse_args(argv)

    report_path: Path = args.report
    if not report_path.exists():
        print(f"报告不存在：{report_path}", file=sys.stderr)
        return 2

    report = json.loads(report_path.read_text(encoding="utf-8"))
    cases = select_cases(
        report,
        max_event_cases=args.max_event_cases,
        max_blur_cases=args.max_blur_cases,
    )

    out_dir: Path = args.out
    frames_dir = out_dir / "frames"
    out_dir.mkdir(parents=True, exist_ok=True)

    frames_missing = 0
    if not args.skip_media:
        frames_dir.mkdir(parents=True, exist_ok=True)
        toolchain = load_toolchain()
        for index, case in enumerate(cases, start=1):
            media = build_media_assets(
                case,
                input_dir=args.input,
                frames_dir=frames_dir,
                ffmpeg_path=toolchain.ffmpeg_path,
                ffprobe_path=toolchain.ffprobe_path,
            )
            case["frames"] = media["frames"]
            case["frame_psnr"] = media["frame_psnr"]
            if not case["frames"]:
                frames_missing += 1
            psnr_text = ""
            if case.get("frame_psnr") is not None:
                psnr_text = f"，两帧 PSNR={_format_psnr(case['frame_psnr'])}"
            print(f"[{index}/{len(cases)}] {case['case_id']}：{len(case['frames'])} 张图{psnr_text}")
    else:
        for case in cases:
            case["frames"] = []
            case["frame_psnr"] = None

    event_case_count = sum(1 for case in cases if case["category"] == "event_interval")
    blur_case_count = sum(1 for case in cases if case["category"] == "low_blur_score")
    summary = {
        "report_path": str(report_path),
        "input_dir": str(args.input),
        "asset_total": len(report.get("assets") or []),
        "case_total": len(cases),
        "event_case_count": event_case_count,
        "blur_case_count": blur_case_count,
        "blur_case_limit": args.max_blur_cases,
        "frames_missing_count": frames_missing,
        "media_extracted": not args.skip_media,
        "verdict_values": list(VERDICT_VALUES),
    }

    write_cases_csv(cases, out_dir / "cases.csv")
    markdown = write_evidence_markdown(
        cases,
        report_path=report_path,
        input_dir=args.input,
        out_dir=out_dir,
        summary=summary,
    )
    (out_dir / "evidence.md").write_text(markdown, encoding="utf-8")
    payload = {"summary": summary, "cases": cases}
    (out_dir / "pack.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print()
    print("证据包已生成")
    print(f"  案例：{len(cases)}（事件 {event_case_count} / 模糊 {blur_case_count}）")
    print(f"  抽图失败：{frames_missing}")
    print(f"  目录：{out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
