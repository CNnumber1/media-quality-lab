"""Semantics of measurements and time intervals.

The report has to be able to say "there was a 3.5 s freeze between 4.0 s and
7.5 s" without a reader having to guess whether the interval is inclusive, what
the unit is, or whether the number is a verdict. Those three questions are
answered here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from media_quality_lab.models import (
    Measurement,
    ModelError,
    RunReport,
    TimeRange,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
FIXTURES = sorted(FIXTURE_DIR.glob("*.json"))


def test_interval_is_half_open() -> None:
    window = TimeRange(start_seconds=4.0, end_seconds=7.5)
    assert window.contains(4.0) is True
    assert window.contains(7.499) is True
    assert window.contains(7.5) is False
    assert window.duration_seconds == pytest.approx(3.5)


def test_zero_length_interval_is_expressible() -> None:
    instant = TimeRange(start_seconds=5.0, end_seconds=5.0)
    assert instant.duration_seconds == 0.0
    assert instant.contains(5.0) is False


def test_negative_start_is_rejected() -> None:
    with pytest.raises(ModelError, match="must not be negative"):
        TimeRange(start_seconds=-1.0, end_seconds=2.0)


def test_non_finite_bound_is_rejected() -> None:
    with pytest.raises(ModelError, match="must be finite"):
        TimeRange(start_seconds=0.0, end_seconds=float("inf"))


def test_interval_scope_requires_a_time_range() -> None:
    with pytest.raises(ModelError, match="interval scope but no time_range"):
        Measurement(
            measurement_id="ms-x",
            metric_name="freeze_duration",
            value=3.5,
            scope="interval",
            unit="s",
        )


def test_asset_scope_must_not_carry_a_time_range() -> None:
    with pytest.raises(ModelError, match="must not\\s+carry a time_range"):
        Measurement(
            measurement_id="ms-x",
            metric_name="event_count",
            value=3,
            scope="asset",
            time_range=TimeRange(0.0, 1.0),
        )


def test_known_dimensionless_metric_may_skip_the_unit() -> None:
    measurement = Measurement(
        measurement_id="ms-x", metric_name="event_count", value=3, scope="asset"
    )
    assert measurement.unit is None


def test_loudness_without_unit_is_rejected() -> None:
    with pytest.raises(ModelError, match="must declare a unit"):
        Measurement(
            measurement_id="ms-x", metric_name="integrated_loudness", value=-22.7, scope="stream"
        )


def test_non_numeric_measurement_may_skip_the_unit() -> None:
    measurement = Measurement(
        measurement_id="ms-x", metric_name="detected_codec", value="h264", scope="stream"
    )
    assert measurement.unit is None


def test_unknown_scope_is_rejected() -> None:
    with pytest.raises(ModelError, match="scope must be one of"):
        Measurement(measurement_id="ms-x", metric_name="width", value=1920, scope="frame", unit="px")


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda path: path.stem)
def test_every_measurement_in_every_fixture_is_internally_consistent(fixture: Path) -> None:
    report = RunReport.from_dict(json.loads(fixture.read_text(encoding="utf-8")))
    for asset in report.assets:
        for check in asset.checks:
            for measurement in check.measurements:
                if measurement.scope == "interval":
                    assert measurement.time_range is not None
                    assert measurement.time_range.duration_seconds >= 0
                else:
                    assert measurement.time_range is None
                for finding in check.findings:
                    ids = {m.measurement_id for m in check.measurements}
                    assert set(finding.measurement_refs) <= ids


def test_multi_event_fixture_keeps_three_separate_intervals() -> None:
    report = RunReport.from_dict(
        json.loads((FIXTURE_DIR / "report_multi_event.json").read_text(encoding="utf-8"))
    )
    check = report.assets[0].checks[0]
    intervals = [m.time_range for m in check.measurements if m.time_range is not None]
    assert len(intervals) == 3
    assert len(check.findings) == 3
    # intervals must not silently overlap after sorting
    ordered = sorted(intervals, key=lambda window: window.start_seconds)
    for previous, current in zip(ordered, ordered[1:], strict=False):
        assert previous.end_seconds <= current.start_seconds
