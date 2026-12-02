"""S1-4.2B: the effective-config snapshot is the hash preimage, and nothing else.

The report used to carry ``ResolvedProfile.to_dict()`` in
``context.effective_config_snapshot``. Recomputing ``effective_config_sha256``
from it needed this package's private projection rules, so the digest was only
verifiable by the tool that wrote it. These tests pin the replacement contract:

* the snapshot has exactly three top-level keys and four keys per check;
* it is closed - extra or forbidden fields are refused, not ignored;
* canonicalising it with RFC 8785 JCS and hashing with SHA-256 reproduces the
  digest, using a JCS implementation written here rather than the package's;
* the fields that must move the digest do move it, and the ones that must not,
  do not.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, ValidationError
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from media_quality_lab.models import EffectiveConfigCheck, EffectiveConfigSnapshot
from media_quality_lab.models.enums import ModelError
from media_quality_lab.models.run_context import RunContext
from media_quality_lab.rules import (
    effective_config_sha256,
    load_profile,
    verify_effective_config_sha256,
)

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schemas"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
PROFILE_DIR = FIXTURE_DIR / "profiles"
YAML_PROFILE = PROFILE_DIR / "profile_ugc_short_video.yaml"


# --------------------------------------------------------------------------
# An independent RFC 8785 implementation: the report must not need our code.
# --------------------------------------------------------------------------


def _es_number(value: float | int) -> str:
    """ECMAScript number formatting, as RFC 8785 section 3.2.2.3 requires."""
    if isinstance(value, int):
        return str(value)
    if math.isnan(value) or math.isinf(value):
        raise AssertionError("JCS refuses NaN and Infinity")
    if value == 0:
        return "0"
    if float(value).is_integer() and abs(value) < 1e21:
        return str(int(value))
    text = repr(value)
    if "e" in text or "E" in text:
        mantissa, exponent = text.lower().split("e")
        so_far = int(exponent)
        sign = "+" if so_far >= 0 else "-"
        return f"{mantissa}e{sign}{abs(so_far)}"
    return text


def jcs(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return _es_number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(jcs(item) for item in value) + "]"
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise AssertionError("JCS object keys must be strings")
        items = sorted(value.items(), key=lambda pair: pair[0].encode("utf-16-be"))
        return "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{jcs(v)}" for k, v in items) + "}"
    raise AssertionError(f"unsupported type for canonical JSON: {type(value).__name__}")


def independent_digest(snapshot: dict[str, Any]) -> str:
    return hashlib.sha256(jcs(snapshot).encode("utf-8")).hexdigest()


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _validator(definition: str) -> Draft202012Validator:
    resources = []
    for path in sorted(SCHEMA_DIR.rglob("*.json")):
        payload = _load(path)
        resources.append(
            (payload["$id"], Resource.from_contents(payload, default_specification=DRAFT202012))
        )
    schema = _load(SCHEMA_DIR / "definitions" / definition)
    return Draft202012Validator(schema, registry=Registry().with_resources(resources))


# --------------------------------------------------------------------------
# Shape: three keys at the top, four keys per check.
# --------------------------------------------------------------------------


def test_the_snapshot_has_exactly_the_three_fields_it_hashes() -> None:
    payload = {
        "profile_schema_version": "1.0",
        "checks": [
            {
                "rule_id": "video.duration",
                "params": {},
                "criteria": {"max_seconds": 60},
                "severity": "error",
            }
        ],
        "registry_digest": "a" * 64,
    }
    snapshot = EffectiveConfigSnapshot.from_dict(payload)
    assert snapshot.to_dict() == payload
    assert list(snapshot.to_dict()) == ["profile_schema_version", "checks", "registry_digest"]


def test_checks_are_sorted_by_rule_id_and_written_in_that_order() -> None:
    snapshot = EffectiveConfigSnapshot.build(
        profile_schema_version="1.0",
        checks=[
            {"rule_id": "video.duration", "params": {}, "criteria": {}, "severity": "error"},
            {"rule_id": "file.allowed_extension", "params": {}, "criteria": {}, "severity": "error"},
            {"rule_id": "audio.codec", "params": {}, "criteria": {}, "severity": "warning"},
        ],
        registry_digest="b" * 64,
    )
    assert snapshot.rule_ids == ("audio.codec", "file.allowed_extension", "video.duration")
    assert [check["rule_id"] for check in snapshot.to_dict()["checks"]] == list(snapshot.rule_ids)


def test_duplicate_rule_ids_are_refused() -> None:
    with pytest.raises(ModelError, match="duplicate rule_id"):
        EffectiveConfigSnapshot.build(
            profile_schema_version="1.0",
            checks=[
                {"rule_id": "video.duration", "params": {}, "criteria": {}, "severity": "error"},
                {"rule_id": "video.duration", "params": {}, "criteria": {}, "severity": "info"},
            ],
            registry_digest="c" * 64,
        )


# --------------------------------------------------------------------------
# Closed: fields outside the preimage are refused, not quietly dropped.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "forbidden",
    [
        "profile_id",
        "profile_version",
        "profile_sha256",
        "effective_config_sha256",
        "name",
        "description",
        "notes",
        "overrides",
    ],
)
def test_the_snapshot_refuses_fields_that_are_not_hashed(forbidden: str) -> None:
    payload = {
        "profile_schema_version": "1.0",
        "checks": [],
        "registry_digest": "d" * 64,
        forbidden: "whatever",
    }
    with pytest.raises(ModelError, match="outside the hash preimage"):
        EffectiveConfigSnapshot.from_dict(payload)


@pytest.mark.parametrize("forbidden", ["category", "declared_params"])
def test_a_snapshot_check_refuses_bookkeeping_fields(forbidden: str) -> None:
    payload = {
        "rule_id": "video.blur",
        "params": {},
        "criteria": {},
        "severity": "warning",
        forbidden: {},
    }
    with pytest.raises(ModelError, match="unknown field"):
        EffectiveConfigCheck.from_dict(payload)


def test_unknown_snapshot_fields_are_refused() -> None:
    payload = {
        "profile_schema_version": "1.0",
        "checks": [],
        "registry_digest": "e" * 64,
        "extra": 1,
    }
    with pytest.raises(ModelError, match="unknown field"):
        EffectiveConfigSnapshot.from_dict(payload)


@pytest.mark.parametrize(
    "missing", ["profile_schema_version", "checks", "registry_digest"]
)
def test_missing_snapshot_fields_are_refused(missing: str) -> None:
    payload = {
        "profile_schema_version": "1.0",
        "checks": [],
        "registry_digest": "f" * 64,
    }
    payload.pop(missing)
    with pytest.raises(ModelError, match="missing required field"):
        EffectiveConfigSnapshot.from_dict(payload)


@pytest.mark.parametrize("missing", ["rule_id", "params", "criteria", "severity"])
def test_missing_check_fields_are_refused(missing: str) -> None:
    payload = {"rule_id": "video.codec", "params": {}, "criteria": {}, "severity": "info"}
    payload.pop(missing)
    with pytest.raises(ModelError, match="missing required field"):
        EffectiveConfigCheck.from_dict(payload)


def test_non_object_snapshot_is_refused() -> None:
    with pytest.raises(ModelError, match="must be an object"):
        EffectiveConfigSnapshot.from_dict([])  # type: ignore[arg-type]


def test_checks_must_be_an_array() -> None:
    with pytest.raises(ModelError, match="checks must be an array"):
        EffectiveConfigSnapshot.from_dict(
            {"profile_schema_version": "1.0", "checks": {}, "registry_digest": "a" * 64}
        )


@pytest.mark.parametrize("severity", ["critical", "", "ERROR", 1])
def test_unknown_severity_is_refused(severity: object) -> None:
    with pytest.raises(ModelError):
        EffectiveConfigCheck(
            rule_id="video.codec", params={}, criteria={}, severity=severity  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("field_name", ["profile_schema_version", "registry_digest"])
def test_identity_strings_must_be_non_empty(field_name: str) -> None:
    payload = {"profile_schema_version": "1.0", "checks": [], "registry_digest": "a" * 64}
    payload[field_name] = "   "
    with pytest.raises(ModelError, match="non-empty string"):
        EffectiveConfigSnapshot.from_dict(payload)


# --------------------------------------------------------------------------
# The digest: reproducible from the snapshot alone, and sensitive to what counts.
# --------------------------------------------------------------------------


def test_a_reader_can_recompute_the_digest_from_the_snapshot_alone() -> None:
    profile = load_profile(YAML_PROFILE)
    snapshot = profile.snapshot.to_dict()
    assert independent_digest(snapshot) == profile.effective_config_sha256
    assert effective_config_sha256(snapshot) == profile.effective_config_sha256
    assert verify_effective_config_sha256(snapshot, profile.effective_config_sha256)


def test_every_contract_fixture_is_self_consistent() -> None:
    """Fixtures ship a real snapshot, so tooling that verifies reports has a vector."""
    fixtures = sorted(FIXTURE_DIR.glob("report_*.json"))
    assert fixtures
    for path in fixtures:
        context = _load(path)["context"]
        snapshot = context["effective_config_snapshot"]
        assert independent_digest(snapshot) == context["effective_config_sha256"], path.name


def test_changing_a_param_moves_the_digest() -> None:
    profile = load_profile(YAML_PROFILE)
    edited = json.loads(json.dumps(profile.snapshot.to_dict()))
    for check in edited["checks"]:
        if check["rule_id"] == "video.blur":
            check["params"]["sample_interval_seconds"] = 2.0
    assert independent_digest(edited) != profile.effective_config_sha256


def test_changing_a_severity_moves_the_digest() -> None:
    profile = load_profile(YAML_PROFILE)
    edited = json.loads(json.dumps(profile.snapshot.to_dict()))
    for check in edited["checks"]:
        if check["rule_id"] == "video.codec":
            check["severity"] = "error"
    assert independent_digest(edited) != profile.effective_config_sha256


def test_changing_the_registry_digest_moves_the_digest() -> None:
    profile = load_profile(YAML_PROFILE)
    edited = json.loads(json.dumps(profile.snapshot.to_dict()))
    edited["registry_digest"] = "0" * 64
    assert independent_digest(edited) != profile.effective_config_sha256


def test_the_author_note_and_document_identity_stay_out_of_the_digest() -> None:
    """Prose lives in ``profile_ref``; rewriting it must not move the config hash."""
    profile = load_profile(YAML_PROFILE)
    assert "notes" not in profile.snapshot.to_dict()
    assert "profile_id" not in profile.snapshot.to_dict()
    assert independent_digest(profile.snapshot.to_dict()) == profile.effective_config_sha256


def test_round_trip_preserves_the_digest() -> None:
    profile = load_profile(YAML_PROFILE)
    payload = profile.snapshot.to_dict()
    restored = EffectiveConfigSnapshot.from_dict(json.loads(json.dumps(payload)))
    assert restored.to_dict() == payload
    assert independent_digest(restored.to_dict()) == profile.effective_config_sha256


def test_verify_rejects_a_digest_that_does_not_match() -> None:
    profile = load_profile(YAML_PROFILE)
    assert not verify_effective_config_sha256(profile.snapshot.to_dict(), "0" * 64)


# --------------------------------------------------------------------------
# Wiring: the context carries the snapshot, required and never null.
# --------------------------------------------------------------------------


def _fixture_context(name: str = "report_pass.json") -> dict[str, Any]:
    return json.loads(json.dumps(_load(FIXTURE_DIR / name)["context"]))


def test_the_context_requires_a_snapshot() -> None:
    payload = _fixture_context()
    context = RunContext.from_dict(payload)
    assert context.effective_config_snapshot.to_dict() == payload["effective_config_snapshot"]

    missing = _fixture_context()
    missing.pop("effective_config_snapshot")
    with pytest.raises(ModelError):
        RunContext.from_dict(missing)

    nulled = _fixture_context()
    nulled["effective_config_snapshot"] = None
    with pytest.raises(ModelError):
        RunContext.from_dict(nulled)


def test_the_context_refuses_a_loose_dict_as_snapshot() -> None:
    context = RunContext.from_dict(_fixture_context())
    with pytest.raises(ModelError, match="snapshot must be an EffectiveConfigSnapshot"):
        RunContext(
            run_id=context.run_id,
            started_at=context.started_at,
            application=context.application,
            toolchain=context.toolchain,
            profile_ref=context.profile_ref,
            effective_config_sha256=context.effective_config_sha256,
            effective_config_snapshot=context.effective_config_snapshot.to_dict(),  # type: ignore[arg-type]
        )


# --------------------------------------------------------------------------
# Schema: the definition is as closed as the model.
# --------------------------------------------------------------------------


def test_the_snapshot_schema_accepts_a_real_snapshot() -> None:
    profile = load_profile(YAML_PROFILE)
    _validator("effective_config_snapshot.v1.schema.json").validate(profile.snapshot.to_dict())


def test_the_snapshot_schema_refuses_null_and_forbidden_fields() -> None:
    validator = _validator("effective_config_snapshot.v1.schema.json")
    validator.validate({"profile_schema_version": "1.0", "checks": [], "registry_digest": "a" * 64})
    for bad in (
        None,
        {"profile_schema_version": "1.0", "checks": [], "registry_digest": "a" * 64, "notes": {}},
        {"profile_schema_version": "1.0", "checks": [{"rule_id": "video.codec"}], "registry_digest": "a" * 64},
        {
            "profile_schema_version": "1.0",
            "checks": [
                {"rule_id": "x.y", "params": {}, "criteria": {}, "severity": "critical"}
            ],
            "registry_digest": "a" * 64,
        },
    ):
        with pytest.raises(ValidationError):
            validator.validate(bad)
