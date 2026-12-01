"""The registry must be the only door from a profile's rule name to behaviour."""

from __future__ import annotations

import pytest

from media_quality_lab.models.enums import CHECK_CATEGORIES, Severity
from media_quality_lab.rules import (
    DEFAULT_REGISTRY,
    OVERRIDABLE_SEVERITIES,
    PLANNED_RULES,
    RuleDescriptor,
    RuleError,
    RuleRegistry,
    UnknownRuleError,
)


def test_registry_covers_the_rules_this_build_can_measure() -> None:
    expected = {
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
    }
    assert set(DEFAULT_REGISTRY.ids) == expected


def test_every_descriptor_is_namespaced_and_categorised() -> None:
    for descriptor in DEFAULT_REGISTRY:
        assert "." in descriptor.rule_id
        assert descriptor.category in CHECK_CATEGORIES
        assert isinstance(descriptor.default_severity, Severity)
        assert descriptor.summary


def test_lookup_of_an_unknown_rule_says_so() -> None:
    with pytest.raises(UnknownRuleError, match="unknown rule_id"):
        DEFAULT_REGISTRY.get("video.does_not_exist")


def test_lookup_of_a_planned_rule_explains_that_it_is_not_implemented() -> None:
    with pytest.raises(UnknownRuleError, match="planned but not implemented"):
        DEFAULT_REGISTRY.get("audio.integrated_loudness")


def test_planned_rules_never_shadow_implemented_ones() -> None:
    overlap = set(PLANNED_RULES) & set(DEFAULT_REGISTRY.ids)
    assert overlap == set()


def test_planned_rule_names_are_namespaced_too() -> None:
    for rule_id in PLANNED_RULES:
        assert "." in rule_id
        assert rule_id.split(".", 1)[0] in CHECK_CATEGORIES


def test_by_category_selects_only_that_category() -> None:
    audio = DEFAULT_REGISTRY.by_category("audio")
    assert audio == ()
    video = DEFAULT_REGISTRY.by_category("video")
    assert video and all(item.category == "video" for item in video)


def test_duplicate_rule_ids_are_rejected_at_construction() -> None:
    descriptor = RuleDescriptor(
        rule_id="video.duration",
        category="video",
        summary="duplicate on purpose",
    )
    with pytest.raises(RuleError, match="duplicate rule_id"):
        RuleRegistry([descriptor, descriptor])


def test_empty_registry_is_rejected() -> None:
    with pytest.raises(RuleError, match="at least one rule"):
        RuleRegistry([])


def test_unnamespaced_rule_id_is_rejected() -> None:
    with pytest.raises(RuleError, match="namespaced"):
        RuleDescriptor(rule_id="duration", category="video", summary="no namespace")


def test_unknown_category_is_rejected() -> None:
    with pytest.raises(RuleError, match="unknown category"):
        RuleDescriptor(rule_id="visual.resolution", category="visual", summary="bad category")


def test_descriptor_default_severity_must_be_a_severity_member() -> None:
    with pytest.raises(RuleError, match="default_severity"):
        RuleDescriptor(
            rule_id="video.duration",
            category="video",
            summary="severity as a bare string",
            default_severity="error",  # type: ignore[arg-type]
        )


def test_schema_fragments_cannot_be_mutated_through_the_descriptor() -> None:
    descriptor = DEFAULT_REGISTRY.get("video.resolution")
    with pytest.raises(TypeError):
        descriptor.criteria_schema["min_long_edge"] = {}  # type: ignore[index]


def test_override_may_raise_but_not_downgrade_to_info() -> None:
    assert Severity.WARNING in OVERRIDABLE_SEVERITIES
    assert Severity.ERROR in OVERRIDABLE_SEVERITIES
    assert Severity.INFO not in OVERRIDABLE_SEVERITIES
