"""The ladder export must measure every sequence at its own frame rate.

The KoNViD sources do not share a frame rate: they run at 24, 25, 30000/1001
and 2997/100 fps. Two defects made the measurement lie about itself, and both
are pinned here:

* the metric filter graph rebuilt both timelines at a hard-coded 30 fps, which
  silently retimed every sequence that was not 30 fps and still produced a
  plausible-looking number for a comparison that never happened;
* the PSNR call omitted ``reference_path``, so the first real run would have
  stopped with ``TypeError`` instead of measuring anything.

Nothing here decodes or encodes video: the FFmpeg boundary is faked, so these
tests assert what the command *would* run and which arguments it would receive.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

import media_quality_lab.ladder.export as export_module
from media_quality_lab.ladder import LadderError

REFERENCE_INFO: dict[str, Any] = {
    "codec": "ffv1",
    "width": 960,
    "height": 540,
    "pixel_format": "yuv420p",
    "fps": "25/1",
    "frames": 200,
    "duration": 8.0,
    "size_bytes": 42000000,
    "video_stream_bitrate": 42000000,
    "container_bitrate": 42000000,
}


def _fake_root_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep FFmpeg arguments readable: the real helper insists on project paths."""
    monkeypatch.setattr(export_module, "_relative_to_root", lambda path: Path(path).name)


# --------------------------------------------------------------------------- #
# frame rates are carried as exact ratios, never rounded and never invented
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("24/1", "24/1"),
        ("25/1", "25/1"),
        ("30000/1001", "30000/1001"),
        ("2997/100", "2997/100"),
        ("30", "30/1"),
        (" 25/1 ", "25/1"),
    ],
)
def test_a_usable_frame_rate_is_passed_through_as_a_ratio(raw: str, expected: str) -> None:
    assert export_module.fps_expression(raw) == expected


@pytest.mark.parametrize("raw", ["", "abc", "25/", "/1", "0/1", "25/0", "-25/1"])
def test_an_unusable_frame_rate_is_rejected_instead_of_guessed(raw: str) -> None:
    with pytest.raises(LadderError):
        export_module.fps_expression(raw)


# --------------------------------------------------------------------------- #
# the metric filter graph
# --------------------------------------------------------------------------- #


def test_the_metric_graph_rebuilds_both_timelines_at_the_sequence_rate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_root_paths(monkeypatch)

    metric_path = tmp_path / "psnr_frames.log"
    captured: dict[str, Any] = {}

    def fake_run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["command"] = command
        metric_path.write_text("n:1 psnr_avg:35.0\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "average:35.0\n", "")

    monkeypatch.setattr(export_module.subprocess, "run", fake_run)

    result = export_module.run_metric(
        Path("ffmpeg"),
        "PSNR",
        tmp_path / "hevc_300k.mp4",
        metric_path,
        tmp_path / "psnr_ffmpeg.log",
        lambda path: f"psnr=stats_file={path}:shortest=1",
        reference_path=tmp_path / "reference_ffv1.mkv",
        fps_expr="25/1",
        progress=lambda _message: None,
    )

    command = captured["command"]
    graph = command[command.index("-filter_complex") + 1]

    assert result["status"] == "SUCCESS"
    # Both inputs are retimed, and both at the reference rate -- not at 30 fps.
    assert graph.count("setpts=N/(25/1*TB)") == 2
    assert "setpts=N/(30*TB)" not in graph
    assert command[command.index("-fps_mode") + 1] == "passthrough"


# --------------------------------------------------------------------------- #
# every metric receives the full call signature
# --------------------------------------------------------------------------- #


def test_every_metric_receives_the_reference_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_root_paths(monkeypatch)

    seen: list[dict[str, Any]] = []

    def fake_run_metric(
        _ffmpeg: Path,
        name: str,
        _distorted_path: Path,
        _metric_path: Path,
        _execution_log_path: Path,
        _metric_expression: Any,
        *,
        reference_path: Path,
        fps_expr: str,
        _progress: Any = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        seen.append({"name": name, "reference_path": reference_path, "fps_expr": fps_expr})
        return {"status": "FAILED", "error": "metric execution is faked in this test"}

    monkeypatch.setattr(export_module, "run_metric", fake_run_metric)
    monkeypatch.setattr(
        export_module, "probe_video", lambda _ffprobe, _path: dict(REFERENCE_INFO)
    )

    experiment_dir = tmp_path / "experiments"
    experiment_dir.mkdir()
    (experiment_dir / "hevc_300k.mp4").write_bytes(b"\x00")

    reference_path = tmp_path / "reference_ffv1.mkv"

    result = export_module.evaluate_sample(
        Path("ffmpeg"),
        Path("ffprobe"),
        {"filename": "hevc_300k.mp4", "target_video_bitrate_kbps": 300},
        dict(REFERENCE_INFO),
        reference_path=reference_path,
        experiment_dir=experiment_dir,
        output_dir=tmp_path / "out",
        model="version=vmaf_v0.6.1",
        expected_frames=None,
        fps_expr="25/1",
        progress=lambda _message: None,
    )

    assert [item["name"] for item in seen] == ["PSNR", "SSIM", "VMAF"]
    assert all(item["reference_path"] == reference_path for item in seen)
    assert all(item["fps_expr"] == "25/1" for item in seen)
    # A faked failure stays visible rather than turning into a zero score.
    assert result["sample"]["sample_status"] == "FAILED"


# --------------------------------------------------------------------------- #
# a manifest may not claim a frame rate the reference does not have
# --------------------------------------------------------------------------- #


class _StubToolchain:
    ffmpeg_path = Path("ffmpeg")
    ffprobe_path = Path("ffprobe")


def test_a_manifest_frame_rate_the_reference_does_not_have_stops_the_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reference = tmp_path / "reference_720p_ffv1.mkv"
    reference.write_bytes(b"")

    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "expected_frames": 200,
                "expected_fps": "30/1",
                "samples": [{"filename": "hevc_300k.mp4"}],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        export_module, "probe_video", lambda _ffprobe, _path: dict(REFERENCE_INFO)
    )

    with pytest.raises(LadderError, match="帧率"):
        export_module.export_ladder(
            manifest_path=manifest,
            reference_path=reference,
            output_dir=tmp_path / "out",
            toolchain=_StubToolchain(),
        )

    # The promise in the message must hold: no report directory appeared.
    assert not (tmp_path / "out").exists()
