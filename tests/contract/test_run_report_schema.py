"""JSON Schema contract for the v1 run report.

The schema guards *structure*; cross-field meaning is guarded in
``test_state_invariants.py``. Both halves matter: a schema that only checks
shapes would happily accept ``execution_status=failed`` together with
``evaluation_status=pass``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from media_quality_lab.models import RunReport

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schemas"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
FIXTURES = sorted(FIXTURE_DIR.glob("*.json"))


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
    return Draft202012Validator(
        schema,
        registry=_registry(),
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )


def test_fixtures_are_discoverable() -> None:
    names = {path.name for path in FIXTURES}
    assert names == {
        "report_pass.json",
        "report_partial.json",
        "report_failed.json",
        "report_multi_event.json",
        "report_audio_only.json",
    }


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda path: path.stem)
def test_fixture_validates_against_schema(validator: Draft202012Validator, fixture: Path) -> None:
    errors = sorted(validator.iter_errors(_load(fixture)), key=lambda err: list(err.path))
    assert errors == [], "\n".join(f"{list(err.path)}: {err.message}" for err in errors)


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda path: path.stem)
def test_fixture_round_trips_through_the_model(validator: Draft202012Validator, fixture: Path) -> None:
    """Load a fixture into the model, dump it back, and re-validate.

    A round trip that changes the document means the model and the schema have
    already drifted apart, which is exactly what a frozen contract forbids.
    """
    payload = _load(fixture)
    report = RunReport.from_dict(payload)
    dumped = report.to_dict()
    assert dumped == payload
    assert list(validator.iter_errors(dumped)) == []


def test_schema_rejects_unknown_top_level_field(validator: Draft202012Validator) -> None:
    payload = _load(FIXTURE_DIR / "report_pass.json")
    payload["unexpected_field"] = True
    assert list(validator.iter_errors(payload))


def test_schema_rejects_missing_schema_version(validator: Draft202012Validator) -> None:
    payload = _load(FIXTURE_DIR / "report_pass.json")
    payload.pop("schema_version")
    assert list(validator.iter_errors(payload))


def test_schema_rejects_absolute_paths_disguised_as_display_names(
    validator: Draft202012Validator,
) -> None:
    """Contract: the schema must not require local absolute paths anywhere.

    A published report may only carry relative display names, so a Windows path
    in ``display_name`` is rejected by the same rule that keeps baseline
    snapshots shareable.
    """
    payload = _load(FIXTURE_DIR / "report_pass.json")
    payload["assets"][0]["display_name"] = r"D:\proj\private\upload_ok.mp4"
    errors = list(validator.iter_errors(payload))
    assert errors, "absolute paths must not be accepted as an asset display name"
