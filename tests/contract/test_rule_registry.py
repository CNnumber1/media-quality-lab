"""The registry must be the only door from a profile's rule name to behaviour."""

from __future__ import annotations

import pytest

from media_quality_lab.models.enums import CHECK_CATEGORIES, Severity
from media_quality_lab.rules import (
    DEFAULT_REGISTRY,
    FFMPEG_FILTER_PREFIX,
    OVERRIDABLE_SEVERITIES,
    PLANNED_RULES,
    RUNTIME_CAPABILITIES,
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
        "audio.integrated_loudness",
        "audio.loudness_range",
        "audio.sample_peak",
        "audio.true_peak",
        "audio.clipping",
        "audio.silence",
        "av_timing.stream_duration_consistency",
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


def test_lookup_of_a_planned_rule_explains_that_it_is_not_implemented(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The planned list is empty since S1-5, so the hint has to be provoked.

    The behaviour still matters: it is what a future scope extension gets when it
    names a rule before the build can execute it, and it must never look like a
    typo in the profile.
    """
    from media_quality_lab.rules import registry as registry_module

    monkeypatch.setattr(
        registry_module,
        "PLANNED_RULES",
        {
            "audio.does_not_exist_yet": registry_module.PlannedRule(
                "audio.does_not_exist_yet", "audio", "not yet"
            )
        },
    )
    with pytest.raises(UnknownRuleError, match="planned but not implemented"):
        DEFAULT_REGISTRY.get("audio.does_not_exist_yet")


def test_planned_rules_never_shadow_implemented_ones() -> None:
    overlap = set(PLANNED_RULES) & set(DEFAULT_REGISTRY.ids)
    assert overlap == set()


def test_planned_rule_names_are_namespaced_too() -> None:
    for rule_id in PLANNED_RULES:
        assert "." in rule_id
        assert rule_id.split(".", 1)[0] in CHECK_CATEGORIES


def test_by_category_selects_only_that_category() -> None:
    audio = DEFAULT_REGISTRY.by_category("audio")
    assert audio and all(item.category == "audio" for item in audio)
    video = DEFAULT_REGISTRY.by_category("video")
    assert video and all(item.category == "video" for item in video)
    assert DEFAULT_REGISTRY.by_category("encoding") == ()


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


def test_runtime_prerequisites_are_capabilities_not_profile_rules() -> None:
    """A runtime capability must never be expressed as another rule's rule_id."""
    for descriptor in DEFAULT_REGISTRY:
        for token in descriptor.runtime_prerequisites:
            assert not token.startswith("file."), (
                f"{descriptor.rule_id} would make a profile carry a rule just to satisfy a "
                "runtime capability"
            )
            assert token in RUNTIME_CAPABILITIES or token.startswith(FFMPEG_FILTER_PREFIX)


def test_unknown_runtime_capability_is_rejected() -> None:
    with pytest.raises(RuleError, match="unknown runtime capability"):
        RuleDescriptor(
            rule_id="video.duration",
            category="video",
            summary="typo in a capability token",
            runtime_prerequisites=("video_streams",),
        )


def test_empty_ffmpeg_filter_capability_is_rejected() -> None:
    with pytest.raises(RuleError, match="empty ffmpeg filter"):
        RuleDescriptor(
            rule_id="video.duration",
            category="video",
            summary="filter name missing",
            runtime_prerequisites=(FFMPEG_FILTER_PREFIX,),
        )


def test_check_dependency_must_look_like_a_rule_id() -> None:
    with pytest.raises(RuleError, match="check_dependencies must name rule_ids"):
        RuleDescriptor(
            rule_id="video.duration",
            category="video",
            summary="dependency without a namespace",
            check_dependencies=("duration",),
        )


def test_a_rule_cannot_depend_on_itself() -> None:
    with pytest.raises(RuleError, match="cannot depend on itself"):
        RuleDescriptor(
            rule_id="video.duration",
            category="video",
            summary="self dependency",
            check_dependencies=("video.duration",),
        )


def test_unknown_measurement_caveat_is_rejected() -> None:
    """The caveat vocabulary is closed; a typo must not become a silent new claim."""
    with pytest.raises(RuleError, match="unknown measurement caveat"):
        RuleDescriptor(
            rule_id="audio.clipping",
            category="audio",
            summary="caveat nobody defined",
            measurement_caveats=("lossless",),
        )


def test_empty_measurement_caveat_is_rejected() -> None:
    with pytest.raises(RuleError, match="non-empty tokens"):
        RuleDescriptor(
            rule_id="audio.clipping",
            category="audio",
            summary="blank caveat",
            measurement_caveats=("",),
        )


def test_repeated_measurement_caveat_is_rejected() -> None:
    with pytest.raises(RuleError, match="repeats measurement caveat"):
        RuleDescriptor(
            rule_id="audio.clipping",
            category="audio",
            summary="duplicated caveat",
            measurement_caveats=("pcm_source", "pcm_source"),
        )


def test_clipping_declares_its_pcm_assumption() -> None:
    """G16: the ratio only means something while the samples are still the samples."""
    descriptor = DEFAULT_REGISTRY.get("audio.clipping")
    assert descriptor.measurement_caveats == ("pcm_source",)
    # The structured token is for machines; the summary is what a reviewer reads.
    assert "PCM" in descriptor.summary
    assert "G16" in descriptor.summary
    # The overloading signal that survives a lossy encode must not carry the caveat,
    # otherwise the registry would be claiming a limit that does not exist.
    assert DEFAULT_REGISTRY.get("audio.true_peak").measurement_caveats == ()


def test_only_the_pcm_dependent_rules_carry_the_caveat() -> None:
    """A blanket caveat would be as useless as none: it must stay per-rule."""
    flagged = {
        descriptor.rule_id
        for descriptor in DEFAULT_REGISTRY
        if "pcm_source" in descriptor.measurement_caveats
    }
    assert flagged == {"audio.clipping"}


def test_measurement_caveats_reach_the_digest() -> None:
    """A declared assumption is part of the contract, so it must move the digest."""
    declared = RuleDescriptor(
        rule_id="audio.clipping",
        category="audio",
        summary="with caveat",
        measurement_caveats=("pcm_source",),
    )
    plain = RuleDescriptor(
        rule_id="audio.clipping",
        category="audio",
        summary="with caveat",
    )
    assert declared.to_dict()["measurement_caveats"] == ["pcm_source"]
    assert plain.to_dict()["measurement_caveats"] == []
    assert RuleRegistry((declared,)).digest != RuleRegistry((plain,)).digest


def test_a_dependency_on_an_unimplemented_rule_is_rejected() -> None:
    descriptor = RuleDescriptor(
        rule_id="video.duration",
        category="video",
        summary="depends on a rule this registry does not ship",
        check_dependencies=("video.ghost",),
    )
    with pytest.raises(RuleError, match="does not implement"):
        RuleRegistry((descriptor,))
