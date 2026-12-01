"""Profile loading in three separate stages.

The stages are kept apart on purpose, because they fail for different reasons and
a single "invalid profile" message would hide which one:

1. **Parse** - bytes to a document. Only syntax lives here (YAML repeated keys,
   unreadable file). Neither the registry nor the schema is involved.
2. **Schema** - shape of the document, checked against
   ``Schemas/profile.v1.schema.json``. No rule knowledge yet.
3. **Semantic** - meaning: does every ``rule_id`` exist, is it listed twice, are
   ``params``/``criteria`` keys the ones the rule actually reads, are required
   criteria present, are the values of the right type.

Every error carries a location such as ``checks[2].criteria`` so a 300-line
profile is fixable without bisecting it.

What the loader deliberately does *not* do: invent defaults. A parameter that is
absent stays absent; the execution adapter (S1-6) is where a missing parameter
gets the analyzer's own default and that resolution is recorded in the effective
config hash. Merging silently here would make "not configured" and "configured to
the default" indistinguishable in the report.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from ..models.enums import Severity, coerce_severity
from ..paths import SCHEMAS_DIR
from ..rules.registry import (
    DEFAULT_REGISTRY,
    OVERRIDABLE_SEVERITIES,
    PLANNED_RULES,
    RuleDescriptor,
    RuleRegistry,
    UnknownRuleError,
)
from .canonical import effective_config_sha256, profile_sha256

PROFILE_SCHEMA_PATH = SCHEMAS_DIR / "profile.v1.schema.json"


class ProfileError(ValueError):
    """A profile could not be parsed, did not match the schema, or was inconsistent.

    ``location`` is a dotted/indexed path into the profile document, so callers
    can point at the offending line instead of the whole file.
    """

    def __init__(self, message: str, *, location: str = "", source: str = "") -> None:
        self.location = location
        self.source = source
        prefix = ""
        if source:
            prefix = f"{source}: "
        if location:
            prefix = f"{prefix}{location}: "
        super().__init__(prefix + message)


class _StrictLoader(yaml.SafeLoader):
    """``SafeLoader`` that refuses duplicate mapping keys.

    PyYAML silently keeps the last of two identical keys, which is exactly how a
    profile ends up judging with a threshold nobody can see in the diff.
    """


def _construct_mapping(loader: _StrictLoader, node: yaml.Node, deep: bool = False) -> dict:
    seen: dict[Any, int] = {}
    for key_node, _value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise ProfileError(
                f"duplicate key {key!r} (first defined on line {seen[key]})",
                location=f"line {key_node.start_mark.line + 1}",
            )
        seen[key] = key_node.start_mark.line + 1
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_StrictLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping,
)


@dataclass(frozen=True)
class ResolvedCheck:
    """One entry of ``checks[]`` after the registry has been consulted."""

    rule_id: str
    category: str
    params: Mapping[str, Any]
    criteria: Mapping[str, Any]
    severity: Severity
    descriptor: RuleDescriptor

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "category": self.category,
            "params": dict(self.params),
            "criteria": dict(self.criteria),
            "severity": self.severity.value,
        }


@dataclass(frozen=True)
class LoadedProfile:
    """A profile that has passed all three stages."""

    profile_schema_version: str
    profile_id: str
    profile_version: str
    checks: tuple[ResolvedCheck, ...]
    name: str = ""
    description: str = ""
    notes: Mapping[str, str] = field(default_factory=dict)
    source_path: str = ""
    #: Identity of the authored document (prose included, checks order ignored).
    profile_sha256: str = ""
    #: Identity of what the evaluator consumes (resolved checks with severity).
    effective_config_sha256: str = ""

    def check(self, rule_id: str) -> ResolvedCheck:
        for item in self.checks:
            if item.rule_id == rule_id:
                return item
        raise KeyError(f"profile {self.profile_id!r} does not run rule {rule_id!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_schema_version": self.profile_schema_version,
            "profile_id": self.profile_id,
            "profile_version": self.profile_version,
            "name": self.name,
            "description": self.description,
            "checks": [check.to_dict() for check in self.checks],
            "notes": dict(self.notes),
            "profile_sha256": self.profile_sha256,
            "effective_config_sha256": self.effective_config_sha256,
        }


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProfileError(f"cannot read profile: {exc}", source=str(path)) from exc


def parse_profile_document(text: str, *, source: str = "") -> dict[str, Any]:
    """Stage 1 - turn profile text into a document.

    The suffix decides the parser only when a file was given; text without a
    suffix is parsed as YAML, because YAML is a superset of JSON for the shapes a
    profile uses and keeps one code path for both.
    """
    try:
        if source.lower().endswith(".json"):
            document = json.loads(text)
        else:
            document = yaml.load(text, Loader=_StrictLoader)  # noqa: S506 - strict loader
    except ProfileError as exc:
        # The strict loader already located the problem; keep the location and
        # re-attach the source, which it could not know.
        raise ProfileError(
            str(exc).split(": ", 1)[-1], location=exc.location, source=source
        ) from None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        location = f"line {mark.line + 1}" if mark is not None else ""
        problem = getattr(exc, "problem", None) or str(exc)
        raise ProfileError(f"invalid YAML: {problem}", location=location, source=source) from exc
    except json.JSONDecodeError as exc:
        raise ProfileError(
            f"invalid JSON: {exc.msg}",
            location=f"line {exc.lineno}, column {exc.colno}",
            source=source,
        ) from exc

    if document is None:
        raise ProfileError("profile is empty", source=source)
    if not isinstance(document, dict):
        raise ProfileError(
            f"profile must be a mapping at the top level, got {type(document).__name__}",
            source=source,
        )
    return document


def profile_validator(path: Path = PROFILE_SCHEMA_PATH) -> Draft202012Validator:
    schema = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _location(parts: Iterator[Any] | list[Any]) -> str:
    out = ""
    for part in parts:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += ("." if out else "") + str(part)
    return out


def validate_profile_document(
    document: Mapping[str, Any],
    *,
    source: str = "",
    validator: Draft202012Validator | None = None,
) -> None:
    """Stage 2 - check the shape of the document. Raises the first error found."""
    validator = validator or profile_validator()
    errors = sorted(validator.iter_errors(document), key=lambda error: list(error.absolute_path))
    for error in errors:
        raise ProfileError(
            error.message,
            location=_location(list(error.absolute_path)),
            source=source,
        )


def _fragment_validator(fragment: Mapping[str, Any]) -> Draft202012Validator:
    return Draft202012Validator(dict(fragment))


def _check_rule_fragment(
    *,
    rule_id: str,
    field_name: str,
    value: Mapping[str, Any],
    fragment: Mapping[str, Any],
    index: int,
    source: str,
) -> None:
    validator = _fragment_validator(fragment)
    for error in sorted(validator.iter_errors(value), key=lambda item: list(item.absolute_path)):
        location = f"checks[{index}].{field_name}"
        if error.absolute_path:
            location += "." + ".".join(str(part) for part in error.absolute_path)
        raise ProfileError(
            f"rule {rule_id!r} rejects this value: {error.message}",
            location=location,
            source=source,
        )


def resolve_checks(
    document: Mapping[str, Any],
    *,
    source: str = "",
    registry: RuleRegistry = DEFAULT_REGISTRY,
) -> tuple[ResolvedCheck, ...]:
    """Stage 3 - make every check mean something against the registry."""
    raw_checks = document.get("checks")
    if not isinstance(raw_checks, list):
        raise ProfileError("checks must be a list", location="checks", source=source)

    seen: dict[str, int] = {}
    resolved: list[ResolvedCheck] = []

    for index, raw in enumerate(raw_checks):
        location = f"checks[{index}]"
        if not isinstance(raw, Mapping):
            raise ProfileError("each check must be a mapping", location=location, source=source)

        rule_id = raw.get("rule_id")
        if not isinstance(rule_id, str):
            raise ProfileError("rule_id must be a string", location=location, source=source)

        if rule_id in seen:
            raise ProfileError(
                f"rule {rule_id!r} is listed twice (first at checks[{seen[rule_id]}]); "
                "one rule may only appear once in a profile",
                location=location,
                source=source,
            )
        seen[rule_id] = index

        try:
            descriptor = registry.get(rule_id)
        except UnknownRuleError as exc:
            hint = ""
            if rule_id in PLANNED_RULES:
                hint = f" ({PLANNED_RULES[rule_id]})"
            raise ProfileError(f"{exc}{hint}", location=location, source=source) from None

        params = raw.get("params") or {}
        criteria = raw.get("criteria") or {}
        if not isinstance(params, Mapping):
            raise ProfileError("params must be a mapping", location=location, source=source)
        if not isinstance(criteria, Mapping):
            raise ProfileError("criteria must be a mapping", location=location, source=source)

        if params:
            _check_rule_fragment(
                rule_id=rule_id,
                field_name="params",
                value=params,
                fragment=descriptor.params_schema,
                index=index,
                source=source,
            )
        _check_rule_fragment(
            rule_id=rule_id,
            field_name="criteria",
            value=criteria,
            fragment=descriptor.criteria_schema,
            index=index,
            source=source,
        )

        severity = descriptor.default_severity
        override = raw.get("severity_override")
        if override is not None:
            severity = coerce_severity(override)
            if severity not in OVERRIDABLE_SEVERITIES:
                raise ProfileError(
                    "severity_override may only be one of "
                    + ", ".join(sorted(item.value for item in OVERRIDABLE_SEVERITIES))
                    + f", got {override!r}",
                    location=f"{location}.severity_override",
                    source=source,
                )

        resolved.append(
            ResolvedCheck(
                rule_id=rule_id,
                category=descriptor.category,
                params=dict(params),
                criteria=dict(criteria),
                severity=severity,
                descriptor=descriptor,
            )
        )

    return tuple(resolved)


def load_profile(
    path: str | Path,
    *,
    registry: RuleRegistry = DEFAULT_REGISTRY,
    validator: Draft202012Validator | None = None,
) -> LoadedProfile:
    """Run all three stages over ``path`` and return a resolved profile."""
    profile_path = Path(path)
    source = str(profile_path)
    document = parse_profile_document(_read_text(profile_path), source=source)
    validate_profile_document(document, source=source, validator=validator)
    checks = resolve_checks(document, source=source, registry=registry)

    # Hashes are computed from the document, never from the file bytes: comments,
    # key order and the YAML/JSON choice must not change an identity.
    document_hash = profile_sha256(document)
    config_hash = effective_config_sha256(
        profile_schema_version=str(document["profile_schema_version"]),
        checks=[check.to_dict() for check in checks],
    )

    return LoadedProfile(
        profile_schema_version=str(document["profile_schema_version"]),
        profile_id=str(document["profile_id"]),
        profile_version=str(document["profile_version"]),
        checks=checks,
        name=str(document.get("name", "")),
        description=str(document.get("description", "")),
        notes=dict(document.get("notes") or {}),
        source_path=source,
        profile_sha256=document_hash,
        effective_config_sha256=config_hash,
    )


__all__ = [
    "PROFILE_SCHEMA_PATH",
    "LoadedProfile",
    "ProfileError",
    "ResolvedCheck",
    "load_profile",
    "parse_profile_document",
    "profile_validator",
    "resolve_checks",
    "validate_profile_document",
]
