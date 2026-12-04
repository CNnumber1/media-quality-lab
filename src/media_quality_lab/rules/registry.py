"""The rule registry: where a ``rule_id`` stops being a name and becomes metadata.

A profile only names rules. Everything needed to run one — which stream or asset
scope it measures, which parameters it accepts and what they default to, which
criteria it can be judged against, and how loud it is by default — lives here, in
code, under review. Business thresholds stay in the profile (see the S1-2 review
note): the registry holds *measurement semantics*, the profile holds *acceptance
criteria*.

Why ``default_params`` lives here rather than in the analyzer:

    If a detector keeps its own default pixel threshold, a profile that omits the
    parameter would be silently judged by a number that no hash covers. Changing
    that number in code would change verdicts while ``effective_config_sha256``
    stayed the same. The default therefore belongs to the reviewed descriptor, is
    validated against ``params_schema`` at import time, and is merged into the
    resolved profile so it lands in the hash.

The registry stays data-only: it does not load profiles, resolve parameters, or
compute verdicts. The loader (S1-2.3) and the evaluator (S1-6) consume it, which
is what makes the S1-0 frozen contract testable without FFmpeg.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from jsonschema import Draft202012Validator

from ..models.enums import CHECK_CATEGORIES, Severity
from .canonical import canonical_json, sha256_hex


class RuleError(ValueError):
    """Raised when a registry entry or a lookup would be inconsistent."""


class UnknownRuleError(RuleError):
    """Raised when a profile names a rule this build does not know."""


#: Only these severities may be overridden by a profile. ``info`` is excluded:
#: a profile may shout a bit louder about a rule, never quietly downgrade it to
#: a note, and never invent a level the reporter cannot render.
OVERRIDABLE_SEVERITIES = frozenset({Severity.WARNING, Severity.ERROR})

_ALLOWED_CRITERIA_TYPES = ("boolean", "integer", "number", "string", "array")

#: Runtime capabilities a measurement can require. Closed on purpose: a typo then
#: fails at import instead of quietly weakening the requirement, and the runner
#: can map every token onto a concrete probe.
RUNTIME_CAPABILITIES = frozenset(
    {
        # FFprobe returned a parseable stream layout.
        "probe_result",
        "video_stream",
        "audio_stream",
        # Per-frame access, e.g. for sharpness sampling.
        "frame_sampling",
    }
)

#: The one parameterised form: a specific ffmpeg filter must exist in this build.
FFMPEG_FILTER_PREFIX = "ffmpeg_filter:"

#: Input-side assumptions a measurement silently rests on. Unlike
#: ``runtime_prerequisites`` these cannot be satisfied by installing something: either
#: the input is what the metric assumes, or the number is not interpretable. They are
#: declared here so a reviewer reads "this metric assumes X" next to the rule, instead
#: of discovering it in a calibration document.
#:
#: ``pcm_source``: the metric counts samples that sit exactly at full scale, which only
#: exists while the decoded samples are the original samples. After lossy reconstruction
#: the population collapses and the ratio degenerates to ``1 / sample_count`` (G16).
MEASUREMENT_CAVEATS = frozenset({"pcm_source"})


def _field(name: str, type_name: str, **constraints: Any) -> tuple[str, str, dict[str, Any]]:
    """One property of a params/criteria fragment, with optional JSON Schema bounds."""
    if type_name not in _ALLOWED_CRITERIA_TYPES:
        raise RuleError(f"field {name!r} has unsupported type {type_name!r}")
    return name, type_name, constraints


def _object_schema(
    fields: Iterable[tuple[str, str, dict[str, Any]]],
    *,
    required: Iterable[str] = (),
) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    for name, type_name, constraints in fields:
        if type_name == "array":
            properties[name] = {"type": "array", "items": {"type": "string"}, "minItems": 1}
        else:
            properties[name] = {"type": type_name}
        properties[name].update(constraints)
    schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
    }
    required_names = list(required)
    if required_names:
        schema["required"] = required_names
    return schema


def _criteria(
    *fields: tuple[str, str, dict[str, Any]],
    required: Iterable[str] = (),
) -> dict[str, Any]:
    """Build a small ``object`` schema for a criteria block.

    Only the shapes the evaluator actually understands are allowed here, so a
    typo in a rule definition fails at import time instead of at run time.
    """
    return _object_schema(fields, required=required)


def _params(
    *fields: tuple[str, str, dict[str, Any]],
    required: Iterable[str] = (),
) -> dict[str, Any]:
    return _object_schema(fields, required=required)


@dataclass(frozen=True)
class RuleDescriptor:
    """Static description of one executable rule.

    ``params_schema`` and ``criteria_schema`` are JSON Schema fragments, not
    validator calls. The schema of a profile check is therefore the union of
    these fragments plus the envelope defined in ``schemas/profile.v1.schema.json``.
    """

    rule_id: str
    category: str
    summary: str
    #: Knobs that change *how* the measurement is taken, plus the reviewed value
    #: each one falls back to. A profile overrides them one by one; the resolved
    #: profile always carries a complete set.
    params_schema: Mapping[str, Any] = field(default_factory=dict)
    default_params: Mapping[str, Any] = field(default_factory=dict)
    #: Knobs that decide *whether* the measurement is acceptable. No defaults: a
    #: criterion is a business decision and must be written down.
    criteria_schema: Mapping[str, Any] = field(default_factory=dict)
    #: Which measurements this rule emits, so the evaluator never invents one.
    produces_metrics: tuple[str, ...] = ()
    #: Media capabilities the measurement needs *at run time*, e.g. a decodable
    #: video stream or an available ffmpeg filter. Absence is a per-check outcome
    #: (``not_applicable`` / ``blocked`` / ``unsupported``), never a profile
    #: defect, so a debug profile may legitimately run one event rule alone.
    runtime_prerequisites: tuple[str, ...] = ()
    #: Other rules whose *result* this rule consumes. Use only when a rule cannot
    #: be evaluated without another check having run first; a profile that omits
    #: such a dependency asks for the impossible and is rejected. Empty here: no
    #: implemented rule reads another rule's output, and a generic dependency
    #: engine is not worth building before one exists.
    check_dependencies: tuple[str, ...] = ()
    #: Input-side assumptions the emitted numbers rest on, e.g. ``pcm_source``. Purely
    #: declarative: it does not change the measurement, it stops the measurement from
    #: being read as unconditional. Empty means "no assumption beyond a decodable
    #: stream"; a review that ignores this field is reading the metric as universal.
    measurement_caveats: tuple[str, ...] = ()
    default_severity: Severity = Severity.ERROR

    def __post_init__(self) -> None:
        if not self.rule_id or not self.rule_id.strip():
            raise RuleError("rule_id must be a non-empty string")
        if "." not in self.rule_id:
            raise RuleError(
                f"rule_id {self.rule_id!r} must be namespaced, e.g. 'video.black_screen'"
            )
        if self.category not in CHECK_CATEGORIES:
            raise RuleError(
                f"rule {self.rule_id!r} has unknown category {self.category!r}; "
                "expected one of " + ", ".join(sorted(CHECK_CATEGORIES))
            )
        if not isinstance(self.default_severity, Severity):
            raise RuleError(
                f"rule {self.rule_id!r} default_severity must be a Severity member, "
                f"got {self.default_severity!r}"
            )

        # Freeze the fragments so a caller cannot mutate the registry by reaching
        # into the dict it was handed.
        object.__setattr__(self, "params_schema", MappingProxyType(dict(self.params_schema)))
        object.__setattr__(self, "criteria_schema", MappingProxyType(dict(self.criteria_schema)))
        object.__setattr__(self, "default_params", MappingProxyType(dict(self.default_params)))

        self._check_default_params()
        self._check_dependencies()
        self._check_measurement_caveats()

    def _check_dependencies(self) -> None:
        """Reject prerequisites this build could never satisfy."""
        for token in self.runtime_prerequisites:
            if not isinstance(token, str) or not token:
                raise RuleError(
                    f"rule {self.rule_id!r} runtime_prerequisites must be non-empty tokens"
                )
            if token.startswith(FFMPEG_FILTER_PREFIX):
                if len(token) == len(FFMPEG_FILTER_PREFIX):
                    raise RuleError(
                        f"rule {self.rule_id!r} names an empty ffmpeg filter: {token!r}"
                    )
                continue
            if token not in RUNTIME_CAPABILITIES:
                raise RuleError(
                    f"rule {self.rule_id!r} needs unknown runtime capability {token!r}; "
                    "expected one of "
                    + ", ".join(sorted(RUNTIME_CAPABILITIES))
                    + f" or {FFMPEG_FILTER_PREFIX}<name>"
                )
        for dependency in self.check_dependencies:
            if "." not in dependency:
                raise RuleError(
                    f"rule {self.rule_id!r} check_dependencies must name rule_ids, "
                    f"got {dependency!r}"
                )
            if dependency == self.rule_id:
                raise RuleError(f"rule {self.rule_id!r} cannot depend on itself")

    def _check_measurement_caveats(self) -> None:
        """Reject caveats nobody defined, so the vocabulary cannot drift silently."""
        seen: set[str] = set()
        for token in self.measurement_caveats:
            if not isinstance(token, str) or not token:
                raise RuleError(
                    f"rule {self.rule_id!r} measurement_caveats must be non-empty tokens"
                )
            if token not in MEASUREMENT_CAVEATS:
                raise RuleError(
                    f"rule {self.rule_id!r} declares unknown measurement caveat {token!r}; "
                    "expected one of " + ", ".join(sorted(MEASUREMENT_CAVEATS))
                )
            if token in seen:
                raise RuleError(
                    f"rule {self.rule_id!r} repeats measurement caveat {token!r}"
                )
            seen.add(token)

    def _check_default_params(self) -> None:
        """A default the schema rejects would be a default nobody can override."""
        if not self.params_schema:
            if self.default_params:
                raise RuleError(
                    f"rule {self.rule_id!r} declares default_params but accepts no params"
                )
            return
        validator = Draft202012Validator(dict(self.params_schema))
        for error in validator.iter_errors(dict(self.default_params)):
            where = ".".join(str(part) for part in error.absolute_path) or "<root>"
            raise RuleError(
                f"rule {self.rule_id!r} default_params violate params_schema at {where}: "
                f"{error.message}"
            )
        declared = set(self.params_schema.get("properties", {}))
        missing = declared - set(self.default_params)
        if missing:
            raise RuleError(
                f"rule {self.rule_id!r} has params without a reviewed default: "
                + ", ".join(sorted(missing))
                + "; either give every knob a default or require the profile to set it"
            )

    def to_dict(self) -> dict[str, Any]:
        """Canonical description, used for the registry digest."""
        return {
            "rule_id": self.rule_id,
            "category": self.category,
            "summary": self.summary,
            "params_schema": dict(self.params_schema),
            "default_params": dict(self.default_params),
            "criteria_schema": dict(self.criteria_schema),
            "produces_metrics": list(self.produces_metrics),
            "runtime_prerequisites": list(self.runtime_prerequisites),
            "check_dependencies": list(self.check_dependencies),
            "measurement_caveats": list(self.measurement_caveats),
            "default_severity": self.default_severity.value,
        }


#: Rules that exist in this build, i.e. rules whose measurement code is already
#: in the repository. Every entry maps one-to-one onto something the current
#: analyzers can actually produce; nothing here is aspirational.
_IMPLEMENTED: tuple[RuleDescriptor, ...] = (
    RuleDescriptor(
        rule_id="file.allowed_extension",
        category="file",
        summary="The container extension must be one the pipeline accepts.",
        criteria_schema=_criteria(
            _field("allowed_extensions", "array"),
            required=["allowed_extensions"],
        ),
        produces_metrics=("extension_matched",),
    ),
    RuleDescriptor(
        rule_id="file.video_stream_required",
        category="file",
        summary="The container must expose at least one decodable video stream.",
        criteria_schema=_criteria(_field("required", "boolean"), required=["required"]),
        produces_metrics=("stream_count",),
    ),
    RuleDescriptor(
        rule_id="file.audio_stream_required",
        category="file",
        summary="The container must expose an audio stream when the profile expects one.",
        criteria_schema=_criteria(_field("required", "boolean"), required=["required"]),
        produces_metrics=("stream_count",),
        default_severity=Severity.WARNING,
    ),
    RuleDescriptor(
        rule_id="video.resolution",
        category="video",
        summary="Coded frame size must reach the minimum long and short edge.",
        criteria_schema=_criteria(
            _field("min_long_edge", "integer", minimum=1),
            _field("min_short_edge", "integer", minimum=1),
            required=["min_long_edge", "min_short_edge"],
        ),
        produces_metrics=("width", "height"),
        runtime_prerequisites=("probe_result", "video_stream"),
    ),
    RuleDescriptor(
        rule_id="video.frame_rate",
        category="video",
        summary="Average frame rate must stay inside the accepted band.",
        criteria_schema=_criteria(
            _field("min_fps", "number", exclusiveMinimum=0),
            _field("max_fps", "number", exclusiveMinimum=0),
        ),
        produces_metrics=("frame_rate",),
        runtime_prerequisites=("probe_result", "video_stream"),
    ),
    RuleDescriptor(
        rule_id="video.duration",
        category="video",
        summary="Container duration must stay inside the accepted band.",
        criteria_schema=_criteria(
            _field("min_seconds", "number", minimum=0),
            _field("max_seconds", "number", minimum=0),
        ),
        produces_metrics=("duration_seconds",),
    ),
    RuleDescriptor(
        rule_id="video.codec",
        category="video",
        summary="Video codec should be one the delivery path accepts, as a recommendation.",
        criteria_schema=_criteria(_field("allowed", "array"), required=["allowed"]),
        produces_metrics=("video_codec",),
        default_severity=Severity.WARNING,
    ),
    RuleDescriptor(
        rule_id="video.bitrate",
        category="video",
        summary="Video bitrate should reach the recommended floor.",
        criteria_schema=_criteria(_field("min_bps", "integer", minimum=0), required=["min_bps"]),
        produces_metrics=("video_bitrate_bps",),
        default_severity=Severity.WARNING,
    ),
    RuleDescriptor(
        rule_id="video.black_screen",
        category="video",
        summary="Detect black intervals; the event itself is a measurement, "
        "the acceptable amount of black is a criterion.",
        params_schema=_params(
            _field("black_pixel_threshold", "number", minimum=0, maximum=1),
            _field("black_picture_ratio", "number", minimum=0, maximum=1),
            _field("min_candidate_duration_seconds", "number", minimum=0),
        ),
        # These are the values video_analyzer already used before the registry
        # existed. Freezing them here means the frozen S1-0 baseline stays valid
        # and a change to any of them becomes a reviewable diff.
        default_params={
            "black_pixel_threshold": 0.10,
            "black_picture_ratio": 0.98,
            "min_candidate_duration_seconds": 2.0,
        },
        criteria_schema=_criteria(
            _field("max_single_interval_seconds", "number", minimum=0),
            _field("max_total_seconds", "number", minimum=0),
            _field("max_event_count", "integer", minimum=0),
        ),
        produces_metrics=("black_interval_duration_seconds", "event_count"),
        runtime_prerequisites=("probe_result", "video_stream", "ffmpeg_filter:blackdetect"),
    ),
    RuleDescriptor(
        rule_id="video.freeze",
        category="video",
        summary="Detect frozen intervals via freezedetect; intervals are the "
        "measurement, tolerance is the criterion.",
        params_schema=_params(
            _field("freeze_noise_threshold", "number", minimum=0, maximum=1),
            _field("min_candidate_duration_seconds", "number", minimum=0),
        ),
        default_params={
            "freeze_noise_threshold": 0.001,
            "min_candidate_duration_seconds": 2.0,
        },
        criteria_schema=_criteria(
            _field("max_single_interval_seconds", "number", minimum=0),
            _field("max_total_seconds", "number", minimum=0),
            _field("max_event_count", "integer", minimum=0),
        ),
        produces_metrics=("freeze_interval_duration_seconds", "event_count"),
        runtime_prerequisites=("probe_result", "video_stream", "ffmpeg_filter:freezedetect"),
    ),
    RuleDescriptor(
        rule_id="video.blur",
        category="video",
        summary="Sample per-frame sharpness and compare the aggregate to a floor.",
        params_schema=_params(_field("sample_interval_seconds", "number", exclusiveMinimum=0)),
        default_params={"sample_interval_seconds": 1.0},
        criteria_schema=_criteria(
            _field("min_score_mean", "number", minimum=0),
            _field("min_score_min", "number", minimum=0),
        ),
        produces_metrics=("blur_score_mean", "blur_score_min", "frame_count"),
        runtime_prerequisites=("probe_result", "video_stream", "frame_sampling"),
        default_severity=Severity.WARNING,
    ),
    # -- audio: the measurement chain S1-5 landed. Each rule owns one number, so
    # -- a profile can ask for loudness without inheriting a peak ceiling it never
    # -- agreed to. They share two FFmpeg passes, not one rule per pass.
    RuleDescriptor(
        rule_id="audio.integrated_loudness",
        category="audio",
        summary="Integrated loudness against a declared target and tolerance. A target "
        "such as -23 LUFS is a broadcast recommendation, not a universal quality law.",
        criteria_schema=_criteria(
            _field("target_lufs", "number"),
            _field("tolerance_lu", "number", minimum=0),
        ),
        produces_metrics=("integrated_loudness_lufs",),
        runtime_prerequisites=("probe_result", "audio_stream", "ffmpeg_filter:ebur128"),
    ),
    RuleDescriptor(
        rule_id="audio.loudness_range",
        category="audio",
        summary="Loudness range (LRA) of the programme. It describes dynamics and is not "
        "interchangeable with integrated loudness.",
        criteria_schema=_criteria(_field("max_lu", "number", minimum=0)),
        produces_metrics=("loudness_range_lu",),
        runtime_prerequisites=("probe_result", "audio_stream", "ffmpeg_filter:ebur128"),
    ),
    RuleDescriptor(
        rule_id="audio.sample_peak",
        category="audio",
        summary="Sample peak, measured on the decoded samples. Kept apart from true peak, "
        "which needs inter-sample reconstruction.",
        criteria_schema=_criteria(_field("max_dbfs", "number", maximum=0)),
        produces_metrics=("sample_peak_dbfs",),
        runtime_prerequisites=("probe_result", "audio_stream", "ffmpeg_filter:astats"),
    ),
    RuleDescriptor(
        rule_id="audio.true_peak",
        category="audio",
        summary="True peak ceiling. Exceeding it is a risk signal for downstream codecs, "
        "not proof of clipping.",
        criteria_schema=_criteria(_field("max_dbfs", "number", maximum=0)),
        produces_metrics=("true_peak_dbfs",),
        runtime_prerequisites=("probe_result", "audio_stream", "ffmpeg_filter:ebur128"),
    ),
    RuleDescriptor(
        rule_id="audio.clipping",
        category="audio",
        summary="Sample-level clipping ratio from full-scale samples and flat factors. "
        "Independent detection even where it shares a decode pass with the peak rules. "
        "Assumes PCM input: after lossy reconstruction the full-scale population "
        "collapses and the ratio degenerates to 1/sample_count (G16).",
        criteria_schema=_criteria(_field("max_ratio", "number", minimum=0, maximum=1)),
        produces_metrics=("clipping_ratio", "flat_factor"),
        runtime_prerequisites=("probe_result", "audio_stream", "ffmpeg_filter:astats"),
        measurement_caveats=("pcm_source",),
    ),
    RuleDescriptor(
        rule_id="audio.silence",
        category="audio",
        summary="Silence as one rule with three event positions (leading, internal, "
        "trailing); the position is a property of the event, not a separate algorithm.",
        params_schema=_params(
            _field("silence_noise_threshold_db", "number", maximum=0),
            _field("min_candidate_duration_seconds", "number", minimum=0),
        ),
        default_params={
            "silence_noise_threshold_db": -50.0,
            "min_candidate_duration_seconds": 1.0,
        },
        criteria_schema=_criteria(
            _field("max_leading_seconds", "number", minimum=0),
            _field("max_internal_seconds", "number", minimum=0),
            _field("max_trailing_seconds", "number", minimum=0),
            _field("max_total_seconds", "number", minimum=0),
            _field("max_event_count", "integer", minimum=0),
        ),
        produces_metrics=("silence_interval_duration_seconds", "event_count"),
        runtime_prerequisites=("probe_result", "audio_stream", "ffmpeg_filter:silencedetect"),
    ),
    RuleDescriptor(
        rule_id="av_timing.stream_duration_consistency",
        category="av_timing",
        summary="Start/end and duration difference between the audio and video streams. "
        "A container-level timing observation, never a claim about A/V sync.",
        criteria_schema=_criteria(_field("max_delta_seconds", "number", minimum=0)),
        produces_metrics=("stream_duration_delta_seconds",),
        runtime_prerequisites=("probe_result", "video_stream", "audio_stream"),
        default_severity=Severity.WARNING,
    ),
)


@dataclass(frozen=True)
class PlannedRule:
    """A rule the S1 scope commits to but this build cannot measure yet.

    Planned rules are named so a profile can be written against them and be
    rejected with "known but not implemented" rather than "unknown rule".
    """

    rule_id: str
    category: str
    summary: str


#: Planned rules: names the project commits to before their measurement exists.
#: Empty since S1-5 landed the audio chain and the A/V stream timing rule; the
#: mechanism stays because the next rule added to the scope needs the same
#: "known but not implemented" answer instead of "unknown rule".
_PLANNED: tuple[PlannedRule, ...] = ()

#: Rules this build knows by name but cannot evaluate yet.
PLANNED_RULES: Mapping[str, PlannedRule] = MappingProxyType(
    {rule.rule_id: rule for rule in _PLANNED}
)


class RuleRegistry:
    """An immutable lookup of :class:`RuleDescriptor` objects."""

    __slots__ = ("_by_id", "_digest")

    def __init__(self, descriptors: Iterable[RuleDescriptor]) -> None:
        index: dict[str, RuleDescriptor] = {}
        for descriptor in descriptors:
            if descriptor.rule_id in index:
                raise RuleError(f"duplicate rule_id {descriptor.rule_id!r}")
            index[descriptor.rule_id] = descriptor
        if not index:
            raise RuleError("a registry must contain at least one rule")
        for descriptor in index.values():
            for dependency in descriptor.check_dependencies:
                if dependency not in index:
                    raise RuleError(
                        f"rule {descriptor.rule_id!r} depends on {dependency!r}, which this "
                        "registry does not implement; a dependency on a name nobody can run "
                        "would make every profile using it unbuildable"
                    )
        self._by_id = MappingProxyType(index)
        # The digest is part of the effective config identity: changing a default
        # parameter or a schema fragment must move the hash of every report that
        # was produced with it, without asking anyone to remember a version number.
        self._digest = sha256_hex(
            canonical_json([index[rule_id].to_dict() for rule_id in sorted(index)])
        )

    def get(self, rule_id: str) -> RuleDescriptor:
        try:
            return self._by_id[rule_id]
        except KeyError:
            hint = ""
            if rule_id in PLANNED_RULES:
                hint = " (this rule is planned but not implemented in this build)"
            raise UnknownRuleError(f"unknown rule_id {rule_id!r}{hint}") from None

    def __contains__(self, rule_id: object) -> bool:
        return rule_id in self._by_id

    def __iter__(self) -> Iterator[RuleDescriptor]:
        return iter(self._by_id.values())

    def __len__(self) -> int:
        return len(self._by_id)

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(self._by_id)

    @property
    def digest(self) -> str:
        """Content hash of every descriptor, so a build cannot silently change defaults."""
        return self._digest

    def by_category(self, category: str) -> tuple[RuleDescriptor, ...]:
        return tuple(item for item in self if item.category == category)


#: The registry the pipeline uses.
DEFAULT_REGISTRY = RuleRegistry(_IMPLEMENTED)

__all__ = [
    "DEFAULT_REGISTRY",
    "FFMPEG_FILTER_PREFIX",
    "MEASUREMENT_CAVEATS",
    "OVERRIDABLE_SEVERITIES",
    "PLANNED_RULES",
    "PlannedRule",
    "RUNTIME_CAPABILITIES",
    "RuleDescriptor",
    "RuleError",
    "RuleRegistry",
    "UnknownRuleError",
]
