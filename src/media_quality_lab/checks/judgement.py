"""From measurements to verdicts, at the three levels a report cares about.

``EvaluationStatus`` has four values and one of them, ``not_evaluated``, carries
three different stories:

* the profile asked for a measurement only, so there was nothing to judge;
* a check never produced a result, so nothing could be judged;
* every check ran, none of them had criteria, so the asset was never judged.

Reporting all three as ``not_evaluated`` is correct - a reader must not see
``pass`` - but it is not enough to *explain* the report, and the aggregation
rules differ between them: a blocked check must not be averaged away by passing
ones, while a measurement-only check is a finished answer. :class:`Judgement`
therefore pairs the status with a :class:`JudgementReason`, and the asset/run
levels are computed from that pair instead of from the bare status.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from media_quality_lab.models import AssetResult, CheckResult, Finding
from media_quality_lab.models.enums import NON_EXECUTED_STATUSES, EvaluationStatus, Severity


class JudgementReason(str, Enum):
    """Why a level reports the status it does.

    The values are stable text because they end up in notes and tests; they are
    deliberately not part of the report schema, which stays at ``1.0``.
    """

    #: Criteria were configured and at least one of them was breached.
    BREACH = "breach"
    #: Criteria were configured, everything was measured, nothing was breached.
    CLEAN = "clean"
    #: Criteria were configured for some checks and absent for others; the
    #: judged ones passed. The verdict is honest, but it is not the whole file.
    PARTIALLY_JUDGED = "partially_judged"
    #: Every contributing check only measured. Nothing was asked, nothing judged.
    MEASUREMENT_ONLY = "measurement_only"
    #: At least one check never produced a result, so the verdict is a lower bound.
    BLOCKED = "blocked"
    #: Nothing to judge at all - no checks, or no assets.
    NOTHING_JUDGED = "nothing_judged"


@dataclass(frozen=True, slots=True)
class Judgement:
    """A verdict plus the reason it was reached."""

    status: EvaluationStatus
    reason: JudgementReason

    def explain(self) -> str:
        return f"{self.status.value} ({self.reason.value})"


#: Reasons that mean "the file was judged and something was wrong with it".
BREACH_REASONS = frozenset({JudgementReason.BREACH})


def judge_findings(findings: Sequence[Finding]) -> EvaluationStatus:
    """The verdict a set of findings implies, with no opinion about criteria.

    An error-level finding is a failure; anything else that was raised is a
    warning, because a finding that is not an error is still something a human
    should read; no findings at all passes.
    """
    if not findings:
        return EvaluationStatus.PASS
    severities = {finding.severity for finding in findings}
    if Severity.ERROR in severities:
        return EvaluationStatus.FAIL
    return EvaluationStatus.WARNING


def judge_check(thresholds: Mapping[str, Any], findings: Sequence[Finding]) -> Judgement:
    """Judge one check from the criteria it actually applied.

    ``thresholds`` is the *effective* criteria mapping: an empty one means the
    profile entry asked for a measurement, not a verdict.
    """
    if not thresholds:
        return Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.MEASUREMENT_ONLY)
    status = judge_findings(findings)
    if status is EvaluationStatus.PASS:
        return Judgement(status, JudgementReason.CLEAN)
    return Judgement(status, JudgementReason.BREACH)


def judge_asset(checks: Sequence[CheckResult]) -> Judgement:
    """The verdict for one asset, given every check result for it.

    The order is the whole point of this function:

    * ``fail`` wins, one failed criterion is not averaged away by passing ones;
    * ``warning`` outranks a check that could not run, because a known problem is
      more actionable than an unknown one;
    * a check that never produced a result keeps the asset from ``pass``;
    * a check that only measured is a finished answer, so it neither blocks a
      ``pass`` nor earns one on its own.
    """
    if not checks:
        return Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.NOTHING_JUDGED)

    statuses = [check.evaluation_status for check in checks]
    if any(status is EvaluationStatus.FAIL for status in statuses):
        return Judgement(EvaluationStatus.FAIL, JudgementReason.BREACH)
    if any(status is EvaluationStatus.WARNING for status in statuses):
        return Judgement(EvaluationStatus.WARNING, JudgementReason.BREACH)
    if any(check.execution_status in NON_EXECUTED_STATUSES for check in checks):
        return Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.BLOCKED)

    passed = sum(1 for status in statuses if status is EvaluationStatus.PASS)
    measured_only = sum(1 for status in statuses if status is EvaluationStatus.NOT_EVALUATED)
    if passed and measured_only:
        return Judgement(EvaluationStatus.PASS, JudgementReason.PARTIALLY_JUDGED)
    if passed:
        return Judgement(EvaluationStatus.PASS, JudgementReason.CLEAN)
    return Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.MEASUREMENT_ONLY)


def judge_run(assets: Sequence[AssetResult]) -> Judgement:
    """The verdict for the whole run: the worst verdict any asset earned."""
    if not assets:
        return Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.NOTHING_JUDGED)

    statuses = [asset.quality_verdict for asset in assets]
    if any(status is EvaluationStatus.FAIL for status in statuses):
        return Judgement(EvaluationStatus.FAIL, JudgementReason.BREACH)
    if any(status is EvaluationStatus.WARNING for status in statuses):
        return Judgement(EvaluationStatus.WARNING, JudgementReason.BREACH)
    if any(status is EvaluationStatus.NOT_EVALUATED for status in statuses):
        # One unjudged asset is enough to keep the run from a clean verdict. The
        # reason is re-derived from the asset's checks so the report says which
        # kind of "unjudged" it was, not just that there was one.
        unjudged = [
            judge_asset(asset.checks).reason
            for asset in assets
            if asset.quality_verdict is EvaluationStatus.NOT_EVALUATED
        ]
        if JudgementReason.BLOCKED in unjudged:
            return Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.BLOCKED)
        if JudgementReason.MEASUREMENT_ONLY in unjudged:
            return Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.MEASUREMENT_ONLY)
        return Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.NOTHING_JUDGED)

    reasons = {judge_asset(asset.checks).reason for asset in assets}
    if reasons <= {JudgementReason.CLEAN}:
        return Judgement(EvaluationStatus.PASS, JudgementReason.CLEAN)
    return Judgement(EvaluationStatus.PASS, JudgementReason.PARTIALLY_JUDGED)


__all__ = [
    "BREACH_REASONS",
    "Judgement",
    "JudgementReason",
    "judge_asset",
    "judge_check",
    "judge_findings",
    "judge_run",
]
