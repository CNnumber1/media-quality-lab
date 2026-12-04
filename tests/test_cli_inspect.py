"""``inspect`` end-to-end behaviour, with FFmpeg replaced by fixed answers.

These tests are about the contract of the command, not about media decoding:

* the profile is required and is the only rule source - there is no fallback to
  ``config/quality_rules.json``;
* a clean inspection, a failed criterion, and an incomplete inspection are three
  different exit codes;
* an event rule with no criteria measures without judging;
* the JSON report is the normative output and survives a round trip through the
  report model.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from media_quality_lab.checks.executors import RuntimeCapabilities
from media_quality_lab.cli import build_parser, cli
from media_quality_lab.inspection.runner import (
    EXIT_CONFIG_ERROR,
    EXIT_INCOMPLETE,
    EXIT_OK,
    EXIT_QUALITY_FAIL,
    InspectionError,
    inspect_directory,
)
from media_quality_lab.models import RunReport
from media_quality_lab.models.enums import (
    AggregatedExecutionStatus,
    EvaluationStatus,
    ExecutionStatus,
)

PROFILE_HEADER = """\
profile_schema_version: "1"
profile_id: inspect_test
profile_version: "1.0.0"
name: inspect test profile
"""

CLEAN_CHECKS = """\
checks:
  - rule_id: file.allowed_extension
    criteria:
      allowed_extensions: [".mp4"]
  - rule_id: file.video_stream_required
    criteria:
      required: true
  - rule_id: video.resolution
    criteria:
      min_long_edge: 1280
      min_short_edge: 720
  - rule_id: video.duration
    criteria:
      min_seconds: 1
      max_seconds: 60
  - rule_id: video.codec
    criteria:
      allowed: [h264]
"""


def _probe_payload() -> dict[str, object]:
    return {
        "filename": "clip.mp4",
        "format": "mp4",
        "duration": 12.0,
        "size": 2048,
        "bit_rate": 3_000_000,
        "video_codec": "h264",
        "width": 1920,
        "height": 1080,
        "fps": 30.0,
        "fps_source": "avg_frame_rate",
        "pixel_format": "yuv420p",
        "video_bit_rate": 2_500_000,
        "audio_codec": "aac",
        "sample_rate": 48000,
        "channels": 2,
        "has_video": True,
        "has_audio": True,
        "video_stream_count": 1,
        "audio_stream_count": 1,
        "video_streams_json": json.dumps([{"index": 0, "codec_name": "h264"}]),
        "audio_streams_json": json.dumps([{"index": 1, "codec_name": "aac"}]),
    }


def _analysis_payload(*, events: int = 0, sampled_frames: int = 12) -> dict[str, object]:
    black_events = [
        {
            "start_seconds": float(index * 3),
            "end_seconds": float(index * 3) + 1.0,
            "duration_seconds": 1.0,
        }
        for index in range(events)
    ]
    return {
        "black_screen": {
            "detected": bool(black_events),
            "event_count": len(black_events),
            "events": black_events,
        },
        "freeze": {"detected": False, "event_count": 0, "events": []},
        "blur": {
            "sample_fps": 1.0,
            "sampled_frames": sampled_frames,
            "score_mean": 30.0,
            "score_min": 18.0,
            "metric": "blurdetect",
        },
    }


def _silence_analysis(
    *, events: list[dict[str, object]], position_known: bool = True
) -> dict[str, object]:
    measured = [event for event in events if event["position"] is not None]
    return {
        "silence": {
            "detected": bool(events),
            "event_count": len(events),
            "unclosed_events": sum(1 for event in events if event["position"] is None),
            "total_duration_seconds": round(
                sum(float(event["duration_seconds"] or 0.0) for event in measured), 6
            ),
            "position_known": position_known,
            "events": events,
        }
    }


#: A "no long silent tail" requirement: the shape under which a fully silent asset
#: currently passes (G18).
TRAILING_ONLY_SILENCE = """\
checks:
  - rule_id: audio.silence
    params:
      min_candidate_duration_seconds: 0.5
    criteria:
      max_trailing_seconds: 0.5
"""


@pytest.fixture()
def isolated_run(tmp_path, monkeypatch):
    """A run whose toolchain and media work are deterministic."""

    def _install(
        *,
        profile_text: str,
        capabilities: RuntimeCapabilities | None = None,
        analysis: dict[str, object] | None = None,
        audio: dict[str, object] | None = None,
        videos: int = 1,
    ):
        input_dir = tmp_path / "input"
        input_dir.mkdir(exist_ok=True)
        for index in range(videos):
            (input_dir / f"clip{index}.mp4").write_bytes(b"not really a video" + bytes([index]))
        profile_path = tmp_path / "profile.yaml"
        profile_path.write_text(profile_text, encoding="utf-8")

        monkeypatch.setattr(
            "media_quality_lab.inspection.runner.probe_video",
            lambda path, ffprobe_path=None, **_: _probe_payload(),
        )
        monkeypatch.setattr(
            "media_quality_lab.inspection.runner.analyze_video",
            lambda path, ffmpeg_path, **_: analysis or _analysis_payload(),
        )
        monkeypatch.setattr(
            "media_quality_lab.inspection.runner.analyze_audio",
            lambda path, ffmpeg_path, **_: _silence_analysis(events=[]) if audio is None else audio,
        )
        if capabilities is not None:
            # run_inspect derives the capabilities from the (faked) toolchain, so a
            # caller that needs silencedetect has to answer for the detection too.
            monkeypatch.setattr(
                "media_quality_lab.inspection.runner.detect_capabilities",
                lambda ffmpeg_path=None: capabilities,
            )
        monkeypatch.setattr(
            "media_quality_lab.inspection.runner.load_toolchain",
            lambda: SimpleNamespace(
                ffmpeg_path=Path("/fake/ffmpeg"),
                ffprobe_path=Path("/fake/ffprobe"),
            ),
        )
        monkeypatch.setattr(
            "media_quality_lab.inspection.runner.verify_toolchain",
            lambda tools=None: {
                "ffmpeg": {"path": "/fake/ffmpeg", "version": "ffmpeg version fake"},
                "ffprobe": {"path": "/fake/ffprobe", "version": "ffprobe version fake"},
            },
        )
        return input_dir, profile_path

    return _install


def test_inspect_requires_explicit_profile():
    with pytest.raises(SystemExit) as exit_info:
        build_parser().parse_args(["inspect"])
    assert exit_info.value.code == EXIT_CONFIG_ERROR


def test_inspect_reports_a_missing_profile_on_stderr(tmp_path, capsys):
    from media_quality_lab.commands.inspect import run_inspect

    exit_code = run_inspect(profile_path=tmp_path / "absent.yaml", input_dir=tmp_path)

    captured = capsys.readouterr()
    assert exit_code == EXIT_CONFIG_ERROR
    assert "inspect: FAILED" in captured.err


def test_inspect_refuses_an_empty_batch(isolated_run, tmp_path):
    input_dir, profile_path = isolated_run(profile_text=PROFILE_HEADER + CLEAN_CHECKS, videos=0)

    with pytest.raises(InspectionError) as error:
        inspect_directory(profile_path=profile_path, input_dir=input_dir)

    assert error.value.exit_code == EXIT_CONFIG_ERROR
    assert "没有可检测的视频文件" in error.value.message


def test_clean_inspection_exits_zero_and_writes_a_round_trippable_report(isolated_run, tmp_path):
    input_dir, profile_path = isolated_run(profile_text=PROFILE_HEADER + CLEAN_CHECKS)

    outcome = inspect_directory(
        profile_path=profile_path,
        input_dir=input_dir,
        run_id="run-fixed",
        capabilities=RuntimeCapabilities(analysis_available=True),
    )

    assert outcome.exit_code == EXIT_OK
    report = outcome.report
    assert report.execution_status is AggregatedExecutionStatus.COMPLETED
    assert report.quality_verdict is EvaluationStatus.PASS
    assert len(report.assets) == 1
    asset = report.assets[0]
    assert asset.display_name == "clip0.mp4"
    assert len(asset.checks) == 5
    assert all(check.execution_status is ExecutionStatus.COMPLETED for check in asset.checks)
    assert asset.media_info is not None
    assert "/fake" not in json.dumps(asset.media_info)

    payload = report.to_dict()
    assert RunReport.from_dict(payload).to_dict() == payload


def test_failed_criterion_exits_one(isolated_run, tmp_path, capsys):
    from media_quality_lab.commands.inspect import run_inspect

    strict = PROFILE_HEADER + CLEAN_CHECKS.replace("min_long_edge: 1280", "min_long_edge: 4000")
    input_dir, profile_path = isolated_run(profile_text=strict)
    reports = tmp_path / "reports"

    exit_code = run_inspect(
        profile_path=profile_path,
        input_dir=input_dir,
        output_dir=reports,
        run_id="run-strict",
    )

    assert exit_code == EXIT_QUALITY_FAIL
    printed = capsys.readouterr().out
    assert "verdict: fail" in printed
    assert "verdict_reason: breach" in printed

    report = json.loads((reports / "run-strict" / "run_report.json").read_text(encoding="utf-8"))
    codes = [
        finding["message_code"]
        for asset in report["assets"]
        for check in asset["checks"]
        for finding in check["findings"]
    ]
    assert "RESOLUTION_LONG_EDGE_BELOW_MIN" in codes


def test_event_rule_without_criteria_measures_without_judging(isolated_run):
    profile_text = (
        PROFILE_HEADER
        + "checks:\n"
        + "  - rule_id: video.black_screen\n"
        + "    params:\n"
        + "      min_candidate_duration_seconds: 0.5\n"
        + "    criteria: {}\n"
    )
    input_dir, profile_path = isolated_run(
        profile_text=profile_text, analysis=_analysis_payload(events=1)
    )

    outcome = inspect_directory(
        profile_path=profile_path,
        input_dir=input_dir,
        capabilities=RuntimeCapabilities(
            analysis_available=True, ffmpeg_filters=frozenset({"blackdetect"})
        ),
    )

    check = outcome.report.assets[0].checks[0]
    assert check.execution_status is ExecutionStatus.COMPLETED
    assert check.evaluation_status is EvaluationStatus.NOT_EVALUATED
    assert check.findings == []
    assert any(measurement.metric_name == "black_interval_duration_seconds" for measurement in check.measurements)
    assert outcome.report.quality_verdict is EvaluationStatus.NOT_EVALUATED
    assert outcome.exit_code == EXIT_OK


def test_missing_ffmpeg_blocks_the_event_check_instead_of_passing_it(isolated_run):
    profile_text = (
        PROFILE_HEADER
        + "checks:\n"
        + "  - rule_id: video.black_screen\n"
        + "    criteria:\n"
        + "      max_event_count: 0\n"
    )
    input_dir, profile_path = isolated_run(profile_text=profile_text)

    outcome = inspect_directory(
        profile_path=profile_path,
        input_dir=input_dir,
        capabilities=RuntimeCapabilities(analysis_available=False),
    )

    check = outcome.report.assets[0].checks[0]
    assert check.execution_status is ExecutionStatus.BLOCKED
    assert check.evaluation_status is EvaluationStatus.NOT_EVALUATED
    assert outcome.report.quality_verdict is not EvaluationStatus.PASS
    assert outcome.exit_code == EXIT_INCOMPLETE


def test_one_blocked_check_among_completed_ones_still_reports_an_incomplete_run(isolated_run):
    """A finished asset can still hide a gap, so the exit code must say ``3``."""
    profile_text = (
        PROFILE_HEADER
        + "checks:\n"
        + "  - rule_id: video.resolution\n"
        + "    criteria:\n"
        + "      min_long_edge: 1280\n"
        + "      min_short_edge: 720\n"
        + "  - rule_id: video.black_screen\n"
        + "    criteria:\n"
        + "      max_event_count: 0\n"
    )
    input_dir, profile_path = isolated_run(profile_text=profile_text)

    outcome = inspect_directory(
        profile_path=profile_path,
        input_dir=input_dir,
        capabilities=RuntimeCapabilities(analysis_available=False),
    )

    asset = outcome.report.assets[0]
    assert asset.execution_status is AggregatedExecutionStatus.PARTIAL
    assert asset.coverage.completed == 1
    assert asset.coverage.blocked == 1
    assert outcome.report.quality_verdict is not EvaluationStatus.PASS
    assert outcome.exit_code == EXIT_INCOMPLETE


def _report_validator():
    """The published run-report schema, resolved against the shipped documents."""
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    schema_dir = Path(__file__).resolve().parents[1] / "schemas"
    resources = []
    for path in sorted(schema_dir.rglob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        resources.append(
            (payload["$id"], Resource.from_contents(payload, default_specification=DRAFT202012))
        )
    schema = json.loads((schema_dir / "run_report.v1.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(
        schema,
        registry=Registry().with_resources(resources),
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )


def test_filter_list_parsing_tolerates_both_flag_column_widths():
    from media_quality_lab.inspection.plan import parse_filter_names

    narrow = "\n".join(
        [
            "Filters:",
            " .S blackdetect       V->V       Detect video intervals that are (almost) black.",
            " .. blurdetect        V->V       Blurdetect filter.",
            " .. freezedetect      V->V       Detects frozen video input.",
        ]
    )
    wide = narrow.replace(" .S blackdetect", " TSC blackdetect")

    assert parse_filter_names(narrow) == frozenset({"blackdetect", "blurdetect", "freezedetect"})
    assert parse_filter_names(wide) == frozenset({"blackdetect", "blurdetect", "freezedetect"})
    assert parse_filter_names("Filters:\n" + "=" * 40) == frozenset()


def test_capability_detection_reports_an_unusable_toolchain(monkeypatch):
    from media_quality_lab.inspection.plan import detect_capabilities

    monkeypatch.setattr(
        "media_quality_lab.inspection.plan.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout="", stderr="boom"),
    )
    assert detect_capabilities("ffmpeg").analysis_available is False

    def explode(*args, **kwargs):
        raise OSError("cannot execute")

    monkeypatch.setattr("media_quality_lab.inspection.plan.subprocess.run", explode)
    assert detect_capabilities("ffmpeg").analysis_available is False


@pytest.mark.parametrize("strict", [False, True])
def test_written_report_satisfies_the_published_schema(isolated_run, tmp_path, strict):
    from media_quality_lab.commands.inspect import run_inspect

    profile_text = PROFILE_HEADER + CLEAN_CHECKS
    if strict:
        profile_text = profile_text.replace("min_long_edge: 1280", "min_long_edge: 4000")
    input_dir, profile_path = isolated_run(profile_text=profile_text)
    reports = tmp_path / "reports"

    run_inspect(
        profile_path=profile_path,
        input_dir=input_dir,
        output_dir=reports,
        run_id="run-schema",
    )

    payload = json.loads((reports / "run-schema" / "run_report.json").read_text(encoding="utf-8"))
    _report_validator().validate(payload)
    assert payload["context"]["effective_config_sha256"]
    assert payload["context"]["profile_ref"]["profile_id"] == "inspect_test"

    # S1-4.2B: the snapshot in the report is the hash preimage, so a reader with
    # nothing but the report can recompute the digest. This profile carries only
    # integer and string criteria, so a plain compact json.dumps is already the
    # canonical form here; the exact JCS vector lives in
    # tests/contract/test_effective_config_snapshot.py.
    snapshot = payload["context"]["effective_config_snapshot"]
    assert set(snapshot) == {"profile_schema_version", "checks", "registry_digest"}
    for check in snapshot["checks"]:
        assert set(check) == {"rule_id", "params", "criteria", "severity"}
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == payload["context"][
        "effective_config_sha256"
    ]


def test_inspect_does_not_depend_on_a_legacy_rule_document(isolated_run):
    # S1-3.3 deleted the JSON entry point, so there is no reader left to fall
    # back to: the guard is structural instead of monkeypatched.
    import media_quality_lab.cli as cli_module
    from media_quality_lab import paths

    assert not hasattr(cli_module, "load_quality_rules")
    assert not hasattr(paths, "DEFAULT_QUALITY_RULES")

    input_dir, profile_path = isolated_run(profile_text=PROFILE_HEADER + CLEAN_CHECKS)
    exit_code = cli(
        [
            "inspect",
            "--profile",
            str(profile_path),
            "--input",
            str(input_dir),
            "--output",
            str(input_dir.parent / "reports"),
            "--run-id",
            "run-legacy-guard",
        ]
    )

    assert exit_code == EXIT_OK
    written = (input_dir.parent / "reports" / "run-legacy-guard" / "run_report.json").read_text(
        encoding="utf-8"
    )
    assert json.loads(written)["context"]["run_id"] == "run-legacy-guard"


SILENCE_CAPABILITIES = RuntimeCapabilities(
    analysis_available=True, ffmpeg_filters=frozenset({"silencedetect"})
)


def test_silence_coverage_bool_and_summary_line_do_not_move_the_verdict(
    isolated_run, tmp_path, capsys
):
    """G18's wrong PASS is unchanged; what changes is that the run now says so.

    A 2.0 s digitally silent asset yields one interval, classified ``leading``, in
    front of a trailing-only limit. The verdict must stay ``pass`` - deciding
    otherwise is a business call this change does not make - but both the details
    boolean and the summary line must report that the silence *was* measured, so
    the reader can no longer mistake "measured and fine" for "not measured".
    """

    from media_quality_lab.commands.inspect import run_inspect

    input_dir, profile_path = isolated_run(
        profile_text=PROFILE_HEADER + TRAILING_ONLY_SILENCE,
        audio=_silence_analysis(
            events=[
                {
                    "position": "leading",
                    "start_seconds": 0.0,
                    "end_seconds": 1.996916,
                    "duration_seconds": 1.996916,
                }
            ]
        ),
        capabilities=SILENCE_CAPABILITIES,
    )
    reports = tmp_path / "reports"

    exit_code = run_inspect(
        profile_path=profile_path,
        input_dir=input_dir,
        output_dir=reports,
        run_id="run-silence-whole",
    )

    assert exit_code == EXIT_OK
    report = json.loads(
        (reports / "run-silence-whole" / "run_report.json").read_text(encoding="utf-8")
    )
    check = report["assets"][0]["checks"][0]
    assert check["rule_id"] == "audio.silence"
    assert check["evaluation_status"] == "pass"
    count = next(
        measurement
        for measurement in check["measurements"]
        if measurement["metric_name"] == "event_count"
    )
    assert count["details"] == {
        "measured_intervals": 1,
        "unclosed_events": 0,
        "position_known": True,
        "all_silence_intervals_measured": True,
    }
    # The extra detail key is additive: a 1.0 report with it still validates.
    _report_validator().validate(report)

    printed = capsys.readouterr().out
    assert "verdict: pass" in printed
    assert "silence_coverage: checks 1 measured_intervals 1 unclosed_events 0" in printed


def test_unmeasured_silence_is_visible_without_becoming_a_finding(isolated_run, tmp_path, capsys):
    """An open silence event must show up as unmeasured, not as a breach.

    The check has no measured duration for the open event, so it cannot be judged
    against a limit and must not produce a finding. The details boolean is the
    only place that says the coverage is incomplete - and it is still not a
    criterion, so the verdict does not move.
    """

    from media_quality_lab.commands.inspect import run_inspect

    input_dir, profile_path = isolated_run(
        profile_text=PROFILE_HEADER + TRAILING_ONLY_SILENCE,
        audio=_silence_analysis(
            events=[
                {
                    "position": "internal",
                    "start_seconds": 1.0,
                    "end_seconds": 1.5,
                    "duration_seconds": 0.5,
                },
                {
                    "position": None,
                    "start_seconds": 5.0,
                    "end_seconds": None,
                    "duration_seconds": None,
                },
            ]
        ),
        capabilities=SILENCE_CAPABILITIES,
    )
    reports = tmp_path / "reports"

    exit_code = run_inspect(
        profile_path=profile_path,
        input_dir=input_dir,
        output_dir=reports,
        run_id="run-silence-open",
    )

    assert exit_code == EXIT_OK
    report = json.loads(
        (reports / "run-silence-open" / "run_report.json").read_text(encoding="utf-8")
    )
    check = report["assets"][0]["checks"][0]
    assert check["findings"] == []
    count = next(
        measurement
        for measurement in check["measurements"]
        if measurement["metric_name"] == "event_count"
    )
    assert count["value"] == 2
    assert count["details"]["measured_intervals"] == 1
    assert count["details"]["unclosed_events"] == 1
    assert count["details"]["all_silence_intervals_measured"] is False

    printed = capsys.readouterr().out
    assert "silence_coverage: checks 1 measured_intervals 1 unclosed_events 1" in printed


def test_a_profile_without_the_silence_rule_prints_no_coverage_line(isolated_run, tmp_path, capsys):
    """``0 / 0`` would read as "measured and complete". It must be absent instead."""

    from media_quality_lab.commands.inspect import run_inspect

    input_dir, profile_path = isolated_run(profile_text=PROFILE_HEADER + CLEAN_CHECKS)

    run_inspect(
        profile_path=profile_path,
        input_dir=input_dir,
        output_dir=tmp_path / "reports",
        run_id="run-no-silence",
    )

    printed = capsys.readouterr().out
    assert "silence_coverage" not in printed
