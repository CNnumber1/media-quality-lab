"""Fixed-shape counters that summarise one run.

The summary exists so a reader can answer "how big was this run and how many
problems did it report" without walking ``assets[]``. It therefore stores only
counts that are a pure function of the assets:

- ``asset_count`` is ``len(assets)``;
- ``finding_count`` is the number of findings across every check of every asset;
- ``findings_by_severity`` splits that same set of findings by severity.

Nothing here restates ``coverage``. Planned / completed check counts already
live in ``Coverage`` and are counted per execution state; duplicating them in a
second shape is how two copies drift apart (contract clause O1).

Every field is derivable, so the model refuses a payload that disagrees with the
assets it describes instead of quietly recalculating it. A report that carries a
wrong summary is a report whose reader has been told a smaller or larger number
of problems existed than the ones listed right below it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from media_quality_lab.models.enums import ModelError, Severity

#: The severities a summary must always account for, in reporting order.
SEVERITY_FIELDS = ("error", "warning", "info")

_SUMMARY_FIELDS = frozenset({"asset_count", "finding_count", "findings_by_severity"})


def _count(value: Any, field_name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ModelError(f"summary.{field_name} must be an integer, got {value!r}")
    if value < 0:
        raise ModelError(f"summary.{field_name} must not be negative, got {value}")
    return value


@dataclass(slots=True)
class RunSummary:
    """Run-level counts, derived from the assets and cross-checked against them."""

    asset_count: int
    finding_count: int
    findings_by_severity: dict[str, int]

    def __post_init__(self) -> None:
        self.asset_count = _count(self.asset_count, "asset_count")
        self.finding_count = _count(self.finding_count, "finding_count")

        if not isinstance(self.findings_by_severity, dict):
            raise ModelError(
                f"summary.findings_by_severity must be an object, "
                f"got {self.findings_by_severity!r}"
            )
        unknown = set(self.findings_by_severity) - set(SEVERITY_FIELDS)
        if unknown:
            raise ModelError(f"unknown summary severity keys: {sorted(unknown)}")
        missing = [name for name in SEVERITY_FIELDS if name not in self.findings_by_severity]
        if missing:
            raise ModelError(f"summary.findings_by_severity is missing {missing}")

        normalised = {
            name: _count(self.findings_by_severity[name], f"findings_by_severity.{name}")
            for name in SEVERITY_FIELDS
        }
        self.findings_by_severity = normalised

        classified = sum(normalised.values())
        if classified != self.finding_count:
            raise ModelError(
                f"summary.finding_count {self.finding_count} does not match the "
                f"{classified} findings classified by severity {normalised}"
            )

    @classmethod
    def from_assets(cls, assets: Sequence[Any]) -> RunSummary:
        """Count the assets and the findings they carry."""
        counts = dict.fromkeys(SEVERITY_FIELDS, 0)
        total = 0
        for asset in assets:
            for check in asset.checks:
                for finding in check.findings:
                    total += 1
                    severity = getattr(finding, "severity", None)
                    if isinstance(severity, Severity):
                        severity = severity.value
                    if severity not in counts:
                        raise ModelError(
                            f"finding {getattr(finding, 'finding_id', '?')} carries "
                            f"unknown severity {severity!r}"
                        )
                    counts[severity] += 1
        return cls(
            asset_count=len(assets),
            finding_count=total,
            findings_by_severity=counts,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_count": self.asset_count,
            "finding_count": self.finding_count,
            "findings_by_severity": {
                name: self.findings_by_severity[name] for name in SEVERITY_FIELDS
            },
        }

    @classmethod
    def from_dict(cls, payload: Any) -> RunSummary:
        if not isinstance(payload, dict):
            raise ModelError(f"summary must be an object, got {payload!r}")
        unknown = set(payload) - _SUMMARY_FIELDS
        if unknown:
            raise ModelError(f"unknown summary fields: {sorted(unknown)}")
        missing = [name for name in _SUMMARY_FIELDS if name not in payload]
        if missing:
            raise ModelError(f"summary is missing {sorted(missing)}")
        return cls(
            asset_count=payload["asset_count"],
            finding_count=payload["finding_count"],
            findings_by_severity=payload["findings_by_severity"],
        )
