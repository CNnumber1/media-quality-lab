"""Unit tests for the event checks: measuring, merging, and honest counting.

The event rules are the only ones whose output can be "several separate periods
of the same defect", so they are where a naive implementation reports three
findings where a reader expects one, or silently drops an interval FFmpeg left
open. Both mistakes look like working code, which is why they are pinned here
rather than only through the CLI.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from media_quality_lab.checks import event_checks
from media_quality_lab.checks.context import CheckPlan, CheckSkipped, ExecutionContext
from media_quality_lab.models.enums import EvaluationStatus, ExecutionStatus, Severity
from media_quality_lab.rules import DEFAULT_REGISTRY
from media_quality_lab.rules.loader import ResolvedCheck


def plan_for(
    rule_id: str,
    *,
    criteria: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    severity: Severity | None = None,
    floor: float = 0.0,
) -> CheckPlan:
    """A plan for the interval rules, with the shortest-candidate floor off.

    The floor is a separate dimension from the ones these tests are about, so it
    defaults to zero here and every test that cares sets it explicitly. Leaving it
    at the registry default would silently delete half the fixtures in this file:
    most of them are one- and two-second intervals, which is below the shipped
    two-second floor. The floor's own behaviour is pinned in
    :func:`test_intervals_shorter_than_the_declared_floor_are_not_events` and its
    neighbours rather than being smeared across unrelated assertions.
    """
    descriptor = DEFAULT_REGISTRY.get(rule_id)
    effective = dict(params if params is not None else descriptor.default_params)
    declared = descriptor.params_schema.get("properties", {})
    if "min_candidate_duration_seconds" in declared and not (
        params is not None and "min_candidate_duration_seconds" in params
    ):
        effective["min_candidate_duration_seconds"] = floor
    check = ResolvedCheck(
        rule_id=rule_id,
        category=descriptor.category,
        params=effective,
        criteria=dict(criteria or {}),
        severity=severity or descriptor.default_severity,
        descriptor=descriptor,
    )
    return CheckPlan(check=check, check_result_id=f"asset-a-{rule_id.replace('.', '-')}")


def context_for(analysis: Mapping[str, Any]) -> ExecutionContext:
    return ExecutionContext(
        display_name="a.mp4",
        probe_provider=dict,
        analysis_provider=lambda: analysis,
    )


def interval(start: float, end: float) -> dict[str, float]:
    return {"start_seconds": start, "end_seconds": end, "duration_seconds": round(end - start, 6)}


def black_events(*windows: dict[str, float]) -> dict[str, Any]:
    return {"black_screen": {"events": list(windows)}, "freeze": {"events": []}}


# --------------------------------------------------------------------------
# Measuring: what counts, and what is only counted
# --------------------------------------------------------------------------


def test_each_interval_becomes_its_own_measurement() -> None:
    plan = plan_for("video.black_screen")
    outcome = event_checks.check_black_screen(
        plan, context_for(black_events(interval(0, 1.5), interval(3, 4), interval(6, 9.5)))
    )
    intervals = [m for m in outcome.measurements if m.scope == "interval"]
    assert [m.time_range.start_seconds for m in intervals if m.time_range] == [0, 3, 6]
    assert [m.details["event_index"] for m in intervals] == [1, 2, 3]
    assert outcome.criteria_applied is not None


def test_open_ended_interval_is_counted_but_never_measured() -> None:
    """FFmpeg can end an interval at EOF. Inventing a length would be a lie."""
    plan = plan_for("video.black_screen", criteria={"max_single_interval_seconds": 100.0})
    outcome = event_checks.check_black_screen(
        plan,
        context_for(black_events(interval(0, 2), {"start_seconds": 5})),
    )
    intervals = [m for m in outcome.measurements if m.scope == "interval"]
    assert len(intervals) == 1
    count = next(m for m in outcome.measurements if m.metric_name == "event_count")
    assert count.value == 2
    assert count.details["measured_intervals"] == 1
    assert count.details["unclosed_events"] == 1


def test_interval_closed_at_media_eof_is_measured_and_judged() -> None:
    """跑到片尾的异常区间带真实时长进入判定，不再被当成零长放过。"""
    plan = plan_for("video.black_screen", criteria={"max_total_seconds": 1.0})
    outcome = event_checks.check_black_screen(
        plan,
        context_for(
            black_events(
                {
                    "start_seconds": 2.4,
                    "end_seconds": 3.0,
                    "duration_seconds": 0.6,
                    "end_source": "media_eof",
                }
            )
        ),
    )

    intervals = [m for m in outcome.measurements if m.scope == "interval"]
    assert len(intervals) == 1
    assert intervals[0].value == pytest.approx(0.6)
    assert intervals[0].details["end_source"] == "media_eof"

    count = next(m for m in outcome.measurements if m.metric_name == "event_count")
    assert count.details["media_eof_events"] == 1
    assert count.details["unclosed_events"] == 0
    assert [f.message_code for f in outcome.findings] == []


def test_zero_length_and_inverted_intervals_are_not_measurements() -> None:
    plan = plan_for("video.freeze")
    outcome = event_checks.check_freeze(
        plan,
        context_for({"freeze": {"events": [interval(2, 2), interval(5, 1)]}}),
    )
    assert [m for m in outcome.measurements if m.scope == "interval"] == []


# --------------------------------------------------------------------------
# Merging: one defect, one finding
# --------------------------------------------------------------------------


def test_several_breached_intervals_merge_into_one_finding() -> None:
    plan = plan_for("video.black_screen", criteria={"max_single_interval_seconds": 1.0})
    outcome = event_checks.check_black_screen(
        plan, context_for(black_events(interval(0, 2), interval(3, 4.5), interval(6, 8)))
    )
    per_interval = [f for f in outcome.findings if f.message_code == "BLACK_INTERVAL_EXCEEDED"]
    assert len(per_interval) == 1
    merged = per_interval[0]
    assert len(merged.measurement_refs) == 3
    assert "3 段" in merged.message
    assert "0–2" in merged.message  # the longest window is spelled out first


def test_single_breach_still_reads_as_one_event() -> None:
    plan = plan_for("video.black_screen", criteria={"max_single_interval_seconds": 1.0})
    outcome = event_checks.check_black_screen(plan, context_for(black_events(interval(4, 6))))
    (finding,) = outcome.findings
    assert "单段持续 2s" in finding.message
    assert "4–6s" in finding.message


def test_distinct_criteria_stay_distinct_findings() -> None:
    """One interval over the limit *and* too much total black are two defects."""
    plan = plan_for(
        "video.black_screen",
        criteria={"max_single_interval_seconds": 1.0, "max_total_seconds": 2.0},
    )
    outcome = event_checks.check_black_screen(
        plan, context_for(black_events(interval(0, 1.5), interval(3, 4.5)))
    )
    codes = {finding.message_code for finding in outcome.findings}
    assert codes == {"BLACK_INTERVAL_EXCEEDED", "BLACK_TOTAL_EXCEEDED"}
    assert len(outcome.findings) == 2
    assert {finding.finding_id for finding in outcome.findings} == {
        f"{plan.check_result_id}-f1",
        f"{plan.check_result_id}-f2",
    }


def test_total_ignores_the_open_ended_interval() -> None:
    plan = plan_for("video.black_screen", criteria={"max_total_seconds": 3.0})
    outcome = event_checks.check_black_screen(
        plan,
        context_for(black_events(interval(0, 2), {"start_seconds": 5, "duration_seconds": None})),
    )
    assert all(f.message_code != "BLACK_TOTAL_EXCEEDED" for f in outcome.findings)


def test_event_count_uses_the_raw_event_count() -> None:
    """A count of events does not need a duration, so open ones still count."""
    plan = plan_for("video.black_screen", criteria={"max_event_count": 1})
    outcome = event_checks.check_black_screen(
        plan,
        context_for(black_events(interval(0, 1), {"start_seconds": 5})),
    )
    (finding,) = outcome.findings
    assert finding.message_code == "BLACK_EVENT_COUNT_EXCEEDED"
    count = next(m for m in outcome.measurements if m.metric_name == "event_count")
    assert finding.measurement_refs == [count.measurement_id]


# --------------------------------------------------------------------------
# Judging
# --------------------------------------------------------------------------


def test_no_criteria_means_measured_but_not_judged() -> None:
    plan = plan_for("video.black_screen")
    outcome = event_checks.check_black_screen(plan, context_for(black_events(interval(0, 5))))
    assert outcome.findings == []
    assert outcome.evaluation is EvaluationStatus.NOT_EVALUATED
    assert outcome.measurements


def test_criteria_applied_names_the_dimensions_left_open() -> None:
    """``{"max_total_seconds": 3}`` alone cannot tell "passed" from "not asked"."""
    plan = plan_for("video.black_screen", criteria={"max_total_seconds": 3.0})
    outcome = event_checks.check_black_screen(plan, context_for(black_events(interval(0, 1))))
    assert outcome.criteria_applied is not None
    assert outcome.criteria_applied["max_total_seconds"] == 3.0
    assert outcome.criteria_applied["not_configured"] == [
        "max_event_count",
        "max_single_interval_seconds",
    ]


def test_breach_of_an_error_level_rule_fails_the_check() -> None:
    plan = plan_for("video.freeze", criteria={"max_single_interval_seconds": 1.0})
    outcome = event_checks.check_freeze(plan, context_for({"freeze": {"events": [interval(0, 3)]}}))
    assert outcome.evaluation is EvaluationStatus.FAIL


def test_warning_level_rule_warns_instead_of_failing() -> None:
    plan = plan_for("video.blur", criteria={"min_score_mean": 50})
    outcome = event_checks.check_blur(
        plan, context_for({"blur": {"sampled_frames": 10, "score_mean": 30, "score_min": 20}})
    )
    assert outcome.evaluation is EvaluationStatus.WARNING
    assert [f.message_code for f in outcome.findings] == ["BLUR_MEAN_BELOW_FLOOR"]


def test_dimension_severity_can_override_the_check_level(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hook exists so a profile review can decide this later; it works now."""
    monkeypatch.setattr(
        event_checks,
        "DIMENSION_SEVERITY",
        {"single_interval": Severity.WARNING, "total_seconds": None, "event_count": None},
    )
    plan = plan_for(
        "video.black_screen",
        criteria={"max_single_interval_seconds": 1.0, "max_total_seconds": 2.0},
    )
    outcome = event_checks.check_black_screen(
        plan, context_for(black_events(interval(0, 1.5), interval(3, 4.5)))
    )
    by_code = {finding.message_code: finding.severity for finding in outcome.findings}
    assert by_code["BLACK_INTERVAL_EXCEEDED"] is Severity.WARNING
    assert by_code["BLACK_TOTAL_EXCEEDED"] is Severity.ERROR


def test_blur_without_sampled_frames_is_not_applicable_not_zero() -> None:
    plan = plan_for("video.blur", criteria={"min_score_mean": 50})
    with pytest.raises(CheckSkipped) as raised:
        event_checks.check_blur(plan, context_for({"blur": {"sampled_frames": 0}}))
    assert raised.value.status is ExecutionStatus.NOT_APPLICABLE
    assert raised.value.code == "NO_SAMPLED_FRAMES"


# --------------------------------------------------------------------------
# The shortest candidate event: what the profile says is not an event
# --------------------------------------------------------------------------


def test_intervals_shorter_than_the_declared_floor_are_not_events() -> None:
    """The floor is executed here because ``blackdetect`` ignores its own ``d``.

    A profile that declares two seconds and then reports a 0.033 s flash as an
    event is not measuring what it says it measures, and no reader can tell from
    the number which of the two happened.
    """
    plan = plan_for("video.black_screen", floor=2.0)
    outcome = event_checks.check_black_screen(
        plan, context_for(black_events(interval(0, 0.0333), interval(1, 1.5), interval(3, 5.5)))
    )

    intervals = [m for m in outcome.measurements if m.scope == "interval"]
    assert [m.value for m in intervals] == [pytest.approx(2.5)]

    count = next(m for m in outcome.measurements if m.metric_name == "event_count")
    assert count.value == 1, "a count that includes sub-floor flashes is the bug"
    assert count.details["detected_events"] == 3
    assert count.details["sub_threshold_events"] == 2
    assert count.details["min_candidate_duration_seconds"] == 2.0


def test_the_floor_applies_to_freeze_as_well_as_black_screen() -> None:
    """One parameter name has to mean one thing, whichever detector feeds it.

    ``freezedetect`` honours ``d`` itself, so this also proves the check layer
    does not undo the filter's work or double-count against it.
    """
    plan = plan_for("video.freeze", floor=2.0)
    outcome = event_checks.check_freeze(
        plan, context_for({"freeze": {"events": [interval(0, 0.5), interval(2, 4)]}})
    )
    count = next(m for m in outcome.measurements if m.metric_name == "event_count")
    assert count.value == 1
    assert count.details["sub_threshold_events"] == 1


def test_an_interval_at_the_floor_is_kept() -> None:
    """Borderline intervals stay: the tolerance is rounding, not a second filter."""
    plan = plan_for("video.black_screen", floor=2.0)
    outcome = event_checks.check_black_screen(
        plan, context_for(black_events(interval(0, 2.0), interval(4, 5.999)))
    )
    count = next(m for m in outcome.measurements if m.metric_name == "event_count")
    assert count.value == 2
    assert count.details["sub_threshold_events"] == 0


def test_a_floor_of_zero_keeps_every_single_event() -> None:
    """Zero is how a profile says "no floor", so nothing may be dropped."""
    plan = plan_for("video.black_screen", floor=0.0)
    outcome = event_checks.check_black_screen(
        plan, context_for(black_events(interval(0, 0.01), interval(1, 1.02)))
    )
    count = next(m for m in outcome.measurements if m.metric_name == "event_count")
    assert count.value == 2
    assert count.details["sub_threshold_events"] == 0


def test_sub_floor_events_cannot_break_a_count_criterion() -> None:
    """``max_event_count: 0`` means no events. Flashes the profile excluded are not events."""
    plan = plan_for("video.black_screen", criteria={"max_event_count": 0}, floor=2.0)
    outcome = event_checks.check_black_screen(
        plan, context_for(black_events(interval(0, 0.0333), interval(1, 1.4)))
    )
    assert outcome.findings == []


def test_a_floor_excludes_even_an_interval_closed_at_media_eof() -> None:
    """EOF gives the interval a real duration, so the floor gets to judge it too."""
    plan = plan_for("video.black_screen", floor=2.0)
    outcome = event_checks.check_black_screen(
        plan,
        context_for(
            black_events(
                {
                    "start_seconds": 2.4,
                    "end_seconds": 3.0,
                    "duration_seconds": 0.6,
                    "end_source": "media_eof",
                }
            )
        ),
    )
    count = next(m for m in outcome.measurements if m.metric_name == "event_count")
    assert count.value == 0
    assert count.details["sub_threshold_events"] == 1


def test_event_index_still_points_at_the_detector_event() -> None:
    """Dropping an interval in the middle must not renumber the ones that survive."""
    plan = plan_for("video.black_screen", floor=2.0)
    outcome = event_checks.check_black_screen(
        plan,
        context_for(
            black_events(interval(0, 0.0333), interval(1, 4), interval(5, 5.2), interval(6, 9))
        ),
    )
    intervals = [m for m in outcome.measurements if m.scope == "interval"]
    assert [m.details["event_index"] for m in intervals] == [2, 4]
    assert [m.time_range.start_seconds for m in intervals if m.time_range] == [1, 6]
