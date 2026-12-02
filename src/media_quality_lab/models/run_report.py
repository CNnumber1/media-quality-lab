"""The authoritative result document of one run.

JSON is the source of truth; every other artefact a caller might want (a table,
a CSV, a dashboard row) is a view derived from this document (contract clause
O1). Anything a downstream tool needs to know about a run has to be reachable
from here, otherwise those views quietly become a second, divergent truth.

Since S1-4.2 every counter in the document is a pure function of ``assets``:
``coverage`` counts check execution states, ``summary`` counts assets and
findings. Both are cross-checked on construction, so a document that disagrees
with its own asset list is rejected rather than repaired.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from media_quality_lab.models.asset_result import AssetResult
from media_quality_lab.models.coverage import Coverage
from media_quality_lab.models.enums import (
    AggregatedExecutionStatus,
    EvaluationStatus,
    ModelError,
    coerce_aggregated_execution_status,
    coerce_evaluation_status,
)
from media_quality_lab.models.run_context import RunContext
from media_quality_lab.models.run_summary import RunSummary

SCHEMA_VERSION = "1.0"


@dataclass(slots=True)
class RunReport:
    """All asset results of one run plus the context that produced them."""

    context: RunContext
    assets: list[AssetResult]
    execution_status: AggregatedExecutionStatus | str
    quality_verdict: EvaluationStatus | str
    coverage: Coverage
    summary: RunSummary | dict[str, Any]
    schema_version: str = SCHEMA_VERSION
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ModelError(
                f"unsupported schema_version {self.schema_version!r}, expected {SCHEMA_VERSION!r}"
            )
        self.execution_status = coerce_aggregated_execution_status(self.execution_status)
        self.quality_verdict = coerce_evaluation_status(self.quality_verdict)

        asset_ids = [asset.asset_id for asset in self.assets]
        if len(set(asset_ids)) != len(asset_ids):
            raise ModelError(f"run {self.context.run_id} repeats an asset_id: {asset_ids}")
        names = [asset.display_name for asset in self.assets]
        duplicated_names = {name for name in names if names.count(name) > 1}
        if duplicated_names:
            for asset in self.assets:
                if asset.display_name in duplicated_names and not asset.asset_id:
                    raise ModelError(
                        "assets sharing a display_name must stay distinguishable by asset_id"
                    )

        recomputed = self.aggregate_coverage()
        if recomputed.to_dict() != self.coverage.to_dict():
            raise ModelError(
                f"run coverage {self.coverage.to_dict()} does not match its assets "
                f"{recomputed.to_dict()}"
            )

        # The summary is derived data. An incoming document is validated against
        # what its own assets say, never silently recalculated: a caller that
        # stored the wrong count has to be told, not corrected.
        if not isinstance(self.summary, RunSummary):
            self.summary = RunSummary.from_dict(self.summary)
        derived_summary = RunSummary.from_assets(self.assets)
        if derived_summary.to_dict() != self.summary.to_dict():
            raise ModelError(
                f"run summary {self.summary.to_dict()} does not match its assets "
                f"{derived_summary.to_dict()}"
            )

        if self.execution_status is AggregatedExecutionStatus.COMPLETED:
            broken = [
                asset.asset_id
                for asset in self.assets
                if asset.execution_status is not AggregatedExecutionStatus.COMPLETED
            ]
            if broken:
                raise ModelError(
                    f"run {self.context.run_id} claims completed execution but {broken} did not"
                )
        if self.execution_status is AggregatedExecutionStatus.FAILED:
            executed = [
                asset.asset_id
                for asset in self.assets
                if asset.execution_status is not AggregatedExecutionStatus.FAILED
            ]
            if executed:
                raise ModelError(
                    f"run {self.context.run_id} claims failed execution although {executed} did not"
                )
        if any(not isinstance(warning, str) or not warning for warning in self.warnings):
            raise ModelError("warnings must be non-empty strings")

    def aggregate_coverage(self) -> Coverage:
        """Sum the per-asset coverage counters."""
        total = dict.fromkeys(Coverage().to_dict(), 0)
        for asset in self.assets:
            for name, value in asset.coverage.to_dict().items():
                total[name] += value
        return Coverage(**total)

    @classmethod
    def build(
        cls,
        *,
        context: RunContext,
        assets: list[AssetResult],
        quality_verdict: EvaluationStatus | str,
        warnings: list[str] | None = None,
    ) -> RunReport:
        """Assemble a report, deriving coverage, summary and execution state."""
        coverage = Coverage()
        totals = dict.fromkeys(coverage.to_dict(), 0)
        for asset in assets:
            for name, value in asset.coverage.to_dict().items():
                totals[name] += value
        coverage = Coverage(**totals)

        states = [asset.execution_status for asset in assets]
        if not states:
            execution = AggregatedExecutionStatus.FAILED
        elif all(state is AggregatedExecutionStatus.COMPLETED for state in states):
            execution = AggregatedExecutionStatus.COMPLETED
        elif all(state is AggregatedExecutionStatus.FAILED for state in states):
            execution = AggregatedExecutionStatus.FAILED
        else:
            execution = AggregatedExecutionStatus.PARTIAL

        return cls(
            context=context,
            assets=assets,
            execution_status=execution,
            quality_verdict=quality_verdict,
            coverage=coverage,
            summary=RunSummary.from_assets(assets),
            warnings=list(warnings or []),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "context": self.context.to_dict(),
            "execution_status": self.execution_status.value,
            "quality_verdict": self.quality_verdict.value,
            "coverage": self.coverage.to_dict(),
            "assets": [asset.to_dict() for asset in self.assets],
            "summary": self.summary.to_dict(),
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RunReport:
        if "summary" not in payload:
            raise ModelError("run report is missing the required summary object")
        return cls(
            schema_version=payload.get("schema_version", SCHEMA_VERSION),
            context=RunContext.from_dict(payload["context"]),
            execution_status=payload["execution_status"],
            quality_verdict=payload["quality_verdict"],
            coverage=Coverage.from_dict(payload["coverage"]),
            assets=[AssetResult.from_dict(item) for item in payload.get("assets") or []],
            summary=RunSummary.from_dict(payload["summary"]),
            warnings=list(payload.get("warnings") or []),
        )
