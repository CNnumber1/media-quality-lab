"""Checks answered by the FFprobe description of the container alone.

Every executor here reads the memoised probe result and nothing else: no FFmpeg
filter runs, no frame is decoded. That keeps the cheap half of a profile cheap
even when the same run also asks for black-screen detection.

An executor either returns a :class:`CheckOutcome` or raises
:class:`CheckSkipped` with the reason the rule could not measure this asset. It
never invents a placeholder measurement: "we could not read the frame rate" is a
statement about the execution, not a value.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import PurePath
from typing import Any

from media_quality_lab.checks.context import (
    CheckOutcome,
    CheckPlan,
    CheckSkipped,
    ExecutionContext,
)
from media_quality_lab.checks.evaluation import component, evaluated, number
from media_quality_lab.models import Measurement, StreamSubject
from media_quality_lab.models.enums import ExecutionStatus


def _video_subject(probe: Mapping[str, Any]) -> StreamSubject:
    """Locate the video stream the probe chose, so measurements can point at it."""
    index = 0
    raw = probe.get("video_streams_json")
    if isinstance(raw, str) and raw:
        try:
            streams = json.loads(raw)
        except ValueError:
            streams = []
        if isinstance(streams, list) and streams and isinstance(streams[0], dict):
            value = streams[0].get("index")
            if isinstance(value, int) and not isinstance(value, bool):
                index = value
    return StreamSubject(stream_index=index, stream_type="video")


def _stream_count_measurement(
    plan: CheckPlan,
    value: Any,
    *,
    stream_type: str,
) -> Measurement:
    return Measurement(
        measurement_id=plan.measurement_id(1),
        metric_name="stream_count",
        value=value,
        scope="asset",
        details={"stream_type": stream_type},
    )


def check_allowed_extension(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Compare the file extension against the profile's allow-list."""
    extension = PurePath(ctx.display_name).suffix.lower()
    allowed = [
        str(item).lower()
        for item in (plan.criteria.get("allowed_extensions") or [])
    ]
    matched = extension in allowed
    measurement = Measurement(
        measurement_id=plan.measurement_id(1),
        metric_name="extension_allowed",
        value=matched,
        scope="asset",
        details={"extension": extension, "allowed_extensions": allowed},
    )
    findings = []
    if not matched:
        findings.append(
            plan.finding(
                1,
                "EXTENSION_NOT_ALLOWED",
                f"扩展名 {component(extension)} 不在允许列表内：{', '.join(allowed) or '（空）'}",
                measurement_refs=[measurement.measurement_id],
            )
        )
    return CheckOutcome(
        measurements=[measurement],
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


def check_video_stream_required(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Verify the container exposes a playable video stream."""
    probe = ctx.probe()
    count = int(probe.get("video_stream_count") or 0)
    measurement = _stream_count_measurement(plan, count, stream_type="video")
    findings = []
    required = bool(plan.criteria.get("required", True))
    if required and count == 0:
        findings.append(
            plan.finding(
                1,
                "VIDEO_STREAM_MISSING",
                "容器内没有可播放的视频流",
                measurement_refs=[measurement.measurement_id],
            )
        )
    return CheckOutcome(
        measurements=[measurement],
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


def check_audio_stream_required(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Verify the container exposes an audio stream, when the profile wants one."""
    probe = ctx.probe()
    count = int(probe.get("audio_stream_count") or 0)
    measurement = _stream_count_measurement(plan, count, stream_type="audio")
    findings = []
    required = bool(plan.criteria.get("required", True))
    if required and count == 0:
        findings.append(
            plan.finding(
                1,
                "AUDIO_STREAM_MISSING",
                "容器内没有音频流",
                measurement_refs=[measurement.measurement_id],
            )
        )
    return CheckOutcome(
        measurements=[measurement],
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


def check_resolution(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Compare the frame geometry, long edge first.

    The criteria are expressed as edges rather than ``1080x1920`` so that the
    same profile accepts both orientations of a short video.
    """
    probe = ctx.probe()
    width = probe.get("width")
    height = probe.get("height")
    if not width or not height:
        raise CheckSkipped(
            ExecutionStatus.NOT_APPLICABLE,
            "GEOMETRY_UNKNOWN",
            "FFprobe 未给出画面尺寸，无法判断分辨率",
        )

    subject = _video_subject(probe)
    width_measurement = Measurement(
        measurement_id=plan.measurement_id(1),
        metric_name="width",
        value=int(width),
        scope="stream",
        unit="px",
        subject=subject,
    )
    height_measurement = Measurement(
        measurement_id=plan.measurement_id(2),
        metric_name="height",
        value=int(height),
        scope="stream",
        unit="px",
        subject=subject,
    )

    long_edge = max(int(width), int(height))
    short_edge = min(int(width), int(height))
    findings = []

    min_long = plan.criteria.get("min_long_edge")
    if min_long is not None and long_edge < min_long:
        findings.append(
            plan.finding(
                1,
                "RESOLUTION_LONG_EDGE_BELOW_MIN",
                f"画面长边 {long_edge}px 低于要求 {number(min_long)}px（实际 {width}x{height}）",
                measurement_refs=[
                    width_measurement.measurement_id,
                    height_measurement.measurement_id,
                ],
            )
        )

    min_short = plan.criteria.get("min_short_edge")
    if min_short is not None and short_edge < min_short:
        findings.append(
            plan.finding(
                2,
                "RESOLUTION_SHORT_EDGE_BELOW_MIN",
                f"画面短边 {short_edge}px 低于要求 {number(min_short)}px（实际 {width}x{height}）",
                measurement_refs=[
                    width_measurement.measurement_id,
                    height_measurement.measurement_id,
                ],
            )
        )

    return CheckOutcome(
        measurements=[width_measurement, height_measurement],
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


def check_frame_rate(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Compare the frame rate the probe settled on against the profile bounds."""
    probe = ctx.probe()
    fps = probe.get("fps")
    if fps is None:
        raise CheckSkipped(
            ExecutionStatus.NOT_APPLICABLE,
            "FRAME_RATE_UNKNOWN",
            "FFprobe 未给出帧率，无法判断",
        )

    measurement = Measurement(
        measurement_id=plan.measurement_id(1),
        metric_name="frame_rate",
        value=float(fps),
        scope="stream",
        unit="fps",
        subject=_video_subject(probe),
        details={"fps_source": probe.get("fps_source")},
    )

    findings = []
    min_fps = plan.criteria.get("min_fps")
    max_fps = plan.criteria.get("max_fps")
    if min_fps is not None and float(fps) < min_fps:
        findings.append(
            plan.finding(
                1,
                "FRAME_RATE_BELOW_MIN",
                f"帧率 {number(float(fps))}fps 低于下限 {number(min_fps)}fps",
                measurement_refs=[measurement.measurement_id],
            )
        )
    if max_fps is not None and float(fps) > max_fps:
        findings.append(
            plan.finding(
                2,
                "FRAME_RATE_ABOVE_MAX",
                f"帧率 {number(float(fps))}fps 高于上限 {number(max_fps)}fps",
                measurement_refs=[measurement.measurement_id],
            )
        )

    return CheckOutcome(
        measurements=[measurement],
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


def check_duration(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Compare the container duration against the profile bounds."""
    probe = ctx.probe()
    duration = probe.get("duration")
    if duration is None:
        raise CheckSkipped(
            ExecutionStatus.NOT_APPLICABLE,
            "DURATION_UNKNOWN",
            "FFprobe 未给出时长，无法判断",
        )

    measurement = Measurement(
        measurement_id=plan.measurement_id(1),
        metric_name="duration_seconds",
        value=float(duration),
        scope="asset",
        unit="s",
    )

    findings = []
    min_seconds = plan.criteria.get("min_seconds")
    max_seconds = plan.criteria.get("max_seconds")
    if min_seconds is not None and float(duration) < min_seconds:
        findings.append(
            plan.finding(
                1,
                "DURATION_BELOW_MIN",
                f"时长 {number(float(duration))}s 短于下限 {number(min_seconds)}s",
                measurement_refs=[measurement.measurement_id],
            )
        )
    if max_seconds is not None and float(duration) > max_seconds:
        findings.append(
            plan.finding(
                2,
                "DURATION_ABOVE_MAX",
                f"时长 {number(float(duration))}s 超过上限 {number(max_seconds)}s",
                measurement_refs=[measurement.measurement_id],
            )
        )

    return CheckOutcome(
        measurements=[measurement],
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


def check_video_codec(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Compare the video codec name against the profile's allow-list."""
    probe = ctx.probe()
    codec = probe.get("video_codec")
    if not codec:
        raise CheckSkipped(
            ExecutionStatus.NOT_APPLICABLE,
            "VIDEO_CODEC_UNKNOWN",
            "FFprobe 未给出视频编码，无法判断",
        )

    measurement = Measurement(
        measurement_id=plan.measurement_id(1),
        metric_name="video_codec",
        value=str(codec),
        scope="stream",
        subject=_video_subject(probe),
    )

    allowed = [str(item).lower() for item in (plan.criteria.get("allowed") or [])]
    findings = []
    if allowed and str(codec).lower() not in allowed:
        findings.append(
            plan.finding(
                1,
                "VIDEO_CODEC_NOT_ALLOWED",
                f"视频编码 {codec} 不在允许列表内：{', '.join(allowed)}",
                measurement_refs=[measurement.measurement_id],
            )
        )

    return CheckOutcome(
        measurements=[measurement],
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


def check_video_bitrate(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Compare the video stream bit rate, falling back to the container rate."""
    probe = ctx.probe()
    bit_rate = probe.get("video_bit_rate")
    source = "stream"
    if bit_rate is None:
        # A container without per-stream bit rates (raw MPEG-TS, some MOV files)
        # still reports a format-level rate; accepting it keeps the check
        # measurable instead of silently dropping it.
        bit_rate = probe.get("bit_rate")
        source = "container"
    if bit_rate is None:
        raise CheckSkipped(
            ExecutionStatus.NOT_APPLICABLE,
            "VIDEO_BITRATE_UNKNOWN",
            "FFprobe 未给出码率，无法判断",
        )

    measurement = Measurement(
        measurement_id=plan.measurement_id(1),
        metric_name="video_bitrate_bps",
        value=int(bit_rate),
        scope="stream",
        unit="bit/s",
        subject=_video_subject(probe),
        details={"source": source},
    )

    findings = []
    min_bps = plan.criteria.get("min_bps")
    if min_bps is not None and int(bit_rate) < min_bps:
        findings.append(
            plan.finding(
                1,
                "BITRATE_BELOW_MIN",
                f"码率 {number(int(bit_rate))}bit/s 低于下限 {number(min_bps)}bit/s",
                measurement_refs=[measurement.measurement_id],
            )
        )
    max_bps = plan.criteria.get("max_bps")
    if max_bps is not None and int(bit_rate) > max_bps:
        findings.append(
            plan.finding(
                2,
                "BITRATE_ABOVE_MAX",
                f"码率 {number(int(bit_rate))}bit/s 高于上限 {number(max_bps)}bit/s",
                measurement_refs=[measurement.measurement_id],
            )
        )

    return CheckOutcome(
        measurements=[measurement],
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


PROBE_EXECUTORS = {
    "file.allowed_extension": check_allowed_extension,
    "file.video_stream_required": check_video_stream_required,
    "file.audio_stream_required": check_audio_stream_required,
    "video.resolution": check_resolution,
    "video.frame_rate": check_frame_rate,
    "video.duration": check_duration,
    "video.codec": check_video_codec,
    "video.bitrate": check_video_bitrate,
}
