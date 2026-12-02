"""The exit-code contract, asserted on real processes (S1-3.4).

``tests/test_cli_inspect.py`` calls ``main(argv)`` in process and compares the
return value. That proves the mapping exists; it does not prove a shell, a CI
job or ``subprocess`` ever sees it. A wrapper could swallow ``SystemExit``, an
exception could escape to the interpreter, and the documented code would be a
fiction while every unit test stayed green.

Every test here starts ``python -m media_quality_lab`` as its own process and
asserts ``returncode`` - the only thing a caller can observe. The four
documented codes are covered: 0 clean, 1 quality failure, 2 configuration
error, 3 incomplete inspection.

Two of the measured codes are not reachable by editing a profile alone, so they
are reached the way a user reaches them:

* a malformed or missing profile is a configuration error (2), because the
  profile is the only rule source and a profile that cannot be read means
  nothing was decided;
* an inspection that finishes but cannot hand over its report is incomplete
  (3): the run happened, the result is gone, and reporting "failed quality"
  would be a different and wrong story.

A blocked check also maps to 3, but only when FFmpeg is unavailable; that path
needs a toolchain the process cannot see, so it stays covered by the in-process
tests that can patch it. The real-FFmpeg cases below cover the happy path and
the failure path with genuine FFprobe output rather than fixtures.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration


def _clean_checks() -> str:
    return (
        "  - rule_id: file.allowed_extension\n"
        "    criteria:\n"
        '      allowed_extensions: [".mp4"]\n'
        "  - rule_id: video.duration\n"
        "    criteria:\n"
        "      min_seconds: 1\n"
        "      max_seconds: 60\n"
    )


def test_a_clean_run_exits_zero(
    cli_runner, colored_clip: Path, write_profile, tmp_path: Path, report_of
) -> None:
    profile = write_profile("clean", _clean_checks())
    output = tmp_path / "reports"

    result = cli_runner(
        "inspect",
        "--profile", str(profile),
        "--input", str(colored_clip.parent),
        "--output", str(output),
        "--run-id", "run-clean",
    )

    assert result.returncode == 0, result.stderr
    report = report_of(output, "run-clean")
    assert report["execution_status"] == "completed"
    assert report["quality_verdict"] == "pass"
    assert report["coverage"]["planned"] == 2
    assert report["coverage"]["completed"] == 2


def test_a_failed_criterion_exits_one(
    cli_runner, colored_clip: Path, write_profile, tmp_path: Path, report_of
) -> None:
    """The clip is real 320x240, so this failure is decided by measured pixels."""
    profile = write_profile(
        "too_small",
        "  - rule_id: video.resolution\n"
        "    criteria:\n"
        "      min_long_edge: 1280\n"
        "      min_short_edge: 720\n",
    )
    output = tmp_path / "reports"

    result = cli_runner(
        "inspect",
        "--profile", str(profile),
        "--input", str(colored_clip.parent),
        "--output", str(output),
        "--run-id", "run-fail",
    )

    assert result.returncode == 1, result.stderr
    report = report_of(output, "run-fail")
    assert report["execution_status"] == "completed"
    assert report["quality_verdict"] == "fail"
    check = report["assets"][0]["checks"][0]
    assert check["execution_status"] == "completed"
    assert check["evaluation_status"] == "fail"
    assert {finding["severity"] for finding in check["findings"]} == {"error"}


def test_a_missing_profile_argument_exits_two(cli_runner, colored_clip: Path, tmp_path: Path) -> None:
    result = cli_runner(
        "inspect",
        "--input", str(colored_clip.parent),
        "--output", str(tmp_path / "reports"),
    )

    assert result.returncode == 2
    assert "profile" in result.stderr.lower()


def test_an_unreadable_profile_exits_two(cli_runner, colored_clip: Path, tmp_path: Path) -> None:
    result = cli_runner(
        "inspect",
        "--profile", str(tmp_path / "does_not_exist.yaml"),
        "--input", str(colored_clip.parent),
        "--output", str(tmp_path / "reports"),
        "--run-id", "run-missing-profile",
    )

    assert result.returncode == 2
    assert "inspect: FAILED" in result.stderr
    assert not (tmp_path / "reports" / "run-missing-profile").exists()


def test_an_empty_input_directory_exits_two(cli_runner, write_profile, tmp_path: Path) -> None:
    """An empty batch is a configuration error, not a clean sweep of nothing."""
    profile = write_profile("clean", _clean_checks())
    empty = tmp_path / "empty"
    empty.mkdir()

    result = cli_runner(
        "inspect",
        "--profile", str(profile),
        "--input", str(empty),
        "--output", str(tmp_path / "reports"),
    )

    assert result.returncode == 2
    assert "inspect: FAILED" in result.stderr


def test_a_missing_input_directory_exits_two(cli_runner, write_profile, tmp_path: Path) -> None:
    """A path the caller got wrong is a usage error, not an unfinished run.

    ``scan_videos`` raises ``FileNotFoundError`` for a missing directory. Before
    it was mapped, that escaped as an unmapped exception and the process exited
    3 - the code that means "the toolchain or the media stopped us", which
    points the reader at the wrong cause.
    """
    profile = write_profile("clean", _clean_checks())
    missing = tmp_path / "nope"

    result = cli_runner(
        "inspect",
        "--profile", str(profile),
        "--input", str(missing),
        "--output", str(tmp_path / "reports"),
    )

    assert result.returncode == 2, result.stderr
    assert "inspect: FAILED" in result.stderr
    assert "no command given" not in result.stderr


def test_an_unwritable_report_exits_three(
    cli_runner, colored_clip: Path, write_profile, tmp_path: Path
) -> None:
    """The checks all ran; the report cannot be written, so the run is incomplete.

    ``--output`` points at an existing *file*: creating ``<output>/<run_id>/``
    fails with ``NotADirectoryError``. Before this test existed the CLI let that
    exception escape, and the interpreter reported 1 - "inspected and failed" -
    for a run whose result was merely unrecorded.
    """
    profile = write_profile("clean", _clean_checks())
    blocker = tmp_path / "reports-is-a-file"
    blocker.write_text("not a directory", encoding="utf-8")

    result = cli_runner(
        "inspect",
        "--profile", str(profile),
        "--input", str(colored_clip.parent),
        "--output", str(blocker),
        "--run-id", "run-unwritable",
    )

    assert result.returncode == 3, result.stderr
    assert "cannot write run report" in result.stderr
    assert "quality_verdict" not in result.stdout


def test_the_report_is_valid_json_on_the_documented_path(
    cli_runner, colored_clip: Path, write_profile, tmp_path: Path
) -> None:
    """A caller parsing stdout or the report must not have to guess the layout."""
    profile = write_profile("clean", _clean_checks())
    output = tmp_path / "reports"

    result = cli_runner(
        "inspect",
        "--profile", str(profile),
        "--input", str(colored_clip.parent),
        "--output", str(output),
        "--run-id", "run-layout",
    )

    assert result.returncode == 0, result.stderr
    report_path = output / "run-layout" / "run_report.json"
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.0"
    assert payload["context"]["run_id"] == "run-layout"
    assert payload["context"]["profile_ref"]["profile_sha256"]
    assert payload["context"]["effective_config_sha256"]
    assert report_path.is_file()
