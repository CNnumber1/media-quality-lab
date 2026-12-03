"""Shared measurement context for one asset, plus the plan/outcome vocabulary.

Two things make this module necessary rather than convenient:

* the expensive measurements are shared. ``video.resolution`` and
  ``video.black_screen`` are different checks on the same file, and decoding it
  twice to answer each is waste. :class:`ExecutionContext` memoises every
  measurement, so the first check that needs it pays for it and the rest inherit
  either the answer or the failure;
* "could not measure" needs a vocabulary that is not an exception traceback.
  :class:`CheckSkipped` carries a legitimate conclusion (the rule does not apply
  to this asset, the toolchain cannot express the filter, an upstream
  measurement is missing), and the runner turns it into a non-executed
  ``CheckResult``. Only a genuine defect raises anything else.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from media_quality_lab.models import EvaluationStatus, Finding, Measurement
from media_quality_lab.models.enums import ExecutionStatus, Severity
from media_quality_lab.rules.loader import ResolvedCheck


class PrerequisiteUnavailable(RuntimeError):
    """A shared measurement could not be produced.

    Checks that depend on it are blocked rather than failed: the rule was fine,
    the infrastructure was not.
    """

    def __init__(self, *, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class CheckSkipped(Exception):
    """A check that produced no measurement on purpose, and says why.

    ``status`` is one of ``not_applicable``, ``unsupported`` or ``blocked``;
    ``failed`` is refused here, because a failure carries an error code and a
    message and is reported through ``CheckResult.error`` instead.
    """

    _ALLOWED = frozenset(
        {
            ExecutionStatus.NOT_APPLICABLE,
            ExecutionStatus.UNSUPPORTED,
            ExecutionStatus.BLOCKED,
        }
    )

    def __init__(self, status: ExecutionStatus, code: str, message: str) -> None:
        super().__init__(message)
        if status not in self._ALLOWED:
            raise ValueError(f"CheckSkipped cannot express {status!r}")
        self.status = status
        self.code = code
        self.message = message


@dataclass(slots=True)
class CheckOutcome:
    """What an executor measured, and how it judged what it measured."""

    measurements: list[Measurement] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    evaluation: EvaluationStatus = EvaluationStatus.NOT_EVALUATED
    criteria_applied: dict[str, Any] | None = None


@dataclass(slots=True)
class CheckPlan:
    """One resolved check, bound to the identifiers its results will carry.

    Identifiers are derived from the check result id so that two assets running
    the same rule cannot collide, which is what makes measurement and finding
    references unambiguous inside a report.
    """

    check: ResolvedCheck
    check_result_id: str

    @property
    def rule_id(self) -> str:
        return self.check.rule_id

    @property
    def category(self) -> str:
        return self.check.category

    @property
    def severity(self) -> Severity:
        return self.check.severity

    @property
    def params(self) -> Mapping[str, Any]:
        return self.check.params

    @property
    def criteria(self) -> Mapping[str, Any]:
        return self.check.criteria

    @property
    def thresholds(self) -> dict[str, Any]:
        """Criteria without the keys that describe the author's intent only."""
        return {key: value for key, value in dict(self.criteria).items() if value is not None}

    def applied_criteria(self) -> dict[str, Any]:
        """The criteria this check actually judged against, plus the open ones.

        ``{"max_total_seconds": 2.0}`` alone is a misleading record: a reader
        cannot tell whether a single interval was checked and passed, or was
        never checked at all. Every dimension the registry declares for this rule
        but the profile left out is therefore listed under ``not_configured``, so
        "passed" and "not asked" stop looking the same in the report.
        """
        applied: dict[str, Any] = dict(self.thresholds)
        declared = self.check.descriptor.criteria_schema.get("properties", {})
        missing = [name for name in declared if name not in applied]
        if missing:
            applied["not_configured"] = sorted(missing)
        return applied

    def measurement_id(self, ordinal: int) -> str:
        return f"{self.check_result_id}-m{ordinal}"

    def finding_id(self, ordinal: int) -> str:
        return f"{self.check_result_id}-f{ordinal}"

    def finding(
        self,
        ordinal: int,
        code: str,
        message: str,
        *,
        measurement_refs: list[str] | None = None,
        severity: Severity | None = None,
    ) -> Finding:
        """Build a finding, optionally raising or lowering the check severity.

        ``severity`` defaults to the check level so a rule keeps one voice unless
        it has a reason to speak louder about one particular breach. ``None``
        means "inherit", never "unknown": the field is not optional in a report.
        """
        return Finding(
            finding_id=self.finding_id(ordinal),
            severity=self.severity if severity is None else severity,
            message_code=code,
            message=message,
            measurement_refs=list(measurement_refs or []),
        )


class ExecutionContext:
    """Lazily produced, memoised measurements for a single asset.

    The providers are callables rather than values so that an asset whose only
    check is ``file.allowed_extension`` never starts FFprobe, and no check ever
    starts FFmpeg unless an event rule actually asked for it.
    """

    def __init__(
        self,
        *,
        display_name: str,
        probe_provider: Callable[[], Mapping[str, Any]],
        analysis_provider: Callable[[], Mapping[str, Any]],
        audio_analysis_provider: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        self.display_name = display_name
        self._probe_provider = probe_provider
        self._analysis_provider = analysis_provider
        self._audio_analysis_provider = audio_analysis_provider
        self._probe: dict[str, Any] | None = None
        self._analysis: dict[str, Any] | None = None
        self._audio_analysis: dict[str, Any] | None = None
        self._probe_error: PrerequisiteUnavailable | None = None
        self._analysis_error: PrerequisiteUnavailable | None = None
        self._audio_analysis_error: PrerequisiteUnavailable | None = None

    def probe(self) -> Mapping[str, Any]:
        """FFprobe's description of this asset, computed at most once."""
        if self._probe is not None:
            return self._probe
        if self._probe_error is not None:
            raise self._probe_error
        try:
            self._probe = dict(self._probe_provider())
        except Exception as error:  # noqa: BLE001 - the reason is reported verbatim
            self._probe_error = PrerequisiteUnavailable(
                code="PROBE_UNAVAILABLE",
                message=f"FFprobe 无法解析 {self.display_name}：{error}",
            )
            raise self._probe_error from error
        return self._probe

    def analysis(self) -> Mapping[str, Any]:
        """The FFmpeg event analysis of this asset, computed at most once."""
        if self._analysis is not None:
            return self._analysis
        if self._analysis_error is not None:
            raise self._analysis_error
        try:
            self._analysis = dict(self._analysis_provider())
        except Exception as error:  # noqa: BLE001 - the reason is reported verbatim
            self._analysis_error = PrerequisiteUnavailable(
                code="ANALYSIS_UNAVAILABLE",
                message=f"FFmpeg 无法分析 {self.display_name}：{error}",
            )
            raise self._analysis_error from error
        return self._analysis

    def audio_analysis(self) -> Mapping[str, Any]:
        """The FFmpeg audio analysis of this asset, computed at most once.

        Separate from :meth:`analysis` on purpose: a profile that only asks for
        video rules must not pay for a second decode of the audio track, and an
        asset with no audio stream never reaches this at all because the audio
        rules declare the stream as a prerequisite.
        """
        if self._audio_analysis is not None:
            return self._audio_analysis
        if self._audio_analysis_error is not None:
            raise self._audio_analysis_error
        if self._audio_analysis_provider is None:
            self._audio_analysis_error = PrerequisiteUnavailable(
                code="AUDIO_ANALYSIS_UNAVAILABLE",
                message=f"本次运行没有配置音频测量，无法分析 {self.display_name}",
            )
            raise self._audio_analysis_error
        try:
            self._audio_analysis = dict(self._audio_analysis_provider())
        except Exception as error:  # noqa: BLE001 - the reason is reported verbatim
            self._audio_analysis_error = PrerequisiteUnavailable(
                code="AUDIO_ANALYSIS_UNAVAILABLE",
                message=f"FFmpeg 无法分析 {self.display_name} 的音频：{error}",
            )
            raise self._audio_analysis_error from error
        return self._audio_analysis
