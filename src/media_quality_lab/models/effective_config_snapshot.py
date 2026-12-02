"""The effective configuration snapshot: the exact preimage of the config hash.

S1-4.2B. Until now ``context.effective_config_snapshot`` was
``ResolvedProfile.to_dict()`` - a superset of what the hash actually covers. It
carried prose (``name``, ``description``, ``notes``), document identity
(``profile_id``, ``profile_version``, ``profile_sha256``) and per-check
bookkeeping (``category``, ``declared_params``). Recomputing
``effective_config_sha256`` from such a snapshot required knowing this package's
private projection rules, so the report could only be verified by the tool that
wrote it.

The snapshot *is* that projection now, and nothing else: canonicalise it with
RFC 8785 JCS, hash the result with SHA-256, and the digest recorded in
``context.effective_config_sha256`` has to come out. Two consequences are
deliberate:

* ``checks`` is sorted by ``rule_id`` here, once, so the hash function no longer
  keeps a second ordering rule of its own.
* Fields that do not participate in the hash are refused rather than ignored. A
  snapshot that quietly carried ``notes`` would still hash correctly, but it would
  imply that prose is part of the effective configuration.

``registry_digest`` stays inside the snapshot because a resolved parameter is only
meaningful together with the registry that resolved it: changing a default in code
must move the hash even when the profile text is untouched.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, ClassVar

from media_quality_lab.models.enums import ModelError, Severity

#: Fields of one snapshot check, in the order they are written to the report.
CHECK_FIELDS: tuple[str, ...] = ("rule_id", "params", "criteria", "severity")

#: Fields of the snapshot itself.
SNAPSHOT_FIELDS: tuple[str, ...] = (
    "profile_schema_version",
    "checks",
    "registry_digest",
)

#: Names that must never appear inside a snapshot: they are real report content
#: elsewhere, and their presence here would blur what the hash covers.
FORBIDDEN_FIELDS: frozenset[str] = frozenset(
    {
        "profile_id",
        "profile_version",
        "profile_sha256",
        "effective_config_sha256",
        "name",
        "description",
        "notes",
        "category",
        "declared_params",
        "overrides",
    }
)


def _require_text(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ModelError(f"{field_name} must be a non-empty string")
    return value


def _require_mapping(value: Any, field_name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ModelError(f"{field_name} must be an object, got {type(value).__name__}")
    for key in value:
        if not isinstance(key, str):
            raise ModelError(f"{field_name} keys must be strings")
    return dict(value)


def _reject_unknown(payload: Mapping[str, Any], allowed: Sequence[str], where: str) -> None:
    unknown = sorted(set(payload) - set(allowed))
    if unknown:
        raise ModelError(f"{where} has unknown field(s): {', '.join(unknown)}")


def _require_all(payload: Mapping[str, Any], required: Sequence[str], where: str) -> None:
    missing = [name for name in required if name not in payload]
    if missing:
        raise ModelError(f"{where} is missing required field(s): {', '.join(missing)}")


@dataclass(frozen=True, slots=True)
class EffectiveConfigCheck:
    """One ``checks[]`` entry as the hash sees it.

    ``params`` and ``criteria`` stay free-form maps on purpose: different rules
    carry genuinely different parameters, so the closed part of the contract is the
    set of keys around them, not their contents.
    """

    rule_id: str
    params: Mapping[str, Any] = field(default_factory=dict)
    criteria: Mapping[str, Any] = field(default_factory=dict)
    severity: str = "error"

    def __post_init__(self) -> None:
        object.__setattr__(self, "rule_id", _require_text(self.rule_id, "checks[].rule_id"))
        object.__setattr__(
            self, "params", MappingProxyType(_require_mapping(self.params, "checks[].params"))
        )
        object.__setattr__(
            self,
            "criteria",
            MappingProxyType(_require_mapping(self.criteria, "checks[].criteria")),
        )
        severity = _require_text(self.severity, "checks[].severity")
        if severity not in {member.value for member in Severity}:
            raise ModelError(
                f"checks[].severity must be one of "
                f"{sorted(member.value for member in Severity)}, got {severity!r}"
            )
        object.__setattr__(self, "severity", severity)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "params": dict(self.params),
            "criteria": dict(self.criteria),
            "severity": self.severity,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> EffectiveConfigCheck:
        where = f"effective_config_snapshot.checks[{payload.get('rule_id', '?')!r}]"
        if not isinstance(payload, Mapping):
            raise ModelError(f"{where} must be an object")
        _reject_unknown(payload, CHECK_FIELDS, where)
        _require_all(payload, CHECK_FIELDS, where)
        return cls(
            rule_id=payload["rule_id"],
            params=payload["params"],
            criteria=payload["criteria"],
            severity=payload["severity"],
        )


@dataclass(frozen=True, slots=True)
class EffectiveConfigSnapshot:
    """What the evaluator consumed, in canonical form."""

    profile_schema_version: str
    checks: tuple[EffectiveConfigCheck, ...] = ()
    registry_digest: str = ""

    #: Declaration order for readers; ``to_dict`` emits exactly this.
    _FIELDS: ClassVar[tuple[str, ...]] = SNAPSHOT_FIELDS

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "profile_schema_version",
            _require_text(self.profile_schema_version, "profile_schema_version"),
        )
        object.__setattr__(
            self, "registry_digest", _require_text(self.registry_digest, "registry_digest")
        )
        checks = tuple(self.checks)
        for position, check in enumerate(checks):
            if not isinstance(check, EffectiveConfigCheck):
                raise ModelError(
                    f"checks[{position}] must be an EffectiveConfigCheck, "
                    f"got {type(check).__name__}"
                )
        ordered = tuple(sorted(checks, key=lambda item: item.rule_id))
        seen: set[str] = set()
        for check in ordered:
            if check.rule_id in seen:
                raise ModelError(f"duplicate rule_id in snapshot: {check.rule_id!r}")
            seen.add(check.rule_id)
        object.__setattr__(self, "checks", ordered)

    @property
    def rule_ids(self) -> tuple[str, ...]:
        return tuple(check.rule_id for check in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_schema_version": self.profile_schema_version,
            "checks": [check.to_dict() for check in self.checks],
            "registry_digest": self.registry_digest,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> EffectiveConfigSnapshot:
        where = "effective_config_snapshot"
        if not isinstance(payload, Mapping):
            raise ModelError(f"{where} must be an object, got {type(payload).__name__}")
        forbidden = sorted(set(payload) & FORBIDDEN_FIELDS)
        if forbidden:
            raise ModelError(
                f"{where} must not carry field(s) outside the hash preimage: "
                f"{', '.join(forbidden)}"
            )
        _reject_unknown(payload, SNAPSHOT_FIELDS, where)
        _require_all(payload, SNAPSHOT_FIELDS, where)

        raw_checks = payload["checks"]
        if not isinstance(raw_checks, Sequence) or isinstance(raw_checks, (str, bytes)):
            raise ModelError(f"{where}.checks must be an array")
        return cls(
            profile_schema_version=payload["profile_schema_version"],
            checks=tuple(EffectiveConfigCheck.from_dict(item) for item in raw_checks),
            registry_digest=payload["registry_digest"],
        )

    @classmethod
    def build(
        cls,
        *,
        profile_schema_version: str,
        checks: Sequence[Mapping[str, Any]],
        registry_digest: str,
    ) -> EffectiveConfigSnapshot:
        """Project resolved checks onto the four fields the hash covers.

        Input may be richer than the snapshot - resolved checks also carry
        ``category`` and ``declared_params`` - and that extra information is dropped
        here, once, instead of in the hash function.
        """
        projected = []
        for position, check in enumerate(checks):
            if not isinstance(check, Mapping):
                raise ModelError(f"checks[{position}] must be an object")
            _require_all(check, CHECK_FIELDS, f"checks[{position}]")
            projected.append(
                EffectiveConfigCheck(
                    rule_id=check["rule_id"],
                    params=check["params"] or {},
                    criteria=check["criteria"] or {},
                    severity=check["severity"],
                )
            )
        return cls(
            profile_schema_version=profile_schema_version,
            checks=tuple(projected),
            registry_digest=registry_digest,
        )


__all__ = [
    "CHECK_FIELDS",
    "FORBIDDEN_FIELDS",
    "SNAPSHOT_FIELDS",
    "EffectiveConfigCheck",
    "EffectiveConfigSnapshot",
]
