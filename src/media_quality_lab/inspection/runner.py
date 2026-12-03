"""Run one profile over one input directory.

The runner is the only place that knows the order of operations, and the order
matters for what a failure means:

1. resolve the profile - a bad profile stops here, before FFmpeg is even
   looked for, and no media is touched;
2. refuse rules this build cannot execute - a rule with no executor is a build
   defect, not a per-asset result, so it cannot be reported as a value;
3. scan the input and refuse an empty batch - "no videos" is a usage problem,
   not a clean run;
4. load and verify the toolchain, then ask what this FFmpeg can do;
5. inspect each asset, sharing one probe and one analysis pass between every
   check that needs them;
6. aggregate the verdict and decide the exit code.

Nothing in this path reads ``config/quality_rules.json``.
"""

from __future__ import annotations

import hashlib
import platform
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from media_quality_lab.analysis.audio_analyzer import analyze_audio
from media_quality_lab.analysis.video_analyzer import analyze_video
from media_quality_lab.checks.context import ExecutionContext, PrerequisiteUnavailable
from media_quality_lab.checks.executors import RuntimeCapabilities, run_plan, supported_rule_ids
from media_quality_lab.core.probe import probe_video
from media_quality_lab.core.scanner import scan_videos
from media_quality_lab.core.toolchain import load_toolchain, verify_toolchain
from media_quality_lab.inspection.plan import (
    AnalysisSettings,
    build_plans,
    detect_capabilities,
    media_summary,
)
from media_quality_lab.inspection.verdict import asset_verdict, run_verdict
from media_quality_lab.models import (
    Application,
    AssetResult,
    CheckResult,
    Coverage,
    ProfileRef,
    RunContext,
    RunReport,
    Severity,
    Toolchain,
    utc_now_iso,
)
from media_quality_lab.models.enums import EvaluationStatus, ExecutionStatus
from media_quality_lab.rules.loader import ResolvedProfile, load_profile

EXIT_OK = 0
EXIT_QUALITY_FAIL = 1
EXIT_CONFIG_ERROR = 2
EXIT_INCOMPLETE = 3

_CHUNK = 1024 * 1024


class InspectionError(RuntimeError):
    """A run that cannot start, carrying the exit code it deserves."""

    def __init__(self, message: str, *, exit_code: int) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


@dataclass(slots=True)
class InspectionOutcome:
    """What a run produced, independent of where it is written."""

    report: RunReport
    exit_code: int
    notes: list[str] = field(default_factory=list)

    @property
    def findings_by_severity(self) -> dict[str, int]:
        counts = {severity.value: 0 for severity in Severity}
        for asset in self.report.assets:
            for check in asset.checks:
                for finding in check.findings:
                    counts[finding.severity.value] += 1
        return counts


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _display_name(path: Path, input_dir: Path) -> str:
    """A report-safe name: relative to the input directory, POSIX separators."""
    try:
        relative = path.resolve().relative_to(input_dir.resolve())
    except ValueError:
        relative = Path(path.name)
    return relative.as_posix()


def _default_run_id(now: datetime | None = None) -> str:
    moment = now or datetime.now(timezone.utc)
    return f"run-{moment.strftime('%Y%m%d-%H%M%S')}"


def _application() -> Application:
    from media_quality_lab import __version__

    return Application(name="media-quality-lab", version=__version__)


def _profile_ref(profile: ResolvedProfile) -> ProfileRef:
    return ProfileRef(
        profile_id=profile.profile_id,
        profile_version=profile.profile_version,
        profile_schema_version=profile.profile_schema_version,
        profile_sha256=profile.profile_sha256,
        name=profile.name or None,
        description=profile.description or None,
    )


def _inspect_asset(
    *,
    asset_id: str,
    path: Path,
    display_name: str,
    profile: ResolvedProfile,
    settings: AnalysisSettings,
    capabilities: RuntimeCapabilities,
    ffmpeg_path: Path,
    ffprobe_path: Path,
    notes: list[str],
) -> AssetResult:
    probe_cache: dict[str, object] = {}

    def probe_once() -> dict[str, object]:
        """One probe per asset, shared by the context and the audio analyzer.

        The audio analyzer needs the container duration to tell a trailing
        silence from an internal one, and asking FFprobe a second time for a
        number already on its way would be waste. The cache also keeps the probe
        lazy: an asset whose profile asks no audio and no probe rule never
        starts FFprobe at all.
        """
        if not probe_cache:
            probe_cache["value"] = probe_video(path, ffprobe_path=ffprobe_path)
        return probe_cache["value"]  # type: ignore[return-value]

    def analyze_audio_track() -> dict[str, object]:
        duration = probe_once().get("duration")
        return analyze_audio(
            path,
            ffmpeg_path,
            duration_seconds=float(duration) if duration is not None else None,
            **settings.as_audio_analyzer_kwargs(),
        )

    context = ExecutionContext(
        display_name=display_name,
        probe_provider=probe_once,
        analysis_provider=lambda: analyze_video(
            path, ffmpeg_path, **settings.as_analyzer_kwargs()
        ),
        audio_analysis_provider=analyze_audio_track,
    )

    checks: list[CheckResult] = []
    for plan in build_plans(profile, asset_id):
        execution = run_plan(plan, context, capabilities)
        checks.append(execution.check)
        if execution.note:
            notes.append(execution.note)

    return AssetResult.build(
        asset_id=asset_id,
        display_name=display_name,
        sha256=_sha256(path),
        size_bytes=path.stat().st_size,
        checks=checks,
        quality_verdict=asset_verdict(checks),
        media_info=_media_info(context),
    )


def _media_info(context: ExecutionContext) -> dict[str, object] | None:
    """Probe fields for the report, or ``None`` when probing never succeeded."""
    try:
        probe = context.probe()
    except PrerequisiteUnavailable:
        return None
    return media_summary(probe)


def inspect_directory(
    *,
    profile_path: str | Path,
    input_dir: str | Path,
    run_id: str | None = None,
    settings: AnalysisSettings | None = None,
    capabilities: RuntimeCapabilities | None = None,
) -> InspectionOutcome:
    """Inspect every video in ``input_dir`` using only ``profile_path``.

    Raises :class:`~media_quality_lab.rules.loader.ProfileError` for a profile
    that cannot be executed and :class:`InspectionError` for everything that
    stops the run before results exist.
    """
    profile = load_profile(profile_path)

    unexecutable = sorted(set(profile.rule_ids) - supported_rule_ids())
    if unexecutable:
        raise InspectionError(
            "这些规则在 profile 里被要求执行，但本版本没有执行器："
            + ", ".join(unexecutable),
            exit_code=EXIT_INCOMPLETE,
        )

    input_path = Path(input_dir)
    try:
        videos = scan_videos(input_path)
    except (FileNotFoundError, NotADirectoryError) as error:
        # A path that is missing or is not a directory is a usage problem, the
        # same family as an empty batch: nothing was inspected because the
        # command asked for the wrong thing. Letting the raw OSError escape
        # would be reported as "inspection did not complete" (3), which reads
        # like an infrastructure failure and hides the caller's mistake.
        raise InspectionError(str(error), exit_code=EXIT_CONFIG_ERROR) from error
    if not videos:
        raise InspectionError(
            f"{input_path} 中没有可检测的视频文件",
            exit_code=EXIT_CONFIG_ERROR,
        )

    tools = load_toolchain()
    versions = verify_toolchain(tools)
    analysis_settings = settings or AnalysisSettings.from_profile(profile)
    runtime_capabilities = capabilities or detect_capabilities(tools.ffmpeg_path)

    notes: list[str] = []
    if not runtime_capabilities.analysis_available:
        notes.append("FFmpeg 不可用：事件类 check 会被标记为 blocked，而不是假装通过")

    started_at = utc_now_iso()
    assets: list[AssetResult] = []
    for index, video in enumerate(videos, start=1):
        asset_id = f"a{index:03d}"
        assets.append(
            _inspect_asset(
                asset_id=asset_id,
                path=video,
                display_name=_display_name(video, input_path),
                profile=profile,
                settings=analysis_settings,
                capabilities=runtime_capabilities,
                ffmpeg_path=tools.ffmpeg_path,
                ffprobe_path=tools.ffprobe_path,
                notes=notes,
            )
        )
    finished_at = utc_now_iso()

    context = RunContext(
        run_id=run_id or _default_run_id(),
        started_at=started_at,
        finished_at=finished_at,
        application=_application(),
        toolchain=Toolchain(
            ffmpeg=versions["ffmpeg"]["version"],
            ffprobe=versions["ffprobe"]["version"],
            python=f"{platform.python_implementation()} {platform.python_version()}",
        ),
        profile_ref=_profile_ref(profile),
        effective_config_sha256=profile.effective_config_sha256,
        effective_config_snapshot=profile.snapshot,
        runtime={
            "registry_digest": profile.registry_digest,
            "analysis_available": runtime_capabilities.analysis_available,
            "ffmpeg_filters": sorted(runtime_capabilities.ffmpeg_filters),
        },
    )

    report = RunReport.build(
        context=context,
        assets=assets,
        quality_verdict=run_verdict(assets),
        warnings=notes,
    )

    return InspectionOutcome(
        report=report,
        exit_code=_exit_code(report),
        notes=notes,
    )


def _exit_code(report: RunReport) -> int:
    """``0`` clean, ``1`` inspected and failed, ``3`` not fully inspected.

    An incomplete inspection outranks a failed one: when part of the file was
    never looked at, the verdict is a lower bound, and a caller that only reads
    the exit code must not treat it as the final answer.
    """
    if any(asset.execution_status in NON_COMPLETED for asset in report.assets):
        return EXIT_INCOMPLETE
    if _has_gaps(report.coverage):
        return EXIT_INCOMPLETE
    if report.quality_verdict is EvaluationStatus.FAIL:
        return EXIT_QUALITY_FAIL
    return EXIT_OK


def _has_gaps(coverage: Coverage) -> bool:
    """A check that was meant to run but did not leaves a gap in the run.

    Asset-level ``FAILED`` alone is not enough: one blocked rule among ten
    completed ones makes the asset ``PARTIAL``, and the run would otherwise
    report ``0``/``1`` as if every rule had been applied.
    """
    return bool(coverage.blocked or coverage.failed or coverage.unsupported)


NON_COMPLETED = frozenset({ExecutionStatus.FAILED})
"""Asset states that mean "we never finished looking at this file".

``PARTIAL`` is deliberately absent. An asset becomes ``PARTIAL`` as soon as one
of its checks is ``not_applicable`` (a 4-second clip has no room to look for a
2-second black segment, for instance), and "the rule does not apply here" is a
finished answer, not a gap. Per-check gaps are caught by :func:`_has_gaps`.
"""


__all__ = [
    "EXIT_CONFIG_ERROR",
    "EXIT_INCOMPLETE",
    "EXIT_OK",
    "EXIT_QUALITY_FAIL",
    "InspectionError",
    "InspectionOutcome",
    "inspect_directory",
]
