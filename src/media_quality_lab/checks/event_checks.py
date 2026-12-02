"""Checks answered by the FFmpeg event analysis.

Black screen, freeze and blur all come from the same two filter passes, so they
share one memoised analysis on the context and differ only in what they read out
of it and which criteria they apply.

Each detected interval becomes an ``interval`` measurement, which is what lets a
finding point at the exact second that broke the rule instead of only reporting
a count. Intervals whose duration FFmpeg left open (the file ends while the
screen is still black) cannot be expressed as a half-open range with a length;
those are counted but not measured, and the count still carries the verdict.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from media_quality_lab.checks.context import (
    CheckOutcome,
    CheckPlan,
    CheckSkipped,
    ExecutionContext,
)
from media_quality_lab.checks.evaluation import evaluated, number
from media_quality_lab.models import Measurement, TimeRange
from media_quality_lab.models.enums import ExecutionStatus


def _interval_events(analysis: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    report = analysis.get(key) or {}
    events = report.get("events") or []
    return [event for event in events if isinstance(event, dict)]


def _interval_check(
    plan: CheckPlan,
    ctx: ExecutionContext,
    *,
    event_key: str,
    label: str,
    metric_name: str,
    codes: tuple[str, str, str],
) -> CheckOutcome:
    """Measure the intervals of one event kind and judge them by the criteria."""
    analysis = ctx.analysis()
    events = _interval_events(analysis, event_key)

    measurements: list[Measurement] = []
    intervals: list[tuple[str, float]] = []

    for ordinal, event in enumerate(events, start=1):
        duration = event.get("duration_seconds")
        start = event.get("start_seconds")
        end = event.get("end_seconds")
        if duration is None or start is None or end is None:
            continue
        if float(duration) <= 0 or float(end) <= float(start):
            continue
        measurement = Measurement(
            measurement_id=plan.measurement_id(len(measurements) + 1),
            metric_name=metric_name,
            value=float(duration),
            scope="interval",
            unit="s",
            time_range=TimeRange(float(start), float(end)),
            details={"event_index": ordinal},
        )
        measurements.append(measurement)
        intervals.append((measurement.measurement_id, float(duration)))

    count_measurement = Measurement(
        measurement_id=plan.measurement_id(len(measurements) + 1),
        metric_name="event_count",
        value=len(events),
        scope="asset",
        details={"event_kind": label},
    )
    measurements.append(count_measurement)

    total_seconds = round(sum(duration for _, duration in intervals), 6)
    findings = []
    ordinal = 0

    max_single = plan.criteria.get("max_single_interval_seconds")
    if max_single is not None:
        for measurement_id, duration in intervals:
            if duration > max_single:
                ordinal += 1
                findings.append(
                    plan.finding(
                        ordinal,
                        codes[0],
                        f"{label}单段持续 {number(duration)}s，超过上限 {number(max_single)}s",
                        measurement_refs=[measurement_id],
                    )
                )

    max_total = plan.criteria.get("max_total_seconds")
    if max_total is not None and total_seconds > max_total:
        ordinal += 1
        findings.append(
            plan.finding(
                ordinal,
                codes[1],
                f"{label}累计 {number(total_seconds)}s，超过上限 {number(max_total)}s",
                measurement_refs=[mid for mid, _ in intervals],
            )
        )

    max_count = plan.criteria.get("max_event_count")
    if max_count is not None and len(events) > max_count:
        ordinal += 1
        findings.append(
            plan.finding(
                ordinal,
                codes[2],
                f"{label}出现 {len(events)} 次，超过上限 {number(max_count)} 次",
                measurement_refs=[count_measurement.measurement_id],
            )
        )

    return CheckOutcome(
        measurements=measurements,
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=dict(plan.thresholds),
    )


def check_black_screen(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Judge the black intervals reported by ``blackdetect``."""
    return _interval_check(
        plan,
        ctx,
        event_key="black_screen",
        label="黑屏",
        metric_name="black_interval_duration_seconds",
        codes=("BLACK_INTERVAL_EXCEEDED", "BLACK_TOTAL_EXCEEDED", "BLACK_EVENT_COUNT_EXCEEDED"),
    )


def check_freeze(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Judge the frozen intervals reported by ``freezedetect``."""
    return _interval_check(
        plan,
        ctx,
        event_key="freeze",
        label="冻结",
        metric_name="freeze_interval_duration_seconds",
        codes=("FREEZE_INTERVAL_EXCEEDED", "FREEZE_TOTAL_EXCEEDED", "FREEZE_EVENT_COUNT_EXCEEDED"),
    )


def check_blur(plan: CheckPlan, ctx: ExecutionContext) -> CheckOutcome:
    """Record the sampled blur scores, and apply a floor only if one is authored.

    ``blurdetect`` reports an edge-width ratio, not a calibrated sharpness value,
    so the default profile measures it without judging it. A profile that does
    want a floor has to state one explicitly.
    """
    analysis = ctx.analysis()
    blur = analysis.get("blur") or {}
    sampled_frames = int(blur.get("sampled_frames") or 0)
    if sampled_frames == 0:
        raise CheckSkipped(
            ExecutionStatus.NOT_APPLICABLE,
            "NO_SAMPLED_FRAMES",
            "抽样没有得到任何画面帧，无法评估模糊度",
        )

    measurements: list[Measurement] = []
    mean_score = blur.get("score_mean")
    min_score = blur.get("score_min")
    mean_measurement = None
    if mean_score is not None:
        mean_measurement = Measurement(
            measurement_id=plan.measurement_id(len(measurements) + 1),
            metric_name="blur_score_mean",
            value=float(mean_score),
            scope="asset",
            unit="ratio",
            details={"metric": blur.get("metric")},
        )
        measurements.append(mean_measurement)

    min_measurement = None
    if min_score is not None:
        min_measurement = Measurement(
            measurement_id=plan.measurement_id(len(measurements) + 1),
            metric_name="blur_score_min",
            value=float(min_score),
            scope="asset",
            unit="ratio",
            details={"metric": blur.get("metric")},
        )
        measurements.append(min_measurement)

    measurements.append(
        Measurement(
            measurement_id=plan.measurement_id(len(measurements) + 1),
            metric_name="frame_count",
            value=sampled_frames,
            scope="asset",
            details={"sample_fps": blur.get("sample_fps")},
        )
    )

    findings = []
    ordinal = 0

    min_mean = plan.criteria.get("min_score_mean")
    if min_mean is not None and mean_measurement is not None and float(mean_score) < min_mean:
        ordinal += 1
        findings.append(
            plan.finding(
                ordinal,
                "BLUR_MEAN_BELOW_FLOOR",
                f"模糊指标均值 {number(float(mean_score))} 低于下限 {number(min_mean)}",
                measurement_refs=[mean_measurement.measurement_id],
            )
        )

    min_floor = plan.criteria.get("min_score_min")
    if min_floor is not None and min_measurement is not None and float(min_score) < min_floor:
        ordinal += 1
        findings.append(
            plan.finding(
                ordinal,
                "BLUR_MIN_BELOW_FLOOR",
                f"模糊指标最小值 {number(float(min_score))} 低于下限 {number(min_floor)}",
                measurement_refs=[min_measurement.measurement_id],
            )
        )

    return CheckOutcome(
        measurements=measurements,
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=dict(plan.thresholds),
    )


EVENT_EXECUTORS = {
    "video.black_screen": check_black_screen,
    "video.freeze": check_freeze,
    "video.blur": check_blur,
}
