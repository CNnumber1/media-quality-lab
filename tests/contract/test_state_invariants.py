"""State invariants that a JSON Schema cannot express.

Every case here is a document that *looks* structurally valid but would make
the report lie. They are the acceptance rows from the S1-1 freeze: illegal
status pairs, dangling measurement references, inverted time ranges, duplicate
identity, and a pass verdict that hides a check which never ran.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from media_quality_lab.models import (
    AssetResult,
    CheckError,
    CheckResult,
    Coverage,
    Finding,
    Measurement,
    ModelError,
    RunReport,
    SkipReason,
    TimeRange,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"


def _sha(char: str) -> str:
    return char * 64


def _check(**overrides) -> CheckResult:
    payload = {
        "check_result_id": "cr-x",
        "rule_id": "video.black_screen",
        "category": "video",
        "execution_status": "completed",
        "evaluation_status": "pass",
    }
    payload.update(overrides)
    return CheckResult(**payload)


def _asset(checks: list[CheckResult], verdict: str = "pass", **overrides) -> AssetResult:
    payload = {
        "asset_id": "asset-x",
        "display_name": "clip.mp4",
        "sha256": _sha("a"),
        "size_bytes": 1024,
        "quality_verdict": verdict,
    }
    payload.update(overrides)
    return AssetResult.build(checks=checks, **payload)


def _report(assets: list[AssetResult], verdict: str = "pass") -> RunReport:
    payload = json.loads((FIXTURE_DIR / "report_pass.json").read_text(encoding="utf-8"))
    context = RunReport.from_dict(payload).context
    return RunReport.build(context=context, assets=assets, quality_verdict=verdict)


def test_failed_execution_cannot_be_reported_as_pass() -> None:
    with pytest.raises(ModelError, match="illegal combination"):
        _check(
            execution_status="failed",
            evaluation_status="pass",
            error=CheckError(error_code="PROBE_FAILED", message="boom"),
        )


def test_not_applicable_cannot_be_reported_as_fail() -> None:
    with pytest.raises(ModelError, match="illegal combination"):
        _check(execution_status="not_applicable", evaluation_status="fail")


def test_finding_must_reference_an_existing_measurement() -> None:
    finding = Finding(
        finding_id="fd-x",
        severity="error",
        message_code="VIDEO_FREEZE_DETECTED",
        message="frozen frames",
        measurement_refs=["ms-ghost"],
    )
    with pytest.raises(ModelError, match="unknown measurements"):
        _check(measurements=[], findings=[finding])


def test_findings_cannot_attach_to_a_check_that_never_ran() -> None:
    finding = Finding(
        finding_id="fd-x",
        severity="error",
        message_code="VIDEO_FREEZE_DETECTED",
        message="frozen frames",
    )
    with pytest.raises(ModelError, match="but reports findings"):
        _check(execution_status="blocked", evaluation_status="not_evaluated", findings=[finding])


def test_time_range_end_must_not_precede_start() -> None:
    with pytest.raises(ModelError, match="end_seconds must not be smaller"):
        TimeRange(start_seconds=7.5, end_seconds=4.0)


def test_numeric_measurement_must_declare_a_unit() -> None:
    with pytest.raises(ModelError, match="must declare a unit"):
        Measurement(
            measurement_id="ms-x",
            metric_name="freeze_duration",
            value=3.5,
            scope="interval",
            time_range=TimeRange(1.0, 4.5),
        )


def test_duplicate_asset_id_is_rejected() -> None:
    first = _asset([_check()], asset_id="asset-dup", display_name="a.mp4")
    second = _asset([_check(check_result_id="cr-y")], asset_id="asset-dup", display_name="b.mp4")
    with pytest.raises(ModelError, match="repeats an asset_id"):
        _report([first, second])


def test_same_name_different_content_assets_stay_distinguishable() -> None:
    """G14: a shared file name must not collapse two different assets."""
    first = _asset([_check()], asset_id="asset-1", display_name="clip.mp4", sha256=_sha("a"))
    second = _asset(
        [_check(check_result_id="cr-y")],
        asset_id="asset-2",
        display_name="clip.mp4",
        sha256=_sha("b"),
    )
    report = _report([first, second])
    assert [asset.asset_id for asset in report.assets] == ["asset-1", "asset-2"]
    assert {asset.sha256 for asset in report.assets} == {_sha("a"), _sha("b")}


def test_pass_verdict_cannot_hide_an_unexecuted_check() -> None:
    """The one hard aggregation invariant frozen in S1-1."""
    checks = [
        _check(check_result_id="cr-ok", evaluation_status="pass"),
        _check(
            check_result_id="cr-unsupported",
            rule_id="audio.integrated_loudness",
            category="audio",
            execution_status="unsupported",
            evaluation_status="not_evaluated",
        ),
    ]
    with pytest.raises(ModelError, match="cannot be pass while these checks did not execute"):
        _asset(checks, verdict="pass")


def test_partial_asset_with_unsupported_check_is_accepted_as_not_evaluated() -> None:
    """``unsupported`` is a legitimate outcome, not a failure.

    The asset stays inspectable, so the run is reported as ``partial`` with a
    warning verdict rather than being collapsed into a hard failure.
    """
    checks = [
        _check(check_result_id="cr-ok", evaluation_status="pass"),
        _check(
            check_result_id="cr-unsupported",
            rule_id="audio.integrated_loudness",
            category="audio",
            execution_status="unsupported",
            evaluation_status="not_evaluated",
        ),
    ]
    asset = _asset(checks, verdict="not_evaluated")
    report = _report([asset], verdict="warning")
    assert asset.execution_status.value == "partial"
    assert asset.coverage.unsupported == 1
    assert report.execution_status.value == "partial"
    assert report.quality_verdict.value == "warning"


def test_coverage_must_match_the_checks_it_describes() -> None:
    asset = _asset([_check()])
    with pytest.raises(ModelError, match="coverage"):
        AssetResult(
            asset_id=asset.asset_id,
            display_name=asset.display_name,
            sha256=asset.sha256,
            size_bytes=asset.size_bytes,
            execution_status=asset.execution_status,
            quality_verdict=asset.quality_verdict,
            coverage=Coverage(planned=5, completed=5),
            checks=asset.checks,
        )


def test_completed_execution_claiming_a_failure_is_rejected() -> None:
    """An asset cannot claim a clean run while one of its checks errored out."""
    broken = _check(
        check_result_id="cr-broken",
        execution_status="failed",
        evaluation_status="not_evaluated",
        error=CheckError(error_code="PROBE_FAILED", message="boom"),
    )
    healthy = _check(check_result_id="cr-ok")
    with pytest.raises(ModelError, match="claims completed execution"):
        AssetResult(
            asset_id="asset-x",
            display_name="clip.mp4",
            sha256=_sha("a"),
            size_bytes=1024,
            execution_status="completed",
            quality_verdict="not_evaluated",
            coverage=Coverage.from_checks([broken, healthy]),
            checks=[broken, healthy],
        )


def test_failed_check_requires_error_detail() -> None:
    with pytest.raises(ModelError, match="without an error detail"):
        _check(execution_status="failed", evaluation_status="not_evaluated")


def test_unknown_schema_version_is_rejected() -> None:
    payload = json.loads((FIXTURE_DIR / "report_pass.json").read_text(encoding="utf-8"))
    payload["schema_version"] = "2.0"
    with pytest.raises(ModelError, match="unsupported schema_version"):
        RunReport.from_dict(payload)


def test_inverted_finished_at_is_rejected() -> None:
    payload = json.loads((FIXTURE_DIR / "report_pass.json").read_text(encoding="utf-8"))
    payload["context"]["finished_at"] = "2026-11-30T09:00:00+00:00"
    with pytest.raises(ModelError, match="finished_at"):
        RunReport.from_dict(payload)


def test_skip_reason_cannot_ride_on_a_check_that_measured() -> None:
    """G15: a reason for not measuring is meaningless once measurements exist."""
    with pytest.raises(ModelError, match="carries a skip reason"):
        _check(skip_reason=SkipReason(code="NO_AUDIO_STREAM", message="文件不含音频流"))


def test_skip_reason_survives_a_round_trip() -> None:
    """G15: the reason travels with the result, not only in a run-level warning."""
    reason = SkipReason(code="MEASUREMENT_UNAVAILABLE", message="asset has no signal to measure")
    skipped = _check(
        execution_status="not_applicable",
        evaluation_status="not_evaluated",
        skip_reason=reason,
    )
    assert skipped.to_dict()["skip_reason"] == {
        "code": "MEASUREMENT_UNAVAILABLE",
        "message": "asset has no signal to measure",
    }
    restored = CheckResult.from_dict(skipped.to_dict())
    assert restored.skip_reason == reason


def test_report_written_before_skip_reason_existed_stays_readable() -> None:
    """Backwards compatibility: absent means 'reason not recorded', not an error."""
    payload = json.loads((FIXTURE_DIR / "report_audio_only.json").read_text(encoding="utf-8"))
    for asset in payload["assets"]:
        for check in asset["checks"]:
            check.pop("skip_reason", None)
    report = RunReport.from_dict(payload)
    unmeasured = [
        check
        for asset in report.assets
        for check in asset.checks
        if check.execution_status.value == "not_applicable"
    ]
    assert unmeasured, "fixture must contain a not_applicable check"
    assert all(check.skip_reason is None for check in unmeasured)
