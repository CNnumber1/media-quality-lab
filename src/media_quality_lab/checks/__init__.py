"""Executors that turn a resolved profile into check results.

The package is split by what the executor needs, not by rule category:

* :mod:`media_quality_lab.checks.probe_checks` - answered by the FFprobe
  description alone;
* :mod:`media_quality_lab.checks.event_checks` - answered by the FFmpeg event
  analysis;
* :mod:`media_quality_lab.checks.executors` - prerequisite enforcement and the
  mapping from executor vocabulary onto execution status.

Nothing here reads ``config/quality_rules.json``. The profile is the only source
of which rules run and with what parameters.
"""

from media_quality_lab.checks.context import (
    CheckOutcome,
    CheckPlan,
    CheckSkipped,
    ExecutionContext,
    PrerequisiteUnavailable,
)
from media_quality_lab.checks.evaluation import evaluated, evaluation_from_findings
from media_quality_lab.checks.executors import (
    EXECUTORS,
    PlanExecution,
    RuntimeCapabilities,
    ensure_prerequisites,
    run_plan,
    supported_rule_ids,
)

__all__ = [
    "EXECUTORS",
    "CheckOutcome",
    "CheckPlan",
    "CheckSkipped",
    "ExecutionContext",
    "PlanExecution",
    "PrerequisiteUnavailable",
    "RuntimeCapabilities",
    "ensure_prerequisites",
    "evaluated",
    "evaluation_from_findings",
    "run_plan",
    "supported_rule_ids",
]
