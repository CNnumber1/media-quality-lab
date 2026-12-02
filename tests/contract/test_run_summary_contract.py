"""The ``summary`` block is a fixed, derived shape -- never a second truth.

``summary`` used to be an unconstrained object the runner filled with whatever it
liked, and it ended up carrying coverage counters that also live in ``coverage``.
Two copies of one number is how a report starts disagreeing with itself. Since
S1-4.2 the shape is frozen to three keys, every key is a pure function of
``assets[]``, and a document whose summary disagrees with its own assets is
rejected instead of silently repaired.

Rows A1-A13 are the S1-4.2 acceptance list; each test name states which row it
proves.
"""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from media_quality_lab.models import ModelError, RunReport, RunSummary

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schemas"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"

SUMMARY_KEYS = {"asset_count", "finding_count", "findings_by_severity"}
SEVERITY_KEYS = {"error", "warning", "info"}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _registry() -> Registry:
    resources = []
    for path in sorted(SCHEMA_DIR.rglob("*.json")):
        payload = _load(path)
        resources.append(
            (payload["$id"], Resource.from_contents(payload, default_specification=DRAFT202012))
        )
    return Registry().with_resources(resources)


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    schema = _load(SCHEMA_DIR / "run_report.v1.schema.json")
    return Draft202012Validator(schema, registry=_registry())


@pytest.fixture()
def payload() -> dict:
    """One asset carrying two error findings and one warning."""
    return _load(FIXTURE_DIR / "report_multi_event.json")


@pytest.fixture()
def report(payload: dict) -> RunReport:
    return RunReport.from_dict(copy.deepcopy(payload))


# A1 ---------------------------------------------------------------------------


@pytest.mark.parametrize("fixture", sorted(FIXTURE_DIR.glob("*.json")), ids=lambda p: p.stem)
def test_a1_a_valid_summary_passes_the_schema(
    validator: Draft202012Validator, fixture: Path
) -> None:
    document = _load(fixture)
    assert set(document["summary"]) == SUMMARY_KEYS
    assert set(document["summary"]["findings_by_severity"]) == SEVERITY_KEYS
    assert list(validator.iter_errors(document)) == []


# A2 / A3 ----------------------------------------------------------------------


def test_a2_a_missing_summary_fails_the_schema(
    validator: Draft202012Validator, payload: dict
) -> None:
    payload.pop("summary")
    errors = list(validator.iter_errors(payload))
    assert errors, "summary is a required top-level field"


def test_a3_a_null_summary_fails_the_schema(
    validator: Draft202012Validator, payload: dict
) -> None:
    payload["summary"] = None
    assert list(validator.iter_errors(payload)), "summary must never be null"


# A4 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        ("asset_count",),
        ("finding_count",),
        ("findings_by_severity",),
        ("findings_by_severity", "error"),
        ("findings_by_severity", "warning"),
        ("findings_by_severity", "info"),
    ],
    ids=lambda path: ".".join(path),
)
def test_a4_a_missing_required_summary_field_fails_the_schema(
    validator: Draft202012Validator, payload: dict, path: tuple[str, ...]
) -> None:
    target = payload["summary"]
    for key in path[:-1]:
        target = target[key]
    target.pop(path[-1])
    assert list(validator.iter_errors(payload))


# A5 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        ("checks_planned",),
        ("checks_completed",),
        ("assets",),
        ("findings_by_severity", "unknown"),
    ],
    ids=lambda path: ".".join(path),
)
def test_a5_an_undefined_summary_field_fails_the_schema(
    validator: Draft202012Validator, payload: dict, path: tuple[str, ...]
) -> None:
    target = payload["summary"]
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = 0
    assert list(validator.iter_errors(payload))


# A6 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_value",
    [-1, 1.5, True, "3", None],
    ids=["negative", "float", "boolean", "string", "null"],
)
@pytest.mark.parametrize(
    "path",
    [
        ("asset_count",),
        ("finding_count",),
        ("findings_by_severity", "error"),
    ],
    ids=lambda path: ".".join(path),
)
def test_a6_a_non_count_value_fails_the_schema(
    validator: Draft202012Validator, payload: dict, path: tuple[str, ...], bad_value: object
) -> None:
    target = payload["summary"]
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = bad_value
    assert list(validator.iter_errors(payload)), f"{'.'.join(path)} accepted {bad_value!r}"


# A7 / A8 / A9 -----------------------------------------------------------------


def test_a7_a_wrong_asset_count_fails_construction(report: RunReport) -> None:
    wrong = RunSummary(
        asset_count=report.summary.asset_count + 1,
        finding_count=report.summary.finding_count,
        findings_by_severity=dict(report.summary.findings_by_severity),
    )
    with pytest.raises(ModelError, match="asset_count"):
        replace(report, summary=wrong)


def test_a8_a_wrong_finding_total_fails_construction(report: RunReport) -> None:
    counts = dict(report.summary.findings_by_severity)
    counts["error"] += 1
    counts["warning"] += 1
    wrong = RunSummary(
        asset_count=report.summary.asset_count,
        finding_count=report.summary.finding_count + 2,
        findings_by_severity=counts,
    )
    with pytest.raises(ModelError, match="does not match its assets"):
        replace(report, summary=wrong)


def test_a9_a_wrong_severity_split_fails_even_when_the_total_agrees(
    report: RunReport,
) -> None:
    """The total staying right is the dangerous case: only a per-severity
    recount catches a report that moved a warning into the error column."""
    counts = dict(report.summary.findings_by_severity)
    assert counts["warning"] >= 1
    counts["warning"] -= 1
    counts["info"] += 1
    wrong = RunSummary(
        asset_count=report.summary.asset_count,
        finding_count=report.summary.finding_count,
        findings_by_severity=counts,
    )
    assert sum(counts.values()) == report.summary.finding_count
    with pytest.raises(ModelError, match="does not match its assets"):
        replace(report, summary=wrong)


# A10 --------------------------------------------------------------------------


def test_a10_build_derives_the_summary_from_the_assets(report: RunReport) -> None:
    rebuilt = RunReport.build(
        context=report.context,
        assets=report.assets,
        quality_verdict=report.quality_verdict,
        warnings=report.warnings,
    )
    assert rebuilt.summary.to_dict() == report.summary.to_dict()
    assert rebuilt.to_dict() == report.to_dict()


# A11 --------------------------------------------------------------------------


def test_a11_from_dict_rejects_an_inconsistent_summary(payload: dict) -> None:
    """Recalculating the numbers here would hide a broken producer; the loader
    has to refuse the document and name the field."""
    payload["summary"]["asset_count"] = 99
    with pytest.raises(ModelError, match="asset_count"):
        RunReport.from_dict(payload)


def test_a11_from_dict_requires_the_summary_object(payload: dict) -> None:
    payload.pop("summary")
    with pytest.raises(ModelError, match="summary"):
        RunReport.from_dict(payload)


# A12 --------------------------------------------------------------------------


def test_a12_a_round_trip_keeps_the_summary_identical(payload: dict) -> None:
    report = RunReport.from_dict(copy.deepcopy(payload))
    dumped = report.to_dict()
    assert dumped["summary"] == payload["summary"]
    assert RunReport.from_dict(dumped).to_dict()["summary"] == payload["summary"]


# A13 --------------------------------------------------------------------------


def test_a13_coverage_counters_are_not_repeated_in_the_summary(payload: dict) -> None:
    summary = set(payload["summary"])
    assert summary == SUMMARY_KEYS
    assert {"planned", "completed"} & summary == set()
    assert {"checks_planned", "checks_completed"} & summary == set()


def test_a13_coverage_remains_the_only_place_check_states_are_counted(
    report: RunReport,
) -> None:
    assert report.coverage.planned >= 0
    assert not hasattr(report.summary, "planned")
    assert not hasattr(report.summary, "checks_planned")
