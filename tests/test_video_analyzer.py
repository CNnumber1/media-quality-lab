from media_quality_lab.analysis.video_analyzer import (
    _extract_metadata_numbers,
    _parse_intervals,
    _summarize,
)


def test_extract_metadata_numbers():
    output = """
frame:0 pts:0 pts_time:0
lavfi.blur=1.250000
frame:1 pts:1 pts_time:1
lavfi.blur=2.500000
"""
    assert _extract_metadata_numbers(output, "lavfi.blur") == [
        1.25,
        2.5,
    ]


def test_extract_metadata_numbers_with_log_prefix():
    output = """
[Parsed_metadata_0 @ 0x123] lavfi.blur=1.750000
"""
    assert _extract_metadata_numbers(output, "lavfi.blur") == [
        1.75,
    ]


def test_parse_single_black_interval():
    output = """
frame:10 pts:10 pts_time:1.0
lavfi.black_start=1.000000
frame:40 pts:40 pts_time:4.0
lavfi.black_end=4.000000
"""

    events = _parse_intervals(
        output,
        "lavfi.black_start",
        "lavfi.black_end",
    )

    assert len(events) == 1
    assert events[0]["start_seconds"] == 1.0
    assert events[0]["end_seconds"] == 4.0
    assert events[0]["duration_seconds"] == 3.0


def test_parse_multiple_freeze_intervals():
    output = """
lavfi.freezedetect.freeze_start=2.0
lavfi.freezedetect.freeze_end=5.0
lavfi.freezedetect.freeze_duration=3.0
lavfi.freezedetect.freeze_start=8.0
lavfi.freezedetect.freeze_end=11.5
lavfi.freezedetect.freeze_duration=3.5
"""

    events = _parse_intervals(
        output,
        "lavfi.freezedetect.freeze_start",
        "lavfi.freezedetect.freeze_end",
        "lavfi.freezedetect.freeze_duration",
    )

    assert len(events) == 2
    assert events[0]["duration_seconds"] == 3.0
    assert events[1]["duration_seconds"] == 3.5


def test_parse_open_interval_without_end():
    output = "lavfi.black_start=12.5"

    events = _parse_intervals(
        output,
        "lavfi.black_start",
        "lavfi.black_end",
    )

    assert len(events) == 1
    assert events[0]["start_seconds"] == 12.5
    assert events[0]["end_seconds"] is None
    assert events[0]["duration_seconds"] is None


def test_parse_empty_output():
    assert _parse_intervals(
        "",
        "lavfi.black_start",
        "lavfi.black_end",
    ) == []


def test_summarize_values():
    result = _summarize([1.0, 2.0, 3.0])

    assert result == {
        "count": 3,
        "mean": 2.0,
        "min": 1.0,
        "max": 3.0,
    }


def test_summarize_empty_values():
    result = _summarize([])

    assert result == {
        "count": 0,
        "mean": None,
        "min": None,
        "max": None,
    }
