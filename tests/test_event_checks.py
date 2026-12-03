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
) -> CheckPlan:
    descriptor = DEFAULT_REGISTRY.get(rule_id)
    check = ResolvedCheck(
        rule_id=rule_id,
        category=descriptor.category,
        params=dict(params if params is not None else descriptor.default_params),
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
