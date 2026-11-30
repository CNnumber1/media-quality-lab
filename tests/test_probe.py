import json
import shutil
import subprocess

import pytest

from media_quality_lab.core.probe import (
    ProbeExecutionError,
    parse_frame_rate,
    probe_video,
)
from media_quality_lab.core.toolchain import ToolchainError, load_toolchain


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("30/1", 30.0),
        ("25/1", 25.0),
        ("30000/1001", 29.97),
        ("24000/1001", 23.976),
        ("29.97", 29.97),
        ("60", 60.0),
        (30, 30.0),
    ],
)
def test_parse_valid_frame_rate(value, expected):
    """????????????"""
    assert parse_frame_rate(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "N/A",
        "0/0",
        "0/1",
        "-30/1",
        "invalid",
        "inf",
    ],
)
def test_parse_invalid_frame_rate(value):
    """????????????? None?"""
    assert parse_frame_rate(value) is None


def resolve_test_tools():
    """???????????????????? PATH?"""
    try:
        tools = load_toolchain()
        return str(tools.ffmpeg_path), str(tools.ffprobe_path)

    except ToolchainError:
        ffmpeg = shutil.which("ffmpeg")
        ffprobe = shutil.which("ffprobe")

        if not ffmpeg or not ffprobe:
            pytest.skip(
                "??? FFmpeg / FFprobe???????????"
            )

        return ffmpeg, ffprobe


def create_synthetic_video(tmp_path):
    """?? FFmpeg ???????????????????"""
    ffmpeg, ffprobe = resolve_test_tools()

    sample = tmp_path / "synthetic_probe_test.mp4"

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-f", "lavfi",
        "-i", "testsrc=size=160x120:rate=24",
        "-t", "1",
        "-an",
        "-c:v", "mpeg4",
        "-pix_fmt", "yuv420p",
        "-frames:v", "24",
        str(sample),
    ]

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )

    if result.returncode != 0:
        pytest.fail(
            "FFmpeg ???????????\n"
            + result.stderr
        )

    if not sample.is_file() or sample.stat().st_size == 0:
        pytest.fail("FFmpeg ????????????")

    return sample, ffprobe


def test_probe_real_video(tmp_path):
    """??????????? FFprobe ??????"""
    sample, ffprobe = create_synthetic_video(tmp_path)

    metadata = probe_video(
        sample,
        ffprobe_path=ffprobe,
    )

    required_fields = [
        "filename",
        "format",
        "duration",
        "size",
        "video_codec",
        "width",
        "height",
        "fps",
        "has_video",
        "has_audio",
        "video_stream_count",
        "audio_stream_count",
        "video_streams_json",
        "audio_streams_json",
    ]

    for field in required_fields:
        assert field in metadata, f"?????{field}"

    assert metadata["filename"] == sample.name
    assert metadata["has_video"] is True
    assert metadata["has_audio"] is False

    assert metadata["duration"] > 0
    assert metadata["size"] > 0
    assert metadata["width"] == 160
    assert metadata["height"] == 120
    assert metadata["fps"] == 24.0

    video_streams = json.loads(
        metadata["video_streams_json"]
    )
    assert isinstance(video_streams, list)
    assert len(video_streams) >= 1

    audio_streams = json.loads(
        metadata["audio_streams_json"]
    )
    assert isinstance(audio_streams, list)
    assert len(audio_streams) == 0


def test_probe_invalid_ffprobe_path(tmp_path):
    """???????? FFprobe ?????????????"""
    sample = tmp_path / "placeholder.mp4"
    sample.write_bytes(b"temporary test placeholder")

    missing_ffprobe = tmp_path / "missing_ffprobe.exe"

    with pytest.raises(ProbeExecutionError):
        probe_video(
            sample,
            ffprobe_path=missing_ffprobe,
        )
