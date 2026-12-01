"""Structure of a quality profile, frozen by schema.

These tests pin the *envelope* of a profile. They deliberately do not decide
whether a criterion is complete for a given rule - that needs the registry
fragment and belongs to the loader (S1-2.4).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from media_quality_lab.rules import DEFAULT_REGISTRY

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schemas"
SCHEMA_PATH = SCHEMA_DIR / "profile.v1.schema.json"
PROFILE_DIR = Path(__file__).resolve().parent / "fixtures" / "profiles"
PROFILES = sorted(PROFILE_DIR.glob("*.json"))
SAMPLE = PROFILE_DIR / "profile_ugc_short_video.json"


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


@pytest.fixture()
def profile() -> dict:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def test_there_is_at_least_one_profile_fixture() -> None:
    assert PROFILES


@pytest.mark.parametrize("path", PROFILES, ids=lambda path: path.stem)
def test_profile_fixture_is_valid(validator: Draft202012Validator, path: Path) -> None:
    validator.validate(json.loads(path.read_text(encoding="utf-8")))


def test_every_profiled_rule_resolves_in_the_registry() -> None:
    profile = json.loads(SAMPLE.read_text(encoding="utf-8"))
    for check in profile["checks"]:
        assert check["rule_id"] in DEFAULT_REGISTRY


def test_profile_id_and_version_are_separate_concerns(
    validator: Draft202012Validator, profile: dict
) -> None:
    """Structure compatibility and business version must not share a field."""
    assert profile["profile_schema_version"] == "1"
    assert profile["profile_version"] != profile["profile_schema_version"]
    broken = copy.deepcopy(profile)
    broken["profile_schema_version"] = 1
    assert list(validator.iter_errors(broken))


def test_a_global_defaults_block_is_rejected(validator: Draft202012Validator, profile: dict) -> None:
    """Registry defaults are applied by the loader; a profile cannot restate them."""
    broken = copy.deepcopy(profile)
    broken["defaults"] = {"severity": "error"}
    assert list(validator.iter_errors(broken))


def test_a_toggle_per_check_is_rejected(validator: Draft202012Validator, profile: dict) -> None:
    """Presence in checks[] is the only switch: no enabled flag."""
    broken = copy.deepcopy(profile)
    broken["checks"][0]["enabled"] = False
    assert list(validator.iter_errors(broken))


def test_a_category_per_check_is_rejected(validator: Draft202012Validator, profile: dict) -> None:
    """Category is a registry fact; restating it would allow the two to disagree."""
    broken = copy.deepcopy(profile)
    broken["checks"][0]["category"] = "file"
    assert list(validator.iter_errors(broken))


def test_criteria_is_required_even_when_empty(
    validator: Draft202012Validator, profile: dict
) -> None:
    broken = copy.deepcopy(profile)
    del broken["checks"][0]["criteria"]
    assert list(validator.iter_errors(broken))

    still_fine = copy.deepcopy(profile)
    still_fine["checks"][0]["criteria"] = {}
    assert not list(validator.iter_errors(still_fine))


def test_empty_check_list_is_rejected(validator: Draft202012Validator, profile: dict) -> None:
    broken = copy.deepcopy(profile)
    broken["checks"] = []
    assert list(validator.iter_errors(broken))


def test_severity_override_may_only_raise(validator: Draft202012Validator, profile: dict) -> None:
    raised = copy.deepcopy(profile)
    raised["checks"][0]["severity_override"] = "error"
    assert not list(validator.iter_errors(raised))

    downgraded = copy.deepcopy(profile)
    downgraded["checks"][0]["severity_override"] = "info"
    assert list(validator.iter_errors(downgraded))


def test_rule_id_must_be_namespaced(validator: Draft202012Validator, profile: dict) -> None:
    broken = copy.deepcopy(profile)
    broken["checks"][0]["rule_id"] = "duration"
    assert list(validator.iter_errors(broken))


def test_profile_version_must_be_semver(validator: Draft202012Validator, profile: dict) -> None:
    broken = copy.deepcopy(profile)
    broken["profile_version"] = "v1"
    assert list(validator.iter_errors(broken))


def test_notes_travel_with_the_profile(validator: Draft202012Validator, profile: dict) -> None:
    assert profile["notes"]
    broken = copy.deepcopy(profile)
    broken["notes"] = {"owner": 1}
    assert list(validator.iter_errors(broken))
