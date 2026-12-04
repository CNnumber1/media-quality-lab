"""Profiles decide what executes, and the proof is behavioural (S1-3.5).

The unit tests prove the loader resolves a profile correctly and that the
analyzers honour the parameters they are handed. Neither answers the question
S1-3 is actually about: does the document a user edits change what the tool
*does*? These tests answer it the only way that counts - by running the CLI as a
separate process against real media and reading the report it wrote.

Four claims, one test each:

* a rule that is not in the profile is not executed and does not appear as a
  skipped check either, because "we never asked" is not "we tried and gave up";
* ``severity_override`` changes how a measured violation is reported without
  changing the measurement itself - the same clip, the same threshold, only the
  verdict moves;
* a parameter the profile omits still reaches the analyzer, at the value the
  registry reviewed, and the effective configuration says so;
* the migrated ``profiles/default.yaml`` executes as the sole rule source, and
  the archived legacy document is documentation, not configuration.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROFILE = REPO_ROOT / "profiles" / "default.yaml"
ARCHIVED_LEGACY_RULES = REPO_ROOT / "docs" / "migration" / "legacy_quality_rules.json"

#: Identity recorded for the default profile. Pinned here so that an accidental
#: edit to the default profile cannot pass unnoticed: the hash change would mean
#: the rules a user gets are no longer the reviewed ones. Moved at 1.1.0 when
#: S1-5 added the audio measurement chain, and at 1.2.0 when G17 made
#: ``min_candidate_duration_seconds`` mean something at the check layer - the
#: numbers in a report change even though no threshold was agreed.
DEFAULT_PROFILE_SHA256 = "ac915e79d24f0840abf58313038b7ae1c63979453f23257f28976f13b2a849dd"

DEFAULT_PROFILE_RULES = (
    "file.allowed_extension",
    "file.video_stream_required",
    "file.audio_stream_required",
    "video.resolution",
    "video.frame_rate",
    "video.duration",
    "video.codec",
    "video.bitrate",
    "video.black_screen",
    "video.freeze",
    "video.blur",
    "audio.integrated_loudness",
    "audio.loudness_range",
    "audio.sample_peak",
    "audio.true_peak",
    "audio.clipping",
    "audio.silence",
    "av_timing.stream_duration_consistency",
)


def _duration_only() -> str:
    return (
        "  - rule_id: video.duration\n"
        "    criteria:\n"
        "      min_seconds: 1\n"
        "      max_seconds: 60\n"
    )


def _duration_and_size() -> str:
    return (
        "  - rule_id: video.duration\n"
        "    criteria:\n"
        "      min_seconds: 1\n"
        "      max_seconds: 60\n"
        "  - rule_id: video.resolution\n"
        "    criteria:\n"
        "      min_long_edge: 1280\n"
        "      min_short_edge: 720\n"
    )


def _black_burst_check(
    severity: str, *, detection_threshold: float | None, max_single_interval_seconds: float = 1.0
) -> str:
    """One black-screen check, with the detection threshold either implied or stated."""
    params = (
        ""
        if detection_threshold is None
        else "    params:\n      min_candidate_duration_seconds: " f"{detection_threshold}\n"
    )
    return (
        "  - rule_id: video.black_screen\n"
        f"{params}"
        "    criteria:\n"
        f"      max_single_interval_seconds: {max_single_interval_seconds}\n"
        f"    severity_override: {severity}\n"
    )


def _metric(check: dict, metric_name: str):
    for measurement in check["measurements"]:
        if measurement["metric_name"] == metric_name:
            return measurement["value"]
    raise AssertionError(f"{metric_name} was not measured; got {check['measurements']}")


def test_a_rule_outside_the_profile_is_not_executed(
    cli_runner, colored_clip: Path, write_profile, tmp_path: Path, report_of
) -> None:
    """Two profiles, one clip: the executed rule set must match the profile exactly."""
    narrow = write_profile("narrow", _duration_only(), profile_id="narrow")
    wide = write_profile("wide", _duration_and_size(), profile_id="wide")
    output = tmp_path / "reports"

    narrow_result = cli_runner(
        "inspect", "--profile", str(narrow), "--input", str(colored_clip.parent),
        "--output", str(output), "--run-id", "run-narrow",
    )
    wide_result = cli_runner(
        "inspect", "--profile", str(wide), "--input", str(colored_clip.parent),
        "--output", str(output), "--run-id", "run-wide",
    )

    assert narrow_result.returncode == 0, narrow_result.stderr
    assert wide_result.returncode == 1, wide_result.stderr

    narrow_report = report_of(output, "run-narrow")
    wide_report = report_of(output, "run-wide")

    narrow_checks = narrow_report["assets"][0]["checks"]
    wide_checks = wide_report["assets"][0]["checks"]
    assert [check["rule_id"] for check in narrow_checks] == ["video.duration"]
    assert [check["rule_id"] for check in wide_checks] == ["video.duration", "video.resolution"]

    # The absent rule must not turn into a skipped or not_applicable placeholder:
    # a check exists only if the profile asked for it.
    assert {check["execution_status"] for check in narrow_checks} == {"completed"}
    assert narrow_report["coverage"]["planned"] == 1
    assert narrow_report["coverage"]["completed"] == 1
    assert narrow_report["coverage"].get("skipped", 0) == 0
    assert narrow_report["coverage"].get("not_applicable", 0) == 0

    # And the same measurement is reproducible across profiles: only the rule set
    # differs, so the duration number itself must not move.
    def duration_of(report: dict) -> float:
        for check in report["assets"][0]["checks"]:
            if check["rule_id"] == "video.duration":
                return check["measurements"][0]["value"]
        raise AssertionError("video.duration did not run")

    assert duration_of(narrow_report) == duration_of(wide_report)


def test_severity_override_changes_the_verdict_not_the_measurement(
    cli_runner, black_burst_clip: Path, write_profile, tmp_path: Path, report_of
) -> None:
    """Same clip, same detection threshold, same measured interval - louder severity.

    The profile may raise a rule's voice (info -> warning -> error) but not lower
    it, so the honest demonstration is the pair below: identical analysis, one
    verdict pass-able and one failing.
    """
    as_warning = write_profile(
        "black_warning", _black_burst_check("warning", detection_threshold=0.5),
        profile_id="black_warning",
    )
    as_error = write_profile(
        "black_error", _black_burst_check("error", detection_threshold=0.5),
        profile_id="black_error",
    )
    output = tmp_path / "reports"

    warning_result = cli_runner(
        "inspect", "--profile", str(as_warning), "--input", str(black_burst_clip.parent),
        "--output", str(output), "--run-id", "run-warning",
    )
    error_result = cli_runner(
        "inspect", "--profile", str(as_error), "--input", str(black_burst_clip.parent),
        "--output", str(output), "--run-id", "run-error",
    )

    warning_report = report_of(output, "run-warning")
    error_report = report_of(output, "run-error")
    warning_check = warning_report["assets"][0]["checks"][0]
    error_check = error_report["assets"][0]["checks"][0]

    # The black burst is really detected in both runs - otherwise the comparison
    # would only prove that nothing happened twice.
    assert warning_check["evaluation_status"] == "warning"
    assert error_check["evaluation_status"] == "fail"
    assert {finding["severity"] for finding in warning_check["findings"]} == {"warning"}
    assert {finding["severity"] for finding in error_check["findings"]} == {"error"}

    # Identical evidence: the same interval was measured, described the same way.
    assert warning_check["measurements"] == error_check["measurements"]
    assert [finding["message_code"] for finding in warning_check["findings"]] == [
        finding["message_code"] for finding in error_check["findings"]
    ]

    assert {check["execution_status"] for check in warning_report["assets"][0]["checks"]} == {
        "completed"
    }
    assert {check["execution_status"] for check in error_report["assets"][0]["checks"]} == {
        "completed"
    }

    # A warning is reported, not fatal; an error is fatal. That difference is what
    # the exit code has to express.
    assert warning_report["quality_verdict"] == "warning"
    assert error_report["quality_verdict"] == "fail"
    assert warning_result.returncode == 0, warning_result.stderr
    assert error_result.returncode == 1, error_result.stderr


def _blur_check(sample_interval_seconds: float | None) -> str:
    """A blur check that always passes, so only the sampling behaviour differs."""
    params = (
        ""
        if sample_interval_seconds is None
        else "    params:\n      sample_interval_seconds: " f"{sample_interval_seconds}\n"
    )
    return (
        "  - rule_id: video.blur\n"
        f"{params}"
        "    criteria:\n"
        "      min_score_mean: 0\n"
    )


def test_a_parameter_the_profile_omits_still_reaches_the_analyzer(
    cli_runner, colored_clip: Path, write_profile, tmp_path: Path, report_of
) -> None:
    """Silence in the profile means "the reviewed default", not "the function default".

    Blur sampling is the honest place to see this: ``sample_interval_seconds``
    decides how many frames the analyzer looks at, and that count is reported. A
    profile that says nothing must sample exactly like one that states the
    reviewed 1.0 s interval, and unlike one that asks for 3.0 s. The effective
    configuration then names the value nobody wrote down.
    """
    implicit = write_profile(
        "implicit_default", _blur_check(None), profile_id="implicit_default"
    )
    explicit = write_profile(
        "explicit_default", _blur_check(1.0), profile_id="explicit_default"
    )
    coarse = write_profile("coarse", _blur_check(3.0), profile_id="coarse")
    output = tmp_path / "reports"

    implicit_result = cli_runner(
        "inspect", "--profile", str(implicit), "--input", str(colored_clip.parent),
        "--output", str(output), "--run-id", "run-implicit",
    )
    explicit_result = cli_runner(
        "inspect", "--profile", str(explicit), "--input", str(colored_clip.parent),
        "--output", str(output), "--run-id", "run-explicit",
    )
    coarse_result = cli_runner(
        "inspect", "--profile", str(coarse), "--input", str(colored_clip.parent),
        "--output", str(output), "--run-id", "run-coarse",
    )

    # Every profile tolerates any blur score here, so the runs are comparable.
    assert implicit_result.returncode == 0, implicit_result.stderr
    assert explicit_result.returncode == 0, explicit_result.stderr
    assert coarse_result.returncode == 0, coarse_result.stderr

    implicit_report = report_of(output, "run-implicit")
    explicit_report = report_of(output, "run-explicit")
    coarse_report = report_of(output, "run-coarse")
    implicit_check = implicit_report["assets"][0]["checks"][0]
    explicit_check = explicit_report["assets"][0]["checks"][0]
    coarse_check = coarse_report["assets"][0]["checks"][0]

    implicit_frames = _metric(implicit_check, "frame_count")
    explicit_frames = _metric(explicit_check, "frame_count")
    coarse_frames = _metric(coarse_check, "frame_count")

    # The reviewed interval samples the 3 s clip once per second; a 3 s interval
    # samples it a third as often. The implicit profile must land on the former.
    assert implicit_frames >= 2
    assert implicit_frames == explicit_frames
    assert coarse_frames < implicit_frames

    for check in (implicit_check, explicit_check, coarse_check):
        assert check["execution_status"] == "completed"
        assert check["findings"] == []
    assert implicit_report["quality_verdict"] == "pass"
    assert coarse_report["quality_verdict"] == "pass"

    # The default is resolved into the effective configuration ...
    snapshot = implicit_report["context"]["effective_config_snapshot"]
    assert set(snapshot) == {"profile_schema_version", "checks", "registry_digest"}
    resolved = {check["rule_id"]: check for check in snapshot["checks"]}
    blur = resolved["video.blur"]
    assert set(blur) == {"rule_id", "params", "criteria", "severity"}
    assert blur["params"]["sample_interval_seconds"] == 1.0

    # ... so leaving a parameter out and restating its reviewed value produce the
    # same effective configuration, hence the same hash. The documents differ, and
    # the report says so.
    assert (
        implicit_report["context"]["effective_config_sha256"]
        == explicit_report["context"]["effective_config_sha256"]
    )
    assert (
        implicit_report["context"]["profile_ref"]["profile_sha256"]
        != explicit_report["context"]["profile_ref"]["profile_sha256"]
    )
    assert (
        coarse_report["context"]["effective_config_sha256"]
        != implicit_report["context"]["effective_config_sha256"]
    )


def test_the_default_profile_is_the_sole_rule_source(
    cli_runner, colored_clip: Path, tmp_path: Path, report_of
) -> None:
    """The migrated profile executes as written, with the identity it was reviewed with."""
    output = tmp_path / "reports"

    result = cli_runner(
        "inspect", "--profile", str(DEFAULT_PROFILE), "--input", str(colored_clip.parent),
        "--output", str(output), "--run-id", "run-default",
    )

    # The clip is 320x240 without an audio track, so the default profile has
    # something to object to; only the exit-code class is asserted here, because
    # which rules complain is a property of the clip, not of this contract.
    assert result.returncode in (0, 1), result.stderr

    report = report_of(output, "run-default")
    assert report["context"]["profile_ref"]["profile_id"] == "short_video_upload"
    assert report["context"]["profile_ref"]["profile_sha256"] == DEFAULT_PROFILE_SHA256
    assert report["coverage"]["planned"] == len(DEFAULT_PROFILE_RULES)
    assert [check["rule_id"] for check in report["assets"][0]["checks"]] == list(
        DEFAULT_PROFILE_RULES
    )

    # The clip has no audio track, so the seven audio-and-timing checks cannot run.
    # They must say so individually and the run must admit it only ran part of the
    # plan: a silent "completed" would let an unchecked audio chain pass for a
    # checked one. The *reason* code is not carried yet (see known gap G15), so this
    # contract stops at the status.
    checks = {check["rule_id"]: check for check in report["assets"][0]["checks"]}
    for rule_id in DEFAULT_PROFILE_RULES[-7:]:
        assert checks[rule_id]["execution_status"] == "not_applicable", rule_id
        assert checks[rule_id]["evaluation_status"] == "not_evaluated", rule_id
        assert checks[rule_id]["findings"] == [], rule_id
    assert report["execution_status"] == "partial"


def test_inspect_does_not_fall_back_to_the_archived_legacy_rules(
    cli_runner, colored_clip: Path, tmp_path: Path
) -> None:
    """A missing profile is a configuration error, not an invitation to read old JSON."""
    output = tmp_path / "reports"

    result = cli_runner(
        "inspect", "--input", str(colored_clip.parent), "--output", str(output),
        "--run-id", "run-fallback",
    )

    assert result.returncode == 2
    combined = f"{result.stdout}\n{result.stderr}".lower()
    assert "quality_rules" not in combined
    assert "legacy_quality_rules" not in combined
    assert not (output / "run-fallback").exists()
    assert list(output.rglob("run_report.json")) == []

    # Repository-level evidence: the executable configuration directory holds no
    # legacy rule document, and the only copy left is the archived one under docs.
    assert not (REPO_ROOT / "config" / "quality_rules.json").exists()
    assert ARCHIVED_LEGACY_RULES.is_file()
    assert "docs" in ARCHIVED_LEGACY_RULES.parts
    archived = json.loads(ARCHIVED_LEGACY_RULES.read_text(encoding="utf-8-sig"))
    assert archived, "the archived migration record should not be empty"

