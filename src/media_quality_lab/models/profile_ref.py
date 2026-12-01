"""Identity of the quality profile that drove a run.

S1-1 freezes identity only: which profile, which version, which schema version
and a hash of the normalised content. The rule fields themselves are S1-2.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from media_quality_lab.models.enums import ModelError

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


def ensure_sha256(value: str, field: str) -> None:
    """Validate a lower-case hex SHA-256 digest."""
    if not isinstance(value, str) or not SHA256_RE.match(value):
        raise ModelError(f"{field} must be a 64-character lower-case hex SHA-256")


@dataclass(slots=True)
class ProfileRef:
    """Reference to the profile selected for this run."""

    profile_id: str
    profile_version: str
    profile_schema_version: str
    profile_sha256: str
    name: str | None = None
    description: str | None = None

    def __post_init__(self) -> None:
        if not self.profile_id:
            raise ModelError("profile_id must not be empty")
        if not SEMVER_RE.match(self.profile_version):
            raise ModelError(
                f"profile_version must look like MAJOR.MINOR.PATCH, got {self.profile_version!r}"
            )
        if not self.profile_schema_version:
            raise ModelError("profile_schema_version must not be empty")
        ensure_sha256(self.profile_sha256, "profile_sha256")

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "profile_id": self.profile_id,
            "profile_version": self.profile_version,
            "profile_schema_version": self.profile_schema_version,
            "profile_sha256": self.profile_sha256,
        }
        if self.name is not None:
            payload["name"] = self.name
        if self.description is not None:
            payload["description"] = self.description
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ProfileRef:
        return cls(
            profile_id=payload["profile_id"],
            profile_version=payload["profile_version"],
            profile_schema_version=payload["profile_schema_version"],
            profile_sha256=payload["profile_sha256"],
            name=payload.get("name"),
            description=payload.get("description"),
        )
