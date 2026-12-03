"""Turning a resolved profile into an execution plan.

Three translations happen here, and they are the reason this is a module rather
than a few lines in the runner:

* **check identity.** Each planned check gets a ``check_result_id`` derived from
  the asset and the rule, so two files that both run ``video.duration`` produce
  two unambiguous result ids;
* **FFmpeg settings.** The event rules share one analysis pass, so their
  parameters have to be merged into a single set of FFmpeg arguments. When a rule
  is absent from the profile its detector still runs (the analyzer is one pass),
  and its measurement is simply not reported;
* **capability detection.** Whether this FFmpeg build has ``blackdetect`` is a
  property of the machine, not of the profile, so it is asked once and passed
  down, rather than discovered by failing halfway through a decode.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from media_quality_lab.checks.context import CheckPlan
from media_quality_lab.checks.executors import RuntimeCapabilities
from media_quality_lab.rules.loader import ResolvedProfile
from media_quality_lab.rules.registry import DEFAULT_REGISTRY

BLACK_SCREEN_RULE = "video.black_screen"
FREEZE_RULE = "video.freeze"
BLUR_RULE = "video.blur"
SILENCE_RULE = "audio.silence"

#: Filters the analyzers need, in the order they need them. Video first: the
#: three video detectors run in one pass over the frames, the three audio ones in
#: another pass over the samples, and a build missing either group is a capability
#: fact the runner has to know before it starts decoding.
DETECTION_FILTERS = (
    "blackdetect",
    "freezedetect",
    "blurdetect",
    "ebur128",
    "astats",
    "silencedetect",
)

#: ``ffmpeg -filters`` rows look like ``" .S blackdetect  V->V  ..."``: a flags
#: column whose width varies between builds (2 or 3 characters), then the name.
_FILTER_LINE = re.compile(r"^\s*([TSC.]{2,3})\s+(\S+)(\s|$)")


@dataclass(frozen=True, slots=True)
class AnalysisSettings:
    """The FFmpeg arguments the shared analysis passes run with.

    Video and audio settings sit in one object because they come from one profile
    and travel together; they are handed to two different analyzers, which is why
    the kwargs are two methods rather than one.
    """

    black_pixel_threshold: float
    black_picture_ratio: float
    black_min_duration_seconds: float
    freeze_noise_threshold: float
    freeze_min_duration_seconds: float
    sample_fps: float
    silence_noise_threshold_db: float
    silence_min_duration_seconds: float

    def as_analyzer_kwargs(self) -> dict[str, float]:
        return {
            "black_pixel_threshold": self.black_pixel_threshold,
            "black_picture_ratio": self.black_picture_ratio,
            "black_min_duration": self.black_min_duration_seconds,
            "freeze_noise": self.freeze_noise_threshold,
            "freeze_min_duration": self.freeze_min_duration_seconds,
            "sample_fps": self.sample_fps,
        }

    def as_audio_analyzer_kwargs(self) -> dict[str, float]:
        return {
            "silence_noise_threshold_db": self.silence_noise_threshold_db,
            "silence_min_duration": self.silence_min_duration_seconds,
        }

    @property
    def filters(self) -> frozenset[str]:
        return frozenset(DETECTION_FILTERS)

    @classmethod
    def from_profile(cls, profile: ResolvedProfile) -> AnalysisSettings:
        """Merge the profile's event-rule parameters into one analyzer call.

        A rule the profile does not run keeps the registry default, because the
        analyzer runs both detection passes in one go; the resulting measurement
        is discarded rather than reported, so the extra work does not become an
        unplanned result.
        """
        black = _params(profile, BLACK_SCREEN_RULE)
        freeze = _params(profile, FREEZE_RULE)
        blur = _params(profile, BLUR_RULE)
        silence = _params(profile, SILENCE_RULE)
        interval = float(blur.get("sample_interval_seconds", 1.0))
        if interval <= 0:
            interval = 1.0
        return cls(
            black_pixel_threshold=float(black["black_pixel_threshold"]),
            black_picture_ratio=float(black["black_picture_ratio"]),
            black_min_duration_seconds=float(black["min_candidate_duration_seconds"]),
            freeze_noise_threshold=float(freeze["freeze_noise_threshold"]),
            freeze_min_duration_seconds=float(freeze["min_candidate_duration_seconds"]),
            sample_fps=1.0 / interval,
            silence_noise_threshold_db=float(silence["silence_noise_threshold_db"]),
            silence_min_duration_seconds=float(silence["min_candidate_duration_seconds"]),
        )


def _params(profile: ResolvedProfile, rule_id: str) -> Mapping[str, Any]:
    """Effective parameters for a rule, or the registry defaults if it is absent."""
    if rule_id in profile.rule_ids:
        return profile.check(rule_id).params
    return DEFAULT_REGISTRY.get(rule_id).default_params


def build_plans(profile: ResolvedProfile, asset_id: str) -> list[CheckPlan]:
    """One plan per check in the profile, in authored order."""
    return [
        CheckPlan(check=check, check_result_id=f"{asset_id}.{check.rule_id}")
        for check in profile.checks
    ]


def detect_capabilities(
    ffmpeg_path: str | Path,
    *,
    timeout: float = 30.0,
) -> RuntimeCapabilities:
    """Ask FFmpeg which filters this build actually ships.

    Failing to ask is not the same as "no filters": an unreadable filter list
    means the toolchain itself could not be used, which blocks the event rules
    with an infrastructure reason instead of claiming the build lacks support.
    """
    try:
        result = subprocess.run(
            [str(ffmpeg_path), "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return RuntimeCapabilities(analysis_available=False)

    if result.returncode != 0:
        return RuntimeCapabilities(analysis_available=False)

    return RuntimeCapabilities(
        analysis_available=True,
        ffmpeg_filters=parse_filter_names(result.stdout or ""),
    )


def parse_filter_names(text: str) -> frozenset[str]:
    """Filter names from the table ``ffmpeg -filters`` prints."""
    names = set()
    for line in text.splitlines():
        match = _FILTER_LINE.match(line)
        if match:
            names.add(match.group(2))
    return frozenset(names)


#: Probe fields worth keeping in the report. An allow-list rather than a
#: deny-list: the raw probe payload contains absolute paths, and a report must
#: never carry one.
_MEDIA_FIELDS = (
    "format",
    "duration",
    "size",
    "bit_rate",
    "has_video",
    "has_audio",
    "video_codec",
    "width",
    "height",
    "fps",
    "fps_source",
    "pixel_format",
    "video_bit_rate",
    "audio_codec",
    "sample_rate",
    "channels",
    "video_stream_count",
    "audio_stream_count",
)


def media_summary(probe: Mapping[str, Any]) -> dict[str, Any]:
    """The subset of a probe result that is safe and useful to persist."""
    summary: dict[str, Any] = {}
    for name in _MEDIA_FIELDS:
        if name in probe and probe[name] is not None:
            summary[name] = probe[name]
    streams: dict[str, Any] = {}
    for name in ("video_streams_json", "audio_streams_json"):
        raw = probe.get(name)
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except ValueError:
            continue
        if parsed:
            streams[name.replace("_streams_json", "_streams")] = parsed
    if streams:
        summary.update(streams)
    return summary
