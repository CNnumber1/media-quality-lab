"""Turning findings into the single verdict a check is allowed to report.

A check reports exactly one :class:`EvaluationStatus`, and it is derived from the
findings it produced rather than written out by hand: ``error`` escalates to
``fail``, anything else is a ``warning``, and no findings at all is a ``pass``.
The one exception is a check whose profile entry carries no criteria at all -
that entry asked for a measurement, not a judgement, so the verdict is
``not_evaluated`` even though nothing went wrong.
"""

from __future__ import annotations

from media_quality_lab.checks.context import CheckPlan
from media_quality_lab.models import EvaluationStatus, Finding
from media_quality_lab.models.enums import Severity


def evaluation_from_findings(findings: list[Finding]) -> EvaluationStatus:
    """Derive the verdict from the findings this check produced."""
    severities = {finding.severity for finding in findings}
    if not severities:
        return EvaluationStatus.PASS
    if Severity.ERROR in severities:
        return EvaluationStatus.FAIL
    return EvaluationStatus.WARNING


def evaluated(plan: CheckPlan, findings: list[Finding]) -> EvaluationStatus:
    """Derive the verdict, honouring profile entries that only ask for a measurement."""
    if not plan.thresholds:
        return EvaluationStatus.NOT_EVALUATED
    return evaluation_from_findings(findings)


def number(value: float | int) -> str:
    """Format a number for a human-readable message without trailing noise."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value == int(value):
        return str(int(value))
    return f"{value:g}"


def component(value: str | None) -> str:
    """Format an optional string component, making an absent one explicit."""
    return value if value else "（未知）"
