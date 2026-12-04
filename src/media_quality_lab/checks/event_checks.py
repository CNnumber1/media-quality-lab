"""Checks answered by the FFmpeg event analysis.

Black screen, freeze and blur all come from the same two filter passes, so they
share one memoised analysis on the context and differ only in what they read out
of it and which criteria they apply.

Each detected interval becomes an ``interval`` measurement, which is what lets a
finding point at the exact second that broke the rule instead of only reporting
a count. An interval the detector left open because the file ended while the
screen was still black (or still) is closed at the media duration by the
analyzer, which records how it was closed in ``end_source``
(``detector`` / ``media_eof``). Those EOF-closed intervals therefore carry a real
duration and are judged like any other: an asset that is black for its whole
length must not report 0 s of accumulated anomaly, or every
``max_total_seconds`` rule would pass it.

The one case that stays unjudgeable is a genuinely unmeasurable one: no end from
the detector *and* no media duration to close it against (``Duration: N/A``).
Those intervals are counted rather than invented - the ``event_count``
measurement reports how many, and how many of those were open-ended and how many
were closed at EOF - and they do not enter ``max_total_seconds``. Inventing a
duration there would be a measurement, not a judgement. That asymmetry is
deliberate and has to stay visible, which is why the counts are recorded instead
of the events dropped.

Several breached intervals become **one** finding per criterion (see
:mod:`media_quality_lab.checks.interval_aggregation`), so the number of findings
keeps meaning "how many criteria were broken".
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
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
from media_quality_lab.models.enums import ExecutionStatus, Severity

#: Severity per judgement dimension, or ``None`` to inherit the check level.
#:
#: The mechanism exists so a rule can say "a single interval over the limit is an
#: error, but merely having too many short ones is a warning" without the
#: dimension being hard-coded into the finding calls. Which dimension deserves
#: which level is a business decision that belongs to the profile review, so the
#: default is to inherit and no level is invented here.
DIMENSION_SEVERITY: Mapping[str, Severity | None] = MappingProxyType(
    {
        "single_interval": None,
        "total_seconds": None,
        "event_count": None,
    }
)

#: Slack allowed when comparing a reported interval against the declared floor.
#:
#: The floor is enforced here for both event kinds, but ``freezedetect`` already
#: enforces the same value itself and its idea of a boundary is not exact: an
#: interval that ended exactly at ``d`` is reported as ``1.999`` often enough that
#: a naive comparison would throw away events the filter had just accepted. The
#: tolerance only absorbs that rounding; it is far below a frame at any sane rate,
#: so it cannot hide a genuinely short interval.
_DURATION_TOLERANCE_SECONDS = 1e-3


@dataclass(slots=True)
class _Intervals:
    """The measured intervals of one event kind, split by how they can be judged."""

    measurements: list[Measurement] = field(default_factory=list)
    closed: list[IntervalBreach] = field(default_factory=list)
    unclosed_indices: list[int] = field(default_factory=list)
    media_eof_indices: list[int] = field(default_factory=list)

    @property
    def total_seconds(self) -> float:
        return round(sum(breach.duration_seconds for breach in self.closed), 6)


def _interval_events(analysis: Mapping[str, Any], key: str) -> list[tuple[int, dict[str, Any]]]:
    """The raw events of one kind, each with the ordinal the detector gave it.

    The ordinal is carried rather than recomputed after filtering so that
    ``event_index`` in a measurement still points at the event it came from in
    the analysis, even when shorter intervals were dropped in between.
    """
    report = analysis.get(key) or {}
    events = report.get("events") or []
    return [
        (ordinal, event)
        for ordinal, event in enumerate(events, start=1)
        if isinstance(event, dict)
    ]


def _drop_sub_threshold_events(
    events: list[tuple[int, dict[str, Any]]],
    *,
    threshold: float | None,
) -> tuple[list[tuple[int, dict[str, Any]]], int]:
    """Apply the profile's shortest candidate event, returning what was dropped.

    Only intervals with a usable duration are candidates for dropping. An event
    the analyzer closed at media EOF has a real duration and is judged normally;
    an event with no end at all is unmeasurable rather than short, so it is kept
    and reported through ``unclosed_events`` where it belongs. A floor of zero
    means "no floor", which is what the registry default already says.
    """
    if threshold is None or threshold <= 0:
        return events, 0

    kept: list[tuple[int, dict[str, Any]]] = []
    dropped = 0
    for ordinal, event in events:
        duration = event.get("duration_seconds")
        if duration is not None and float(duration) + _DURATION_TOLERANCE_SECONDS < threshold:
            dropped += 1
            continue
        kept.append((ordinal, event))
    return kept, dropped


def _collect_intervals(
    plan: CheckPlan,
    events: list[tuple[int, dict[str, Any]]],
    *,
    metric_name: str,
) -> _Intervals:
    """Turn raw events into interval measurements, keeping open ones separate."""
    collected = _Intervals()
    for ordinal, event in events:
        duration = event.get("duration_seconds")
        start = event.get("start_seconds")
        end = event.get("end_seconds")
        if duration is None or start is None or end is None:
            collected.unclosed_indices.append(ordinal)
            continue
        if float(duration) <= 0 or float(end) <= float(start):
            collected.unclosed_indices.append(ordinal)
            continue
        end_source = event.get("end_source")
        if end_source == "media_eof":
            collected.media_eof_indices.append(ordinal)
        measurement = Measurement(
            measurement_id=plan.measurement_id(len(collected.measurements) + 1),
            metric_name=metric_name,
            value=float(duration),
            scope="interval",
            unit="s",
            time_range=TimeRange(float(start), float(end)),
            details={"event_index": ordinal, "end_source": end_source},
        )
        collected.measurements.append(measurement)
        collected.closed.append(
            IntervalBreach(
                measurement_id=measurement.measurement_id,
                start_seconds=float(start),
                end_seconds=float(end),
                duration_seconds=float(duration),
            )
        )
    return collected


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
    raw_events = _interval_events(analysis, event_key)
    candidate_floor = plan.params.get("min_candidate_duration_seconds")
    detection_floor = None if candidate_floor is None else float(candidate_floor)
    events, sub_threshold_events = _drop_sub_threshold_events(
        raw_events, threshold=detection_floor
    )
    intervals = _collect_intervals(plan, events, metric_name=metric_name)

    count_measurement = Measurement(
        measurement_id=plan.measurement_id(len(intervals.measurements) + 1),
        metric_name="event_count",
        value=len(events),
        scope="asset",
        details={
            "event_kind": label,
            "measured_intervals": len(intervals.closed),
            "unclosed_events": len(intervals.unclosed_indices),
            "media_eof_events": len(intervals.media_eof_indices),
            # What the detector reported versus what the profile accepted as an
            # event. The gap is the part of the measurement the check layer
            # decided, so it is recorded instead of being silently folded in.
            "detected_events": len(raw_events),
            "sub_threshold_events": sub_threshold_events,
            "min_candidate_duration_seconds": detection_floor,
        },
    )
    intervals.measurements.append(count_measurement)

    findings = []
    ordinal = 0

    max_single = plan.criteria.get("max_single_interval_seconds")
    if max_single is not None:
        breaches = [
            breach for breach in intervals.closed if breach.duration_seconds > float(max_single)
        ]
        if breaches:
            ordinal += 1
            findings.append(
                merge_breaches(
                    plan,
                    ordinal,
                    breaches,
                    code=codes[0],
                    label=label,
                    limit=float(max_single),
                    severity=DIMENSION_SEVERITY["single_interval"],
                )
            )

    max_total = plan.criteria.get("max_total_seconds")
    if max_total is not None and intervals.total_seconds > float(max_total):
        ordinal += 1
        findings.append(
            plan.finding(
                ordinal,
                codes[1],
                f"{label}累计 {number(intervals.total_seconds)}s，超过上限 "
                f"{number(float(max_total))}s",
                measurement_refs=[breach.measurement_id for breach in intervals.closed],
                severity=DIMENSION_SEVERITY["total_seconds"],
            )
        )

    max_count = plan.criteria.get("max_event_count")
    if max_count is not None and len(events) > int(max_count):
        ordinal += 1
        findings.append(
            plan.finding(
                ordinal,
                codes[2],
                f"{label}出现 {len(events)} 次，超过上限 {number(int(max_count))} 次",
                measurement_refs=[count_measurement.measurement_id],
                severity=DIMENSION_SEVERITY["event_count"],
            )
        )

    return CheckOutcome(
        measurements=intervals.measurements,
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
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
    if min_mean is not None and mean_measurement is not None and float(mean_score) < float(min_mean):
        ordinal += 1
        findings.append(
            plan.finding(
                ordinal,
                "BLUR_MEAN_BELOW_FLOOR",
                f"模糊指标均值 {number(float(mean_score))} 低于下限 {number(float(min_mean))}",
                measurement_refs=[mean_measurement.measurement_id],
            )
        )

    min_floor = plan.criteria.get("min_score_min")
    if min_floor is not None and min_measurement is not None and float(min_score) < float(min_floor):
        ordinal += 1
        findings.append(
            plan.finding(
                ordinal,
                "BLUR_MIN_BELOW_FLOOR",
                f"模糊指标最小值 {number(float(min_score))} 低于下限 {number(float(min_floor))}",
                measurement_refs=[min_measurement.measurement_id],
            )
        )

    return CheckOutcome(
        measurements=measurements,
        findings=findings,
        evaluation=evaluated(plan, findings),
        criteria_applied=plan.applied_criteria(),
    )


EVENT_EXECUTORS = {
    "video.black_screen": check_black_screen,
    "video.freeze": check_freeze,
    "video.blur": check_blur,
}

__all__ = ["DIMENSION_SEVERITY", "EVENT_EXECUTORS", "check_black_screen", "check_blur", "check_freeze"]
