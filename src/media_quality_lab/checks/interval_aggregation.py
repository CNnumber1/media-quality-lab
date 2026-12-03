"""Merging many breached intervals into the findings a report can act on.

A rule like ``video.black_screen`` can breach on several separate intervals in
the same file. Emitting one finding per interval was wrong in two ways: the count
of findings no longer meant "how many rules were broken" (it meant "how many
seconds were bad"), and nothing in the report said that those findings described
one and the same problem. Each interval already has its own ``interval``
measurement carrying ``time_range`` and ``event_index``, so the evidence for
"where" is kept there; the finding states the "what" once and references every
offending interval.

The merge is deliberately per criterion, not per rule: "single interval too long"
and "total time too long" are different defects and stay separate findings.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from media_quality_lab.checks.context import CheckPlan
from media_quality_lab.checks.evaluation import number
from media_quality_lab.models import Finding
from media_quality_lab.models.enums import Severity

#: How many window coordinates a message spells out before summarising the rest.
WINDOW_LIMIT = 3


@dataclass(frozen=True, slots=True)
class IntervalBreach:
    """One interval that broke a per-interval criterion."""

    measurement_id: str
    start_seconds: float
    end_seconds: float
    duration_seconds: float


def format_windows(breaches: Sequence[IntervalBreach], *, limit: int = WINDOW_LIMIT) -> str:
    """Spell out the worst few intervals, then summarise the rest.

    The list is ordered by duration, so the intervals a reader will care about
    survive the truncation.
    """
    ordered = sorted(breaches, key=lambda breach: breach.duration_seconds, reverse=True)
    shown = [
        f"{number(round(breach.start_seconds, 3))}–{number(round(breach.end_seconds, 3))}s"
        for breach in ordered[:limit]
    ]
    text = "、".join(shown)
    if len(ordered) > limit:
        text += f" 等 {len(ordered)} 段"
    return text


def merge_breaches(
    plan: CheckPlan,
    ordinal: int,
    breaches: Sequence[IntervalBreach],
    *,
    code: str,
    label: str,
    limit: float,
    severity: Severity | None = None,
) -> Finding:
    """One finding for every interval that broke ``limit``.

    Callers only call this when ``breaches`` is non-empty; the single-interval
    case keeps a message that reads like a single event, because that is what a
    human will most often be looking at.
    """
    if not breaches:
        raise ValueError("merge_breaches needs at least one breach")
    longest = max(breaches, key=lambda breach: breach.duration_seconds).duration_seconds
    if len(breaches) == 1:
        message = (
            f"{label}单段持续 {number(longest)}s，超过单段上限 {number(limit)}s"
            f"（区间 {format_windows(breaches)}）"
        )
    else:
        message = (
            f"{label}有 {len(breaches)} 段超过单段上限 {number(limit)}s，"
            f"最长 {number(longest)}s（区间 {format_windows(breaches)}）"
        )
    return plan.finding(
        ordinal,
        code,
        message,
        measurement_refs=[breach.measurement_id for breach in breaches],
        severity=severity,
    )


__all__ = ["WINDOW_LIMIT", "IntervalBreach", "format_windows", "merge_breaches"]
