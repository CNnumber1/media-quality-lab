"""From per-check evaluations to the asset and run verdict.

The whole point of keeping execution status and evaluation status apart is spent
here, so the rules are written down in one place:

* ``fail`` wins. One failed criterion is not averaged away by passing ones;
* ``warning`` outranks anything that merely couldn't run, because a known
  problem is more actionable than an unknown one;
* a check that never produced a result can never leave the asset at ``pass``.
  "Everything we managed to look at is fine" is not "the file is fine", and the
  model refuses that combination anyway - this module decides what the honest
  verdict is instead of tripping over the invariant.
"""

from __future__ import annotations

from collections.abc import Sequence

from media_quality_lab.models import AssetResult, CheckResult
from media_quality_lab.models.enums import NON_EXECUTED_STATUSES, EvaluationStatus


def _aggregate(evaluations: Sequence[EvaluationStatus], *, blocked: bool) -> EvaluationStatus:
    if not evaluations:
        return EvaluationStatus.NOT_EVALUATED
    if any(item is EvaluationStatus.FAIL for item in evaluations):
        return EvaluationStatus.FAIL
    if any(item is EvaluationStatus.WARNING for item in evaluations):
        return EvaluationStatus.WARNING
    if blocked:
        return EvaluationStatus.NOT_EVALUATED
    if all(item is EvaluationStatus.NOT_EVALUATED for item in evaluations):
        # Every check ran but none of them had criteria, so nothing was judged.
        return EvaluationStatus.NOT_EVALUATED
    return EvaluationStatus.PASS


def asset_verdict(checks: Sequence[CheckResult]) -> EvaluationStatus:
    """The verdict for one asset, given every check result for it."""
    blocked = any(check.execution_status in NON_EXECUTED_STATUSES for check in checks)
    return _aggregate([check.evaluation_status for check in checks], blocked=blocked)


def run_verdict(assets: Sequence[AssetResult]) -> EvaluationStatus:
    """The verdict for the whole run: the worst verdict any asset earned."""
    if not assets:
        return EvaluationStatus.NOT_EVALUATED
    evaluations = [asset.quality_verdict for asset in assets]
    if any(item is EvaluationStatus.FAIL for item in evaluations):
        return EvaluationStatus.FAIL
    if any(item is EvaluationStatus.WARNING for item in evaluations):
        return EvaluationStatus.WARNING
    if any(item is EvaluationStatus.NOT_EVALUATED for item in evaluations):
        return EvaluationStatus.NOT_EVALUATED
    return EvaluationStatus.PASS
