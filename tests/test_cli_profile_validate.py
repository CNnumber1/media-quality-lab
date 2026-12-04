"""``profile validate`` must answer "can this profile run?" without decoding media.

Two properties matter and are tested separately:

* the narration is *complete* - a reviewer can read the exit-0 output and know
  which rules run, with which effective parameters (registry defaults marked), and
  under which criteria and severity;
* the narration is *honest* - anything the loader rejects is reported on stderr
  with its location and exit code 2, and no code path reaches FFmpeg.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from media_quality_lab import cli
from media_quality_lab.commands.profile import (
    EXIT_CONFIG_ERROR,
    EXIT_OK,
    format_validation,
    run_validate,
)
from media_quality_lab.rules import ResolvedCheck, load_profile

FIXTURE = (
    Path(__file__).parent / "contract" / "fixtures" / "profiles" / "profile_ugc_short_video.yaml"
)


def _write_profile(tmp_path: Path, body: str, name: str = "profile.yaml") -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def test_reference_profile_validates_with_exit_zero(capsys):
    assert cli.cli(["profile", "validate", str(FIXTURE)]) == EXIT_OK

    captured = capsys.readouterr()

    assert captured.err == ""
    assert "ugc_short_video" in captured.out
    assert "1.0.0" in captured.out


def test_output_reports_the_hashes_that_identify_the_run(capsys):
    expected = load_profile(FIXTURE)

    cli.cli(["profile", "validate", str(FIXTURE)])
    out = capsys.readouterr().out

    assert expected.profile_sha256 in out
    assert expected.effective_config_sha256 in out
    assert expected.registry_digest in out


def test_output_lists_every_resolved_check_in_order(capsys):
    expected = load_profile(FIXTURE)

    cli.cli(["profile", "validate", str(FIXTURE)])
    out = capsys.readouterr().out

    assert f"Resolved checks ({len(expected.checks)})" in out

    positions = [out.index(check.rule_id) for check in expected.checks]
    assert positions == sorted(positions)


def test_output_shows_effective_criteria_and_severity(capsys):
    cli.cli(["profile", "validate", str(FIXTURE)])
    out = capsys.readouterr().out

    # A criterion as authored.
    assert "min_long_edge=1280" in out
    # A severity the profile re-prioritised against the registry default.
    assert "video.codec  [video]  severity=warning" in out


def test_registry_defaults_are_shown_and_marked(tmp_path, capsys):
    # Only the noise threshold is declared; the candidate duration falls back to the
    # registry. The output must say so, or "0.001" and "2.0" look equally deliberate.
    profile_path = _write_profile(
        tmp_path,
        """
profile_schema_version: "1"
profile_id: freeze_defaults
profile_version: "1.0.0"
checks:
  - rule_id: video.freeze
    params:
      freeze_noise_threshold: 0.001
    criteria:
      max_single_interval_seconds: 3.0
""",
    )

    assert cli.cli(["profile", "validate", str(profile_path)]) == EXIT_OK
    out = capsys.readouterr().out

    assert "freeze_noise_threshold=0.001" in out
    assert "min_candidate_duration_seconds=2.0 (default)" in out
    assert "min_candidate_duration_seconds=2.0 (default) " not in out


def test_unknown_rule_fails_with_exit_two_and_a_location(tmp_path, capsys):
    profile_path = _write_profile(
        tmp_path,
        """
profile_schema_version: "1"
profile_id: broken
profile_version: "0.1.0"
checks:
  - rule_id: video.not_a_rule
    criteria: {}
""",
    )

    assert cli.cli(["profile", "validate", str(profile_path)]) == EXIT_CONFIG_ERROR

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "FAILED" in captured.err
    assert "checks[0]" in captured.err
    assert "video.not_a_rule" in captured.err


def test_contradicting_criteria_fail_with_exit_two(tmp_path, capsys):
    profile_path = _write_profile(
        tmp_path,
        """
profile_schema_version: "1"
profile_id: contradiction
profile_version: "0.1.0"
checks:
  - rule_id: video.frame_rate
    criteria:
      min_fps: 60
      max_fps: 24
""",
    )

    assert cli.cli(["profile", "validate", str(profile_path)]) == EXIT_CONFIG_ERROR

    captured = capsys.readouterr()
    assert "checks[0].criteria" in captured.err


def test_missing_file_fails_with_exit_two(tmp_path, capsys):
    missing = tmp_path / "absent.yaml"

    assert cli.cli(["profile", "validate", str(missing)]) == EXIT_CONFIG_ERROR

    captured = capsys.readouterr()
    assert "cannot read profile" in captured.err


def test_non_utf8_profile_is_a_configuration_error(tmp_path, capsys):
    # A GBK-saved profile is a plausible accident on this host; it must not surface
    # as a traceback.
    path = tmp_path / "gbk.yaml"
    path.write_bytes("profile_id: 质检".encode("gbk"))

    assert cli.cli(["profile", "validate", str(path)]) == EXIT_CONFIG_ERROR

    captured = capsys.readouterr()
    assert "UTF-8" in captured.err


def test_validation_never_reaches_the_media_toolchain(capsys):
    # The CLI no longer imports the toolchain, the probe or the anomaly analyzer:
    # validation cannot reach FFmpeg even by accident, so this is a structural
    # guarantee rather than a monkeypatched one.
    import media_quality_lab.cli as cli_module

    for name in ("load_toolchain", "probe_video", "analyze_video"):
        assert not hasattr(cli_module, name), name

    assert cli.cli(["profile", "validate", str(FIXTURE)]) == EXIT_OK

    captured = capsys.readouterr()
    assert "not required" in captured.out


def test_no_subcommand_is_a_usage_error(capsys):
    # The legacy batch pipeline is gone: a bare invocation must fail loudly
    # instead of silently running a hard-coded rule document.
    assert cli.cli([]) == EXIT_CONFIG_ERROR

    captured = capsys.readouterr()
    assert "--profile" in captured.err
    assert captured.out == ""


def test_defaulted_keys_are_marked_in_the_renderer():
    profile = load_profile(FIXTURE)
    first = profile.checks[0]

    # The reference profile declares every parameter it uses, so nothing is defaulted;
    # the renderer must therefore not claim any default it did not merge.
    assert isinstance(first, ResolvedCheck)
    assert all("(default)" not in line for line in format_validation(profile).splitlines())


def test_declared_input_assumptions_are_shown(capsys):
    """A metric that only holds for PCM input must say so where the rules are listed."""
    default_profile = Path(__file__).parent.parent / "profiles" / "default.yaml"
    assert cli.cli(["profile", "validate", str(default_profile)]) == EXIT_OK

    lines = capsys.readouterr().out.splitlines()
    clipping_at = next(
        index for index, line in enumerate(lines) if "audio.clipping" in line
    )
    assumptions = [
        line for line in lines[clipping_at + 1 :] if line.strip().startswith("assumes:")
    ]
    assert assumptions, "audio.clipping declares pcm_source but the renderer hid it"
    assert "pcm_source" in assumptions[0]

    # Rules that carry no assumption must not grow an empty section.
    assert sum(line.strip().startswith("assumes:") for line in lines) == 1


def test_run_validate_accepts_explicit_streams(tmp_path):
    import io

    out, err = io.StringIO(), io.StringIO()

    assert run_validate(FIXTURE, stdout=out, stderr=err) == EXIT_OK
    assert out.getvalue().startswith("profile: ")
    assert err.getvalue() == ""


@pytest.mark.parametrize("flag", [["profile"], ["profile", "validate"]])
def test_incomplete_subcommand_is_a_usage_error(flag):
    with pytest.raises(SystemExit) as excinfo:
        cli.cli(flag)

    # argparse exits with 2 for usage errors, matching the configuration-error code.
    assert excinfo.value.code == EXIT_CONFIG_ERROR
