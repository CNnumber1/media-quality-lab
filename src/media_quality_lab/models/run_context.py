"""How to identify and reproduce one run.

Two hashes are recorded on purpose:

* ``profile_sha256`` says which business specification was selected.
* ``effective_config_sha256`` says what actually executed once CLI overrides
  were applied.

Recording only one of them makes "the report changed" ambiguous: either the
profile changed or the invocation did, and the two need different answers. This
is contract clause B3 / defect G6.

S1-4.2B: ``effective_config_snapshot`` is the exact preimage of
``effective_config_sha256`` - a closed structure (schema version, resolved checks,
registry digest) rather than the whole profile document. It is required, never
null, so "recompute the digest from the report" is always a well-posed question.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from media_quality_lab.models.effective_config_snapshot import EffectiveConfigSnapshot
from media_quality_lab.models.enums import ModelError
from media_quality_lab.models.profile_ref import ProfileRef, ensure_sha256


def parse_timestamp(value: str, field: str) -> datetime:
    """Parse an ISO-8601 timestamp, accepting a trailing ``Z`` on Python 3.10."""
    if not isinstance(value, str) or not value:
        raise ModelError(f"{field} must be an ISO-8601 timestamp")
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        return datetime.fromisoformat(text)
    except ValueError as exc:
        raise ModelError(f"{field} is not a valid ISO-8601 timestamp: {value!r}") from exc


@dataclass(slots=True)
class Application:
    """The tool that produced the report, so reports stay attributable."""

    name: str
    version: str

    def __post_init__(self) -> None:
        if not self.name or not self.version:
            raise ModelError("application name and version must not be empty")

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "version": self.version}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Application:
        return cls(name=payload["name"], version=payload["version"])


@dataclass(slots=True)
class Toolchain:
    """External binaries whose behaviour the measurements depend on."""

    ffmpeg: str
    ffprobe: str
    python: str

    def __post_init__(self) -> None:
        for name in ("ffmpeg", "ffprobe", "python"):
            if not getattr(self, name):
                raise ModelError(f"toolchain.{name} must not be empty")

    def to_dict(self) -> dict[str, str]:
        return {"ffmpeg": self.ffmpeg, "ffprobe": self.ffprobe, "python": self.python}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Toolchain:
        return cls(
            ffmpeg=payload["ffmpeg"],
            ffprobe=payload["ffprobe"],
            python=payload["python"],
        )


@dataclass(slots=True)
class RunContext:
    """Run identity plus everything needed to reproduce it."""

    run_id: str
    started_at: str
    application: Application
    toolchain: Toolchain
    profile_ref: ProfileRef
    effective_config_sha256: str
    effective_config_snapshot: EffectiveConfigSnapshot
    finished_at: str | None = None
    runtime: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ModelError("run_id must not be empty")
        started = parse_timestamp(self.started_at, "started_at")
        if self.finished_at is not None:
            finished = parse_timestamp(self.finished_at, "finished_at")
            if finished < started:
                raise ModelError("finished_at must not be earlier than started_at")
        ensure_sha256(self.effective_config_sha256, "effective_config_sha256")
        if self.effective_config_snapshot is None:
            raise ModelError("effective_config_snapshot must not be null")
        if not isinstance(self.effective_config_snapshot, EffectiveConfigSnapshot):
            raise ModelError(
                "effective_config_snapshot must be an EffectiveConfigSnapshot, "
                f"got {type(self.effective_config_snapshot).__name__}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "application": self.application.to_dict(),
            "toolchain": self.toolchain.to_dict(),
            "profile_ref": self.profile_ref.to_dict(),
            "effective_config_sha256": self.effective_config_sha256,
            "effective_config_snapshot": self.effective_config_snapshot.to_dict(),
            "runtime": self.runtime,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RunContext:
        if "effective_config_snapshot" not in payload:
            raise ModelError("context.effective_config_snapshot is required")
        return cls(
            run_id=payload["run_id"],
            started_at=payload["started_at"],
            finished_at=payload.get("finished_at"),
            application=Application.from_dict(payload["application"]),
            toolchain=Toolchain.from_dict(payload["toolchain"]),
            profile_ref=ProfileRef.from_dict(payload["profile_ref"]),
            effective_config_sha256=payload["effective_config_sha256"],
            effective_config_snapshot=EffectiveConfigSnapshot.from_dict(
                payload["effective_config_snapshot"]
            ),
            runtime=payload.get("runtime"),
        )


def utc_now_iso() -> str:
    """Current UTC time in the format the model expects."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
