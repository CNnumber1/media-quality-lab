"""Binding a resolved profile to executors, and turning one plan into a result.

Three responsibilities live here, and they are the only place they live:

* **prerequisite enforcement.** The Registry declares what a rule needs to run.
  This module is what makes that declaration real: a video rule on an audio-only
  file is ``not_applicable``, not a crash and not a pass; a filter this build of
  FFmpeg does not have is ``unsupported``; a toolchain that cannot decode at all
  is ``blocked``. Nothing else in the pipeline is allowed to invent those
  verdicts;
* **status translation.** Executors return measurements and findings, they do
  not know about execution status. Mapping "the executor refused" onto
  ``not_applicable``/``unsupported``/``blocked`` happens here, once;
* **failure isolation.** A defect in one executor must not take down the run, so
  an unexpected exception becomes a ``failed`` check carrying the error, and the
  remaining checks on that asset still run.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass

from media_quality_lab.checks.audio_checks import AUDIO_EXECUTORS
from media_quality_lab.checks.context import (
    CheckOutcome,
    CheckPlan,
    CheckSkipped,
    ExecutionContext,
    PrerequisiteUnavailable,
)
from media_quality_lab.checks.event_checks import EVENT_EXECUTORS
from media_quality_lab.checks.probe_checks import PROBE_EXECUTORS
from media_quality_lab.models import CheckError, CheckResult, SkipReason
from media_quality_lab.models.enums import EvaluationStatus, ExecutionStatus


@dataclass(frozen=True, slots=True)
class RuntimeCapabilities:
    """What this machine can actually do, as opposed to what the profile asks for.

    ``analysis_available`` is false when the toolchain has no usable FFmpeg;
    ``ffmpeg_filters`` is the set of filter names that build reports. An unknown
    capability set (empty filter set) is deliberately not treated as "everything
    is missing": the caller passes what it verified.
    """

    analysis_available: bool
    ffmpeg_filters: frozenset[str] = frozenset()

    def has_filter(self, name: str) -> bool:
        return name in self.ffmpeg_filters


@dataclass(frozen=True, slots=True)
class PlanExecution:
    """The check result, plus anything the report should say about it out of band."""

    check: CheckResult
    note: str | None = None


EXECUTORS: Mapping[str, object] = {**PROBE_EXECUTORS, **EVENT_EXECUTORS, **AUDIO_EXECUTORS}


def supported_rule_ids() -> frozenset[str]:
    """Rule ids this build can execute, used to refuse a plan early."""
    return frozenset(EXECUTORS)


def _no_video(reason: str) -> CheckSkipped:
    return CheckSkipped(ExecutionStatus.NOT_APPLICABLE, "NO_VIDEO_STREAM", reason)


def ensure_prerequisites(
    plan: CheckPlan,
    ctx: ExecutionContext,
    capabilities: RuntimeCapabilities,
) -> None:
    """Raise unless every prerequisite the rule declares is satisfied."""
    for token in plan.check.descriptor.runtime_prerequisites:
        if token == "probe_result":
            ctx.probe()
            continue
        if token == "video_stream":
            if not ctx.probe().get("has_video"):
                raise _no_video("文件不含可播放的视频流，该规则不适用")
            continue
        if token == "audio_stream":
            if not ctx.probe().get("has_audio"):
                raise CheckSkipped(
                    ExecutionStatus.NOT_APPLICABLE,
                    "NO_AUDIO_STREAM",
                    "文件不含音频流，该规则不适用",
                )
            continue
        if token == "frame_sampling":
            if not capabilities.analysis_available:
                raise CheckSkipped(
                    ExecutionStatus.BLOCKED,
                    "FFMPEG_UNAVAILABLE",
                    "没有可用的 FFmpeg，无法抽样画面帧",
                )
            continue
        if token.startswith("ffmpeg_filter:"):
            name = token.split(":", 1)[1]
            if not capabilities.analysis_available:
                raise CheckSkipped(
                    ExecutionStatus.BLOCKED,
                    "FFMPEG_UNAVAILABLE",
                    f"没有可用的 FFmpeg，无法运行 {name}",
                )
            if not capabilities.has_filter(name):
                raise CheckSkipped(
                    ExecutionStatus.UNSUPPORTED,
                    "FFMPEG_FILTER_UNAVAILABLE",
                    f"当前 FFmpeg 不提供 {name} 滤镜，该规则无法执行",
                )
            continue
        raise CheckSkipped(
            ExecutionStatus.UNSUPPORTED,
            "UNKNOWN_PREREQUISITE",
            f"无法识别的前置条件：{token}",
        )


def _skipped_result(
    plan: CheckPlan,
    status: ExecutionStatus,
    code: str,
    message: str,
    duration_ms: int,
) -> CheckResult:
    """A check that deliberately measured nothing, carrying the reason it did not.

    The status says which of the three "nothing was measured" cases this is; the
    reason says *why*, and it has to travel on the result: a run-level warning
    string is not addressable per asset, so a consumer looking at one asset
    cannot tell "no audio stream" from "an audio stream with no signal".
    """
    return CheckResult(
        check_result_id=plan.check_result_id,
        rule_id=plan.rule_id,
        category=plan.category,
        execution_status=status,
        evaluation_status=EvaluationStatus.NOT_EVALUATED,
        criteria_applied=plan.applied_criteria(),
        duration_ms=duration_ms,
        skip_reason=SkipReason(code=code, message=message),
    )


def run_plan(
    plan: CheckPlan,
    ctx: ExecutionContext,
    capabilities: RuntimeCapabilities,
) -> PlanExecution:
    """Execute one resolved check and report what happened to it."""
    started = time.perf_counter()

    def elapsed() -> int:
        return int((time.perf_counter() - started) * 1000)

    try:
        ensure_prerequisites(plan, ctx, capabilities)
        executor = EXECUTORS.get(plan.rule_id)
        if executor is None:
            # A registered rule without an executor is a build defect, not an
            # asset defect: it must be loud, and it must not be mistaken for a
            # skip. ``inspect`` refuses such a plan before reaching here.
            raise RuntimeError(f"规则 {plan.rule_id} 已注册但没有执行器")
        outcome: CheckOutcome = executor(plan, ctx)  # type: ignore[operator]
    except CheckSkipped as skipped:
        note = f"{ctx.display_name} / {plan.rule_id}: {skipped.status.value} ({skipped.code}) {skipped.message}"
        return PlanExecution(
            check=_skipped_result(
                plan, skipped.status, skipped.code, skipped.message, elapsed()
            ),
            note=note,
        )
    except PrerequisiteUnavailable as unavailable:
        # The measurement this rule depends on could not be produced. That is an
        # infrastructure problem: the rule was never given a chance to judge.
        note = (
            f"{ctx.display_name} / {plan.rule_id}: blocked "
            f"({unavailable.code}) {unavailable.message}"
        )
        return PlanExecution(
            check=_skipped_result(
                plan,
                ExecutionStatus.BLOCKED,
                unavailable.code,
                unavailable.message,
                elapsed(),
            ),
            note=note,
        )
    except Exception as error:  # noqa: BLE001 - a broken executor must not stop the run
        return PlanExecution(
            check=CheckResult(
                check_result_id=plan.check_result_id,
                rule_id=plan.rule_id,
                category=plan.category,
                execution_status=ExecutionStatus.FAILED,
                evaluation_status=EvaluationStatus.NOT_EVALUATED,
                criteria_applied=plan.applied_criteria(),
                duration_ms=elapsed(),
                error=CheckError(
                    error_code="EXECUTOR_ERROR",
                    message=f"{type(error).__name__}: {error}",
                ),
            ),
            note=f"{ctx.display_name} / {plan.rule_id}: failed ({type(error).__name__}) {error}",
        )

    return PlanExecution(
        check=CheckResult(
            check_result_id=plan.check_result_id,
            rule_id=plan.rule_id,
            category=plan.category,
            execution_status=ExecutionStatus.COMPLETED,
            evaluation_status=outcome.evaluation,
            measurements=outcome.measurements,
            findings=outcome.findings,
            criteria_applied=outcome.criteria_applied,
            duration_ms=elapsed(),
        )
    )
