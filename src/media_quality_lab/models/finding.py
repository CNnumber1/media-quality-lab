"""Reportable problems.

A finding is one instance of a problem worth telling a human about, not one
measurement. ``visual.freeze`` on a clip with three frozen segments produces one
check result, several measurements and three findings, each pointing at the
measurement that justifies it.

A finding deliberately does not store ``asset_id`` or ``check_result_id``: it is
already nested inside them, so repeating the parent identity only creates room
for the nested copy and the recorded copy to disagree.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from media_quality_lab.models.enums import ModelError, Severity, coerce_severity

MESSAGE_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


@dataclass(slots=True)
class Finding:
    """One problem instance, linked to the measurements that evidence it."""

    finding_id: str
    severity: Severity | str
    message_code: str
    message: str
    measurement_refs: list[str] = field(default_factory=list)
    evidence_refs: list[str] = field(default_factory=list)
    related_finding_ids: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.finding_id:
            raise ModelError("finding_id must not be empty")
        self.severity = coerce_severity(self.severity)
        if not MESSAGE_CODE_RE.match(self.message_code or ""):
            raise ModelError(
                f"message_code must be an upper-case stable code, got {self.message_code!r}"
            )
        if not self.message:
            raise ModelError(
                f"finding {self.finding_id} must carry a human-readable message"
            )
        for name in ("measurement_refs", "evidence_refs", "related_finding_ids"):
            refs = getattr(self, name)
            if len(set(refs)) != len(refs):
                raise ModelError(f"finding {self.finding_id} repeats an entry in {name}")
        if self.finding_id in self.related_finding_ids:
            raise ModelError(f"finding {self.finding_id} cannot relate to itself")

    def to_dict(self) -> dict[str, Any]:
        return {
            "finding_id": self.finding_id,
            "severity": self.severity.value,
            "message_code": self.message_code,
            "message": self.message,
            "measurement_refs": list(self.measurement_refs),
            "evidence_refs": list(self.evidence_refs),
            "related_finding_ids": list(self.related_finding_ids),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Finding:
        return cls(
            finding_id=payload["finding_id"],
            severity=payload["severity"],
            message_code=payload["message_code"],
            message=payload["message"],
            measurement_refs=list(payload.get("measurement_refs") or []),
            evidence_refs=list(payload.get("evidence_refs") or []),
            related_finding_ids=list(payload.get("related_finding_ids") or []),
        )
