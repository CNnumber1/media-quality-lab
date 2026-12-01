"""Measured values.

A measurement is neutral: it records a number (or a string, or a boolean) and
says nothing about whether that number is good. This is what lets the engine
report blur, loudness or true peak without turning them into verdicts, which is
what contract clauses A4 and R2 ask for.

Three rules keep measurements addressable and honest (S1-1 review, 2026-12-01):

* a measurement only exists when something was actually measured, so ``value``
  is never ``None``; "could not measure" is expressed on ``CheckResult``;
* a stream measurement names the stream it belongs to, otherwise two audio
  tracks produce indistinguishable loudness numbers;
* an ``interval`` measurement is a non-empty half-open range, while an
  instantaneous event uses ``scope="point"`` -- ``[t, t)`` is the empty set and
  cannot stand in for "the peak happened at 2.35 s".
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from media_quality_lab.models.enums import (
    MEASUREMENT_SCOPES,
    NO_UNIT_METRICS,
    STREAM_TYPES,
    ModelError,
)

MeasurementValue = float | int | str | bool


@dataclass(slots=True, frozen=True)
class TimeRange:
    """A half-open interval ``[start_seconds, end_seconds)`` on the media timeline.

    Half-open because adjacent events must not both claim the boundary instant.
    A zero-length range is structurally expressible but a measurement is not
    allowed to use it: see :class:`Measurement`.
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_seconds": self.start_seconds,
            "end_seconds": self.end_seconds,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> TimeRange:
        return cls(
            start_seconds=payload["start_seconds"],
            end_seconds=payload["end_seconds"],
        )


@dataclass(slots=True, frozen=True)
class StreamSubject:
    """Which media stream a measurement belongs to.

    ``stream_index`` is the ffprobe stream index, which is the only identifier
    that is stable across tools inside one asset. ``stream_id`` is kept when the
    container provides one, but it is not required.
    """

    stream_index: int
    stream_type: str
    stream_id: str | None = None
    kind: str = "stream"

    def __post_init__(self) -> None:
        if self.kind != "stream":
            raise ModelError(f"subject kind of a stream subject must be 'stream', got {self.kind!r}")
        if isinstance(self.stream_index, bool) or not isinstance(self.stream_index, int):
            raise ModelError(f"stream_index must be an integer, got {self.stream_index!r}")
        if self.stream_index < 0:
            raise ModelError(f"stream_index must not be negative, got {self.stream_index}")
        if self.stream_type not in STREAM_TYPES:
            raise ModelError(
                f"stream_type must be one of {sorted(STREAM_TYPES)}, got {self.stream_type!r}"
            )
        if self.stream_id is not None and not self.stream_id:
            raise ModelError("stream_id must be null or a non-empty string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "stream_index": self.stream_index,
            "stream_type": self.stream_type,
            "stream_id": self.stream_id,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> StreamSubject:
        return cls(
            stream_index=payload["stream_index"],
            stream_type=payload["stream_type"],
            stream_id=payload.get("stream_id"),
            kind=payload.get("kind", "stream"),
        )


@dataclass(slots=True)
class Measurement:
    """One measured value produced by one check."""

    measurement_id: str
    metric_name: str
    value: MeasurementValue
    scope: str
    unit: str | None = None
    subject: StreamSubject | None = None
    time_range: TimeRange | None = None
    time_point_seconds: float | None = None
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
        if self.value is None:
            raise ModelError(
                f"measurement {self.measurement_id} must carry a measured value; "
                "'could not measure' belongs in CheckResult.execution_status"
            )
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise ModelError(f"value of {self.metric_name} must be finite, got {self.value!r}")

        self._check_placement()
        self._check_subject()

        numeric = isinstance(self.value, (int, float)) and not isinstance(self.value, bool)
        if numeric and self.unit is None and self.metric_name not in NO_UNIT_METRICS:
            raise ModelError(
                f"numeric measurement {self.metric_name!r} must declare a unit "
                f"(known dimensionless metrics: {sorted(NO_UNIT_METRICS)})"
            )

    def _check_placement(self) -> None:
        if self.scope == "interval":
            if self.time_range is None:
                raise ModelError(
                    f"measurement {self.measurement_id} has interval scope but no time_range"
                )
            if self.time_range.duration_seconds <= 0:
                raise ModelError(
                    f"measurement {self.measurement_id} has a zero-length interval "
                    f"[{self.time_range.start_seconds}, {self.time_range.end_seconds}); "
                    "an instantaneous event must use scope='point'"
                )
        elif self.scope == "point":
            if self.time_range is not None:
                raise ModelError(
                    f"measurement {self.measurement_id} has point scope and must not "
                    "carry a time_range"
                )
            if self.time_point_seconds is None:
                raise ModelError(
                    f"measurement {self.measurement_id} has point scope but no time_point_seconds"
                )
        else:
            if self.time_range is not None:
                raise ModelError(
                    f"measurement {self.measurement_id} has {self.scope} scope and must not "
                    "carry a time_range"
                )
            if self.time_point_seconds is not None:
                raise ModelError(
                    f"measurement {self.measurement_id} has {self.scope} scope and must not "
                    "carry time_point_seconds"
                )

        if self.time_point_seconds is not None:
            point = self.time_point_seconds
            if isinstance(point, bool) or not isinstance(point, (int, float)):
                raise ModelError(f"time_point_seconds must be a number, got {point!r}")
            if not math.isfinite(point) or point < 0:
                raise ModelError(
                    f"time_point_seconds must be a finite non-negative number, got {point!r}"
                )

    def _check_subject(self) -> None:
        if self.subject is None:
            if self.scope == "stream":
                raise ModelError(
                    f"measurement {self.measurement_id} has stream scope but no subject; "
                    "two audio tracks would otherwise produce indistinguishable values"
                )
            return
        if not isinstance(self.subject, StreamSubject):
            raise ModelError("subject must be a StreamSubject")
        if self.scope == "asset":
            raise ModelError(
                f"measurement {self.measurement_id} has asset scope and must not name a stream"
            )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "measurement_id": self.measurement_id,
            "metric_name": self.metric_name,
            "value": self.value,
            "unit": self.unit,
            "scope": self.scope,
            "time_range": None if self.time_range is None else self.time_range.to_dict(),
            "details": self.details,
        }
        # Optional identity fields are omitted rather than emitted as null, so a
        # measurement that carries no stream subject round trips unchanged.
        if self.subject is not None:
            payload["subject"] = self.subject.to_dict()
        if self.time_point_seconds is not None:
            payload["time_point_seconds"] = self.time_point_seconds
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Measurement:
        raw_range = payload.get("time_range")
        raw_subject = payload.get("subject")
        return cls(
            measurement_id=payload["measurement_id"],
            metric_name=payload["metric_name"],
            value=payload["value"],
            scope=payload["scope"],
            unit=payload.get("unit"),
            subject=None if raw_subject is None else StreamSubject.from_dict(raw_subject),
            time_range=None if raw_range is None else TimeRange.from_dict(raw_range),
            time_point_seconds=payload.get("time_point_seconds"),
            details=payload.get("details"),
        )
