"""The loader has to fail at the right stage and point at the right line."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from media_quality_lab.models.enums import Severity
from media_quality_lab.rules import (
    ProfileError,
    RuleDescriptor,
    RuleRegistry,
    load_profile,
    parse_profile_document,
    resolve_checks,
    validate_profile_document,
)

PROFILE_DIR = Path(__file__).resolve().parent / "fixtures" / "profiles"
YAML_PROFILE = PROFILE_DIR / "profile_ugc_short_video.yaml"
JSON_PROFILE = PROFILE_DIR / "profile_ugc_short_video.json"

BASE_YAML = """\
profile_schema_version: "1"
profile_id: probe
profile_version: "1.0.0"
checks:
  - rule_id: video.duration
    criteria:
      min_seconds: 1
"""


def write(tmp_path: Path, text: str, name: str = "profile.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_yaml_profile_loads_into_resolved_checks() -> None:
    profile = load_profile(YAML_PROFILE)
    assert profile.profile_id == "ugc_short_video"
    assert profile.profile_version == "1.0.0"
    assert profile.profile_schema_version == "1"
    assert len(profile.checks) == 11
    assert [check.rule_id for check in profile.checks][:3] == [
        "file.allowed_extension",
        "file.video_stream_required",
        "file.audio_stream_required",
    ]


def test_the_json_twin_resolves_to_the_same_checks() -> None:
    yaml_profile = load_profile(YAML_PROFILE)
    json_profile = load_profile(JSON_PROFILE)
    assert json_profile.to_dict() == yaml_profile.to_dict()


def test_category_comes_from_the_registry_not_the_profile() -> None:
    profile = load_profile(YAML_PROFILE)
    assert profile.check("video.black_screen").category == "video"
    assert profile.check("file.allowed_extension").category == "file"


def test_severity_defaults_come_from_the_registry() -> None:
    profile = load_profile(YAML_PROFILE)
    assert profile.check("file.allowed_extension").severity is Severity.ERROR
    # Declared as a recommendation in the registry, not as a defect.
    assert profile.check("video.codec").severity is Severity.WARNING


def test_registry_defaults_are_merged_but_declared_params_are_kept() -> None:
    """The effective set is complete; the authored set stays visible beside it."""
    profile = load_profile(YAML_PROFILE)
    # No params_schema, so nothing to merge: an empty mapping is the whole truth.
    assert profile.check("video.resolution").params == {}
    assert profile.check("video.resolution").declared_params == {}

    blur = profile.check("video.blur")
    assert blur.params == {"sample_interval_seconds": 1.0}
    assert blur.declared_params == {"sample_interval_seconds": 1.0}
    assert blur.defaulted_keys == ()

    # Declared on purpose here vs supplied by the registry: same effective params,
    # different provenance.
    freeze = profile.check("video.freeze")
    assert freeze.params == {
        "freeze_noise_threshold": 0.001,
        "min_candidate_duration_seconds": 1.0,
    }
    assert freeze.declared_params == {
        "freeze_noise_threshold": 0.001,
        "min_candidate_duration_seconds": 1.0,
    }


def test_profile_lookup_of_a_rule_it_does_not_run() -> None:
    profile = load_profile(YAML_PROFILE)
    with pytest.raises(KeyError, match="does not run rule"):
        profile.check("audio.integrated_loudness")


def test_unknown_rule_is_reported_at_its_checks_index(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        BASE_YAML + "  - rule_id: video.does_not_exist\n    criteria: {}\n",
    )
    with pytest.raises(ProfileError) as excinfo:
        load_profile(path)
    assert "checks[1]" in str(excinfo.value)
    assert "unknown rule_id" in str(excinfo.value)
    assert str(path) in str(excinfo.value)


def test_audio_rule_is_loadable_now_that_s15_landed(tmp_path: Path) -> None:
    """A rule the registry implements must load even with empty criteria.

    Empty criteria is the measurement-only shape the dataset calibration starts
    from: the number is produced, nothing is judged yet.
    """
    path = write(tmp_path, BASE_YAML + "  - rule_id: audio.true_peak\n    criteria: {}\n")
    profile = load_profile(path)
    assert "audio.true_peak" in profile.rule_ids


def test_listing_one_rule_twice_is_rejected(tmp_path: Path) -> None:
    path = write(tmp_path, BASE_YAML + "  - rule_id: video.duration\n    criteria: {}\n")
    with pytest.raises(ProfileError) as excinfo:
        load_profile(path)
    message = str(excinfo.value)
    assert "listed twice" in message
    assert "checks[0]" in message and "checks[1]" in message


def test_unknown_criteria_key_is_rejected(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        'profile_schema_version: "1"\n'
        "profile_id: probe\n"
        'profile_version: "1.0.0"\n'
        "checks:\n"
        "  - rule_id: video.duration\n"
        "    criteria:\n"
        "      min_seconds: 1\n"
        "      max_lenght_seconds: 10\n",
    )
    with pytest.raises(ProfileError) as excinfo:
        load_profile(path)
    assert "checks[0].criteria" in str(excinfo.value)


def test_missing_required_criterion_is_rejected(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        'profile_schema_version: "1"\n'
        "profile_id: probe\n"
        'profile_version: "1.0.0"\n'
        "checks:\n"
        "  - rule_id: video.bitrate\n"
        "    criteria:\n"
        "      max_bps: 10\n",
    )
    with pytest.raises(ProfileError, match="checks\\[0\\].criteria"):
        load_profile(path)


def test_wrong_criterion_type_is_rejected(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        'profile_schema_version: "1"\n'
        "profile_id: probe\n"
        'profile_version: "1.0.0"\n'
        "checks:\n"
        "  - rule_id: video.resolution\n"
        "    criteria:\n"
        '      min_long_edge: "1280"\n'
        "      min_short_edge: 720\n",
    )
    with pytest.raises(ProfileError) as excinfo:
        load_profile(path)
    assert "checks[0].criteria.min_long_edge" in str(excinfo.value)


def test_unknown_param_key_is_rejected(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        'profile_schema_version: "1"\n'
        "profile_id: probe\n"
        'profile_version: "1.0.0"\n'
        "checks:\n"
        "  - rule_id: video.blur\n"
        "    params:\n"
        "      smaple_interval_seconds: 1.0\n"
        "    criteria: {}\n",
    )
    with pytest.raises(ProfileError) as excinfo:
        load_profile(path)
    assert "checks[0].params" in str(excinfo.value)


def test_duplicate_yaml_key_is_rejected_with_a_line_number(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        'profile_schema_version: "1"\n'
        "profile_id: probe\n"
        "profile_id: probe_two\n"
        'profile_version: "1.0.0"\n'
        "checks: []\n",
    )
    with pytest.raises(ProfileError) as excinfo:
        load_profile(path)
    message = str(excinfo.value)
    assert "duplicate key" in message
    assert "line 3" in message


def test_empty_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match="profile is empty"):
        load_profile(write(tmp_path, "# nothing but a comment\n"))


def test_missing_file_is_reported_as_such(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match="cannot read profile"):
        load_profile(tmp_path / "absent.yaml")


def test_top_level_must_be_a_mapping(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match="must be a mapping"):
        load_profile(write(tmp_path, "- one\n- two\n"))


def test_schema_stage_rejects_a_numeric_schema_version(tmp_path: Path) -> None:
    """``profile_schema_version: 1`` parses to an int; the const is the string "1"."""
    path = write(
        tmp_path,
        "profile_schema_version: 1\n"
        "profile_id: probe\n"
        'profile_version: "1.0.0"\n'
        "checks:\n"
        "  - rule_id: video.duration\n"
        "    criteria:\n"
        "      min_seconds: 1\n",
    )
    with pytest.raises(ProfileError) as excinfo:
        load_profile(path)
    assert "profile_schema_version" in str(excinfo.value)


def test_the_three_stages_can_be_driven_separately() -> None:
    document = parse_profile_document(BASE_YAML, source="inline.yaml")
    validate_profile_document(document, source="inline.yaml")
    checks = resolve_checks(document, source="inline.yaml")
    assert len(checks) == 1
    assert checks[0].severity is Severity.ERROR


def test_json_and_yaml_agree_on_the_document(tmp_path: Path) -> None:
    yaml_document = parse_profile_document(BASE_YAML, source="p.yaml")
    json_document = parse_profile_document(json.dumps(yaml_document), source="p.json")
    assert yaml_document == json_document


def test_a_profile_may_run_one_rule_without_its_runtime_capabilities() -> None:
    """A single event rule alone is a legitimate debug profile, not a defect."""
    document = parse_profile_document(
        "profile_schema_version: '1'\n"
        "profile_id: probe\n"
        'profile_version: "1.0.0"\n'
        "checks:\n"
        "  - rule_id: video.black_screen\n"
        "    criteria:\n"
        "      max_total_seconds: 5\n",
        source="inline.yaml",
    )
    checks = resolve_checks(document, source="inline.yaml")
    assert [check.rule_id for check in checks] == ["video.black_screen"]
    assert checks[0].descriptor.runtime_prerequisites


def test_a_missing_check_dependency_is_a_semantic_error() -> None:
    """Result dependencies are profile defects, unlike runtime capabilities."""
    registry = RuleRegistry(
        (
            RuleDescriptor(
                rule_id="video.duration",
                category="video",
                summary="the consumed measurement",
            ),
            RuleDescriptor(
                rule_id="video.summary",
                category="video",
                summary="aggregates another rule's result",
                check_dependencies=("video.duration",),
            ),
        )
    )
    document = parse_profile_document(
        "profile_schema_version: '1'\n"
        "profile_id: probe\n"
        'profile_version: "1.0.0"\n'
        "checks:\n"
        "  - rule_id: video.summary\n",
        source="inline.yaml",
    )
    with pytest.raises(ProfileError) as excinfo:
        resolve_checks(document, source="inline.yaml", registry=registry)
    assert "video.duration" in str(excinfo.value)
    assert "does not run" in str(excinfo.value)


def test_supplying_the_check_dependency_satisfies_the_profile() -> None:
    registry = RuleRegistry(
        (
            RuleDescriptor(rule_id="video.duration", category="video", summary="consumed"),
            RuleDescriptor(
                rule_id="video.summary",
                category="video",
                summary="aggregates another rule's result",
                check_dependencies=("video.duration",),
            ),
        )
    )
    document = parse_profile_document(
        "profile_schema_version: '1'\n"
        "profile_id: probe\n"
        'profile_version: "1.0.0"\n'
        "checks:\n"
        "  - rule_id: video.duration\n"
        "  - rule_id: video.summary\n",
        source="inline.yaml",
    )
    checks = resolve_checks(document, source="inline.yaml", registry=registry)
    assert [check.rule_id for check in checks] == ["video.duration", "video.summary"]


def test_event_floor_above_the_single_interval_cap_is_rejected(tmp_path: Path) -> None:
    """G17: a floor above the cap makes every reportable event pass by construction.

    Short events are dropped before counting, so an event long enough to survive
    the floor is already short enough to satisfy the cap: the check cannot fail
    no matter what the asset contains. The profile is rejected instead of
    shipping a rule that can only ever say pass.
    """
    path = write(
        tmp_path,
        BASE_YAML
        + "  - rule_id: video.black_screen\n"
        + "    params:\n"
        + "      min_candidate_duration_seconds: 2.0\n"
        + "    criteria:\n"
        + "      max_single_interval_seconds: 1.0\n",
    )
    with pytest.raises(ProfileError, match="max_single_interval_seconds"):
        load_profile(path)


def test_registry_floor_is_compared_after_defaults_are_merged(tmp_path: Path) -> None:
    """The clash is caught even when the profile never writes the floor down.

    The floor has a registry default (2.0 s), so a profile that only sets the cap
    would otherwise pass the loader and silently disable the rule.
    """
    path = write(
        tmp_path,
        BASE_YAML
        + "  - rule_id: video.black_screen\n"
        + "    criteria:\n"
        + "      max_single_interval_seconds: 1.0\n",
    )
    with pytest.raises(ProfileError, match="max_single_interval_seconds"):
        load_profile(path)
