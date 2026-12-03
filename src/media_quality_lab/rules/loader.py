"""Profile loading in three stages, ending in a *resolved* profile.

Stages are kept apart because they fail for different reasons:

1. **Parse** - bytes to a document. Only syntax lives here (YAML repeated keys,
   unreadable file).
2. **Schema** - shape of the document, against ``schemas/profile.v1.schema.json``.
3. **Semantic** - meaning: unknown rule, duplicate rule, params/criteria keys the
   rule actually reads, required criteria, value types, self-contradicting
   thresholds, and non-configuration content (local paths, non-finite numbers).

The output is a :class:`ResolvedProfile`: every check carries the parameters that
will *actually* be used, not merely the ones the author typed. Resolving here,
rather than in the execution adapter, is what makes three questions answerable
from the profile alone before any media is decoded:

* what will run (which rules);
* how it will run (the complete parameter set, registry defaults included);
* what counts as a failure (criteria plus effective severity).

A parameter default that lives only in an analyzer signature is invisible to the
report hash: changing it in code would change verdicts while
``effective_config_sha256`` stayed identical. Defaults therefore live in the
reviewed :class:`~media_quality_lab.rules.registry.RuleDescriptor`, are merged
here, and enter the hash together with the registry digest.

What the loader still does *not* do: invent criteria. A parameter always has a
reviewed default; an acceptance threshold is a business decision and must be
written down.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from ..models.effective_config_snapshot import EffectiveConfigSnapshot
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

#: min/max pairs inside one criteria block. A floor above its own ceiling is not a
#: stricter rule, it is a contradictory one: no measurement can ever satisfy it.
_ORDERED_CRITERIA_PAIRS: tuple[tuple[str, str], ...] = (
    ("min_fps", "max_fps"),
    ("min_seconds", "max_seconds"),
)

#: ``(required_relationship)``: left value must be greater than or equal to right.
_ORDERED_SHAPE: Mapping[str, tuple[str, str]] = {
    "video.resolution": ("min_long_edge", "min_short_edge"),
}

#: A profile is configuration, not a place to record where this machine keeps its
#: files. A local path is either a leak or a fixture that cannot travel.
_SCHEME_PREFIX = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_LOCAL_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/)|(?:[A-Za-z]:\\)")


class ProfileError(ValueError):
    """A profile could not be parsed, did not match the schema, or was inconsistent.

    ``location`` is a dotted/indexed path into the profile document, so callers can
    point at the offending entry instead of the whole file.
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
    """One entry of ``checks[]`` after the registry has been consulted.

    ``params`` is the *effective* set: registry defaults with the author's values
    merged over them. ``declared_params`` keeps only what the author wrote, so a
    report can distinguish "left at the reviewed default" from "chosen on purpose"
    while ``profile_sha256`` and ``effective_config_sha256`` keep answering
    different questions.
    """

    rule_id: str
    category: str
    params: Mapping[str, Any]
    criteria: Mapping[str, Any]
    severity: Severity
    descriptor: RuleDescriptor
    declared_params: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # A caller that edited ``params`` after resolution would change what runs
        # without changing the hash that claims to describe it. Freeze all three.
        object.__setattr__(self, "params", MappingProxyType(dict(self.params)))
        object.__setattr__(self, "criteria", MappingProxyType(dict(self.criteria)))
        object.__setattr__(
            self, "declared_params", MappingProxyType(dict(self.declared_params))
        )

    @property
    def defaulted_keys(self) -> tuple[str, ...]:
        """Parameters the profile did not set and the registry supplied."""
        return tuple(sorted(set(self.params) - set(self.declared_params)))

    def to_dict(self) -> dict[str, Any]:
        """Effective configuration of this check, as it enters the report hash."""
        return {
            "rule_id": self.rule_id,
            "category": self.category,
            "params": dict(self.params),
            "criteria": dict(self.criteria),
            "severity": self.severity.value,
        }


@dataclass(frozen=True)
class ResolvedProfile:
    """A profile that passed all three stages and can be executed as written."""

    profile_schema_version: str
    profile_id: str
    profile_version: str
    checks: tuple[ResolvedCheck, ...]
    #: The exact preimage of ``effective_config_sha256``, as it is written to the
    #: report. S1-4.2B: the report no longer stores this whole profile - only the
    #: snapshot - so a reviewer can recompute the digest without this package.
    snapshot: EffectiveConfigSnapshot
    name: str = ""
    description: str = ""
    notes: Mapping[str, str] = field(default_factory=dict)
    source_path: str = ""
    #: Identity of the authored document (prose included, checks order ignored).
    profile_sha256: str = ""
    #: Identity of what the evaluator consumes: effective params, criteria, severity,
    #: plus the registry digest that supplied the defaults.
    effective_config_sha256: str = ""
    #: Digest of the registry used to resolve this profile.
    registry_digest: str = ""

    def check(self, rule_id: str) -> ResolvedCheck:
        for item in self.checks:
            if item.rule_id == rule_id:
                return item
        raise KeyError(f"profile {self.profile_id!r} does not run rule {rule_id!r}")

    @property
    def rule_ids(self) -> tuple[str, ...]:
        return tuple(check.rule_id for check in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_schema_version": self.profile_schema_version,
            "profile_id": self.profile_id,
            "profile_version": self.profile_version,
            "name": self.name,
            "description": self.description,
            "checks": [
                {**check.to_dict(), "declared_params": dict(check.declared_params)}
                for check in self.checks
            ],
            "notes": dict(self.notes),
            "profile_sha256": self.profile_sha256,
            "effective_config_sha256": self.effective_config_sha256,
            "registry_digest": self.registry_digest,
        }


#: Backwards-compatible alias: earlier S1-2 code names it ``LoadedProfile``.
LoadedProfile = ResolvedProfile


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        # A profile that is not UTF-8 is a parse-stage failure like any other; letting
        # the raw codec error escape would surface a traceback instead of a location.
        raise ProfileError(
            f"profile is not valid UTF-8 ({exc.reason} at byte {exc.start})",
            source=str(path),
        ) from exc
    except OSError as exc:
        raise ProfileError(f"cannot read profile: {exc}", source=str(path)) from exc


def parse_profile_document(text: str, *, source: str = "") -> dict[str, Any]:
    """Stage 1 - turn profile text into a document.

    The suffix decides the parser only when a file was given; text without a
    suffix is parsed as YAML, which covers JSON for the shapes a profile uses and
    keeps one code path for both.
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


def _iter_scalars(value: Any, prefix: str = "") -> Iterator[tuple[str, str, Any]]:
    """Yield ``(location, leaf_key, value)`` for every scalar in the document."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            yield from _iter_scalars(item, child)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _iter_scalars(item, f"{prefix}[{index}]")
    else:
        leaf = prefix.rsplit(".", 1)[-1] if prefix else ""
        yield prefix, leaf, value


def _reject_non_finite(document: Mapping[str, Any], *, source: str) -> None:
    """``.inf``/``.nan`` parse in YAML and mean nothing as a threshold."""
    for location, _key, value in _iter_scalars(document):
        if isinstance(value, float) and not math.isfinite(value):
            raise ProfileError(
                f"{value!r} is not a finite number; thresholds must be finite",
                location=location,
                source=source,
            )


def _reject_local_paths(document: Mapping[str, Any], *, source: str) -> None:
    """No machine-local absolute paths: they leak hosts and never travel."""
    for location, _key, value in _iter_scalars(document):
        if not isinstance(value, str):
            continue
        candidate = value.strip()
        if not candidate or _SCHEME_PREFIX.match(candidate):
            continue
        if _LOCAL_PATH.search(candidate):
            raise ProfileError(
                "local filesystem paths must not appear in a profile "
                f"(found {candidate!r}); profiles travel between machines",
                location=location,
                source=source,
            )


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
    # Things a JSON Schema cannot police but a reviewer still needs refused.
    _reject_non_finite(document, source=source)
    _reject_local_paths(document, source=source)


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


def _declared(schema: Mapping[str, Any]) -> set[str]:
    """The property names a rule fragment schema declares."""
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return set()
    return set(properties)


def _nested_bound_pairs(descriptor: RuleDescriptor) -> tuple[tuple[str, str], ...]:
    """Criteria where one bounds another, read off the rule instead of a name list.

    A per-interval allowance that exceeds the total allowance for the same event
    type is contradictory. Which rules carry both keys is exactly what their
    criteria schema says, so a new event rule is covered the day it is registered
    and no rule can be forgotten here.
    """
    criteria = _declared(descriptor.criteria_schema)
    if {"max_single_interval_seconds", "max_total_seconds"} <= criteria:
        return (("max_single_interval_seconds", "max_total_seconds"),)
    return ()


def _detects_candidate_intervals(descriptor: RuleDescriptor) -> bool:
    """True when a detection threshold must fit inside the accepted event length.

    A rule that detects events from ``min_candidate_duration_seconds`` and accepts
    them up to ``max_single_interval_seconds`` says: everything I am capable of
    reporting already passes. Which rules those are is again a property of the
    rule, not of a list kept in this module.
    """
    params = _declared(descriptor.params_schema)
    criteria = _declared(descriptor.criteria_schema)
    return "min_candidate_duration_seconds" in params and "max_single_interval_seconds" in criteria


def _check_cross_field(
    *,
    descriptor: RuleDescriptor,
    params: Mapping[str, Any],
    criteria: Mapping[str, Any],
    index: int,
    source: str,
) -> None:
    """Reject thresholds that contradict each other.

    Each of these patterns passes the fragment schemas on its own, then produces a
    rule that cannot fail, cannot pass, or fails for the wrong reason. That is a
    configuration bug, not a strict profile.
    """
    for lower, upper in _ORDERED_CRITERIA_PAIRS:
        if lower in criteria and upper in criteria and criteria[lower] > criteria[upper]:
            raise ProfileError(
                f"{lower}={criteria[lower]!r} is above {upper}={criteria[upper]!r}; "
                "no measurement can satisfy both",
                location=f"checks[{index}].criteria",
                source=source,
            )

    for lower, upper in _nested_bound_pairs(descriptor):
        if lower in criteria and upper in criteria and criteria[lower] > criteria[upper]:
            raise ProfileError(
                f"{lower}={criteria[lower]!r} exceeds {upper}={criteria[upper]!r}; "
                "a single event cannot be allowed longer than the total allowance",
                location=f"checks[{index}].criteria",
                source=source,
            )

    shape = _ORDERED_SHAPE.get(descriptor.rule_id)
    if shape is not None:
        larger, smaller = shape
        if larger in criteria and smaller in criteria and criteria[larger] < criteria[smaller]:
            raise ProfileError(
                f"{larger}={criteria[larger]!r} is below {smaller}={criteria[smaller]!r}; "
                "the long edge cannot be shorter than the short edge",
                location=f"checks[{index}].criteria",
                source=source,
            )

    if criteria and _detects_candidate_intervals(descriptor):
        detection = params.get("min_candidate_duration_seconds")
        tolerance = criteria.get("max_single_interval_seconds")
        if detection is not None and tolerance is not None and detection > tolerance:
            raise ProfileError(
                f"detection threshold min_candidate_duration_seconds={detection!r} is above "
                f"max_single_interval_seconds={tolerance!r}; every detected event would "
                "already pass, so the check can never fail",
                location=f"checks[{index}]",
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
            planned = PLANNED_RULES.get(rule_id)
            if planned is not None:
                hint = f" (planned for category {planned.category!r}: {planned.summary})"
            raise ProfileError(f"{exc}{hint}", location=location, source=source) from None

        declared_params = raw.get("params") or {}
        criteria = raw.get("criteria") or {}
        if not isinstance(declared_params, Mapping):
            raise ProfileError("params must be a mapping", location=location, source=source)
        if not isinstance(criteria, Mapping):
            raise ProfileError("criteria must be a mapping", location=location, source=source)

        if declared_params:
            _check_rule_fragment(
                rule_id=rule_id,
                field_name="params",
                value=declared_params,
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

        # Effective parameters: the reviewed defaults, overridden one key at a time.
        # Anything the registry declares without a default was already rejected at
        # import time, so the merged set is complete and copy-safe.
        effective_params: dict[str, Any] = dict(descriptor.default_params)
        effective_params.update(declared_params)

        _check_cross_field(
            descriptor=descriptor,
            params=effective_params,
            criteria=criteria,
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
                params=effective_params,
                criteria=dict(criteria),
                severity=severity,
                descriptor=descriptor,
                declared_params=dict(declared_params),
            )
        )

    _check_check_dependencies(resolved, source=source)
    return tuple(resolved)


def _check_check_dependencies(checks: list[ResolvedCheck], *, source: str) -> None:
    """A rule that consumes another rule's result needs that rule in the plan.

    Runtime capabilities are deliberately *not* checked here: a profile that runs
    one event rule alone is legitimate, and a missing stream is reported per check
    as ``not_applicable`` rather than turned into a configuration error.
    """
    planned = {check.rule_id for check in checks}
    for check in checks:
        for dependency in check.descriptor.check_dependencies:
            if dependency not in planned:
                raise ProfileError(
                    f"rule {check.rule_id!r} needs the result of {dependency!r}, which this "
                    "profile does not run",
                    location=f"checks[{check.rule_id}]",
                    source=source,
                )


def resolve_profile(
    document: Mapping[str, Any],
    *,
    source: str = "",
    registry: RuleRegistry = DEFAULT_REGISTRY,
    validator: Draft202012Validator | None = None,
) -> ResolvedProfile:
    """Run stages 2 and 3 over an already-parsed document."""
    validate_profile_document(document, source=source, validator=validator)
    checks = resolve_checks(document, source=source, registry=registry)

    # Hashes come from the document, never from file bytes: comments, key order and
    # the YAML/JSON choice must not change an identity.
    document_hash = profile_sha256(document)
    snapshot = EffectiveConfigSnapshot.build(
        profile_schema_version=str(document["profile_schema_version"]),
        checks=[check.to_dict() for check in checks],
        registry_digest=registry.digest,
    )
    config_hash = effective_config_sha256(snapshot.to_dict())

    return ResolvedProfile(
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
        registry_digest=registry.digest,
        snapshot=snapshot,
    )


def load_profile(
    path: str | Path,
    *,
    registry: RuleRegistry = DEFAULT_REGISTRY,
    validator: Draft202012Validator | None = None,
) -> ResolvedProfile:
    """Run all three stages over ``path`` and return a resolved profile."""
    profile_path = Path(path)
    source = str(profile_path)
    document = parse_profile_document(_read_text(profile_path), source=source)
    return resolve_profile(document, source=source, registry=registry, validator=validator)


__all__ = [
    "PROFILE_SCHEMA_PATH",
    "LoadedProfile",
    "ProfileError",
    "ResolvedCheck",
    "ResolvedProfile",
    "load_profile",
    "parse_profile_document",
    "profile_validator",
    "resolve_checks",
    "resolve_profile",
    "validate_profile_document",
]
