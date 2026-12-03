import pytest

from media_quality_lab.analysis.video_analyzer import (
    _extract_metadata_numbers,
    _parse_intervals,
    _parse_media_duration,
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


def test_parse_media_duration_reads_the_header_line():
    output = """
  Duration: 00:00:03.00, start: 0.000000, bitrate: 210 kb/s
    Stream #0:0: Video: h264
"""
    assert _parse_media_duration(output) == 3.0


def test_parse_media_duration_handles_hours_and_is_none_when_absent():
    assert _parse_media_duration("  Duration: 01:02:03.50, start: 0.0") == 3723.5
    assert _parse_media_duration("  Duration: N/A, start: 0.0, bitrate: 128 kb/s") is None
    assert _parse_media_duration("") is None


def test_open_interval_is_closed_at_media_eof_when_duration_is_known():
    """跑到片尾的异常区间以媒体 EOF 闭合，而不是零长。"""
    output = """
  Duration: 00:00:03.00, start: 0.000000, bitrate: 210 kb/s
lavfi.black_start=2.400000
"""
    events = _parse_intervals(
        output,
        "lavfi.black_start",
        "lavfi.black_end",
        media_duration=_parse_media_duration(output),
    )

    assert len(events) == 1
    assert events[0]["start_seconds"] == 2.4
    assert events[0]["end_seconds"] == 3.0
    assert events[0]["duration_seconds"] == pytest.approx(0.6, abs=1e-9)
    assert events[0]["end_source"] == "media_eof"


def test_open_freeze_interval_ignores_the_duration_list_when_closed_at_eof():
    """闭合区间不受 ``freeze_duration`` 索引错位影响：长度只由片尾减起点定义。"""
    output = """
  Duration: 00:00:03.00, start: 0.000000
lavfi.freezedetect.freeze_start=0.0
lavfi.freezedetect.freeze_end=1.0
lavfi.freezedetect.freeze_duration=1.0
lavfi.freezedetect.freeze_start=2.4
"""
    events = _parse_intervals(
        output,
        "lavfi.freezedetect.freeze_start",
        "lavfi.freezedetect.freeze_end",
        "lavfi.freezedetect.freeze_duration",
        media_duration=3.0,
    )

    assert [event["duration_seconds"] for event in events] == pytest.approx([1.0, 0.6])
    assert [event["end_source"] for event in events] == ["detector", "media_eof"]


def test_open_interval_stays_open_when_media_duration_is_unknown():
    """读不出媒体时长时保持未闭合：宁可少算，也不编一个结束时间。"""
    events = _parse_intervals(
        "lavfi.black_start=12.5",
        "lavfi.black_start",
        "lavfi.black_end",
        media_duration=None,
    )

    assert events[0]["end_seconds"] is None
    assert events[0]["duration_seconds"] is None
    assert events[0]["end_source"] is None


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
