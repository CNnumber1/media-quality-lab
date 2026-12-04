"""Rule registry package.

Two entry points matter:

* :data:`DEFAULT_REGISTRY` resolves a ``rule_id`` into executable metadata.
* :func:`load_profile` runs the three loading stages (parse, schema, semantic)
  over a profile file and returns a :class:`ResolvedProfile`.
"""

from __future__ import annotations

from .canonical import (
    CanonicalJSONError,
    canonical_json,
    effective_config_sha256,
    profile_sha256,
    sha256_hex,
    verify_effective_config_sha256,
)
from .loader import (
    PROFILE_SCHEMA_PATH,
    LoadedProfile,
    ProfileError,
    ResolvedCheck,
    ResolvedProfile,
    load_profile,
    parse_profile_document,
    profile_validator,
    resolve_checks,
    resolve_profile,
    validate_profile_document,
)
from .registry import (
    DEFAULT_REGISTRY,
    FFMPEG_FILTER_PREFIX,
    MEASUREMENT_CAVEATS,
    OVERRIDABLE_SEVERITIES,
    PLANNED_RULES,
    RUNTIME_CAPABILITIES,
    RuleDescriptor,
    RuleError,
    RuleRegistry,
    UnknownRuleError,
)

__all__ = [
    "DEFAULT_REGISTRY",
    "FFMPEG_FILTER_PREFIX",
    "MEASUREMENT_CAVEATS",
    "RUNTIME_CAPABILITIES",
    "CanonicalJSONError",
    "canonical_json",
    "effective_config_sha256",
    "profile_sha256",
    "sha256_hex",
    "verify_effective_config_sha256",
    "OVERRIDABLE_SEVERITIES",
    "PLANNED_RULES",
    "PROFILE_SCHEMA_PATH",
    "LoadedProfile",
    "ProfileError",
    "ResolvedCheck",
    "ResolvedProfile",
    "RuleDescriptor",
    "RuleError",
    "RuleRegistry",
    "UnknownRuleError",
    "load_profile",
    "parse_profile_document",
    "profile_validator",
    "resolve_checks",
    "resolve_profile",
    "validate_profile_document",
]
