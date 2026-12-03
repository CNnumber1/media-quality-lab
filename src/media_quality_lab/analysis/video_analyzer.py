from __future__ import annotations

import math
import re
import subprocess
from pathlib import Path


class VideoAnalysisError(RuntimeError):
    """视频分析执行失败。"""


class VideoAnalysisTimeoutError(VideoAnalysisError):
    """视频分析超时。"""


_NUMBER_PATTERN = (
    r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
)

#: FFmpeg 头部日志里的媒体时长：``Duration: 00:00:03.00, start: ...``。
#: ``Duration: N/A``（流式或无法 seek 的输入）不匹配，因此读不出时长。
_DURATION_PATTERN = re.compile(
    r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)"
)


def _extract_metadata_numbers(output: str, key: str) -> list[float]:
    """从 FFmpeg metadata=print 输出中提取指定数值。"""
    pattern = re.compile(
        rf"(?m)^.*?{re.escape(key)}=({_NUMBER_PATTERN})\s*$"
    )

    values = []

    for match in pattern.finditer(output):
        try:
            value = float(match.group(1))
        except ValueError:
            continue

        if math.isfinite(value):
            values.append(value)

    return values


def _parse_media_duration(output: str) -> float | None:
    """从 FFmpeg 日志的 ``Duration:`` 行读出媒体时长。

    ``blackdetect`` / ``freezedetect`` 只在事件闭合时打印结束时间，所以跑到片尾
    的异常事件永远拿不到 end。分析结束时唯一的客观结束边界就是媒体自己的 EOF，
    而这个边界只出现在 FFmpeg 的头部日志里（``Duration: 00:00:03.00``）。读不到
    （``Duration: N/A``、流式输入、日志被截断）时返回 ``None``：宁可不补，也不
    要用一个猜出来的数字冒充测量值。
    """
    match = _DURATION_PATTERN.search(output)
    if match is None:
        return None

    hours, minutes, seconds = match.groups()
    try:
        value = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except ValueError:
        return None

    if not math.isfinite(value) or value <= 0:
        return None

    return value


def _parse_intervals(
    output: str,
    start_key: str,
    end_key: str,
    duration_key: str | None = None,
    *,
    media_duration: float | None = None,
) -> list[dict]:
    """将 FFmpeg 输出的起止时间元数据配对为事件区间。

    ``media_duration`` 给定时，检测器没有打印 end 的区间（事件一直持续到文件结束）
    以媒体 EOF 作为结束时间。这正是 ``black_eof`` / ``freeze_eof`` 类素材的语义：
    异常不是"没有长度"，而是"长度等于片尾减去起点"。``end_source`` 把两种闭合
    方式分开记录（``detector`` / ``media_eof``），补出来的时长不会被读成检测器
    自己的报告值。
    """
    starts = _extract_metadata_numbers(output, start_key)
    ends = _extract_metadata_numbers(output, end_key)

    durations = (
        _extract_metadata_numbers(output, duration_key)
        if duration_key
        else []
    )

    events = []

    for index, start in enumerate(starts):
        end = ends[index] if index < len(ends) else None
        end_source = "detector" if end is not None else None

        if end is None and media_duration is not None and media_duration > start:
            end = media_duration
            end_source = "media_eof"

        if end_source == "media_eof":
            # 媒体 EOF 补出来的区间按"片尾 - 起点"定义长度。检测器对未闭合区间
            # 不打印时长，若套用 duration 列表只能借到别的段的值（索引错位），
            # 那会把一个段的长度算到另一个段头上。
            duration = max(0.0, end - start)
        elif index < len(durations):
            duration = durations[index]
        elif end is not None:
            duration = max(0.0, end - start)
        else:
            duration = None

        events.append({
            "start_seconds": round(start, 6),
            "end_seconds": (
                round(end, 6) if end is not None else None
            ),
            "duration_seconds": (
                round(duration, 6)
                if duration is not None
                else None
            ),
            "end_source": end_source,
        })

    return events


def _summarize(values: list[float]) -> dict:
    """计算一组指标的数量、均值、最小值和最大值。"""
    if not values:
        return {
            "count": 0,
            "mean": None,
            "min": None,
            "max": None,
        }

    return {
        "count": len(values),
        "mean": round(sum(values) / len(values), 6),
        "min": round(min(values), 6),
        "max": round(max(values), 6),
    }


def _run_ffmpeg_filter(
    ffmpeg_path: Path,
    video_path: Path,
    filter_graph: str,
    timeout: float,
) -> str:
    """执行一次 FFmpeg 视频滤镜分析，返回标准错误日志。"""
    command = [
        str(ffmpeg_path),
        "-hide_banner",
        "-nostats",
        "-loglevel", "info",
        "-i", str(video_path),
        "-map", "0:v:0",
        "-an",
        "-vf", filter_graph,
        "-f", "null",
        "-",
    ]

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise VideoAnalysisTimeoutError(
            f"视频分析超时（{timeout} 秒）：{video_path.name}"
        ) from error
    except OSError as error:
        raise VideoAnalysisError(
            f"无法启动 FFmpeg：{error}"
        ) from error

    if result.returncode != 0:
        detail = (result.stderr or "")[-3000:]
        raise VideoAnalysisError(
            f"FFmpeg 分析失败，退出码 {result.returncode}。\n{detail}"
        )

    return result.stderr or ""


def _build_event_report(events: list[dict]) -> dict:
    """构建黑屏或冻结事件统计。

    ``total_duration_seconds`` 现在包含"以媒体 EOF 闭合"的区间：跑到片尾的异常
    不是零长事件。仍未闭合的区间（读不出媒体时长）依旧贡献 0，其数量单独记在
    ``unclosed_event_count`` 里，避免"累计时长 0"被误读成"没有异常"。
    """
    total_duration = sum(
        event["duration_seconds"] or 0.0
        for event in events
    )

    return {
        "detected": bool(events),
        "event_count": len(events),
        "total_duration_seconds": round(total_duration, 6),
        "media_eof_event_count": sum(
            1 for event in events if event.get("end_source") == "media_eof"
        ),
        "unclosed_event_count": sum(
            1 for event in events if event.get("end_source") is None
        ),
        "events": events,
    }


def analyze_video(
    video_path: str | Path,
    ffmpeg_path: str | Path,
    *,
    timeout: float = 600.0,
    black_min_duration: float = 2.0,
    black_picture_ratio: float = 0.98,
    black_pixel_threshold: float = 0.10,
    freeze_noise: float = 0.001,
    freeze_min_duration: float = 2.0,
    sample_fps: float = 1.0,
) -> dict:
    """
    对单个视频进行黑屏、冻结、模糊和信号统计分析。

    黑屏和冻结：以原始视频帧率分析。
    模糊和信号统计：按 sample_fps 抽样分析。

    注意：模糊指标暂不提供通用合格阈值。
    """
    video_path = Path(video_path)
    ffmpeg_path = Path(ffmpeg_path)

    if not video_path.is_file():
        raise FileNotFoundError(f"视频文件不存在：{video_path}")

    if not ffmpeg_path.is_file():
        raise FileNotFoundError(f"FFmpeg 不存在：{ffmpeg_path}")

    if timeout <= 0 or not math.isfinite(timeout):
        raise ValueError("timeout 必须是有限正数")

    if black_min_duration < 0 or not math.isfinite(black_min_duration):
        raise ValueError("black_min_duration 必须是非负有限数")

    if not 0 <= black_picture_ratio <= 1:
        raise ValueError("black_picture_ratio 必须在 0 到 1 之间")

    if not 0 <= black_pixel_threshold <= 1:
        raise ValueError("black_pixel_threshold 必须在 0 到 1 之间")

    if not 0 <= freeze_noise <= 1:
        raise ValueError("freeze_noise 必须在 0 到 1 之间")

    if freeze_min_duration < 0 or not math.isfinite(freeze_min_duration):
        raise ValueError("freeze_min_duration 必须是非负有限数")

    if sample_fps <= 0 or not math.isfinite(sample_fps):
        raise ValueError("sample_fps 必须是有限正数")

    # 第一遍：完整帧率检测黑屏和冻结。
    detection_filter = (
        f"blackdetect="
        f"d={black_min_duration:g}:"
        f"pic_th={black_picture_ratio:g}:"
        f"pix_th={black_pixel_threshold:g},"
        f"freezedetect="
        f"n={freeze_noise:g}:"
        f"d={freeze_min_duration:g},"
        f"metadata=mode=print"
    )

    detection_output = _run_ffmpeg_filter(
        ffmpeg_path,
        video_path,
        detection_filter,
        timeout,
    )

    # 跑到片尾的异常事件拿不到 end，唯一的客观结束边界是媒体自己的时长。
    media_duration = _parse_media_duration(detection_output)

    black_events = _parse_intervals(
        detection_output,
        "lavfi.black_start",
        "lavfi.black_end",
        media_duration=media_duration,
    )

    freeze_events = _parse_intervals(
        detection_output,
        "lavfi.freezedetect.freeze_start",
        "lavfi.freezedetect.freeze_end",
        "lavfi.freezedetect.freeze_duration",
        media_duration=media_duration,
    )

    # 第二遍：每秒抽样分析模糊度和画面信号。
    metrics_filter = (
        f"fps={sample_fps:g},"
        f"blurdetect,"
        f"signalstats,"
        f"metadata=mode=print"
    )

    metrics_output = _run_ffmpeg_filter(
        ffmpeg_path,
        video_path,
        metrics_filter,
        timeout,
    )

    blur_values = _extract_metadata_numbers(
        metrics_output,
        "lavfi.blur",
    )

    def signal_values(name: str) -> list[float]:
        return _extract_metadata_numbers(
            metrics_output,
            f"lavfi.signalstats.{name}",
        )

    yavg = signal_values("YAVG")
    ymin = signal_values("YMIN")
    ymax = signal_values("YMAX")
    uavg = signal_values("UAVG")
    vavg = signal_values("VAVG")

    return {
        "filename": video_path.name,
        "video_path": str(video_path.resolve()),
        "analysis_status": "SUCCESS",

        "black_screen": _build_event_report(black_events),
        "freeze": _build_event_report(freeze_events),

        "blur": {
            "sample_fps": sample_fps,
            "sampled_frames": len(blur_values),
            "score_mean": _summarize(blur_values)["mean"],
            "score_min": _summarize(blur_values)["min"],
            "score_max": _summarize(blur_values)["max"],
            "metric": "FFmpeg blurdetect",
            "interpretation": (
                "边缘宽度类无参考模糊指标；"
                "需要结合分辨率和画面内容校准，暂不设置通用阈值。"
            ),
        },

        "signal_stats": {
            "sampled_frames": len(yavg),
            "yavg_mean": _summarize(yavg)["mean"],
            "ymin_min": min(ymin) if ymin else None,
            "ymax_max": max(ymax) if ymax else None,
            "uavg_mean": _summarize(uavg)["mean"],
            "vavg_mean": _summarize(vavg)["mean"],
        },

        "parameters": {
            "black_min_duration": black_min_duration,
            "black_picture_ratio": black_picture_ratio,
            "black_pixel_threshold": black_pixel_threshold,
            "freeze_noise": freeze_noise,
            "freeze_min_duration": freeze_min_duration,
            "sample_fps": sample_fps,
        },
    }
