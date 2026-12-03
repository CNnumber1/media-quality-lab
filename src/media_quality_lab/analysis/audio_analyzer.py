"""Measuring the audio track of one asset, without judging it.

Six numbers drive the audio rules, and they come from three FFmpeg filters that
answer different questions:

* ``ebur128`` measures loudness - integrated loudness, loudness range, and true
  peak, which is the only peak that survives resampling into a lossy codec;
* ``astats`` measures the decoded samples - sample peak, flat factor, and how
  many samples sit at that peak, which is what a clipping ratio is made of;
* ``silencedetect`` reports where the signal goes quiet, so silence can be
  classified as leading, internal or trailing.

They run as two passes over the same stream rather than one graph, because
``ebur128`` prints its summary as the filter exits while ``astats`` prints one
block per channel plus an overall block. Concatenating them interleaves the two
summaries in one log, and the parsers would then depend on filter order for
their answers. One extra decode buys parsers that each read exactly one filter's
output.

Nothing here judges. Whether -14 LUFS is acceptable is a criterion owned by the
profile; what this module returns is what the file actually measures.
"""

from __future__ import annotations

import math
import re
import subprocess
from pathlib import Path

_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"

# ``ebur128`` prints one progress line per 100 ms that also contains ``I:``, so
# the patterns below are anchored to the indented summary lines the filter emits
# when it exits. The prefix in front of them is the filter's own log header.
_LOUDNESS_PATTERNS = {
    "integrated_loudness_lufs": re.compile(rf"(?m)^\s+I:\s+({_NUMBER})\s+LUFS\s*$"),
    "loudness_range_lu": re.compile(rf"(?m)^\s+LRA:\s+({_NUMBER})\s+LU\s*$"),
    "true_peak_dbfs": re.compile(rf"(?m)^\s+Peak:\s+({_NUMBER})\s+dBFS\s*$"),
}

_SILENCE_START = re.compile(rf"silence_start:\s*({_NUMBER})")
_SILENCE_END = re.compile(rf"silence_end:\s*({_NUMBER})")
_SILENCE_DURATION = re.compile(rf"silence_duration:\s*({_NUMBER})")

_ASTATS_PEAK_DB = re.compile(rf"Peak level dB:\s*({_NUMBER})")
_ASTATS_FLAT_FACTOR = re.compile(rf"Flat factor:\s*({_NUMBER})")
_ASTATS_PEAK_COUNT = re.compile(rf"Peak count:\s*({_NUMBER})")
_ASTATS_SAMPLES = re.compile(rf"Number of samples:\s*({_NUMBER})")

#: A sample peak this close to 0 dBFS is a full-scale sample. Anything quieter
#: is not clipping no matter how many samples share that level.
_FULL_SCALE_TOLERANCE_DB = 1e-3

#: An event that starts or ends within this distance of a file boundary is
#: treated as touching it, so a leading silence reported as 0.0004 s is not
#: misfiled as an internal one.
_EDGE_TOLERANCE_SECONDS = 0.05


class AudioAnalysisError(RuntimeError):
    """音频分析执行失败。"""


class AudioAnalysisTimeoutError(AudioAnalysisError):
    """音频分析超时。"""


def _as_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _last_number(pattern: re.Pattern[str], text: str) -> float | None:
    """The final match in the log, which is the summary rather than a progress line."""
    matches = pattern.findall(text)
    if not matches:
        return None
    return _as_float(matches[-1])


def _overall_astats_block(text: str) -> str:
    """The ``Overall`` statistics ``astats`` appends after the per-channel blocks."""
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        if line.rstrip().endswith("Overall"):
            start = index + 1
    if start is None:
        return ""
    return "\n".join(lines[start:])


def _run_ffmpeg_audio(
    ffmpeg_path: Path,
    audio_path: Path,
    filter_chain: str,
    timeout: float,
) -> str:
    """Run one audio filter pass and return the FFmpeg log it produced."""
    command = [
        str(ffmpeg_path),
        "-hide_banner",
        "-nostats",
        "-loglevel", "info",
        "-i", str(audio_path),
        "-map", "0:a:0",
        "-vn",
        "-af", filter_chain,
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
        raise AudioAnalysisTimeoutError(
            f"音频分析超时（{timeout} 秒）：{audio_path.name}"
        ) from error
    except OSError as error:
        raise AudioAnalysisError(
            f"无法启动 FFmpeg：{error}"
        ) from error

    if result.returncode != 0:
        detail = (result.stderr or "")[-3000:]
        raise AudioAnalysisError(
            f"FFmpeg 音频分析失败，退出码 {result.returncode}。\n{detail}"
        )

    return result.stderr or ""


def _parse_silence_events(
    output: str,
    duration_seconds: float | None,
) -> dict:
    """Pair ``silencedetect`` starts and ends, and classify each by position.

    A silence still open when the file ends has no ``silence_end`` line. It is
    counted but not classified: filling in the end from the file duration would
    be an assumption about why the end is missing, and the report must not turn
    that assumption into a measurement.
    """
    starts = [_as_float(value) for value in _SILENCE_START.findall(output)]
    ends = [_as_float(value) for value in _SILENCE_END.findall(output)]
    durations = [_as_float(value) for value in _SILENCE_DURATION.findall(output)]

    events = []
    unclosed = 0

    for index, start in enumerate(starts):
        if start is None:
            continue
        end = ends[index] if index < len(ends) else None
        if end is None:
            unclosed += 1
            events.append({
                "position": None,
                "start_seconds": round(start, 6),
                "end_seconds": None,
                "duration_seconds": None,
            })
            continue

        duration = (
            durations[index]
            if index < len(durations) and durations[index] is not None
            else max(0.0, end - start)
        )

        position = "internal"
        if start <= _EDGE_TOLERANCE_SECONDS:
            position = "leading"
        elif (
            duration_seconds is not None
            and end >= duration_seconds - _EDGE_TOLERANCE_SECONDS
        ):
            position = "trailing"

        events.append({
            "position": position,
            "start_seconds": round(start, 6),
            "end_seconds": round(end, 6),
            "duration_seconds": round(duration, 6),
        })

    measured = [event for event in events if event["position"] is not None]

    return {
        "detected": bool(events),
        "event_count": len(events),
        "unclosed_events": unclosed,
        "total_duration_seconds": round(
            sum(event["duration_seconds"] or 0.0 for event in measured), 6
        ),
        "position_known": duration_seconds is not None,
        "events": events,
    }


def analyze_audio(
    audio_path: str | Path,
    ffmpeg_path: str | Path,
    *,
    timeout: float = 600.0,
    silence_noise_threshold_db: float = -50.0,
    silence_min_duration: float = 1.0,
    duration_seconds: float | None = None,
) -> dict:
    """Measure loudness, sample behaviour and silence for one asset's audio.

    ``duration_seconds`` is only used to tell a trailing silence from an
    internal one. When it is unknown the events are still reported, with
    ``position`` left as ``None`` rather than guessed.
    """
    audio_path = Path(audio_path)
    ffmpeg_path = Path(ffmpeg_path)

    if not audio_path.is_file():
        raise FileNotFoundError(f"媒体文件不存在：{audio_path}")

    if not ffmpeg_path.is_file():
        raise FileNotFoundError(f"FFmpeg 不存在：{ffmpeg_path}")

    if timeout <= 0 or not math.isfinite(timeout):
        raise ValueError("timeout 必须是有限正数")

    if silence_noise_threshold_db > 0 or not math.isfinite(silence_noise_threshold_db):
        raise ValueError("silence_noise_threshold_db 必须是非正有限数")

    if silence_min_duration < 0 or not math.isfinite(silence_min_duration):
        raise ValueError("silence_min_duration 必须是非负有限数")

    if duration_seconds is not None and (
        duration_seconds < 0 or not math.isfinite(duration_seconds)
    ):
        raise ValueError("duration_seconds 必须是非负有限数")

    # Pass one: loudness. ``peak=true`` adds the true-peak summary, which is a
    # different number from the sample peak in pass two and is needed on its own.
    loudness_output = _run_ffmpeg_audio(
        ffmpeg_path,
        audio_path,
        "ebur128=peak=true",
        timeout,
    )

    integrated = _last_number(
        _LOUDNESS_PATTERNS["integrated_loudness_lufs"], loudness_output
    )
    loudness_range = _last_number(
        _LOUDNESS_PATTERNS["loudness_range_lu"], loudness_output
    )
    true_peak = _last_number(
        _LOUDNESS_PATTERNS["true_peak_dbfs"], loudness_output
    )

    # Pass two: samples and silence. ``astats`` runs at the source sample rate
    # with no reset, so its counters cover the whole stream rather than one frame.
    sample_output = _run_ffmpeg_audio(
        ffmpeg_path,
        audio_path,
        (
            "astats,"
            f"silencedetect=noise={silence_noise_threshold_db:g}dB:"
            f"d={silence_min_duration:g}"
        ),
        timeout,
    )

    overall = _overall_astats_block(sample_output)
    sample_peak = _last_number(_ASTATS_PEAK_DB, overall)
    flat_factor = _last_number(_ASTATS_FLAT_FACTOR, overall)
    peak_count = _last_number(_ASTATS_PEAK_COUNT, overall)
    sample_count = _last_number(_ASTATS_SAMPLES, overall)

    full_scale = (
        sample_peak is not None and sample_peak >= -_FULL_SCALE_TOLERANCE_DB
    )
    clipping_ratio = None
    if peak_count is not None and sample_count:
        clipping_ratio = round(
            peak_count / sample_count if full_scale else 0.0, 6
        )

    return {
        "filename": audio_path.name,
        "audio_path": str(audio_path.resolve()),
        "analysis_status": "SUCCESS",

        "loudness": {
            "integrated_lufs": integrated,
            "range_lu": loudness_range,
            "true_peak_dbfs": true_peak,
            "metric": "FFmpeg ebur128 (peak=true)",
        },

        "samples": {
            "peak_level_dbfs": sample_peak,
            "peak_count": (
                int(peak_count) if peak_count is not None else None
            ),
            "number_of_samples": (
                int(sample_count) if sample_count is not None else None
            ),
            "flat_factor": flat_factor,
            "full_scale": full_scale,
            "clipping_ratio": clipping_ratio,
            "metric": "FFmpeg astats",
            "interpretation": (
                "削波比例等于满幅样本数除以总样本数；"
                "峰值未触及 0 dBFS 时比例为 0，无论有多少样本共享该峰值。"
            ),
        },

        "silence": _parse_silence_events(sample_output, duration_seconds),

        "parameters": {
            "silence_noise_threshold_db": silence_noise_threshold_db,
            "silence_min_duration": silence_min_duration,
            "duration_seconds": duration_seconds,
        },
    }
