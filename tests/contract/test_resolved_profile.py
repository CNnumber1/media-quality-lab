"""Resolving a profile: registry defaults merged in, and the consequences hashed.

These tests exist because the earlier loader stopped at "the document is valid".
A profile that only carries what the author typed cannot answer "how will the
measurement actually run", and a default parameter that lives in an analyzer
signature cannot enter any hash. Everything below asserts one of those two
properties.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from media_quality_lab.models.enums import Severity
from media_quality_lab.rules import (
    DEFAULT_REGISTRY,
    ProfileError,
    RuleRegistry,
    load_profile,
    parse_profile_document,
    resolve_checks,
    resolve_profile,
)

PROFILE_DIR = Path(__file__).resolve().parent / "fixtures" / "profiles"
YAML_PROFILE = PROFILE_DIR / "profile_ugc_short_video.yaml"

HEADER = """\
profile_schema_version: "1"
profile_id: probe
profile_version: "1.0.0"
"""


def write(tmp_path: Path, body: str, name: str = "profile.yaml") -> Path:
    path = tmp_path / name
    path.write_text(HEADER + body, encoding="utf-8")
    return path


def registry_with(**overrides: dict) -> RuleRegistry:
    """``DEFAULT_REGISTRY`` with selected descriptors replaced."""
    return RuleRegistry(
        replace(descriptor, **overrides[descriptor.rule_id])
        if descriptor.rule_id in overrides
        else descriptor
        for descriptor in DEFAULT_REGISTRY
    )


# --------------------------------------------------------------------------
# Merging: the effective parameters are not the declared ones
# --------------------------------------------------------------------------


def test_registry_defaults_fill_the_effective_params(tmp_path: Path) -> None:
    profile = load_profile(
        write(
            tmp_path,
            "checks:\n"
            "  - rule_id: video.blur\n"
            "    criteria:\n"
            "      min_score_mean: 12.0\n",
        )
    )
    check = profile.check("video.blur")
    # The measurement runs with a sampling interval whether or not the author
    # wrote one down; that interval is what the hash has to cover.
    assert dict(check.params) == {"sample_interval_seconds": 1.0}
    assert dict(check.declared_params) == {}
    assert check.defaulted_keys == ("sample_interval_seconds",)


def test_declared_params_survive_next_to_the_merged_ones(tmp_path: Path) -> None:
    profile = load_profile(
        write(
            tmp_path,
            "checks:\n"
            "  - rule_id: video.black_screen\n"
            "    params:\n"
            "      min_candidate_duration_seconds: 0.5\n"
            "    criteria:\n"
            "      max_total_seconds: 2.0\n",
        )
    )
    check = profile.check("video.black_screen")
    assert dict(check.params) == {
        "black_pixel_threshold": 0.10,
        "black_picture_ratio": 0.98,
        "min_candidate_duration_seconds": 0.5,
    }
    assert dict(check.declared_params) == {"min_candidate_duration_seconds": 0.5}
    assert check.defaulted_keys == ("black_picture_ratio", "black_pixel_threshold")


def test_resolved_profile_reports_both_parameter_sets(tmp_path: Path) -> None:
    profile = load_profile(
        write(
            tmp_path,
            "checks:\n"
            "  - rule_id: video.freeze\n"
            "    criteria:\n"
            "      max_total_seconds: 2.0\n",
        )
    )
    entry = profile.to_dict()["checks"][0]
    assert entry["params"] == {
        "freeze_noise_threshold": 0.001,
        "min_candidate_duration_seconds": 2.0,
    }
    assert entry["declared_params"] == {}
    # The report hash covers the effective set only; declared_params is provenance.
    assert set(entry) == {
        "rule_id",
        "category",
        "params",
        "criteria",
        "severity",
        "declared_params",
    }


def test_measure_only_rule_keeps_empty_criteria(tmp_path: Path) -> None:
    """``criteria: {}`` means measure and do not judge, not "invent a threshold"."""
    profile = load_profile(
        write(tmp_path, "checks:\n  - rule_id: video.frame_rate\n    criteria: {}\n")
    )
    check = profile.check("video.frame_rate")
    assert dict(check.criteria) == {}
    assert dict(check.params) == {}


# --------------------------------------------------------------------------
# Hashing: what a change in code must move, and what it must not
# --------------------------------------------------------------------------


def test_writing_the_default_explicitly_moves_only_the_document_hash(
    tmp_path: Path,
) -> None:
    implicit = load_profile(
        write(
            tmp_path,
            "checks:\n"
            "  - rule_id: video.blur\n"
            "    criteria:\n"
            "      min_score_mean: 12.0\n",
            name="implicit.yaml",
        )
    )
    explicit = load_profile(
        write(
            tmp_path,
            "checks:\n"
            "  - rule_id: video.blur\n"
            "    params:\n"
            "      sample_interval_seconds: 1.0\n"
            "    criteria:\n"
            "      min_score_mean: 12.0\n",
            name="explicit.yaml",
        )
    )
    # Same measurement, same verdicts: the effective config is identical.
    assert implicit.effective_config_sha256 == explicit.effective_config_sha256
    # Different authored documents, so the prose-level identity differs too.
    assert implicit.profile_sha256 != explicit.profile_sha256


def test_changing_a_reviewed_default_moves_the_effective_hash(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        "checks:\n"
        "  - rule_id: video.blur\n"
        "    criteria:\n"
        "      min_score_mean: 12.0\n",
    )
    document = parse_profile_document(path.read_text(encoding="utf-8"), source=str(path))

    current = resolve_profile(document, source=str(path))
    faster = resolve_profile(
        document,
        source=str(path),
        registry=registry_with(**{"video.blur": {"default_params": {"sample_interval_seconds": 2.0}}}),
    )

    assert faster.profile_sha256 == current.profile_sha256
    assert faster.effective_config_sha256 != current.effective_config_sha256
    assert faster.check("video.blur").params["sample_interval_seconds"] == 2.0


def test_registry_digest_is_part_of_the_effective_identity(tmp_path: Path) -> None:
    """Two registries that resolve identically still hash differently if they differ."""
    path = write(
        tmp_path,
        "checks:\n"
        "  - rule_id: video.blur\n"
        "    criteria:\n"
        "      min_score_mean: 12.0\n",
    )
    document = parse_profile_document(path.read_text(encoding="utf-8"), source=str(path))

    current = resolve_profile(document, source=str(path))
    reworded = resolve_profile(
        document,
        source=str(path),
        registry=registry_with(**{"video.blur": {"summary": "Reworded, same behaviour."}}),
    )

    assert dict(current.check("video.blur").params) == dict(reworded.check("video.blur").params)
    assert current.registry_digest != reworded.registry_digest
    assert current.effective_config_sha256 != reworded.effective_config_sha256


def test_the_fixture_profile_records_the_registry_it_was_resolved_with() -> None:
    profile = load_profile(YAML_PROFILE)
    assert profile.registry_digest == DEFAULT_REGISTRY.digest
    assert len(profile.registry_digest) == 64
    assert profile.source_path == str(YAML_PROFILE)


# --------------------------------------------------------------------------
# Semantics: values that pass the schema and still mean nothing
# --------------------------------------------------------------------------


def test_non_finite_parameter_is_rejected(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        "checks:\n"
        "  - rule_id: video.blur\n"
        "    params:\n"
        "      sample_interval_seconds: .inf\n"
        "    criteria:\n"
        "      min_score_mean: 12.0\n",
    )
    with pytest.raises(ProfileError, match="finite"):
        load_profile(path)


def test_local_path_in_notes_is_rejected(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        "checks:\n  - rule_id: video.frame_rate\n    criteria:\n      min_fps: 24\n"
        "notes:\n"
        '  sample: "D:\\\\media\\\\clip.mp4"\n',
    )
    with pytest.raises(ProfileError, match="local filesystem path"):
        load_profile(path)


def test_floor_above_its_own_ceiling_is_rejected(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        "checks:\n"
        "  - rule_id: video.frame_rate\n"
        "    criteria:\n"
        "      min_fps: 60\n"
        "      max_fps: 24\n",
    )
    with pytest.raises(ProfileError, match="no measurement can satisfy both"):
        load_profile(path)


def test_single_event_longer_than_the_total_allowance_is_rejected(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        "checks:\n"
        "  - rule_id: video.black_screen\n"
        "    params:\n"
        "      min_candidate_duration_seconds: 0.5\n"
        "    criteria:\n"
        "      max_single_interval_seconds: 5.0\n"
        "      max_total_seconds: 2.0\n",
    )
    with pytest.raises(ProfileError, match="longer than the total allowance"):
        load_profile(path)


def test_long_edge_below_short_edge_is_rejected(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        "checks:\n"
        "  - rule_id: video.resolution\n"
        "    criteria:\n"
        "      min_long_edge: 640\n"
        "      min_short_edge: 720\n",
    )
    with pytest.raises(ProfileError, match="cannot be shorter than the short edge"):
        load_profile(path)


def test_detection_threshold_above_the_tolerance_is_rejected(tmp_path: Path) -> None:
    """Otherwise every detected event already passes: configured, hashed, useless."""
    path = write(
        tmp_path,
        "checks:\n"
        "  - rule_id: video.freeze\n"
        "    params:\n"
        "      min_candidate_duration_seconds: 3.0\n"
        "    criteria:\n"
        "      max_single_interval_seconds: 1.0\n",
    )
    with pytest.raises(ProfileError, match="can never fail"):
        load_profile(path)


def test_severity_override_is_limited_to_reportable_levels() -> None:
    """Stage 3 alone must refuse it: the schema guard is not the only one."""
    document = {
        "profile_schema_version": "1",
        "profile_id": "probe",
        "profile_version": "1.0.0",
        "checks": [
            {
                "rule_id": "video.bitrate",
                "criteria": {"min_bps": 1},
                "severity_override": "info",
            }
        ],
    }
    with pytest.raises(ProfileError, match="severity_override may only be one of"):
        resolve_checks(document)


def test_severity_override_replaces_the_registry_default(tmp_path: Path) -> None:
    profile = load_profile(
        write(
            tmp_path,
            "checks:\n"
            "  - rule_id: video.bitrate\n"
            "    criteria:\n"
            "      min_bps: 1000000\n"
            "    severity_override: error\n",
        )
    )
    assert DEFAULT_REGISTRY.get("video.bitrate").default_severity is Severity.WARNING
    assert profile.check("video.bitrate").severity is Severity.ERROR


# --------------------------------------------------------------------------
# Immutability: a resolved check cannot be edited behind the hash's back
# --------------------------------------------------------------------------


def test_resolved_check_refuses_post_hoc_parameter_edits() -> None:
    profile = load_profile(YAML_PROFILE)
    check = profile.check("video.blur")
    with pytest.raises(TypeError):
        check.params["sample_interval_seconds"] = 2.0  # type: ignore[index]
    with pytest.raises(TypeError):
        check.criteria["min_score_mean"] = 0.0  # type: ignore[index]
    with pytest.raises(TypeError):
        check.declared_params["sample_interval_seconds"] = 2.0  # type: ignore[index]
