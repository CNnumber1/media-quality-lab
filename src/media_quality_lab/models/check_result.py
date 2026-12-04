"""One rule evaluated against one asset.

The check result is where the two status axes meet, so it is also where the
"never looked / looked and it was fine" confusion has to be caught. The legal
combinations live in :mod:`media_quality_lab.models.enums` and are enforced
here on construction, not only at schema-validation time: JSON Schema can check
shapes, not cross-field meaning.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from media_quality_lab.models.enums import (
    CHECK_CATEGORIES,
    EvaluationStatus,
    ExecutionStatus,
    ModelError,
    coerce_evaluation_status,
    coerce_execution_status,
    ensure_legal_status_pair,
)
from media_quality_lab.models.finding import Finding
from media_quality_lab.models.measurement import Measurement


@dataclass(slots=True)
class CheckError:
    """Technical failure detail for a check that could not run to completion."""

    error_code: str
    message: str

    def __post_init__(self) -> None:
        if not self.error_code:
            raise ModelError("error_code must not be empty")
        if not self.message:
            raise ModelError("error message must not be empty")

    def to_dict(self) -> dict[str, str]:
        return {"error_code": self.error_code, "message": self.message}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> CheckError:
        return cls(error_code=payload["error_code"], message=payload["message"])


@dataclass(slots=True)
class SkipReason:
    """Why a check produced no measurement, kept next to the status it explains.

    ``not_applicable``, ``unsupported`` and ``blocked`` all mean "nothing was
    measured", and without a reason those three become indistinguishable from
    each other and from a bug. The status alone cannot say *why*, so the reason
    travels with the result instead of only in a run-level warning string.
    """

    code: str
    message: str

    def __post_init__(self) -> None:
        if not self.code:
            raise ModelError("skip reason code must not be empty")
        if not self.message:
            raise ModelError("skip reason message must not be empty")

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> SkipReason:
        return cls(code=payload["code"], message=payload["message"])


@dataclass(slots=True)
class CheckResult:
    """Outcome of a single check: what ran, what it measured, what it found."""

    check_result_id: str
    rule_id: str
    category: str
    execution_status: ExecutionStatus | str
    evaluation_status: EvaluationStatus | str
    measurements: list[Measurement] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    criteria_applied: dict[str, Any] | None = None
    duration_ms: int | None = None
    error: CheckError | None = None
    skip_reason: SkipReason | None = None

    def __post_init__(self) -> None:
        if not self.check_result_id:
            raise ModelError("check_result_id must not be empty")
        if not self.rule_id:
            raise ModelError("rule_id must not be empty")
        if self.category not in CHECK_CATEGORIES:
            raise ModelError(f"unknown check category {self.category!r}")
        self.execution_status = coerce_execution_status(self.execution_status)
        self.evaluation_status = coerce_evaluation_status(self.evaluation_status)
        ensure_legal_status_pair(self.execution_status, self.evaluation_status)

        if self.execution_status is ExecutionStatus.FAILED and self.error is None:
            raise ModelError(
                f"check {self.check_result_id} reports failed execution without an error detail"
            )
        if self.execution_status is not ExecutionStatus.FAILED and self.error is not None:
            raise ModelError(
                f"check {self.check_result_id} reports {self.execution_status.value} but carries "
                "an error detail"
            )
        if self.duration_ms is not None and self.duration_ms < 0:
            raise ModelError("duration_ms must not be negative")

        # A skip reason only makes sense on the three "nothing was measured"
        # statuses. On a completed check it would be a second, contradictory
        # account of an outcome that already has measurements. A *missing*
        # reason on a skip is tolerated so that reports written before this
        # field existed stay readable; new runs always supply one.
        if self.skip_reason is not None and self.execution_status not in (
            ExecutionStatus.NOT_APPLICABLE,
            ExecutionStatus.BLOCKED,
            ExecutionStatus.UNSUPPORTED,
        ):
            raise ModelError(
                f"check {self.check_result_id} reports {self.execution_status.value} but carries "
                "a skip reason"
            )

        measurement_ids = [m.measurement_id for m in self.measurements]
        if len(set(measurement_ids)) != len(measurement_ids):
            raise ModelError(f"check {self.check_result_id} repeats a measurement_id")
        finding_ids = [f.finding_id for f in self.findings]
        if len(set(finding_ids)) != len(finding_ids):
            raise ModelError(f"check {self.check_result_id} repeats a finding_id")

        known = set(measurement_ids)
        for finding in self.findings:
            dangling = [ref for ref in finding.measurement_refs if ref not in known]
            if dangling:
                raise ModelError(
                    f"finding {finding.finding_id} references unknown measurements {dangling}"
                )

        if self.execution_status in (
            ExecutionStatus.NOT_APPLICABLE,
            ExecutionStatus.BLOCKED,
            ExecutionStatus.UNSUPPORTED,
        ) and self.findings:
            raise ModelError(
                f"check {self.check_result_id} is {self.execution_status.value} but reports findings"
            )

    @property
    def measured(self) -> bool:
        return self.execution_status is ExecutionStatus.COMPLETED

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_result_id": self.check_result_id,
            "rule_id": self.rule_id,
            "category": self.category,
            "execution_status": self.execution_status.value,
            "evaluation_status": self.evaluation_status.value,
            "measurements": [m.to_dict() for m in self.measurements],
            "findings": [f.to_dict() for f in self.findings],
            "criteria_applied": self.criteria_applied,
            "duration_ms": self.duration_ms,
            "error": None if self.error is None else self.error.to_dict(),
            "skip_reason": None if self.skip_reason is None else self.skip_reason.to_dict(),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> CheckResult:
        raw_error = payload.get("error")
        raw_skip = payload.get("skip_reason")
        return cls(
            check_result_id=payload["check_result_id"],
            rule_id=payload["rule_id"],
            category=payload["category"],
            execution_status=payload["execution_status"],
            evaluation_status=payload["evaluation_status"],
            measurements=[Measurement.from_dict(item) for item in payload.get("measurements") or []],
            findings=[Finding.from_dict(item) for item in payload.get("findings") or []],
            criteria_applied=payload.get("criteria_applied"),
            duration_ms=payload.get("duration_ms"),
            error=None if raw_error is None else CheckError.from_dict(raw_error),
            skip_reason=None if raw_skip is None else SkipReason.from_dict(raw_skip),
        )
