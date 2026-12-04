"""``profile validate``: can this profile be executed as written?

A profile can be wrong in three ways, and only the third one is interesting:
unreadable, structurally malformed, or *meaningfully* inconsistent. The loader
already separates those three stages; this command only consumes its result and
narrates it, so validation logic is never duplicated here.

The narration answers three questions a reviewer actually asks before trusting a
report:

* what will run - every ``rule_id`` in execution order;
* how it will run - the effective parameter set, with registry-supplied values
  marked as such rather than silently blended in;
* what counts as a failure - the criteria plus the severity that will be used.

Nothing is decoded. That is deliberate: the command must be runnable in CI, on a
reviewer's laptop, and on a host without FFmpeg, and it must never fail for a
reason that has nothing to do with the profile. Exit codes follow the CLI-wide
scheme: ``0`` valid, ``2`` configuration error. Codes ``1`` and ``3`` describe
the outcome of an actual inspection and arrive with that command.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

from ..rules import ProfileError, ResolvedCheck, ResolvedProfile, load_profile

#: The profile loaded and describes a run that can happen.
EXIT_OK = 0
#: The profile cannot be executed: unreadable, malformed, or self-contradicting.
EXIT_CONFIG_ERROR = 2

_LABEL_WIDTH = 25  # len("effective_config_sha256") + 2, so the longest label still breathes
_FIELD_INDENT = 2
_DETAIL_INDENT = "    "


def _render_value(value: Any) -> str:
    """Config values are shown as JSON so a float stays a float, not a guess."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _render_pairs(
    values: Mapping[str, Any],
    *,
    defaulted: frozenset[str] = frozenset(),
) -> str:
    """``key=value`` list, sorted, with registry-supplied keys marked ``(default)``.

    The marker is the point: "0.5 because I chose it" and "0.5 because the registry
    says so" produce the same effective hash input but very different reviews.
    """
    if not values:
        return "none"
    parts = []
    for key in sorted(values):
        suffix = " (default)" if key in defaulted else ""
        parts.append(f"{key}={_render_value(values[key])}{suffix}")
    return ", ".join(parts)


def _field(lines: list[str], label: str, value: str) -> None:
    lines.append(" " * _FIELD_INDENT + label.ljust(_LABEL_WIDTH) + value)


def _format_check(lines: list[str], index: int, check: ResolvedCheck) -> None:
    lines.append(f"  {index:>2}. {check.rule_id}  [{check.category}]  severity={check.severity.value}")
    lines.append(
        f"{_DETAIL_INDENT}params:   "
        + _render_pairs(check.params, defaulted=frozenset(check.defaulted_keys))
    )
    lines.append(f"{_DETAIL_INDENT}criteria: " + _render_pairs(check.criteria))
    if check.descriptor.runtime_prerequisites:
        lines.append(
            f"{_DETAIL_INDENT}runtime:  " + ", ".join(check.descriptor.runtime_prerequisites)
        )
    if check.descriptor.check_dependencies:
        lines.append(
            f"{_DETAIL_INDENT}needs:    " + ", ".join(check.descriptor.check_dependencies)
        )
    if check.descriptor.measurement_caveats:
        lines.append(
            f"{_DETAIL_INDENT}assumes:  " + ", ".join(check.descriptor.measurement_caveats)
        )


def format_validation(profile: ResolvedProfile, *, source: str = "") -> str:
    """Render a resolved profile as the report a reviewer reads."""
    lines: list[str] = [f"profile: {source or profile.source_path or '<profile>'}", ""]

    lines.append("Profile")
    _field(lines, "profile_id", profile.profile_id)
    _field(lines, "profile_version", profile.profile_version)
    _field(lines, "profile_schema_version", profile.profile_schema_version)
    if profile.name:
        _field(lines, "name", profile.name)
    if profile.description:
        _field(lines, "description", profile.description)
    lines.append("")

    lines.append("Identity")
    _field(lines, "profile_sha256", profile.profile_sha256)
    _field(lines, "effective_config_sha256", profile.effective_config_sha256)
    _field(lines, "registry_digest", profile.registry_digest)
    lines.append("")

    lines.append(f"Resolved checks ({len(profile.checks)})")
    for index, check in enumerate(profile.checks, start=1):
        _format_check(lines, index, check)
        lines.append("")

    severities = Counter(check.severity.value for check in profile.checks)
    lines.append("Summary")
    _field(lines, "checks", str(len(profile.checks)))
    _field(lines, "severity", ", ".join(f"{name}={count}" for name, count in sorted(severities.items())))
    _field(lines, "decoding", "not required (this command reads configuration only)")
    return "\n".join(lines)


def run_validate(
    profile_path: str | Path,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Validate one profile file and print what it would do. Returns an exit code."""
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr

    try:
        profile = load_profile(profile_path)
    except ProfileError as error:
        print(f"profile validate: FAILED: {profile_path}", file=err)
        print(f"  {error}", file=err)
        print("  nothing was inspected; fix the entry above and run again", file=err)
        return EXIT_CONFIG_ERROR

    print(format_validation(profile, source=str(profile_path)), file=out)
    return EXIT_OK


__all__ = [
    "EXIT_CONFIG_ERROR",
    "EXIT_OK",
    "format_validation",
    "run_validate",
]
