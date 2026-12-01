"""The rule registry: where a ``rule_id`` stops being a name and becomes metadata.

A profile only names rules. Everything needed to run one — which stream or asset
scope it measures, which parameters it accepts, which criteria it can be judged
against, and how loud it is by default — lives here, in code, under review.
Business thresholds stay in the profile (see the S1-2 review note): the registry
holds *measurement semantics*, the profile holds *acceptance criteria*.

The registry is deliberately data-only. It does not load profiles, resolve
parameters, or compute verdicts; the loader (S1-2.3) and the evaluator (S1-6)
consume it. Keeping it inert is what makes the S1-0 frozen contract testable
without FFmpeg.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from ..models.enums import CHECK_CATEGORIES, Severity


class RuleError(ValueError):
    """Raised when a registry entry or a lookup would be inconsistent."""


class UnknownRuleError(RuleError):
    """Raised when a profile names a rule this build does not know."""


#: Only these severities may be overridden by a profile. ``info`` is excluded:
#: a profile may shout a bit louder about a rule, never quietly downgrade it to
#: a note, and never invent a level the reporter cannot render.
OVERRIDABLE_SEVERITIES = frozenset({Severity.WARNING, Severity.ERROR})


@dataclass(frozen=True)
class RuleDescriptor:
    """Static description of one executable rule.

    ``params`` and ``criteria`` are JSON Schema fragments, not validator calls.
    The schema of a profile check is therefore the union of these fragments plus
    the envelope defined in ``Schemas/profile.v1.schema.json``.
    """

    rule_id: str
    category: str
    summary: str
    #: Scheme of the knobs that change *how* the measurement is taken, e.g.
    #: detection sensitivity. Defaults are applied by the loader, not here.
    params_schema: Mapping[str, Any] = field(default_factory=dict)
    #: Scheme of the knobs that decide *whether* the measurement is acceptable.
    criteria_schema: Mapping[str, Any] = field(default_factory=dict)
    #: Which measurements this rule emits, so the evaluator never invents one.
    produces_metrics: tuple[str, ...] = ()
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


_ALLOWED_CRITERIA_TYPES = ("boolean", "integer", "number", "string", "array")


def _criteria(*names_and_types: tuple[str, str], required: Iterable[str] = ()) -> dict[str, Any]:
    """Build a small ``object`` schema for a criteria block.

    Only the shapes the evaluator actually understands are allowed here, so a
    typo in a rule definition fails at import time instead of at run time.
    """
    properties: dict[str, Any] = {}
    for name, type_name in names_and_types:
        if type_name not in _ALLOWED_CRITERIA_TYPES:
            raise RuleError(f"criteria field {name!r} has unsupported type {type_name!r}")
        if type_name == "array":
            properties[name] = {"type": "array", "items": {"type": "string"}, "minItems": 1}
        else:
            properties[name] = {"type": type_name}
    schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
    }
    required_names = list(required)
    if required_names:
        schema["required"] = required_names
    return schema


def _params(*names_and_types: tuple[str, str]) -> dict[str, Any]:
    return _criteria(*names_and_types)


#: Rules that exist in this build, i.e. rules whose measurement code is already
#: in the repository. Every entry maps one-to-one onto something the current
#: analyzers can actually produce; nothing here is aspirational.
_IMPLEMENTED: tuple[RuleDescriptor, ...] = (
    RuleDescriptor(
        rule_id="file.allowed_extension",
        category="file",
        summary="The container extension must be one the pipeline accepts.",
        criteria_schema=_criteria(("allowed_extensions", "array"), required=["allowed_extensions"]),
        produces_metrics=("extension_matched",),
    ),
    RuleDescriptor(
        rule_id="file.video_stream_required",
        category="file",
        summary="The container must expose at least one decodable video stream.",
        criteria_schema=_criteria(("required", "boolean"), required=["required"]),
        produces_metrics=("stream_count",),
    ),
    RuleDescriptor(
        rule_id="file.audio_stream_required",
        category="file",
        summary="The container must expose an audio stream when the profile expects one.",
        criteria_schema=_criteria(("required", "boolean"), required=["required"]),
        produces_metrics=("stream_count",),
        default_severity=Severity.WARNING,
    ),
    RuleDescriptor(
        rule_id="video.resolution",
        category="video",
        summary="Coded frame size must reach the minimum long and short edge.",
        criteria_schema=_criteria(
            ("min_long_edge", "integer"),
            ("min_short_edge", "integer"),
            required=["min_long_edge", "min_short_edge"],
        ),
        produces_metrics=("width", "height"),
    ),
    RuleDescriptor(
        rule_id="video.frame_rate",
        category="video",
        summary="Average frame rate must stay inside the accepted band.",
        criteria_schema=_criteria(("min_fps", "number"), ("max_fps", "number")),
        produces_metrics=("frame_rate",),
    ),
    RuleDescriptor(
        rule_id="video.duration",
        category="video",
        summary="Container duration must stay inside the accepted band.",
        criteria_schema=_criteria(("min_seconds", "number"), ("max_seconds", "number")),
        produces_metrics=("duration_seconds",),
    ),
    RuleDescriptor(
        rule_id="video.codec",
        category="video",
        summary="Video codec should be one the delivery path accepts, as a recommendation.",
        criteria_schema=_criteria(("allowed", "array"), required=["allowed"]),
        produces_metrics=("video_codec",),
        default_severity=Severity.WARNING,
    ),
    RuleDescriptor(
        rule_id="video.bitrate",
        category="video",
        summary="Video bitrate should reach the recommended floor.",
        criteria_schema=_criteria(("min_bps", "integer"), required=["min_bps"]),
        produces_metrics=("video_bitrate_bps",),
        default_severity=Severity.WARNING,
    ),
    RuleDescriptor(
        rule_id="video.black_screen",
        category="video",
        summary="Detect black intervals; the event itself is a measurement, "
        "the acceptable amount of black is a criterion.",
        params_schema=_params(
            ("black_pixel_threshold", "number"),
            ("black_picture_ratio", "number"),
            ("min_candidate_duration_seconds", "number"),
        ),
        criteria_schema=_criteria(
            ("max_single_interval_seconds", "number"),
            ("max_total_seconds", "number"),
            ("max_event_count", "integer"),
        ),
        produces_metrics=("black_interval_duration_seconds", "event_count"),
    ),
    RuleDescriptor(
        rule_id="video.freeze",
        category="video",
        summary="Detect frozen intervals via freezedetect; intervals are the "
        "measurement, tolerance is the criterion.",
        params_schema=_params(
            ("freeze_noise_threshold", "number"),
            ("min_candidate_duration_seconds", "number"),
        ),
        criteria_schema=_criteria(
            ("max_single_interval_seconds", "number"),
            ("max_total_seconds", "number"),
            ("max_event_count", "integer"),
        ),
        produces_metrics=("freeze_interval_duration_seconds", "event_count"),
    ),
    RuleDescriptor(
        rule_id="video.blur",
        category="video",
        summary="Sample per-frame sharpness and compare the aggregate to a floor.",
        params_schema=_params(("sample_interval_seconds", "number")),
        criteria_schema=_criteria(
            ("min_score_mean", "number"),
            ("min_score_min", "number"),
        ),
        produces_metrics=("blur_score_mean", "blur_score_min", "frame_count"),
        default_severity=Severity.WARNING,
    ),
)

#: Rules the S1 scope commits to but this build cannot measure yet. They are
#: named here so a profile can be written against them and rejected with a clear
#: "known but not implemented" error instead of "unknown rule".
_PLANNED: dict[str, str] = {
    "audio.integrated_loudness": "Integrated loudness against a target and tolerance.",
    "audio.true_peak": "True peak ceiling; exceeding it is a risk signal, not clipping.",
    "audio.clipping": "Sample-level clipping ratio, kept distinct from true peak.",
    "audio.silence_leading": "Leading silence before meaningful audio starts.",
    "audio.silence_internal": "Silence inside the programme, where it is usually a defect.",
    "audio.silence_trailing": "Trailing silence after the programme ends.",
    "av_timing.stream_duration_consistency": "Duration difference between the audio and "
    "video streams; a timing observation, never a claim about sync.",
}


class RuleRegistry:
    """An immutable lookup of :class:`RuleDescriptor` objects."""

    __slots__ = ("_by_id",)

    def __init__(self, descriptors: Iterable[RuleDescriptor]) -> None:
        index: dict[str, RuleDescriptor] = {}
        for descriptor in descriptors:
            if descriptor.rule_id in index:
                raise RuleError(f"duplicate rule_id {descriptor.rule_id!r}")
            index[descriptor.rule_id] = descriptor
        if not index:
            raise RuleError("a registry must contain at least one rule")
        self._by_id = MappingProxyType(index)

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

    def by_category(self, category: str) -> tuple[RuleDescriptor, ...]:
        return tuple(item for item in self if item.category == category)


#: Rules this build knows by name but cannot evaluate yet.
PLANNED_RULES: Mapping[str, str] = MappingProxyType(dict(_PLANNED))

#: The registry the pipeline uses.
DEFAULT_REGISTRY = RuleRegistry(_IMPLEMENTED)

__all__ = [
    "DEFAULT_REGISTRY",
    "OVERRIDABLE_SEVERITIES",
    "PLANNED_RULES",
    "RuleDescriptor",
    "RuleError",
    "RuleRegistry",
    "UnknownRuleError",
]
