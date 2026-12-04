"""Run-level silence coverage: how much of the measured silence was measurable.

``audio.silence`` already writes the two numbers this module re-reads - how many
intervals it could close and how many events it had to leave open - into
``event_count.details``. They are per interval, per asset. G18 is the case where
that is not enough: a fully silent asset reports one interval, one position and
no finding, and the reader has no single place to check that the rule actually
measured the silence it is silent about.

This aggregate is **observation only**. It adds nothing to the JSON report - the
report schema stays 1.0, and ``RunSummary`` stays a pure function of the assets -
and no criterion reads it. What it buys is one honest line in the human-readable
``inspect`` summary instead of leaving the reader to sum per-asset details by
hand. Deciding what an unclosed silence event *means* for delivery rules is
G18's business question, not this module's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: The rule whose coverage is summarised. Silence is one rule with three
#: positions, so there is exactly one rule id to look for per asset.
SILENCE_RULE_ID = "audio.silence"

#: The metric that carries the coverage details on the silence check.
SILENCE_COUNT_METRIC = "event_count"

#: Keys that must be present before a check counts as a coverage source. A
#: report written before they existed still parses; it simply contributes
#: nothing, which is the same treatment ``skip_reason`` gets.
_COUNT_KEYS = ("measured_intervals", "unclosed_events")


@dataclass(frozen=True, slots=True)
class SilenceCoverage:
    """Per-run totals of the silence intervals that were and were not measured."""

    checks: int
    measured_intervals: int
    unclosed_events: int

    def __post_init__(self) -> None:
        for name in ("checks", "measured_intervals", "unclosed_events"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"silence coverage {name} must be a non-negative integer")

    @property
    def complete(self) -> bool:
        """True when every detected silence event produced a measurable interval."""
        return self.unclosed_events == 0

    def render(self) -> str:
        return (
            "silence_coverage: "
            f"checks {self.checks} "
            f"measured_intervals {self.measured_intervals} "
            f"unclosed_events {self.unclosed_events}"
        )


def _count_details(check: Any) -> tuple[int, int] | None:
    for measurement in getattr(check, "measurements", ()) or ():
        if getattr(measurement, "metric_name", None) != SILENCE_COUNT_METRIC:
            continue
        details = getattr(measurement, "details", None)
        if not isinstance(details, dict):
            continue
        if not all(key in details for key in _COUNT_KEYS):
            continue
        measured = details["measured_intervals"]
        unclosed = details["unclosed_events"]
        # ``bool`` is a subclass of ``int`` and would slip through otherwise.
        if isinstance(measured, bool) or not isinstance(measured, int):
            continue
        if isinstance(unclosed, bool) or not isinstance(unclosed, int):
            continue
        return measured, unclosed
    return None


def collect_silence_coverage(report: Any) -> SilenceCoverage | None:
    """Aggregate the silence coverage details of a report, or ``None`` if absent.

    ``None`` means "this run never completed an ``audio.silence`` check that
    reports coverage" - a profile without the rule, an asset with no audio
    stream, a blocked check. Reporting ``0 / 0`` in that case would read as
    "silence was measured and it was complete", which is the exact confusion
    this line exists to avoid.
    """

    checks = 0
    measured = 0
    unclosed = 0
    for asset in getattr(report, "assets", ()) or ():
        for check in getattr(asset, "checks", ()) or ():
            if getattr(check, "rule_id", None) != SILENCE_RULE_ID:
                continue
            counts = _count_details(check)
            if counts is None:
                continue
            checks += 1
            measured += counts[0]
            unclosed += counts[1]

    if checks == 0:
        return None
    return SilenceCoverage(checks=checks, measured_intervals=measured, unclosed_events=unclosed)


__all__ = ["SILENCE_COUNT_METRIC", "SILENCE_RULE_ID", "SilenceCoverage", "collect_silence_coverage"]
