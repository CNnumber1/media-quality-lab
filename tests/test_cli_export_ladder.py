"""``export-ladder`` must refuse bad requests and report what it measured.

The command decodes video, so these tests never encode anything: they cover the
guard rails that must fire *before* FFmpeg is touched, the narration a reviewer
reads afterwards, and the exit code contract (0 measured / 1 incomplete /
2 request rejected).

The measurement itself is exercised end to end by running the command against
the ladder files, which live outside the repository because they carry real
picture content. What is pinned here is everything that decides whether a run is
allowed to start and how its result is described.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from media_quality_lab.commands.export_ladder import (
    EXIT_CONFIG_ERROR,
    EXIT_INCOMPLETE,
    EXIT_OK,
    format_ladder,
    run_export_ladder,
)
from media_quality_lab.ladder import LadderError, build_ladder_summary


def _reference_files(tmp_path: Path) -> tuple[Path, Path]:
    """Create stand-ins for the reference video and the ladder manifest.

    Both are only checked for existence before the command decides whether it may
    start, so empty files are enough to reach the guard rails under test.
    """
    reference = tmp_path / "reference_720p_ffv1.mkv"
    reference.write_bytes(b"")

    manifest = tmp_path / "hevc_ladder_manifest.json"
    manifest.write_text(
        json.dumps({"expected_frames": 969, "samples": [{"filename": "hevc_1000k.mp4"}]}),
        encoding="utf-8",
    )

    return reference, manifest


def _run(tmp_path: Path, capsys: pytest.CaptureFixture[str], **kwargs: Any) -> int:
    reference, manifest = _reference_files(tmp_path)
    kwargs.setdefault("reference", reference)
    kwargs.setdefault("manifest", manifest)
    kwargs.setdefault("output", tmp_path / "out")

    code = run_export_ladder(**kwargs)
    return code


# --------------------------------------------------------------------------- #
# guard rails: nothing may be written, and nothing may be measured
# --------------------------------------------------------------------------- #


def test_missing_reference_rejects_the_run_with_exit_two(tmp_path, capsys):
    _, manifest = _reference_files(tmp_path)

    code = run_export_ladder(
        manifest=manifest,
        reference=tmp_path / "absent.mkv",
        output=tmp_path / "out",
    )

    captured = capsys.readouterr()

    assert code == EXIT_CONFIG_ERROR
    assert "找不到参考视频" in captured.err
    # The promise in the message must be true: no output directory appeared.
    assert not (tmp_path / "out").exists()


def test_missing_manifest_rejects_the_run_with_exit_two(tmp_path, capsys):
    reference, _ = _reference_files(tmp_path)

    code = run_export_ladder(
        manifest=tmp_path / "absent.json",
        reference=reference,
        output=tmp_path / "out",
    )

    captured = capsys.readouterr()

    assert code == EXIT_CONFIG_ERROR
    assert "找不到码率阶梯清单" in captured.err
    assert not (tmp_path / "out").exists()


def test_manifest_without_rungs_rejects_the_run(tmp_path, capsys):
    reference, _ = _reference_files(tmp_path)
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"samples": []}), encoding="utf-8")

    code = run_export_ladder(manifest=empty, reference=reference, output=tmp_path / "out")

    captured = capsys.readouterr()

    assert code == EXIT_CONFIG_ERROR
    assert "没有任何档位" in captured.err
    assert not (tmp_path / "out").exists()


def test_existing_run_is_never_overwritten(tmp_path, capsys):
    """A populated output directory is rejected, because it is the evidence."""
    reference, manifest = _reference_files(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / "quality_ladder_report.json").write_text("{}", encoding="utf-8")

    code = run_export_ladder(manifest=manifest, reference=reference, output=out)

    captured = capsys.readouterr()

    assert code == EXIT_CONFIG_ERROR
    assert "输出目录非空" in captured.err
    # Untouched, byte for byte.
    assert (out / "quality_ladder_report.json").read_text(encoding="utf-8") == "{}"


def test_rejection_message_promises_only_what_happened(tmp_path, capsys):
    code = run_export_ladder(
        manifest=tmp_path / "absent.json",
        reference=tmp_path / "absent.mkv",
        output=tmp_path / "out",
    )

    captured = capsys.readouterr()

    assert code == EXIT_CONFIG_ERROR
    assert "nothing was written; nothing was overwritten" in captured.err


# --------------------------------------------------------------------------- #
# narration: the rung table a reviewer reads
# --------------------------------------------------------------------------- #


def _row(
    *,
    filename: str = "hevc_1000k.mp4",
    target: int = 1000,
    status: str = "SUCCESS",
    vmaf: float | None = 93.75,
    psnr: float | None = 42.5,
    ssim: float | None = 0.9871,
) -> dict[str, Any]:
    return {
        "filename": filename,
        "target_video_bitrate_kbps": target,
        "video_stream_bitrate_kbps": target * 0.96,
        "actual_container_bitrate_kbps": target * 0.97,
        "duration_seconds": 32.3,
        "frames": 969,
        "psnr_average_db": psnr,
        "ssim_all": ssim,
        "vmaf_mean": vmaf,
        "vmaf_min": vmaf,
        "vmaf_max": vmaf,
        "sample_status": status,
    }


def _report(*rows: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    report: dict[str, Any] = {
        "experiment": "HEVC bitrate ladder quality assessment",
        "manifest": "data/experiments/hevc_ladder_manifest.json",
        "output_dir": "data/experiments/quality_metrics/hevc_ladder_v1",
        "vmaf_model": "version=vmaf_v0.6.1",
        "expected_frames": 969,
        "reference": {
            "codec": "ffv1",
            "width": 1280,
            "height": 720,
            "fps": "30/1",
            "frames": 969,
        },
        "summary": list(rows),
        "paths": {
            "csv": "…/quality_ladder_report.csv",
            "json": "…/quality_ladder_report.json",
            "ladder_summary": "…/ladder_summary.json",
        },
    }
    report.update(overrides)
    return report


def test_rung_table_shows_target_and_measured_bitrate_separately():
    text = format_ladder(_report(_row()))

    assert "1000 kbps" in text
    assert "970.0 kbps" in text
    assert "hevc_1000k.mp4" in text


def test_missing_measurement_is_rendered_as_not_available():
    """A number that was not produced must not look like a number that was."""
    text = format_ladder(_report(_row(status="FAILED_VALIDATION", vmaf=None, psnr=None, ssim=None)))

    assert "n/a" in text
    assert "FAILED_VALIDATION" in text


def test_failed_rung_is_retained_in_the_table():
    """Deleting a failed rung would claim coverage the run does not have."""
    text = format_ladder(
        _report(
            _row(filename="hevc_500k.mp4", target=500),
            _row(filename="hevc_250k.mp4", target=250, status="TIMEOUT"),
        )
    )

    assert "Rungs (2)" in text
    assert "hevc_250k.mp4" in text
    assert "TIMEOUT" in text
    assert "SUCCESS=1" in text
    assert "TIMEOUT=1" in text


def test_narration_states_that_no_threshold_was_applied():
    """The command measures; it does not pass or fail a business criterion."""
    text = format_ladder(_report(_row()))

    assert "none applied (measurement only)" in text
    assert "version=vmaf_v0.6.1" in text


def test_narration_lists_the_files_written():
    text = format_ladder(_report(_row()))

    assert "Written" in text
    assert "quality_ladder_report.json" in text
    assert "ladder_summary.json" in text


# --------------------------------------------------------------------------- #
# exit codes
# --------------------------------------------------------------------------- #


def test_exit_zero_when_every_rung_measured(tmp_path, monkeypatch, capsys):
    report = _report(_row())

    monkeypatch.setattr(
        "media_quality_lab.commands.export_ladder.export_ladder",
        lambda **_kwargs: report,
    )

    code = _run(tmp_path, capsys)

    assert code == EXIT_OK


def test_exit_one_when_the_run_completed_but_a_rung_failed(tmp_path, monkeypatch, capsys):
    report = _report(_row(), _row(filename="hevc_180k.mp4", target=180, status="FAILED_VALIDATION"))

    monkeypatch.setattr(
        "media_quality_lab.commands.export_ladder.export_ladder",
        lambda **_kwargs: report,
    )

    code = _run(tmp_path, capsys)

    assert code == EXIT_INCOMPLETE


def test_ladder_error_surfaces_as_exit_two(tmp_path, monkeypatch, capsys):
    def explode(**_kwargs):
        raise LadderError("参考视频帧数与清单不符")

    monkeypatch.setattr(
        "media_quality_lab.commands.export_ladder.export_ladder",
        explode,
    )

    code = _run(tmp_path, capsys)

    captured = capsys.readouterr()

    assert code == EXIT_CONFIG_ERROR
    assert "参考视频帧数与清单不符" in captured.err


# --------------------------------------------------------------------------- #
# the condensed summary handed to the downstream experiment
# --------------------------------------------------------------------------- #


def test_summary_declares_measured_only_when_all_rungs_succeeded():
    summary = build_ladder_summary(_report(_row(), _row(filename="hevc_500k.mp4", target=500)))

    assert summary["measurement_status"] == "MEASURED"
    assert len(summary["rungs"]) == 2
    assert summary["rungs"][0]["level"] == 1


def test_summary_declares_partial_and_keeps_the_failed_rung():
    summary = build_ladder_summary(
        _report(_row(), _row(filename="hevc_500k.mp4", target=500, status="TIMEOUT"))
    )

    assert summary["measurement_status"] == "PARTIAL"
    # The hole is reported, not hidden.
    assert [rung["sample_status"] for rung in summary["rungs"]] == ["SUCCESS", "TIMEOUT"]


def test_summary_contains_no_threshold_verdict():
    """The summary is data for a decision, never the decision itself."""
    summary = build_ladder_summary(_report(_row()))

    forbidden = {"pass", "fail", "verdict", "grade", "acceptable", "threshold_met"}

    assert not forbidden & set(summary)
    assert not any(forbidden & set(rung) for rung in summary["rungs"])
