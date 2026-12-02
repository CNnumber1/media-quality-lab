"""Canonical JSON and the two hashes: same meaning, same identity."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from media_quality_lab.models import EffectiveConfigSnapshot
from media_quality_lab.rules import (
    CanonicalJSONError,
    canonical_json,
    effective_config_sha256,
    load_profile,
    profile_sha256,
)
from media_quality_lab.rules.loader import parse_profile_document

PROFILE_DIR = Path(__file__).resolve().parent / "fixtures" / "profiles"
YAML_PROFILE = PROFILE_DIR / "profile_ugc_short_video.yaml"
JSON_PROFILE = PROFILE_DIR / "profile_ugc_short_video.json"


def document() -> dict:
    return parse_profile_document(YAML_PROFILE.read_text(encoding="utf-8"), source="ugc.yaml")


def checks_payload(profile) -> list[dict]:
    return [
        {
            "rule_id": check.rule_id,
            "params": dict(check.params),
            "criteria": dict(check.criteria),
            "severity": check.severity.value,
        }
        for check in profile.checks
    ]


def snapshot_payload(profile, *, checks=None, registry_digest=None) -> dict:
    """A mutable copy of the profile's hash preimage, with optional edits."""
    payload = json.loads(json.dumps(profile.snapshot.to_dict()))
    if checks is not None:
        payload["checks"] = checks
    if registry_digest is not None:
        payload["registry_digest"] = registry_digest
    return payload


# --- RFC 8785 vectors -------------------------------------------------------


def test_numbers_follow_ecmascript_formatting() -> None:
    value = [333333333.33333329, 1e30, 4.50, 2e-3, 0.000000000000000000000000001]
    assert canonical_json(value) == "[333333333.3333333,1e+30,4.5,0.002,1e-27]"


def test_integral_floats_lose_the_trailing_zero() -> None:
    assert canonical_json(1.0) == "1"
    assert canonical_json(-0.0) == "0"


def test_keys_are_sorted_by_utf16_code_units() -> None:
    value = {
        "\u20ac": "Euro Sign",
        "\r": "Carriage Return",
        "\ufb33": "Hebrew Letter Dalet With Dagesh",
        "1": "One",
        "\U0001f600": "Emoji: Grinning Face",
        "\u0080": "Control",
        "\u00f6": "Latin Small Letter O With Diaeresis",
    }
    assert list(json.loads(canonical_json(value))) == [
        "\r",
        "1",
        "\u0080",
        "\u00f6",
        "\u20ac",
        "\U0001f600",
        "\ufb33",
    ]


def test_strings_are_not_ascii_escaped() -> None:
    assert canonical_json({"k": "中"}) == '{"k":"中"}'


def test_nan_and_infinity_are_refused() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(CanonicalJSONError):
            canonical_json([bad])


def test_non_string_keys_are_refused() -> None:
    with pytest.raises(CanonicalJSONError):
        canonical_json({1: "one"})


def test_booleans_and_null_are_lowercase() -> None:
    assert canonical_json({"a": None, "b": True, "c": False}) == '{"a":null,"b":true,"c":false}'


# --- profile hashes --------------------------------------------------------


def test_both_hashes_are_stable_across_loads() -> None:
    first = load_profile(YAML_PROFILE)
    second = load_profile(YAML_PROFILE)
    assert first.profile_sha256 == second.profile_sha256
    assert first.effective_config_sha256 == second.effective_config_sha256
    assert len(first.profile_sha256) == 64
    assert first.profile_sha256 != first.effective_config_sha256


def test_yaml_and_json_twins_hash_identically() -> None:
    yaml_profile = load_profile(YAML_PROFILE)
    json_profile = load_profile(JSON_PROFILE)
    assert yaml_profile.profile_sha256 == json_profile.profile_sha256
    assert yaml_profile.effective_config_sha256 == json_profile.effective_config_sha256


def test_check_order_changes_neither_hash() -> None:
    original = document()
    shuffled = copy.deepcopy(original)
    shuffled["checks"] = list(reversed(shuffled["checks"]))
    assert profile_sha256(original) == profile_sha256(shuffled)

    base = load_profile(YAML_PROFILE)
    forward = checks_payload(base)
    backward = list(reversed(forward))

    # S1-4.2B: ordering is applied once, by the snapshot model, not silently by
    # the hash function. Two orderings of the same checks therefore land on the
    # same preimage and the same digest.
    snap_forward = EffectiveConfigSnapshot.build(
        profile_schema_version=base.snapshot.profile_schema_version,
        checks=forward,
        registry_digest=base.registry_digest,
    )
    snap_backward = EffectiveConfigSnapshot.build(
        profile_schema_version=base.snapshot.profile_schema_version,
        checks=backward,
        registry_digest=base.registry_digest,
    )
    assert snap_forward.to_dict() == snap_backward.to_dict()
    assert effective_config_sha256(
        snap_forward.to_dict()
    ) == effective_config_sha256(snap_backward.to_dict())

    # A hand-rolled dict that skips the model keeps whatever order it was given:
    # the hash function hashes what it is handed, nothing else.
    assert (
        effective_config_sha256(snapshot_payload(base, checks=backward))
        != effective_config_sha256(snapshot_payload(base, checks=forward))
    )


def test_editing_prose_moves_the_document_hash_only() -> None:
    base = load_profile(YAML_PROFILE)
    edited = document()
    edited["notes"]["owner"] = "someone-else"
    edited["description"] = "A rewritten description."

    assert profile_sha256(edited) != base.profile_sha256
    assert effective_config_sha256(snapshot_payload(base)) == base.effective_config_sha256


def test_editing_a_threshold_moves_both_hashes() -> None:
    base = load_profile(YAML_PROFILE)
    edited = document()
    for check in edited["checks"]:
        if check["rule_id"] == "video.duration":
            check["criteria"]["max_seconds"] = 120

    assert profile_sha256(edited) != base.profile_sha256

    payload = checks_payload(base)
    for item in payload:
        if item["rule_id"] == "video.duration":
            item["criteria"] = {"min_seconds": 1, "max_seconds": 120}
    assert (
        effective_config_sha256(snapshot_payload(base, checks=payload))
        != base.effective_config_sha256
    )


def test_severity_override_moves_the_effective_hash() -> None:
    base = load_profile(YAML_PROFILE)
    payload = checks_payload(base)
    for item in payload:
        if item["rule_id"] == "video.codec":
            item["severity"] = "error"  # promoted from the registry default of warning
    assert (
        effective_config_sha256(snapshot_payload(base, checks=payload))
        != base.effective_config_sha256
    )


def test_params_change_moves_the_effective_hash() -> None:
    base = load_profile(YAML_PROFILE)
    payload = checks_payload(base)
    for item in payload:
        if item["rule_id"] == "video.blur":
            item["params"]["sample_interval_seconds"] = 2.0
    assert (
        effective_config_sha256(snapshot_payload(base, checks=payload))
        != base.effective_config_sha256
    )


def test_registry_digest_moves_the_effective_hash() -> None:
    """A different rule registry means a different resolver, hence a different identity."""
    base = load_profile(YAML_PROFILE)
    assert base.registry_digest
    assert (
        effective_config_sha256(snapshot_payload(base, registry_digest="f" * 64))
        != base.effective_config_sha256
    )


def test_effective_hash_ignores_profile_identity() -> None:
    """``profile_ref`` records identity; the effective config only covers settings."""
    base = load_profile(YAML_PROFILE)
    assert effective_config_sha256(snapshot_payload(base)) == base.effective_config_sha256
