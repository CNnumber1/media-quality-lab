
"""
Media Quality Lab - Media Probe Engine

职责：
1. 调用 FFprobe 提取媒体信息。
2. 统一处理数值类型和缺失字段。
3. 支持多视频流、多音频流。
4. 提供超时保护和结构化异常。
5. 保留 VideoInspector v0.1 的 probe_video() 兼容接口。
"""

from __future__ import annotations

import json
import math
import subprocess

from fractions import Fraction
from pathlib import Path
from typing import Any

from .toolchain import ToolchainError, load_toolchain


# ============================================================
# 1. Structured exceptions
# ============================================================

class ProbeError(RuntimeError):
    """媒体探测基础异常。"""


class ProbeTimeoutError(ProbeError):
    """FFprobe 执行超时。"""


class ProbeExecutionError(ProbeError):
    """FFprobe 无法启动或执行失败。"""


class ProbeOutputError(ProbeError):
    """FFprobe 输出无效或无法解析。"""


# ============================================================
# 2. Data normalization helpers
# ============================================================

UNKNOWN_VALUES = {
    "",
    "n/a",
    "na",
    "none",
    "null",
    "unknown",
}


def _to_text(value: Any) -> str | None:
    """将字段转换为规范字符串，处理 N/A 等缺失值。"""

    if value is None:
        return None

    text = str(value).strip()

    if text.lower() in UNKNOWN_VALUES:
        return None

    return text


def _to_int(value: Any) -> int | None:
    """将 FFprobe 数值转换为整数。"""

    if value is None or isinstance(value, bool):
        return None

    try:
        number = float(str(value).strip())

        if not math.isfinite(number):
            return None

        if not number.is_integer():
            return None

        return int(number)

    except (ValueError, TypeError, OverflowError):
        return None


def _to_float(value: Any) -> float | None:
    """将 FFprobe 数值转换为浮点数。"""

    if value is None:
        return None

    try:
        number = float(str(value).strip())

        if not math.isfinite(number):
            return None

        return round(number, 6)

    except (ValueError, TypeError, OverflowError):
        return None


def parse_frame_rate(value: Any) -> float | None:
    """
    解析 FFprobe 帧率。

    支持：
        30/1
        30000/1001
        29.97
        N/A
        0/0

    返回：
        float 或 None
    """

    text = _to_text(value)

    if text is None:
        return None

    try:
        rate = float(Fraction(text))

        if not math.isfinite(rate) or rate <= 0:
            return None

        return round(rate, 3)

    except (
        ValueError,
        ZeroDivisionError,
        TypeError,
        OverflowError,
    ):
        return None


# ============================================================
# 3. Stream normalization
# ============================================================

def _normalize_video_stream(stream: dict) -> dict:
    """提取单个视频流的标准化信息。"""

    disposition = stream.get("disposition") or {}

    return {
        "index": _to_int(stream.get("index")),
        "codec_name": _to_text(stream.get("codec_name")),
        "codec_long_name": _to_text(
            stream.get("codec_long_name")
        ),
        "width": _to_int(stream.get("width")),
        "height": _to_int(stream.get("height")),
        "pixel_format": _to_text(stream.get("pix_fmt")),
        "avg_frame_rate": parse_frame_rate(
            stream.get("avg_frame_rate")
        ),
        "r_frame_rate": parse_frame_rate(
            stream.get("r_frame_rate")
        ),
        "bit_rate": _to_int(stream.get("bit_rate")),
        "duration": _to_float(stream.get("duration")),
        "nb_frames": _to_int(stream.get("nb_frames")),
        "is_attached_picture": bool(
            _to_int(disposition.get("attached_pic")) or 0
        ),
    }


def _normalize_audio_stream(stream: dict) -> dict:
    """提取单个音频流的标准化信息。"""

    return {
        "index": _to_int(stream.get("index")),
        "codec_name": _to_text(stream.get("codec_name")),
        "codec_long_name": _to_text(
            stream.get("codec_long_name")
        ),
        "sample_rate": _to_int(stream.get("sample_rate")),
        "channels": _to_int(stream.get("channels")),
        "channel_layout": _to_text(
            stream.get("channel_layout")
        ),
        "sample_format": _to_text(stream.get("sample_fmt")),
        "bit_rate": _to_int(stream.get("bit_rate")),
        "duration": _to_float(stream.get("duration")),
    }


# ============================================================
# 4. FFprobe execution
# ============================================================

def _resolve_ffprobe(ffprobe_path: str | Path | None) -> str:
    """
    确定 FFprobe 路径。

    默认读取项目的 toolchain.local.json。
    显式传入路径时，优先使用传入路径。
    """

    if ffprobe_path is not None:
        value = str(ffprobe_path).strip()

        if not value:
            raise ProbeExecutionError(
                "FFprobe 路径不能为空"
            )

        return value

    try:
        toolchain = load_toolchain()
        return str(toolchain.ffprobe_path)

    except ToolchainError as error:
        raise ProbeExecutionError(
            f"无法加载项目 FFprobe 配置：{error}"
        ) from error


def _run_ffprobe(
    video_path: Path,
    ffprobe_path: str,
    timeout: float,
) -> dict:
    """运行 FFprobe，并返回解析后的原始 JSON 对象。"""

    command = [
        ffprobe_path,
        "-v", "error",
        "-show_format",
        "-show_streams",
        "-of", "json",
        str(video_path),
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
        raise ProbeTimeoutError(
            f"媒体探测超时：{video_path.name}，"
            f"限制时间：{timeout} 秒"
        ) from error

    except OSError as error:
        raise ProbeExecutionError(
            f"无法启动 FFprobe：{error}"
        ) from error

    if result.returncode != 0:
        detail = (
            result.stderr or result.stdout or ""
        ).strip()

        if not detail:
            detail = "FFprobe 没有返回错误详情"

        raise ProbeExecutionError(
            f"FFprobe 执行失败：{video_path.name}\n"
            f"Exit code: {result.returncode}\n"
            f"Details: {detail}"
        )

    try:
        data = json.loads(result.stdout)

    except json.JSONDecodeError as error:
        raise ProbeOutputError(
            f"FFprobe 返回了无效 JSON：{video_path.name}"
        ) from error

    if not isinstance(data, dict):
        raise ProbeOutputError(
            f"FFprobe JSON 根节点不是对象：{video_path.name}"
        )

    return data


# ============================================================
# 5. Public API
# ============================================================

def probe_video(
    video_path: str | Path,
    ffprobe_path: str | Path | None = None,
    timeout: float = 30.0,
) -> dict:
    """
    探测单个视频文件。

    Args:
        video_path:
            媒体文件路径。

        ffprobe_path:
            FFprobe 可执行文件路径。
            默认使用项目 toolchain.local.json。

        timeout:
            FFprobe 最大运行时间，单位为秒。

    Returns:
        dict:
            标准化媒体元数据。

    Compatibility:
        保留 VideoInspector v0.1 的主要字段，
        现有 main.py 和 reporter.py 可以继续使用。
    """

    path = Path(video_path).expanduser()

    if not path.exists():
        raise FileNotFoundError(
            f"媒体文件不存在：{path}"
        )

    if not path.is_file():
        raise ValueError(
            f"指定路径不是文件：{path}"
        )

    if timeout <= 0:
        raise ValueError("timeout 必须大于 0")

    path = path.resolve()

    executable = _resolve_ffprobe(ffprobe_path)

    data = _run_ffprobe(
        video_path=path,
        ffprobe_path=executable,
        timeout=float(timeout),
    )

    streams = data.get("streams", [])
    format_info = data.get("format") or {}

    if not isinstance(streams, list):
        raise ProbeOutputError(
            f"FFprobe streams 字段格式错误：{path.name}"
        )

    if not isinstance(format_info, dict):
        raise ProbeOutputError(
            f"FFprobe format 字段格式错误：{path.name}"
        )

    # 过滤并分类不同类型的流
    video_streams = [
        stream for stream in streams
        if isinstance(stream, dict)
        and stream.get("codec_type") == "video"
    ]

    audio_streams = [
        stream for stream in streams
        if isinstance(stream, dict)
        and stream.get("codec_type") == "audio"
    ]

    subtitle_streams = [
        stream for stream in streams
        if isinstance(stream, dict)
        and stream.get("codec_type") == "subtitle"
    ]

    # 封面图片流不作为主要视频流
    playable_video_streams = [
        stream for stream in video_streams
        if not (
            _to_int(
                (stream.get("disposition") or {}).get(
                    "attached_pic"
                )
            ) or 0
        )
    ]

    primary_video = (
        playable_video_streams[0]
        if playable_video_streams else {}
    )

    primary_audio = (
        audio_streams[0]
        if audio_streams else {}
    )

    # 标准化所有视频流和音频流
    normalized_video_streams = [
        _normalize_video_stream(stream)
        for stream in video_streams
    ]

    normalized_audio_streams = [
        _normalize_audio_stream(stream)
        for stream in audio_streams
    ]

    # 帧率同时保留两种口径
    avg_frame_rate = parse_frame_rate(
        primary_video.get("avg_frame_rate")
    )

    r_frame_rate = parse_frame_rate(
        primary_video.get("r_frame_rate")
    )

    if avg_frame_rate is not None:
        fps = avg_frame_rate
        fps_source = "avg_frame_rate"

    elif r_frame_rate is not None:
        fps = r_frame_rate
        fps_source = "r_frame_rate"

    else:
        fps = None
        fps_source = None

    # 元数据数值转换
    duration = _to_float(format_info.get("duration"))

    size = _to_int(format_info.get("size"))

    # 文件大小以文件系统实际值作为后备
    if size is None:
        try:
            size = path.stat().st_size
        except OSError:
            size = None

    metadata = {
        # -------- v0.1 compatibility fields --------
        "filename": path.name,
        "format": _to_text(format_info.get("format_name")),
        "duration": duration,
        "size": size,
        "bit_rate": _to_int(format_info.get("bit_rate")),

        "video_codec": _to_text(
            primary_video.get("codec_name")
        ),
        "width": _to_int(primary_video.get("width")),
        "height": _to_int(primary_video.get("height")),
        "fps": fps,
        "video_bit_rate": _to_int(
            primary_video.get("bit_rate")
        ),

        "audio_codec": _to_text(
            primary_audio.get("codec_name")
        ),
        "sample_rate": _to_int(
            primary_audio.get("sample_rate")
        ),
        "channels": _to_int(
            primary_audio.get("channels")
        ),

        "has_video": bool(playable_video_streams),
        "has_audio": bool(audio_streams),

        # -------- Media Quality Lab extensions --------
        "file_path": str(path),
        "format_long_name": _to_text(
            format_info.get("format_long_name")
        ),
        "avg_frame_rate": avg_frame_rate,
        "r_frame_rate": r_frame_rate,
        "fps_source": fps_source,
        "pixel_format": _to_text(
            primary_video.get("pix_fmt")
        ),

        "video_stream_count": len(video_streams),
        "audio_stream_count": len(audio_streams),
        "subtitle_stream_count": len(subtitle_streams),

        "video_streams_json": json.dumps(
            normalized_video_streams,
            ensure_ascii=False,
            separators=(",", ":"),
        ),

        "audio_streams_json": json.dumps(
            normalized_audio_streams,
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    }

    return metadata
