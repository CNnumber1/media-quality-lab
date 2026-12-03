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

The aggregation itself lives in :mod:`media_quality_lab.checks.judgement`, which
also records *why* a level ended up ``not_evaluated`` (only measured, blocked, or
nothing to judge). This module keeps the two status-only entry points that the
runner and the tests already use.
"""

from __future__ import annotations

from collections.abc import Sequence

from media_quality_lab.checks.judgement import Judgement, judge_asset, judge_run
from media_quality_lab.models import AssetResult, CheckResult
from media_quality_lab.models.enums import EvaluationStatus


def asset_judgement(checks: Sequence[CheckResult]) -> Judgement:
    """The verdict for one asset plus the reason it was reached."""
    return judge_asset(checks)


def asset_verdict(checks: Sequence[CheckResult]) -> EvaluationStatus:
    """The verdict for one asset, given every check result for it."""
    return judge_asset(checks).status


def run_judgement(assets: Sequence[AssetResult]) -> Judgement:
    """The verdict for the whole run plus the reason it was reached."""
    return judge_run(assets)


def run_verdict(assets: Sequence[AssetResult]) -> EvaluationStatus:
    """The verdict for the whole run: the worst verdict any asset earned."""
    return judge_run(assets).status


__all__ = ["asset_judgement", "asset_verdict", "run_judgement", "run_verdict"]
