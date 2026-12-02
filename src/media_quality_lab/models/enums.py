"""Controlled vocabularies for the S1-1 data model.

Two axes are deliberately kept apart:

* :class:`ExecutionStatus` answers "did this check actually run?".
* :class:`EvaluationStatus` answers "did what it measured satisfy the profile?".

Collapsing both into one ``overall_status`` field is the defect recorded as G10
and G11 in ``docs/characterization/known_gaps.md``: "never looked" and "looked
and it was fine" ended up indistinguishable.
"""

from __future__ import annotations

from enum import Enum


class ModelError(ValueError):
    """Raised when a model object would be internally inconsistent."""


class ExecutionStatus(str, Enum):
    """Per-check execution state.

    ``partial`` is intentionally absent: a single check either ran or it did
    not. "Partial" only makes sense for an aggregate of several checks.
    """

    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    NOT_APPLICABLE = "not_applicable"
    BLOCKED = "blocked"
    UNSUPPORTED = "unsupported"


class AggregatedExecutionStatus(str, Enum):
    """Execution state of an asset or of a whole run, i.e. an aggregate."""

    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class EvaluationStatus(str, Enum):
    """Quality verdict of one check, one asset or one run."""

    PASS = "pass"
    WARNING = "warning"
    FAIL = "fail"
    NOT_EVALUATED = "not_evaluated"


class Severity(str, Enum):
    """How loudly a finding should be reported."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


CHECK_CATEGORIES = frozenset(
    {"file", "video", "audio", "av_timing", "encoding", "compatibility"}
)

#: ``interval`` is a non-empty range, ``point`` is a single instant. Zero-length
#: ranges are rejected so that "[t, t)" cannot silently stand in for an event.
MEASUREMENT_SCOPES = frozenset({"asset", "stream", "interval", "point"})

#: Stream kinds a measurement can be attributed to.
STREAM_TYPES = frozenset({"video", "audio", "subtitle", "attachment", "data"})

#: Metrics that are genuinely dimensionless. Every other numeric measurement
#: has to name a unit, otherwise "-23" and "-23 dB" become the same thing.
NO_UNIT_METRICS = frozenset({"event_count", "frame_count", "sample_count", "stream_count"})

#: Statuses that mean "the check did not produce a result". Anything here
#: blocks a clean verdict for the asset; ``not_applicable`` and ``skipped`` do not,
#: because those are legitimate conclusions rather than failures.
NON_EXECUTED_STATUSES = frozenset(
    {ExecutionStatus.FAILED, ExecutionStatus.BLOCKED, ExecutionStatus.UNSUPPORTED}
)

_LEGAL_EVALUATIONS: dict[ExecutionStatus, frozenset[EvaluationStatus]] = {
    ExecutionStatus.COMPLETED: frozenset(
        {
            EvaluationStatus.PASS,
            EvaluationStatus.WARNING,
            EvaluationStatus.FAIL,
            EvaluationStatus.NOT_EVALUATED,
        }
    ),
    ExecutionStatus.FAILED: frozenset({EvaluationStatus.NOT_EVALUATED}),
    ExecutionStatus.SKIPPED: frozenset({EvaluationStatus.NOT_EVALUATED}),
    ExecutionStatus.NOT_APPLICABLE: frozenset({EvaluationStatus.NOT_EVALUATED}),
    ExecutionStatus.BLOCKED: frozenset({EvaluationStatus.NOT_EVALUATED}),
    ExecutionStatus.UNSUPPORTED: frozenset({EvaluationStatus.NOT_EVALUATED}),
}


def legal_evaluations(execution: ExecutionStatus) -> frozenset[EvaluationStatus]:
    """Return the evaluation statuses that may accompany ``execution``."""
    return _LEGAL_EVALUATIONS[execution]


def ensure_legal_status_pair(execution: ExecutionStatus, evaluation: EvaluationStatus) -> None:
    """Reject combinations that would make the report self-contradictory."""
    allowed = _LEGAL_EVALUATIONS.get(execution)
    if allowed is None:
        raise ModelError(
            f"unknown execution status {execution!r}; expected one of "
            + ", ".join(sorted(status.value for status in ExecutionStatus))
        )
    if evaluation not in allowed:
        raise ModelError(
            f"illegal combination execution_status={execution.value!r} with "
            f"evaluation_status={evaluation.value!r}; allowed: "
            + ", ".join(sorted(status.value for status in allowed))
        )


def coerce_execution_status(value: str | ExecutionStatus) -> ExecutionStatus:
    """Return an :class:`ExecutionStatus`, accepting either a member or its text."""
    if isinstance(value, ExecutionStatus):
        return value
    try:
        return ExecutionStatus(value)
    except ValueError as exc:
        raise ModelError(f"unknown execution status {value!r}") from exc


def coerce_aggregated_execution_status(
    value: str | AggregatedExecutionStatus,
) -> AggregatedExecutionStatus:
    if isinstance(value, AggregatedExecutionStatus):
        return value
    try:
        return AggregatedExecutionStatus(value)
    except ValueError as exc:
        raise ModelError(f"unknown aggregated execution status {value!r}") from exc


def coerce_evaluation_status(value: str | EvaluationStatus) -> EvaluationStatus:
    if isinstance(value, EvaluationStatus):
        return value
    try:
        return EvaluationStatus(value)
    except ValueError as exc:
        raise ModelError(f"unknown evaluation status {value!r}") from exc


def coerce_severity(value: str | Severity) -> Severity:
    if isinstance(value, Severity):
        return value
    try:
        return Severity(value)
    except ValueError as exc:
        raise ModelError(f"unknown severity {value!r}") from exc
