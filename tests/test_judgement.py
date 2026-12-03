"""The three-level verdict rules, plus the reason that explains them.

``not_evaluated`` is one status with several meanings, and the difference matters:
a blocked check must not disappear behind a passing one, while a measurement-only
check is a finished answer. These tests pin both the status and the reason, because
the reason is what makes the report readable.
"""

from __future__ import annotations

import pytest

from media_quality_lab.checks.evaluation import evaluation_from_findings
from media_quality_lab.checks.judgement import (
    Judgement,
    JudgementReason,
    judge_asset,
    judge_check,
    judge_findings,
    judge_run,
)
from media_quality_lab.inspection.verdict import asset_judgement, run_judgement
from media_quality_lab.models import AssetResult, CheckResult, Coverage, Finding
from media_quality_lab.models.enums import EvaluationStatus, ExecutionStatus, Severity


def finding(severity: Severity, code: str = "SOMETHING") -> Finding:
    return Finding(
        finding_id=f"f-{severity.value}-{code}",
        severity=severity,
        message_code=code,
        message="x",
    )


def check(
    execution: ExecutionStatus,
    evaluation: EvaluationStatus,
    *,
    check_id: str = "c1",
    findings: list[Finding] | None = None,
) -> CheckResult:
    return CheckResult(
        check_result_id=check_id,
        rule_id="video.duration",
        category="video",
        execution_status=execution,
        evaluation_status=evaluation,
        findings=list(findings or []),
    )


def asset(*checks: CheckResult, verdict: EvaluationStatus = EvaluationStatus.PASS) -> AssetResult:
    """An asset whose execution status is derived, so model invariants stay honest."""
    completed = all(check.measured for check in checks)
    return AssetResult(
        asset_id="asset-a",
        display_name="a.mp4",
        sha256="0" * 64,
        size_bytes=1,
        execution_status="completed" if completed else "partial",
        quality_verdict=verdict,
        coverage=Coverage.from_checks(list(checks)),
        checks=list(checks),
    )


# --------------------------------------------------------------------------
# Check level
# --------------------------------------------------------------------------


def test_no_criteria_is_measurement_only() -> None:
    assert judge_check({}, []) == Judgement(
        EvaluationStatus.NOT_EVALUATED, JudgementReason.MEASUREMENT_ONLY
    )


def test_criteria_met_is_clean() -> None:
    assert judge_check({"min_seconds": 1}, []) == Judgement(
        EvaluationStatus.PASS, JudgementReason.CLEAN
    )


def test_breach_is_a_breach() -> None:
    assert judge_check({"min_seconds": 1}, [finding(Severity.ERROR)]) == Judgement(
        EvaluationStatus.FAIL, JudgementReason.BREACH
    )


@pytest.mark.parametrize(
    ("severities", "expected"),
    [
        ([], EvaluationStatus.PASS),
        ([Severity.INFO], EvaluationStatus.WARNING),
        ([Severity.WARNING], EvaluationStatus.WARNING),
        ([Severity.WARNING, Severity.ERROR], EvaluationStatus.FAIL),
    ],
)
def test_findings_map_to_verdicts_worst_first(
    severities: list[Severity], expected: EvaluationStatus
) -> None:
    assert judge_findings([finding(severity) for severity in severities]) is expected
    assert evaluation_from_findings([finding(severity) for severity in severities]) is expected


def test_empty_criteria_outranks_findings() -> None:
    """Documented edge: no criteria is measurement-only even if a finding slipped through.

    A rule with no criteria cannot legitimately raise a finding, so this is a
    "cannot happen" branch; asserting it keeps it from silently becoming a pass.
    """
    assert judge_check({}, [finding(Severity.ERROR)]) == Judgement(
        EvaluationStatus.NOT_EVALUATED, JudgementReason.MEASUREMENT_ONLY
    )


# --------------------------------------------------------------------------
# Asset level
# --------------------------------------------------------------------------


def test_no_checks_is_nothing_judged() -> None:
    assert judge_asset([]) == Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.NOTHING_JUDGED)


def test_fail_outranks_everything() -> None:
    judgement = judge_asset(
        [
            check(ExecutionStatus.COMPLETED, EvaluationStatus.FAIL, check_id="a"),
            check(ExecutionStatus.BLOCKED, EvaluationStatus.NOT_EVALUATED, check_id="b"),
        ]
    )
    assert judgement == Judgement(EvaluationStatus.FAIL, JudgementReason.BREACH)


def test_warning_outranks_a_blocked_check() -> None:
    """A known problem is more actionable than an unknown one."""
    judgement = judge_asset(
        [
            check(ExecutionStatus.COMPLETED, EvaluationStatus.WARNING, check_id="a"),
            check(ExecutionStatus.BLOCKED, EvaluationStatus.NOT_EVALUATED, check_id="b"),
        ]
    )
    assert judgement == Judgement(EvaluationStatus.WARNING, JudgementReason.BREACH)


def test_a_blocked_check_keeps_the_asset_from_passing() -> None:
    judgement = judge_asset(
        [
            check(ExecutionStatus.COMPLETED, EvaluationStatus.PASS, check_id="a"),
            check(ExecutionStatus.BLOCKED, EvaluationStatus.NOT_EVALUATED, check_id="b"),
        ]
    )
    assert judgement == Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.BLOCKED)


def test_measurement_only_does_not_block_a_pass() -> None:
    judgement = judge_asset(
        [
            check(ExecutionStatus.COMPLETED, EvaluationStatus.PASS, check_id="a"),
            check(ExecutionStatus.COMPLETED, EvaluationStatus.NOT_EVALUATED, check_id="b"),
        ]
    )
    assert judgement == Judgement(EvaluationStatus.PASS, JudgementReason.PARTIALLY_JUDGED)


def test_all_measurement_only_is_not_a_pass() -> None:
    judgement = judge_asset(
        [
            check(ExecutionStatus.COMPLETED, EvaluationStatus.NOT_EVALUATED, check_id="a"),
            check(ExecutionStatus.COMPLETED, EvaluationStatus.NOT_EVALUATED, check_id="b"),
        ]
    )
    assert judgement == Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.MEASUREMENT_ONLY)


def test_verdict_module_agrees_with_the_judgement() -> None:
    checks = [
        check(ExecutionStatus.COMPLETED, EvaluationStatus.PASS, check_id="a"),
        check(ExecutionStatus.COMPLETED, EvaluationStatus.NOT_EVALUATED, check_id="b"),
    ]
    assert asset_judgement(checks) == judge_asset(checks)


# --------------------------------------------------------------------------
# Run level
# --------------------------------------------------------------------------


def test_run_without_assets_is_nothing_judged() -> None:
    assert judge_run([]) == Judgement(EvaluationStatus.NOT_EVALUATED, JudgementReason.NOTHING_JUDGED)


def test_run_takes_the_worst_asset() -> None:
    judgement = judge_run(
        [
            asset(verdict=EvaluationStatus.PASS),
            asset(verdict=EvaluationStatus.WARNING),
        ]
    )
    assert judgement == Judgement(EvaluationStatus.WARNING, JudgementReason.BREACH)


def test_run_reports_why_an_asset_was_unjudged() -> None:
    blocked = asset(
        check(ExecutionStatus.BLOCKED, EvaluationStatus.NOT_EVALUATED),
        verdict=EvaluationStatus.NOT_EVALUATED,
    )
    measured = asset(
        check(ExecutionStatus.COMPLETED, EvaluationStatus.NOT_EVALUATED),
        verdict=EvaluationStatus.NOT_EVALUATED,
    )
    assert judge_run([measured, blocked]).reason is JudgementReason.BLOCKED
    assert judge_run([measured]).reason is JudgementReason.MEASUREMENT_ONLY


def test_a_partly_judged_run_is_a_pass_but_not_a_clean_one() -> None:
    judgement = judge_run(
        [
            asset(
                check(ExecutionStatus.COMPLETED, EvaluationStatus.PASS),
                verdict=EvaluationStatus.PASS,
            ),
            asset(
                check(ExecutionStatus.COMPLETED, EvaluationStatus.NOT_EVALUATED),
                verdict=EvaluationStatus.PASS,
            ),
        ]
    )
    assert judgement == Judgement(EvaluationStatus.PASS, JudgementReason.PARTIALLY_JUDGED)
    assert run_judgement(
        [
            asset(
                check(ExecutionStatus.COMPLETED, EvaluationStatus.PASS),
                verdict=EvaluationStatus.PASS,
            )
        ]
    ) == Judgement(EvaluationStatus.PASS, JudgementReason.CLEAN)
