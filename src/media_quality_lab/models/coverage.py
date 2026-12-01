"""Aggregate execution counts for an asset or for a whole run.

v1 stores counts only. A percentage would need a denominator that stays stable
across media with different check plans, which is an S1-2 question once the
Profile check plan exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from media_quality_lab.models.enums import ModelError

_COUNT_FIELDS = (
    "planned",
    "completed",
    "failed",
    "skipped",
    "not_applicable",
    "blocked",
    "unsupported",
)


@dataclass(slots=True)
class Coverage:
    """How many planned checks ended in each execution state."""

    planned: int = 0
    completed: int = 0
    failed: int = 0
    skipped: int = 0
    not_applicable: int = 0
    blocked: int = 0
    unsupported: int = 0

    def __post_init__(self) -> None:
        for name in _COUNT_FIELDS:
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ModelError(f"coverage.{name} must be an integer, got {value!r}")
            if value < 0:
                raise ModelError(f"coverage.{name} must not be negative, got {value}")

    @classmethod
    def from_checks(cls, checks: list[Any]) -> Coverage:
        """Count the execution states of ``checks``."""
        counts = dict.fromkeys(_COUNT_FIELDS, 0)
        for check in checks:
            status = check.execution_status
            counts[status.value] += 1
        counts["planned"] = len(checks)
        return cls(**counts)

    def to_dict(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in _COUNT_FIELDS}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Coverage:
        unknown = set(payload) - set(_COUNT_FIELDS)
        if unknown:
            raise ModelError(f"unknown coverage fields: {sorted(unknown)}")
        return cls(**{name: payload.get(name, 0) for name in _COUNT_FIELDS})

    def executed(self) -> int:
        """Number of checks that actually produced measurements."""
        return self.completed
