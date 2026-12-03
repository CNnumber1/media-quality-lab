"""Cross-field guardrails must come from the rule's own schema, not a rule list.

The loader used to keep a hardcoded set of "event rules" whose tolerances it
cross-checked. A new event rule therefore arrived silently ungarded, and a rule
that happens to share one of the field names could be checked against a bound it
never declared. Both are decided by the descriptor now, so the tests below use a
made-up rule rather than the shipped ones.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from media_quality_lab.rules import (
    DEFAULT_REGISTRY,
    ProfileError,
    RuleDescriptor,
    RuleRegistry,
    load_profile,
    resolve_checks,
)

HEADER = """\
profile_schema_version: "1"
profile_id: probe
profile_version: "1.0.0"
"""


def write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "profile.yaml"
    path.write_text(HEADER + body, encoding="utf-8")
    return path


def synthetic_event_rule() -> RuleDescriptor:
    """A rule that is *not* in the shipped registry, shaped like an event rule."""
    return RuleDescriptor(
        rule_id="video.synthetic_event",
        category="video",
        summary="Test-only event rule.",
        params_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {"min_candidate_duration_seconds": {"type": "number", "minimum": 0}},
        },
        default_params={"min_candidate_duration_seconds": 1.0},
        criteria_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "max_single_interval_seconds": {"type": "number", "minimum": 0},
                "max_total_seconds": {"type": "number", "minimum": 0},
            },
        },
        produces_metrics=("event_count",),
        runtime_prerequisites=("probe_result", "video_stream"),
    )


def registry_including(descriptor: RuleDescriptor) -> RuleRegistry:
    return RuleRegistry([*DEFAULT_REGISTRY, descriptor])


def document(rule_id: str, params: dict, criteria: dict) -> dict:
    return {
        "profile_schema_version": "1",
        "profile_id": "probe",
        "profile_version": "1.0.0",
        "checks": [{"rule_id": rule_id, "params": params, "criteria": criteria}],
    }


def test_a_new_event_rule_is_guarded_without_being_listed() -> None:
    registry = registry_including(synthetic_event_rule())
    with pytest.raises(ProfileError, match="longer than the total allowance"):
        resolve_checks(
            document(
                "video.synthetic_event",
                {"min_candidate_duration_seconds": 1.0},
                {"max_single_interval_seconds": 5.0, "max_total_seconds": 2.0},
            ),
            registry=registry,
        )


def test_a_new_event_rule_cannot_be_configured_to_never_fail() -> None:
    registry = registry_including(synthetic_event_rule())
    with pytest.raises(ProfileError, match="can never fail"):
        resolve_checks(
            document(
                "video.synthetic_event",
                {"min_candidate_duration_seconds": 3.0},
                {"max_single_interval_seconds": 1.0},
            ),
            registry=registry,
        )


def test_blur_is_not_held_to_event_bounds_it_never_declared() -> None:
    """``video.blur`` emits a mean, not intervals; the old list never covered it."""
    resolved = resolve_checks(
        document("video.blur", {}, {"min_score_mean": 40.0}), registry=DEFAULT_REGISTRY
    )
    assert len(resolved) == 1
    assert resolved[0].criteria == {"min_score_mean": 40.0}


def test_shipped_event_rules_still_declare_both_bounds() -> None:
    """The derivation decides *how far* to check, not whether to check at all."""
    for rule_id in ("video.black_screen", "video.freeze"):
        properties = DEFAULT_REGISTRY.get(rule_id).criteria_schema["properties"]
        assert "max_single_interval_seconds" in properties
        assert "max_total_seconds" in properties


def test_default_profile_still_passes_with_empty_criteria(tmp_path: Path) -> None:
    profile = load_profile(
        write(
            tmp_path,
            "checks:\n"
            "  - rule_id: video.black_screen\n"
            "    criteria: {}\n"
            "  - rule_id: video.freeze\n"
            "    criteria: {}\n",
        )
    )
    assert [check.criteria for check in profile.checks] == [{}, {}]
