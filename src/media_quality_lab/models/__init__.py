"""S1-1 domain model for Profile-driven media inspection reports.

Import order matters here only in the sense that this module is the single
public entry point: callers should import from ``media_quality_lab.models``
rather than reaching into individual modules.

Frozen in S1-1: the six report objects, their identity fields, the two status
axes and their legal combinations, the measurement/finding link, and the
run→asset→check→measurement/finding hierarchy. Not frozen here: the profile
rule fields themselves, which are S1-2.
"""

from __future__ import annotations

from media_quality_lab.models.asset_result import AssetResult
from media_quality_lab.models.check_result import CheckError, CheckResult, SkipReason
from media_quality_lab.models.coverage import Coverage
from media_quality_lab.models.effective_config_snapshot import (
    EffectiveConfigCheck,
    EffectiveConfigSnapshot,
)
from media_quality_lab.models.enums import (
    CHECK_CATEGORIES,
    MEASUREMENT_SCOPES,
    NO_UNIT_METRICS,
    NON_EXECUTED_STATUSES,
    AggregatedExecutionStatus,
    EvaluationStatus,
    ExecutionStatus,
    ModelError,
    Severity,
    ensure_legal_status_pair,
    legal_evaluations,
)
from media_quality_lab.models.finding import Finding
from media_quality_lab.models.measurement import Measurement, StreamSubject, TimeRange
from media_quality_lab.models.profile_ref import ProfileRef
from media_quality_lab.models.run_context import (
    Application,
    RunContext,
    Toolchain,
    utc_now_iso,
)
from media_quality_lab.models.run_report import SCHEMA_VERSION, RunReport
from media_quality_lab.models.run_summary import SEVERITY_FIELDS, RunSummary

__all__ = [
    "CHECK_CATEGORIES",
    "MEASUREMENT_SCOPES",
    "NON_EXECUTED_STATUSES",
    "NO_UNIT_METRICS",
    "SCHEMA_VERSION",
    "AggregatedExecutionStatus",
    "Application",
    "AssetResult",
    "CheckError",
    "SkipReason",
    "CheckResult",
    "Coverage",
    "EffectiveConfigCheck",
    "EffectiveConfigSnapshot",
    "EvaluationStatus",
    "ExecutionStatus",
    "Finding",
    "Measurement",
    "ModelError",
    "ProfileRef",
    "RunContext",
    "RunReport",
    "RunSummary",
    "SEVERITY_FIELDS",
    "Severity",
    "StreamSubject",
    "TimeRange",
    "Toolchain",
    "ensure_legal_status_pair",
    "legal_evaluations",
    "utc_now_iso",
]
