"""Measured values.

A measurement is neutral: it records a number (or a string, or a boolean) and
says nothing about whether that number is good. This is what lets the engine
report blur, loudness or true peak without turning them into verdicts, which is
what contract clauses A4 and R2 ask for.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from media_quality_lab.models.enums import (
    MEASUREMENT_SCOPES,
    NO_UNIT_METRICS,
    ModelError,
)

MeasurementValue = float | int | str | bool | None


@dataclass(slots=True, frozen=True)
class TimeRange:
    """A half-open interval ``[start_seconds, end_seconds)`` on the media timeline.

    Half-open because adjacent events must not both claim the boundary instant,
    and because a zero-length event has to stay expressible.
    """

    start_seconds: float
    end_seconds: float

    def __post_init__(self) -> None:
        for name in ("start_seconds", "end_seconds"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ModelError(f"{name} must be a number, got {value!r}")
            if not math.isfinite(value):
                raise ModelError(f"{name} must be finite, got {value!r}")
            if value < 0:
                raise ModelError(f"{name} must not be negative, got {value}")
        if self.end_seconds < self.start_seconds:
            raise ModelError(
                "end_seconds must not be smaller than start_seconds: "
                f"[{self.start_seconds}, {self.end_seconds})"
            )

    @property
    def duration_seconds(self) -> float:
        return self.end_seconds - self.start_seconds

    def contains(self, seconds: float) -> bool:
        """Half-open membership test: ``start <= seconds < end``."""
        return self.start_seconds <= seconds < self.end_seconds

    def to_dict(self) -> dict[str, float]:
        return {"start_seconds": self.start_seconds, "end_seconds": self.end_seconds}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> TimeRange:
        return cls(
            start_seconds=payload["start_seconds"],
            end_seconds=payload["end_seconds"],
        )


@dataclass(slots=True)
class Measurement:
    """One measured value produced by one check."""

    measurement_id: str
    metric_name: str
    value: MeasurementValue
    scope: str
    unit: str | None = None
    time_range: TimeRange | None = None
    details: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if not self.measurement_id:
            raise ModelError("measurement_id must not be empty")
        if not self.metric_name:
            raise ModelError("metric_name must not be empty")
        if self.scope not in MEASUREMENT_SCOPES:
            raise ModelError(
                f"scope must be one of {sorted(MEASUREMENT_SCOPES)}, got {self.scope!r}"
            )
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise ModelError(f"value of {self.metric_name} must be finite, got {self.value!r}")
        if self.scope == "interval" and self.time_range is None:
            raise ModelError(
                f"measurement {self.measurement_id} has interval scope but no time_range"
            )
        if self.scope != "interval" and self.time_range is not None:
            raise ModelError(
                f"measurement {self.measurement_id} has {self.scope} scope and must not "
                "carry a time_range"
            )
        numeric = isinstance(self.value, (int, float)) and not isinstance(self.value, bool)
        if numeric and self.unit is None and self.metric_name not in NO_UNIT_METRICS:
            raise ModelError(
                f"numeric measurement {self.metric_name!r} must declare a unit "
                f"(known dimensionless metrics: {sorted(NO_UNIT_METRICS)})"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "measurement_id": self.measurement_id,
            "metric_name": self.metric_name,
            "value": self.value,
            "unit": self.unit,
            "scope": self.scope,
            "time_range": None if self.time_range is None else self.time_range.to_dict(),
            "details": self.details,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Measurement:
        raw_range = payload.get("time_range")
        return cls(
            measurement_id=payload["measurement_id"],
            metric_name=payload["metric_name"],
            value=payload.get("value"),
            scope=payload["scope"],
            unit=payload.get("unit"),
            time_range=None if raw_range is None else TimeRange.from_dict(raw_range),
            details=payload.get("details"),
        )
