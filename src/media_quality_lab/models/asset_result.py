"""Everything one run learned about one input asset.

``asset_id`` is run-scoped identity and ``sha256`` is content identity. Keeping
them separate is how two different files that happen to share a name stop being
merged into one row (defect G14): the display name is for humans, the id is for
joining, the hash is for reproducibility.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from media_quality_lab.models.check_result import CheckResult
from media_quality_lab.models.coverage import Coverage
from media_quality_lab.models.enums import (
    NON_EXECUTED_STATUSES,
    AggregatedExecutionStatus,
    EvaluationStatus,
    ModelError,
    coerce_aggregated_execution_status,
    coerce_evaluation_status,
)
from media_quality_lab.models.profile_ref import ensure_sha256


@dataclass(slots=True)
class AssetResult:
    """Aggregated result for a single asset."""

    asset_id: str
    display_name: str
    sha256: str
    size_bytes: int
    execution_status: AggregatedExecutionStatus | str
    quality_verdict: EvaluationStatus | str
    coverage: Coverage
    checks: list[CheckResult] = field(default_factory=list)
    media_info: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if not self.asset_id:
            raise ModelError("asset_id must not be empty")
        if not self.display_name:
            raise ModelError("display_name must not be empty")
        ensure_sha256(self.sha256, "sha256")
        if not isinstance(self.size_bytes, int) or isinstance(self.size_bytes, bool):
            raise ModelError("size_bytes must be an integer")
        if self.size_bytes < 0:
            raise ModelError("size_bytes must not be negative")

        self.execution_status = coerce_aggregated_execution_status(self.execution_status)
        self.quality_verdict = coerce_evaluation_status(self.quality_verdict)

        check_ids = [check.check_result_id for check in self.checks]
        if len(set(check_ids)) != len(check_ids):
            raise ModelError(f"asset {self.asset_id} repeats a check_result_id")

        recomputed = Coverage.from_checks(self.checks)
        if recomputed.to_dict() != self.coverage.to_dict():
            raise ModelError(
                f"asset {self.asset_id} coverage {self.coverage.to_dict()} does not match its "
                f"checks {recomputed.to_dict()}"
            )

        self._ensure_verdict_not_masking_gaps()

    def _ensure_verdict_not_masking_gaps(self) -> None:
        """A pass verdict must never hide a check that could not be executed.

        This is the one hard invariant S1-1 does freeze: the aggregation formula
        itself stays open until S1-2 defines required checks in the profile, but
        "everything else passed therefore the asset passed" is never allowed.
        """
        if self.quality_verdict is EvaluationStatus.PASS:
            unexecuted = [
                check.check_result_id
                for check in self.checks
                if check.execution_status in NON_EXECUTED_STATUSES
            ]
            if unexecuted:
                raise ModelError(
                    f"asset {self.asset_id} cannot be pass while these checks did not execute: "
                    f"{unexecuted}"
                )
        if self.execution_status is AggregatedExecutionStatus.COMPLETED:
            broken = [c.check_result_id for c in self.checks if not c.measured]
            if broken:
                raise ModelError(
                    f"asset {self.asset_id} claims completed execution but {broken} did not complete"
                )
        if self.execution_status is AggregatedExecutionStatus.FAILED:
            executed = [c.check_result_id for c in self.checks if c.measured]
            if executed:
                raise ModelError(
                    f"asset {self.asset_id} claims failed execution although {executed} completed"
                )

    @classmethod
    def build(
        cls,
        *,
        asset_id: str,
        display_name: str,
        sha256: str,
        size_bytes: int,
        checks: list[CheckResult],
        quality_verdict: EvaluationStatus | str,
        media_info: dict[str, Any] | None = None,
    ) -> AssetResult:
        """Assemble an asset result, deriving coverage and execution state."""
        coverage = Coverage.from_checks(checks)
        completed = coverage.completed
        if completed == len(checks):
            execution = AggregatedExecutionStatus.COMPLETED
        elif completed == 0:
            execution = AggregatedExecutionStatus.FAILED
        else:
            execution = AggregatedExecutionStatus.PARTIAL
        return cls(
            asset_id=asset_id,
            display_name=display_name,
            sha256=sha256,
            size_bytes=size_bytes,
            execution_status=execution,
            quality_verdict=quality_verdict,
            coverage=coverage,
            checks=checks,
            media_info=media_info,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "display_name": self.display_name,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "execution_status": self.execution_status.value,
            "quality_verdict": self.quality_verdict.value,
            "coverage": self.coverage.to_dict(),
            "checks": [check.to_dict() for check in self.checks],
            "media_info": self.media_info,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> AssetResult:
        return cls(
            asset_id=payload["asset_id"],
            display_name=payload["display_name"],
            sha256=payload["sha256"],
            size_bytes=payload["size_bytes"],
            execution_status=payload["execution_status"],
            quality_verdict=payload["quality_verdict"],
            coverage=Coverage.from_dict(payload["coverage"]),
            checks=[CheckResult.from_dict(item) for item in payload.get("checks") or []],
            media_info=payload.get("media_info"),
        )
