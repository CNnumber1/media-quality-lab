"""Anomaly intervals that run to EOF are measured, judged and counted (N2-3 / G19).

``blackdetect`` and ``freezedetect`` only print an end time when the event
closes, so an anomaly running to the last frame used to reach the rule layer as
"count 1, duration 0". Every ``max_total_seconds`` rule therefore passed an asset
that was black (or frozen) for its entire length: the count said one event
happened, the duration said nothing happened.

The fix closes such an interval at the media duration in the analyzer and records
how it was closed (``end_source = media_eof``), so the duration is a real
measurement rather than an invented one. What this module proves is the part that
only a real process can prove:

* with a temporary ``max_total_seconds: 1.0`` criteria, a 1.5 s black run to EOF
  produces a finding, a failed asset, a failed run and exit code 1;
* the same rule stays silent for anomalies shorter than the criteria, both when
  they close mid-file and when they run to EOF - so the new closure path cannot
  be "always fires";
* the report keeps its documented shape (schema-valid, summary consistent with
  the findings it summarises).

The 1.0 s criteria exists only inside the pytest temporary directory. It is a
test threshold, not a business one: ``profiles/default.yaml`` keeps empty
criteria and the same ``profile_version``, which the last test in this module
locks so a later edit cannot slip a threshold in through a test.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIR = REPO_ROOT / "schemas"

#: The temporary test threshold. Not a business decision, not shipped.
TEMPORARY_MAX_TOTAL_SECONDS = 1.0

#: The asset is 3.0 s long; the anomaly runs from ``1.5`` s to the last frame.
EOF_BLACK_SECONDS = 1.5

#: Frame-accurate construction, generous assertion: which build of FFmpeg closes
#: the interval at which timestamp is not part of this contract (see the toolchain
#: baseline), the contract is "the duration is real, not zero".
TOLERANCE = 0.12


def _encode(ffmpeg: Path, target: Path, args: list[str]) -> Path:
    command = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", *args, str(target)]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=180)
    if completed.returncode != 0:
        pytest.fail(f"FFmpeg could not synthesise {target.name}: {completed.stderr.strip()}")
    return target


def _concat_clip(
    ffmpeg: Path,
    target: Path,
    segments: list[tuple[str, float]],
    *,
    rate: int = 30,
) -> Path:
    """Synthesise one clip out of ``(kind, duration)`` segments, losslessly.

    ``kind`` is ``"picture"`` (moving test pattern) or ``"black"`` (the anomaly).
    The video track is encoded with ``-qp 0`` because a lossy encode perturbs
    ``blackdetect``/``freezedetect`` boundaries by tens of milliseconds and the
    point here is the rule layer, not encoder noise.
    """
    sources = {
        "picture": f"testsrc=size=320x240:rate={rate}",
        "black": f"color=c=black:size=320x240:rate={rate}",
    }

    inputs: list[str] = []
    for kind, _ in segments:
        inputs.extend(["-f", "lavfi", "-i", sources[kind]])

    trimmed = []
    for index, (_, duration) in enumerate(segments):
        trimmed.append(
            f"[{index}:v]trim=duration={duration},setpts=PTS-STARTPTS[v{index}]"
        )
    graph = ";".join(
        [*trimmed, "".join(f"[v{i}]" for i in range(len(segments)))
         + f"concat=n={len(segments)}:v=1:a=0[v]"]
    )

    return _encode(
        ffmpeg,
        target,
        [
            *inputs,
            "-filter_complex", graph,
            "-map", "[v]",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-qp", "0",
            "-pix_fmt", "yuv420p",
        ],
    )


@pytest.fixture(scope="module")
def eof_black_clip(
    ffmpeg_pair: tuple[Path, Path], tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """3.0 s: 1.5 s of picture, then black to the last frame.

    1.5 s is deliberately above the temporary 1.0 s criteria, so the EOF-closed
    interval has to be judged for the asset to fail.
    """
    directory = tmp_path_factory.mktemp("eof_black")
    return _concat_clip(
        ffmpeg_pair[0],
        directory / "eof_black.mp4",
        [("picture", 1.5), ("black", 1.5)],
    )


@pytest.fixture(scope="module")
def short_eof_black_clip(
    ffmpeg_pair: tuple[Path, Path], tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Same EOF path, anomaly below the criteria: 0.4 s of black to the last frame."""
    directory = tmp_path_factory.mktemp("eof_black_short")
    return _concat_clip(
        ffmpeg_pair[0],
        directory / "eof_black_short.mp4",
        [("picture", 2.6), ("black", 0.4)],
    )


@pytest.fixture(scope="module")
def internal_black_clip(
    ffmpeg_pair: tuple[Path, Path], tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Control group on the ordinary path: 0.4 s of black, closed by the detector."""
    directory = tmp_path_factory.mktemp("internal_black")
    return _concat_clip(
        ffmpeg_pair[0],
        directory / "internal_black.mp4",
        [("picture", 1.2), ("black", 0.4), ("picture", 1.4)],
    )


def _black_screen_checks() -> str:
    """One black-screen rule whose only criterion is the temporary total duration."""
    return (
        "  - rule_id: video.black_screen\n"
        "    params:\n"
        "      min_candidate_duration_seconds: 0.1\n"
        "    criteria:\n"
        f"      max_total_seconds: {TEMPORARY_MAX_TOTAL_SECONDS}\n"
        "    severity_override: error\n"
    )


def _run(cli_runner, profile: Path, clip: Path, output: Path, run_id: str):
    return cli_runner(
        "inspect",
        "--profile", str(profile),
        "--input", str(clip.parent),
        "--output", str(output),
        "--run-id", run_id,
    )


def _black_check(report: dict) -> dict:
    checks = [
        check
        for asset in report["assets"]
        for check in asset["checks"]
        if check["rule_id"] == "video.black_screen"
    ]
    assert len(checks) == 1, f"expected exactly one black-screen check, got {checks}"
    return checks[0]


def _measurement(check: dict, metric_name: str) -> dict:
    for measurement in check["measurements"]:
        if measurement["metric_name"] == metric_name:
            return measurement
    raise AssertionError(f"{metric_name} was not measured; got {check['measurements']}")


def _report_validator():
    """The published run-report schema, resolved against the shipped documents."""
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    resources = []
    for path in sorted(SCHEMA_DIR.rglob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        resources.append(
            (payload["$id"], Resource.from_contents(payload, default_specification=DRAFT202012))
        )
    schema = json.loads((SCHEMA_DIR / "run_report.v1.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(
        schema,
        registry=Registry().with_resources(resources),
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )


def test_an_anomaly_running_to_eof_is_measured_and_fails_the_run(
    cli_runner, eof_black_clip: Path, write_profile, tmp_path: Path, report_of
) -> None:
    """The whole point of G19: 1.5 s of black to EOF is 1.5 s, not 0."""
    profile = write_profile("eof_black", _black_screen_checks())
    output = tmp_path / "reports"

    result = _run(cli_runner, profile, eof_black_clip, output, "run-eof")

    assert result.returncode == 1, result.stderr
    report = report_of(output, "run-eof")
    assert report["execution_status"] == "completed"
    assert report["quality_verdict"] == "fail"

    check = _black_check(report)
    assert check["execution_status"] == "completed"
    assert check["evaluation_status"] == "fail"

    interval = _measurement(check, "black_interval_duration_seconds")
    assert interval["value"] == pytest.approx(EOF_BLACK_SECONDS, abs=TOLERANCE)
    assert interval["scope"] == "interval"
    # The interval ends where the file ends, and says so.
    assert interval["details"]["end_source"] == "media_eof"
    assert interval["time_range"]["end_seconds"] == pytest.approx(3.0, abs=TOLERANCE)

    count = _measurement(check, "event_count")
    assert count["value"] == 1
    assert count["details"]["media_eof_events"] == 1
    assert count["details"]["unclosed_events"] == 0

    # One defect, one finding: the single interval is not double-counted.
    assert [finding["severity"] for finding in check["findings"]] == ["error"]
    assert check["findings"][0]["message_code"].startswith("BLACK_")


def test_the_failing_run_report_is_schema_valid_and_internally_consistent(
    cli_runner, eof_black_clip: Path, write_profile, tmp_path: Path, report_of
) -> None:
    """A duration that suddenly became real must not break the report contract."""
    profile = write_profile("eof_black", _black_screen_checks())
    output = tmp_path / "reports"

    result = _run(cli_runner, profile, eof_black_clip, output, "run-eof-schema")
    assert result.returncode == 1, result.stderr

    report = report_of(output, "run-eof-schema")
    _report_validator().validate(report)

    findings = [
        finding
        for asset in report["assets"]
        for check in asset["checks"]
        for finding in check["findings"]
    ]
    assert report["summary"]["asset_count"] == len(report["assets"])
    assert report["summary"]["finding_count"] == len(findings)
    assert report["summary"]["findings_by_severity"]["error"] == sum(
        1 for finding in findings if finding["severity"] == "error"
    )
    assert report["summary"]["finding_count"] >= 1


@pytest.mark.parametrize(
    ("fixture_name", "label"),
    [
        ("short_eof_black_clip", "eof-short"),
        ("internal_black_clip", "internal-short"),
    ],
)
def test_an_anomaly_below_the_criteria_does_not_fire(
    request: pytest.FixtureRequest,
    cli_runner,
    write_profile,
    tmp_path: Path,
    report_of,
    fixture_name: str,
    label: str,
) -> None:
    """The new closure path must not turn the rule into "always fires".

    Both controls are shorter than the temporary criteria: one still open at EOF
    (the path this change touches) and one closed by the detector (the path it
    does not).
    """
    clip = request.getfixturevalue(fixture_name)
    profile = write_profile("below_criteria", _black_screen_checks())
    output = tmp_path / "reports"

    result = _run(cli_runner, profile, clip, output, f"run-{label}")

    assert result.returncode == 0, result.stderr
    report = report_of(output, f"run-{label}")
    assert report["execution_status"] == "completed"
    assert report["quality_verdict"] == "pass"

    check = _black_check(report)
    assert check["execution_status"] == "completed"
    assert check["evaluation_status"] == "pass"
    assert check["findings"] == []

    interval = _measurement(check, "black_interval_duration_seconds")
    assert interval["value"] < TEMPORARY_MAX_TOTAL_SECONDS
    assert interval["value"] == pytest.approx(0.4, abs=TOLERANCE)


def test_the_shipped_profile_gained_no_threshold_from_this_work() -> None:
    """The temporary criteria stays temporary.

    N2-3 is a fix to how an event is measured, not a decision about what is
    acceptable. If ``profiles/default.yaml`` ever grows criteria for these rules,
    it has to arrive with a business decision and a version bump - not as a
    side effect of an engineering test.
    """
    import yaml

    profile = yaml.safe_load((REPO_ROOT / "profiles" / "default.yaml").read_text(encoding="utf-8"))
    # 1.2.0 is a measurement-口径 bump (G17), not a threshold: the shipped
    # ``min_candidate_duration_seconds`` now actually excludes shorter intervals
    # at the check layer, so the reported numbers moved. The criteria below are
    # still empty, which is the part that would need a business decision.
    assert profile["profile_version"] == "1.2.0"

    checks = {check["rule_id"]: check for check in profile["checks"]}
    for rule_id in ("video.black_screen", "video.freeze"):
        assert checks[rule_id]["criteria"] == {}, (
            f"{rule_id} must keep empty criteria until a threshold is agreed"
        )
