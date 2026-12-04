"""Checks answered by the audio analysis, plus the one container timing rule.

Two shapes live here and they are not the same rule with different numbers:

* **a single scalar per asset** - integrated loudness, loudness range, sample
  peak, true peak, clipping ratio. One measurement, at most one finding. The
  comparisons differ only in which side of the number is the bad one, which is
  why they share :func:`_ceiling_check` instead of five near-identical bodies;
* **a set of intervals with a position** - silence. A leading silence and an
  internal one are the same measurement and different problems, so the interval
  carries its position and each position gets its own limit.

The A/V timing rule is here because it is the other rule S1-5 owed, and because
it is the only one that reads the probe instead of the audio pass: it compares
stream durations, and a difference is a container observation, never a claim
about A/V sync.

Interval events whose end FFmpeg left open are counted but not judged, exactly as
the video event rules do: inventing a duration for them would be a measurement
rather than a judgement.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from media_quality_lab.checks.context import (
    CheckOutcome,
    CheckPlan,
    CheckSkipped,
    ExecutionContext,
)
from media_quality_lab.checks.evaluation import evaluated, number
from media_quality_lab.checks.interval_aggregation import IntervalBreach, merge_breaches
from media_quality_lab.models import Measurement, TimeRange
from media_quality_lab.models.enums import ExecutionStatus

#: Silence positions, in the order the report lists them. The order is authored
#: rather than sorted so a report reads front-of-file to back-of-file.
SILENCE_POSITIONS = ("leading", "internal", "trailing")

_SILENCE_LABELS = {
    "leading": "片头静音",
    "internal": "片中静音",
    "trailing": "片尾静音",
}

_SILENCE_CODES = {
    "leading": "SILENCE_LEADING_EXCEEDED",
    "internal": "SILENCE_INTERNAL_EXCEEDED",
    "trailing": "SILENCE_TRAILING_EXCEEDED",
}

_SILENCE_LIMITS = {
    "leading": "max_leading_seconds",
    "internal": "max_internal_seconds",
    "trailing": "max_trailing_seconds",
}


def _section_number(analysis: Mapping[str, Any], section: str, key: str) -> float | None:
    """One measured number, or ``None`` when the filter did not report it."""
    block = analysis.get(section) or {}
    value = block.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _asset_measurement(
    plan: CheckPlan,
    *,
    metric_name: str,
    value: float,
    unit: str | None,
    details: Mapping[str, Any] | None = None,
) -> Measurement:
    return Measurement(
        measurement_id=plan.measurement_id(1),
        metric_name=metric_name,
        value=value,
        scope="asset",
        unit=unit,
        details=dict(details or {}),
    )


def _ceiling_check(
    plan: CheckPlan,
    ctx: ExecutionContext,
    *,
    section: str,
    key: str,
    metric_name: str,
    unit: str,
    label: str,
    limit_key: str,
    code: str,
    details: Mapping[str, Any] | None = None,
) -> CheckOutcome:
    """Measure one number and flag it when it sits above the authored ceiling.

    ``unit`` is a bare unit ("LU", "dBFS", "s"), the same shape every other
    executor writes into ``Measurement.unit``. The finding message re-inserts the
    separating space itself, because "超过上限 0.5" without saying 0.5 of what is
    the kind of message that makes a reader open the profile anyway.
    """
    value = _section_number(ctx.audio_analysis(), section, key)
    if value is None:
        raise CheckSkipped(
            ExecutionStatus.NOT_APPLICABLE,
            "MEASUREMENT_UNAVAILABLE",
            f"FFmpeg 没有报告{label}，无法测量",
        )

    measurement = _asset_measurement(
        plan,
        metric_name=metric_name,
        value=value,
        unit=unit or None,
        details=details,
    )

    findings = []
    limit = plan.criteria.get(limit_key)
    if limit is not None and value > float(limit):
        findings.append(
            plan.finding(
                1,
                code,
                f"{label} {number(value)} {unit}，超过上限 {number(float(limit))} {unit}",
                measurement_refs=[measurement.measurement_id],
            )
        )

    return CheckOutcome(
        measurements=[measurement],
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


def check_integrated_loudness(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Compare integrated loudness to a target, within a stated tolerance.

    Judged only when both the target and the tolerance are authored: a target
    alone would make every file off-target by some amount, and a tolerance alone
    has nothing to be tolerant about.
    """
    value = _section_number(ctx.audio_analysis(), "loudness", "integrated_lufs")
    if value is None:
        raise CheckSkipped(
            ExecutionStatus.NOT_APPLICABLE,
            "MEASUREMENT_UNAVAILABLE",
            "EBU R128 没有输出整体响度汇总，无法测量",
        )

    measurement = _asset_measurement(
        plan,
        metric_name="integrated_loudness_lufs",
        value=value,
        unit="LUFS",
    )

    findings = []
    target = plan.criteria.get("target_lufs")
    tolerance = plan.criteria.get("tolerance_lu")
    if target is not None and tolerance is not None:
        deviation = round(value - float(target), 6)
        if abs(deviation) > float(tolerance):
            findings.append(
                plan.finding(
                    1,
                    "LOUDNESS_OFF_TARGET",
                    f"整体响度 {number(value)} LUFS，偏离目标 {number(float(target))} LUFS "
                    f"达 {number(abs(deviation))} LU，超过允许 {number(float(tolerance))} LU",
                    measurement_refs=[measurement.measurement_id],
                )
            )

    return CheckOutcome(
        measurements=[measurement],
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


def check_loudness_range(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Measure the loudness range, and apply a ceiling only if one is authored."""
    return _ceiling_check(
        plan,
        ctx,
        section="loudness",
        key="range_lu",
        metric_name="loudness_range_lu",
        unit="LU",
        label="响度范围",
        limit_key="max_lu",
        code="LOUDNESS_RANGE_EXCEEDED",
    )


def check_sample_peak(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Sample peak of the decoded samples, against an authored ceiling."""
    return _ceiling_check(
        plan,
        ctx,
        section="samples",
        key="peak_level_dbfs",
        metric_name="sample_peak_dbfs",
        unit="dBFS",
        label="采样峰值",
        limit_key="max_dbfs",
        code="SAMPLE_PEAK_EXCEEDED",
    )


def check_true_peak(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Inter-sample true peak, against an authored ceiling."""
    return _ceiling_check(
        plan,
        ctx,
        section="loudness",
        key="true_peak_dbfs",
        metric_name="true_peak_dbfs",
        unit="dBFS",
        label="真峰值",
        limit_key="max_dbfs",
        code="TRUE_PEAK_EXCEEDED",
    )


def check_clipping(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Full-scale sample ratio, reported together with the flat factor.

    The ratio alone cannot distinguish "one full-scale sample" from "a flat top
    that lasted a millisecond", so the flat factor is measured alongside it even
    though only the ratio has a criterion.
    """
    analysis = ctx.audio_analysis()
    ratio = _section_number(analysis, "samples", "clipping_ratio")
    if ratio is None:
        raise CheckSkipped(
            ExecutionStatus.NOT_APPLICABLE,
            "MEASUREMENT_UNAVAILABLE",
            "astats 没有报告样本统计，无法计算削波比例",
        )

    flat = _section_number(analysis, "samples", "flat_factor")
    block: Mapping[str, Any] = analysis.get("samples") or {}

    measurements = [
        Measurement(
            measurement_id=plan.measurement_id(1),
            metric_name="clipping_ratio",
            value=ratio,
            scope="asset",
            unit="ratio",
            details={
                "full_scale": block.get("full_scale"),
                "peak_count": block.get("peak_count"),
                "number_of_samples": block.get("number_of_samples"),
            },
        )
    ]
    if flat is not None:
        measurements.append(
            Measurement(
                measurement_id=plan.measurement_id(2),
                metric_name="flat_factor",
                value=flat,
                scope="asset",
                unit="ratio",
            )
        )

    findings = []
    limit = plan.criteria.get("max_ratio")
    if limit is not None and ratio > float(limit):
        findings.append(
            plan.finding(
                1,
                "CLIPPING_RATIO_EXCEEDED",
                f"满幅样本比例 {number(ratio)}，超过上限 {number(float(limit))}",
                measurement_refs=[measurements[0].measurement_id],
            )
        )

    return CheckOutcome(
        measurements=measurements,
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


def check_silence(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Measure silence intervals and judge each position against its own limit.

    An interval still open when the file ends has no measured duration, so it is
    counted in ``event_count`` and left out of the per-position limits. It is also
    left out of ``max_total_seconds``: a lower bound added into a total would
    silently understate the total while looking complete.

    ``all_silence_intervals_measured`` states that subtraction's result as one
    boolean. It is an observation, not a criterion: judging reads the limits
    above only, so adding it changes no verdict. It exists because "no silence
    exceeded its limit" and "the silence could not be measured" currently share
    the same report shape (G18), and a consumer had to recompute
    ``measured_intervals + unclosed_events`` to tell them apart.
    """
    analysis = ctx.audio_analysis()
    report: Mapping[str, Any] = analysis.get("silence") or {}
    events = [event for event in report.get("events") or [] if isinstance(event, dict)]

    measurements: list[Measurement] = []
    closed: list[IntervalBreach] = []
    by_position: dict[str, list[IntervalBreach]] = {position: [] for position in SILENCE_POSITIONS}
    unclosed = 0

    for ordinal, event in enumerate(events, start=1):
        position = event.get("position")
        start = event.get("start_seconds")
        end = event.get("end_seconds")
        duration = event.get("duration_seconds")
        if position is None or start is None or end is None or duration is None:
            unclosed += 1
            continue
        if float(duration) <= 0 or float(end) <= float(start):
            unclosed += 1
            continue

        measurement = Measurement(
            measurement_id=plan.measurement_id(len(measurements) + 1),
            metric_name="silence_interval_duration_seconds",
            value=float(duration),
            scope="interval",
            unit="s",
            time_range=TimeRange(float(start), float(end)),
            details={"event_index": ordinal, "position": position},
        )
        measurements.append(measurement)
        breach = IntervalBreach(
            measurement_id=measurement.measurement_id,
            start_seconds=float(start),
            end_seconds=float(end),
            duration_seconds=float(duration),
        )
        closed.append(breach)
        if position in by_position:
            by_position[position].append(breach)

    count_measurement = Measurement(
        measurement_id=plan.measurement_id(len(measurements) + 1),
        metric_name="event_count",
        value=len(events),
        scope="asset",
        details={
            "measured_intervals": len(closed),
            "unclosed_events": unclosed,
            "position_known": bool(report.get("position_known")),
            # Observation only. Detail keys are free-form inside the 1.0 report
            # schema, so this is additive for readers that do not know it, and no
            # criterion below reads it.
            "all_silence_intervals_measured": unclosed == 0,
        },
    )
    measurements.append(count_measurement)

    findings = []
    ordinal = 0

    for position in SILENCE_POSITIONS:
        limit = plan.criteria.get(_SILENCE_LIMITS[position])
        if limit is None:
            continue
        breaches = [
            breach
            for breach in by_position[position]
            if breach.duration_seconds > float(limit)
        ]
        if not breaches:
            continue
        ordinal += 1
        findings.append(
            merge_breaches(
                plan,
                ordinal,
                breaches,
                code=_SILENCE_CODES[position],
                label=_SILENCE_LABELS[position],
                limit=float(limit),
            )
        )

    total_seconds = round(sum(breach.duration_seconds for breach in closed), 6)
    max_total = plan.criteria.get("max_total_seconds")
    if max_total is not None and total_seconds > float(max_total):
        ordinal += 1
        findings.append(
            plan.finding(
                ordinal,
                "SILENCE_TOTAL_EXCEEDED",
                f"静音累计 {number(total_seconds)}s，超过上限 {number(float(max_total))}s",
                measurement_refs=[breach.measurement_id for breach in closed],
            )
        )

    max_count = plan.criteria.get("max_event_count")
    if max_count is not None and len(events) > int(max_count):
        ordinal += 1
        findings.append(
            plan.finding(
                ordinal,
                "SILENCE_EVENT_COUNT_EXCEEDED",
                f"静音出现 {len(events)} 次，超过上限 {number(int(max_count))} 次",
                measurement_refs=[count_measurement.measurement_id],
            )
        )

    return CheckOutcome(
        measurements=measurements,
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


def _stream_duration(probe: Mapping[str, Any], key: str) -> float | None:
    """Duration of the first stream in one of the probe's stream lists."""
    raw = probe.get(key)
    if not raw:
        return None
    try:
        streams = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not streams or not isinstance(streams[0], dict):
        return None
    value = streams[0].get("duration")
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def check_stream_duration_consistency(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Compare the audio and video stream durations the container reports."""
    probe = ctx.probe()
    video = _stream_duration(probe, "video_streams_json")
    audio = _stream_duration(probe, "audio_streams_json")
    if video is None or audio is None:
        raise CheckSkipped(
            ExecutionStatus.NOT_APPLICABLE,
            "STREAM_DURATION_UNKNOWN",
            "容器没有同时给出音频与视频流时长，无法比较",
        )

    delta = round(abs(video - audio), 6)
    measurement = _asset_measurement(
        plan,
        metric_name="stream_duration_delta_seconds",
        value=delta,
        unit="s",
        details={"video_stream_duration_seconds": video, "audio_stream_duration_seconds": audio},
    )

    findings = []
    limit = plan.criteria.get("max_delta_seconds")
    if limit is not None and delta > float(limit):
        findings.append(
            plan.finding(
                1,
                "STREAM_DURATION_MISMATCH",
                f"音频与视频流时长相差 {number(delta)}s（视频 {number(video)}s / "
                f"音频 {number(audio)}s），超过上限 {number(float(limit))}s",
                measurement_refs=[measurement.measurement_id],
            )
        )

    return CheckOutcome(
        measurements=[measurement],
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


AUDIO_EXECUTORS = {
    "audio.integrated_loudness": check_integrated_loudness,
    "audio.loudness_range": check_loudness_range,
    "audio.sample_peak": check_sample_peak,
    "audio.true_peak": check_true_peak,
    "audio.clipping": check_clipping,
    "audio.silence": check_silence,
    "av_timing.stream_duration_consistency": check_stream_duration_consistency,
}

__all__ = [
    "AUDIO_EXECUTORS",
    "SILENCE_POSITIONS",
    "check_clipping",
    "check_integrated_loudness",
    "check_loudness_range",
    "check_sample_peak",
    "check_silence",
    "check_stream_duration_consistency",
    "check_true_peak",
]
