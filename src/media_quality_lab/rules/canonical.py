"""Canonical JSON (RFC 8785 JCS) and the two profile hashes.

Two hashes, not one, because they answer different questions:

``profile_sha256``
    "Which document was this?" It covers everything a reviewer could change -
    name, description, notes and the checks - so a typo fix in a note is visible.

``effective_config_sha256``
    "Which settings produced this report?" It covers only what the evaluator
    actually consumed: the resolved checks, sorted by ``rule_id`` and stripped of
    prose. Editing a comment in a profile does not make two reports incomparable,
    while changing a threshold does.

``profile_ref`` carries the identity fields, so they are not repeated inside the
effective config.

The JCS implementation is a subset with an explicit boundary: RFC 8785 number
formatting is ECMAScript ``Number::toString``, which differs from Python's
``repr`` for integral floats (``1.0`` vs ``1``) and for magnitudes below 1e-6 or
at/above 1e21. Those cases are normalised here; NaN and the infinities, which JCS
forbids, raise instead of silently becoming ``NaN``.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

#: Exponent bounds from ECMAScript's Number::toString.
_LOWER_EXPONENT_BOUND = -6
_UPPER_EXPONENT_BOUND = 21


class CanonicalJSONError(ValueError):
    """A value could not be represented in canonical JSON."""


def _es_number(value: float) -> str:
    """Format a float the way ECMAScript does (the subset JCS needs)."""
    if math.isnan(value) or math.isinf(value):
        raise CanonicalJSONError("NaN and Infinity are not valid JSON numbers")
    if value == 0:
        return "0"

    sign = "-" if value < 0 else ""
    digits_tuple = Decimal(repr(abs(value))).as_tuple()
    digits = list(digits_tuple.digits)
    exponent = digits_tuple.exponent
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
        exponent += 1

    digit_string = "".join(str(digit) for digit in digits)
    count = len(digit_string)
    point = exponent + count  # value == 0.<digits> * 10**point

    if count <= point <= _UPPER_EXPONENT_BOUND:
        return sign + digit_string + "0" * (point - count)
    if 0 < point <= _UPPER_EXPONENT_BOUND:
        return sign + digit_string[:point] + "." + digit_string[point:]
    if _LOWER_EXPONENT_BOUND < point <= 0:
        return sign + "0." + "0" * (-point) + digit_string
    mantissa = digit_string[0] + ("." + digit_string[1:] if len(digit_string) > 1 else "")
    return sign + mantissa + "e" + (f"+{point - 1}" if point - 1 >= 0 else f"-{abs(point - 1)}")


def _sort_key(key: str) -> bytes:
    """RFC 8785 sorts object keys by their UTF-16 code units."""
    return key.encode("utf-16-be")


def _encode(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        # RFC 8785 operates on UTF-8 text. A lone surrogate cannot be encoded as
        # UTF-8, so it must be refused rather than escaped into "\ud800": two
        # strings that differ only in an unpaired surrogate must never hash alike
        # by accident, and a report that cannot be encoded is not a valid report.
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise CanonicalJSONError(
                f"string contains an unpaired surrogate and cannot be encoded as UTF-8: {exc}"
            ) from None
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _es_number(value)
    if isinstance(value, Mapping):
        for key in value:
            if not isinstance(key, str):
                raise CanonicalJSONError(f"object keys must be strings, got {type(key).__name__}")
        items = sorted(value.items(), key=lambda item: _sort_key(item[0]))
        inner = ",".join(f"{json.dumps(key, ensure_ascii=False)}:{_encode(item)}" for key, item in items)
        return "{" + inner + "}"
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return "[" + ",".join(_encode(item) for item in value) + "]"
    raise CanonicalJSONError(f"{type(value).__name__} has no canonical JSON form")


def canonical_json(value: Any) -> str:
    """Return ``value`` as RFC 8785 canonical JSON."""
    return _encode(value)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _ordered_checks(checks: Sequence[Mapping[str, Any]]) -> list[dict]:
    ordered = []
    for check in sorted(checks, key=lambda item: item["rule_id"]):
        ordered.append(
            {
                "rule_id": check["rule_id"],
                "params": dict(check.get("params") or {}),
                "criteria": dict(check.get("criteria") or {}),
                "severity": check.get("severity"),
            }
        )
    return ordered


def profile_sha256(document: Mapping[str, Any]) -> str:
    """Hash the whole authored document, independent of ``checks`` order.

    ``checks`` is sorted by ``rule_id`` first: two profiles that differ only in
    the order of their checks configure the same run, so they must hash the same.
    """
    canonical_document: dict[str, Any] = dict(document)
    raw_checks = document.get("checks")
    if isinstance(raw_checks, list):
        canonical_document["checks"] = sorted(
            raw_checks,
            key=lambda item: item.get("rule_id", "") if isinstance(item, Mapping) else "",
        )
    return sha256_hex(canonical_json(canonical_document))


def effective_config_sha256(
    *,
    profile_schema_version: str,
    checks: Sequence[Mapping[str, Any]],
    registry_digest: str = "",
) -> str:
    """Hash only what the evaluator consumes: resolved checks with their severity.

    ``registry_digest`` is included because a resolved parameter is only meaningful
    together with the registry that resolved it: if a default value changes in
    code, every report produced afterwards must hash differently even when the
    profile text is untouched. Code and tool versions are traced separately in
    ``RunContext``; this hash covers configuration, not builds.
    """
    payload: dict[str, Any] = {
        "profile_schema_version": profile_schema_version,
        "checks": _ordered_checks(checks),
    }
    if registry_digest:
        payload["registry_digest"] = registry_digest
    return sha256_hex(canonical_json(payload))


__all__ = [
    "CanonicalJSONError",
    "canonical_json",
    "effective_config_sha256",
    "profile_sha256",
    "sha256_hex",
]
