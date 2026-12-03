"""The merge itself: message shape and reference completeness.

Kept separate from the checks so the rule "one finding per criterion, one
reference per offending interval" can be read and tested without an execution
context.
"""

from __future__ import annotations

import pytest

from media_quality_lab.checks.context import CheckPlan
from media_quality_lab.checks.interval_aggregation import (
    WINDOW_LIMIT,
    IntervalBreach,
    format_windows,
    merge_breaches,
)
from media_quality_lab.models.enums import Severity
from media_quality_lab.rules import DEFAULT_REGISTRY
from media_quality_lab.rules.loader import ResolvedCheck


def plan() -> CheckPlan:
    descriptor = DEFAULT_REGISTRY.get("video.black_screen")
    return CheckPlan(
        check=ResolvedCheck(
            rule_id=descriptor.rule_id,
            category=descriptor.category,
            params=dict(descriptor.default_params),
            criteria={"max_single_interval_seconds": 1.0},
            severity=descriptor.default_severity,
            descriptor=descriptor,
        ),
        check_result_id="asset-a-video-black-screen",
    )


def breach(index: int, duration: float) -> IntervalBreach:
    return IntervalBreach(
        measurement_id=f"m{index}",
        start_seconds=float(index * 10),
        end_seconds=float(index * 10) + duration,
        duration_seconds=duration,
    )


def test_windows_are_listed_longest_first() -> None:
    text = format_windows([breach(1, 1.5), breach(2, 4.0), breach(3, 2.5)])
    assert text.split("、")[0] == "20–24s"
    assert text.split("、")[1] == "30–32.5s"


def test_short_breach_list_is_not_summarised() -> None:
    text = format_windows([breach(1, 2.0), breach(2, 3.0)])
    assert "等" not in text


def test_long_breach_list_is_truncated_but_still_counted() -> None:
    text = format_windows([breach(index, 1.0 + index) for index in range(1, WINDOW_LIMIT + 3)])
    assert text.count("–") == WINDOW_LIMIT
    assert f"等 {WINDOW_LIMIT + 2} 段" in text


def test_every_breach_is_referenced_even_when_the_message_truncates() -> None:
    breaches = [breach(index, 2.0) for index in range(1, 6)]
    finding = merge_breaches(
        plan(), 1, breaches, code="BLACK_INTERVAL_EXCEEDED", label="黑屏", limit=1.0
    )
    assert finding.measurement_refs == [item.measurement_id for item in breaches]


def test_merging_nothing_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="at least one breach"):
        merge_breaches(plan(), 1, [], code="BLACK_INTERVAL_EXCEEDED", label="黑屏", limit=1.0)


def test_severity_is_inherited_unless_asked_otherwise() -> None:
    inherited = merge_breaches(
        plan(), 1, [breach(1, 2.0)], code="BLACK_INTERVAL_EXCEEDED", label="黑屏", limit=1.0
    )
    raised = merge_breaches(
        plan(),
        1,
        [breach(1, 2.0)],
        code="BLACK_INTERVAL_EXCEEDED",
        label="黑屏",
        limit=1.0,
        severity=Severity.WARNING,
    )
    assert inherited.severity is Severity.ERROR
    assert raised.severity is Severity.WARNING
