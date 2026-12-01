"""End-to-end integration tests for the real Media Quality Lab CLI pipeline.

Design notes
------------
* Every media fixture is synthesised locally with FFmpeg (``lavfi`` sources),
  so the suite runs on any machine with FFmpeg/FFprobe installed and never
  depends on private footage or the git-ignored ``data/`` directory.
* The tests drive the real ``media_quality_lab.cli.main()`` entry point. Only
  the input/output locations and the toolchain configuration file are
  redirected into pytest temporary directories; FFprobe probing, the eight
  quality rules, black/freeze analysis, blur/signal sampling and the CSV export
  all run for real.
* Files are generated once per session and copied into each test's own input
  directory, so no test can influence another one.
"""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

import pytest

from media_quality_lab import cli as app
from media_quality_lab.core import toolchain as toolchain_module

pytestmark = pytest.mark.integration

VIDEO_REPORT = "video_report.csv"
QUALITY_REPORT = "quality_report.csv"
ANOMALY_REPORT = "anomaly_report.csv"

REPORT_NAMES = (VIDEO_REPORT, QUALITY_REPORT, ANOMALY_REPORT)

#: Fields every quality report row must carry, before the per-check columns.
QUALITY_BASE_FIELDS = (
    "filename",
    "overall_status",
    "pass_count",
    "warning_count",
    "fail_count",
    "inspection_error",
)

#: Metadata fields the CLI must always be able to report.
METADATA_FIELDS = ("filename", "video_codec", "width", "height", "fps", "duration")


# ---------------------------------------------------------------------------
# FFmpeg sample synthesis
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def ffmpeg_binaries() -> tuple[Path, Path]:
    """Locate real FFmpeg/FFprobe executables or skip the whole module."""
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")

    if not ffmpeg or not ffprobe:
        pytest.skip("未找到 FFmpeg/FFprobe，跳过端到端集成测试")

    return Path(ffmpeg), Path(ffprobe)


def _encode(ffmpeg: Path, args: Iterable[str]) -> None:
    """Run one FFmpeg invocation and fail loudly when sample creation breaks."""
    command = [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error", *args]

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )

    assert result.returncode == 0, (
        "FFmpeg 合成样本失败：\n"
        f"命令：{' '.join(command)}\n"
        f"输出：{(result.stderr or '')[-2000:]}"
    )


def _video_encoder_args(ffmpeg: Path) -> list[str]:
    """Pick a widely available encoder so the fixtures stay portable."""
    result = subprocess.run(
        [str(ffmpeg), "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )

    if "libx264" in (result.stdout or ""):
        return ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]

    return ["-c:v", "mpeg4", "-pix_fmt", "yuv420p"]


@pytest.fixture(scope="session")
def samples(tmp_path_factory, ffmpeg_binaries) -> dict[str, Path]:
    """Synthesise the whole sample set once per session."""
    ffmpeg, _ = ffmpeg_binaries
    root = tmp_path_factory.mktemp("synthetic_samples")
    encoder = _video_encoder_args(ffmpeg)

    created: dict[str, Path] = {}

    # 1. Normal, fully compliant 720p clip with an audio track.
    normal_720p = root / "normal_720p.mp4"
    _encode(
        ffmpeg,
        [
            "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=44100:duration=3",
            *encoder,
            "-b:v", "2M",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest",
            str(normal_720p),
        ],
    )
    created[normal_720p.name] = normal_720p

    # 2. Small silent clip: still parseable, but breaks the quality rules.
    small_360p = root / "small_360p.mp4"
    _encode(
        ffmpeg,
        [
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15:duration=3",
            *encoder,
            str(small_360p),
        ],
    )
    created[small_360p.name] = small_360p

    # 3. Defective clip: 2.5 s pure black, 3 s frozen picture, 1.5 s motion.
    defective = root / "defective_black_freeze.mp4"
    _encode(
        ffmpeg,
        [
            "-f", "lavfi", "-i", "color=black:size=320x240:rate=25:duration=2.5",
            "-f", "lavfi", "-i", "color=blue:size=320x240:rate=25:duration=3",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=1.5",
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
            "-map", "[v]",
            *encoder,
            "-g", "25",
            str(defective),
        ],
    )
    created[defective.name] = defective

    # 4. Audio-only MP4: valid container, but no video stream at all.
    audio_only = root / "audio_only.mp4"
    _encode(
        ffmpeg,
        [
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2",
            "-c:a", "aac", "-b:a", "96k",
            str(audio_only),
        ],
    )
    created[audio_only.name] = audio_only

    # 5. Additional containers for the mixed-format batch.
    mixed_mkv = root / "mixed_clip.mkv"
    _encode(
        ffmpeg,
        [
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=2",
            *encoder,
            str(mixed_mkv),
        ],
    )
    created[mixed_mkv.name] = mixed_mkv

    mixed_avi = root / "mixed_clip.avi"
    _encode(
        ffmpeg,
        [
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=2",
            "-c:v", "mpeg4", "-pix_fmt", "yuv420p",
            str(mixed_avi),
        ],
    )
    created[mixed_avi.name] = mixed_avi

    mixed_mov = root / "mixed_clip.mov"
    _encode(
        ffmpeg,
        [
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=600:sample_rate=44100:duration=2",
            *encoder,
            "-c:a", "aac", "-b:a", "96k",
            "-shortest",
            str(mixed_mov),
        ],
    )
    created[mixed_mov.name] = mixed_mov

    # 6. Corrupted payload wearing a supported extension.
    corrupted = root / "corrupted.mp4"
    corrupted.write_bytes(b"\x00\x01\x02\x03not-a-real-mp4-payload" * 64)
    created[corrupted.name] = corrupted

    return created


# ---------------------------------------------------------------------------
# CLI harness
# ---------------------------------------------------------------------------


@pytest.fixture
def toolchain_config(tmp_path, ffmpeg_binaries) -> Path:
    """Write a real toolchain JSON pointing at the local FFmpeg build."""
    ffmpeg, ffprobe = ffmpeg_binaries
    config = tmp_path / "toolchain.integration.json"
    config.write_text(
        json.dumps(
            {"ffmpeg_path": str(ffmpeg), "ffprobe_path": str(ffprobe)},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return config


@pytest.fixture
def run_pipeline(monkeypatch, toolchain_config):
    """Run the real CLI against redirected input/output directories."""

    def _run(input_dir: Path, output_dir: Path) -> None:
        monkeypatch.setattr(toolchain_module, "DEFAULT_CONFIG", toolchain_config)

        monkeypatch.setattr(app, "INPUT_DIR", input_dir)
        monkeypatch.setattr(app, "OUTPUT_DIR", output_dir)
        monkeypatch.setattr(app, "VIDEO_REPORT_PATH", output_dir / VIDEO_REPORT)
        monkeypatch.setattr(app, "QUALITY_REPORT_PATH", output_dir / QUALITY_REPORT)
        monkeypatch.setattr(app, "ANOMALY_REPORT_PATH", output_dir / ANOMALY_REPORT)
        monkeypatch.setattr(app, "ANALYSIS_TIMEOUT_SECONDS", 300.0)

        app.main()

    return _run


def _stage_input(target: Path, samples: dict[str, Path], names: Iterable[str]) -> Path:
    """Copy the requested samples into a dedicated input directory."""
    target.mkdir(parents=True, exist_ok=True)

    for name in names:
        shutil.copy2(samples[name], target / name)

    return target


def _read_rows(path: Path) -> list[dict[str, str]]:
    """Read one exported CSV report as dictionaries."""
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _header(path: Path) -> list[str]:
    """Return the raw header line of an exported report."""
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return next(csv.reader(handle))


def _rows_by_name(report_path: Path) -> dict[str, dict[str, str]]:
    """Index report rows by file name for readable assertions."""
    return {row["filename"]: row for row in _read_rows(report_path)}


# ---------------------------------------------------------------------------
# 1. Normal batch
# ---------------------------------------------------------------------------


def test_normal_batch_parses_videos_and_exports_three_reports(
    run_pipeline,
    samples,
    tmp_path,
    capsys,
):
    input_dir = _stage_input(
        tmp_path / "input",
        samples,
        ["normal_720p.mp4", "small_360p.mp4"],
    )
    output_dir = tmp_path / "output"

    run_pipeline(input_dir, output_dir)
    stdout = capsys.readouterr().out

    for name in REPORT_NAMES:
        assert (output_dir / name).is_file(), f"缺少报告：{name}"

    assert "批量处理完成" in stdout
    assert "视频总数：2" in stdout

    video_rows = _rows_by_name(output_dir / VIDEO_REPORT)
    assert set(video_rows) == {"normal_720p.mp4", "small_360p.mp4"}

    normal = video_rows["normal_720p.mp4"]
    for field in METADATA_FIELDS:
        assert normal[field], f"媒体报告字段 {field} 为空"

    assert normal["video_codec"] in {"h264", "hevc", "mpeg4"}
    assert normal["width"] == "1280"
    assert normal["height"] == "720"
    assert float(normal["duration"]) > 0

    quality_rows = _rows_by_name(output_dir / QUALITY_REPORT)
    assert set(quality_rows) == set(video_rows)
    assert quality_rows["normal_720p.mp4"]["overall_status"] != "FAIL"
    assert int(quality_rows["normal_720p.mp4"]["pass_count"]) >= 6
    # The silent 360p clip must be caught by the real rule engine.
    assert quality_rows["small_360p.mp4"]["overall_status"] in {"WARNING", "FAIL"}

    anomaly_rows = _rows_by_name(output_dir / ANOMALY_REPORT)
    assert set(anomaly_rows) == set(video_rows)
    for row in anomaly_rows.values():
        assert row["analysis_status"] == "SUCCESS"
        assert int(row["signal_sampled_frames"]) >= 1
        assert row["yavg_mean"] != ""


# ---------------------------------------------------------------------------
# 2. Black screen / freeze detection
# ---------------------------------------------------------------------------


def test_defective_video_reports_black_screen_and_freeze_evidence(
    run_pipeline,
    samples,
    tmp_path,
    capsys,
):
    input_dir = _stage_input(tmp_path / "input", samples, ["defective_black_freeze.mp4"])
    output_dir = tmp_path / "output"

    run_pipeline(input_dir, output_dir)
    stdout = capsys.readouterr().out

    assert "批量处理完成" in stdout

    row = _rows_by_name(output_dir / ANOMALY_REPORT)["defective_black_freeze.mp4"]

    assert row["analysis_status"] == "SUCCESS"
    assert row["black_screen_detected"] == "True"
    assert int(row["black_screen_event_count"]) >= 1
    assert float(row["black_screen_total_duration_seconds"]) > 0

    black_events = json.loads(row["black_screen_events_json"])
    assert black_events, "黑屏事件证据为空"
    assert black_events[0]["start_seconds"] is not None
    assert black_events[0]["end_seconds"] is not None
    assert black_events[0]["duration_seconds"] >= 2.0

    assert row["freeze_detected"] == "True"
    assert int(row["freeze_event_count"]) >= 1

    freeze_events = json.loads(row["freeze_events_json"])
    assert freeze_events, "冻结事件证据为空"
    assert freeze_events[0]["duration_seconds"] >= 2.0

    # The CLI must surface the anomaly counts in its run summary as well.
    assert "黑屏事件总数：" in stdout
    assert "冻结事件总数：" in stdout


# ---------------------------------------------------------------------------
# 3. Corrupted / unsupported inputs must not abort the batch
# ---------------------------------------------------------------------------


def test_corrupted_and_unsupported_files_do_not_abort_batch(
    run_pipeline,
    samples,
    tmp_path,
    capsys,
):
    input_dir = _stage_input(
        tmp_path / "input",
        samples,
        ["normal_720p.mp4", "corrupted.mp4", "audio_only.mp4"],
    )
    (input_dir / "readme.txt").write_text("not a video", encoding="utf-8")
    output_dir = tmp_path / "output"

    run_pipeline(input_dir, output_dir)
    stdout = capsys.readouterr().out

    assert "批量处理完成" in stdout
    assert "媒体解析失败" in stdout
    # The scanner only picks up known video extensions.
    assert "视频总数：3" in stdout

    quality_rows = _rows_by_name(output_dir / QUALITY_REPORT)
    assert set(quality_rows) == {
        "normal_720p.mp4",
        "corrupted.mp4",
        "audio_only.mp4",
    }

    corrupted = quality_rows["corrupted.mp4"]
    assert corrupted["overall_status"] == "FAIL"
    assert "媒体解析失败" in corrupted["inspection_error"]

    audio_only = quality_rows["audio_only.mp4"]
    assert audio_only["overall_status"] == "FAIL"
    assert audio_only["video_stream_status"] == "FAIL"
    assert "视频流" in audio_only["video_stream_message"]

    # The healthy file keeps its real result: one broken file cannot poison it.
    assert quality_rows["normal_720p.mp4"]["overall_status"] != "FAIL"

    video_rows = _rows_by_name(output_dir / VIDEO_REPORT)
    assert set(video_rows) == {"normal_720p.mp4", "audio_only.mp4"}

    anomaly_rows = _rows_by_name(output_dir / ANOMALY_REPORT)
    assert set(anomaly_rows) == set(quality_rows)
    assert anomaly_rows["normal_720p.mp4"]["analysis_status"] == "SUCCESS"
    assert anomaly_rows["corrupted.mp4"]["analysis_status"] == "FAILED"
    assert anomaly_rows["corrupted.mp4"]["analysis_error"]
    assert anomaly_rows["audio_only.mp4"]["analysis_status"] == "FAILED"


# ---------------------------------------------------------------------------
# 4. Mixed containers must keep a stable report schema
# ---------------------------------------------------------------------------


def test_mixed_container_batch_keeps_report_schema_stable(
    run_pipeline,
    samples,
    tmp_path,
    capsys,
):
    names = [
        "normal_720p.mp4",
        "mixed_clip.mkv",
        "mixed_clip.avi",
        "mixed_clip.mov",
    ]
    input_dir = _stage_input(tmp_path / "input", samples, names)
    output_dir = tmp_path / "output"

    run_pipeline(input_dir, output_dir)
    stdout = capsys.readouterr().out

    assert "视频总数：4" in stdout

    expected_quality_header = list(QUALITY_BASE_FIELDS) + [
        f"{check}_{suffix}"
        for check in app.CHECK_NAMES
        for suffix in ("status", "actual", "expected", "message")
    ]
    expected_anomaly_header = list(
        app.make_failed_anomaly_row("probe.mp4", "probe").keys()
    )

    expected_headers = {
        VIDEO_REPORT: None,
        QUALITY_REPORT: expected_quality_header,
        ANOMALY_REPORT: expected_anomaly_header,
    }

    for report_name, expected_header in expected_headers.items():
        report_path = output_dir / report_name
        header = _header(report_path)
        rows = _read_rows(report_path)

        if expected_header is not None:
            assert header == expected_header, f"{report_name} 表头发生漂移"
        else:
            for field in METADATA_FIELDS:
                assert field in header, f"{report_name} 缺少字段 {field}"

        assert len(rows) == 4, f"{report_name} 行数异常：{len(rows)}"
        for row in rows:
            assert list(row.keys()) == header
            assert row["filename"]

    quality_rows = _rows_by_name(output_dir / QUALITY_REPORT)
    assert set(quality_rows) == set(names)

    # Container rules still apply for real: only .mp4/.mov pass the extension check.
    assert quality_rows["mixed_clip.mkv"]["allowed_extensions_status"] == "FAIL"
    assert quality_rows["mixed_clip.avi"]["allowed_extensions_status"] == "FAIL"
    assert quality_rows["normal_720p.mp4"]["allowed_extensions_status"] == "PASS"

    anomaly_rows = _rows_by_name(output_dir / ANOMALY_REPORT)
    for row in anomaly_rows.values():
        assert row["analysis_status"] == "SUCCESS"
        assert row["black_screen_events_json"].startswith("[")
        assert row["freeze_events_json"].startswith("[")


# ---------------------------------------------------------------------------
# 5. Empty / invalid input must fail fast without misleading success
# ---------------------------------------------------------------------------


def test_empty_input_directory_reports_nothing_to_process(
    run_pipeline,
    tmp_path,
    capsys,
):
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    output_dir = tmp_path / "output"

    run_pipeline(input_dir, output_dir)
    stdout = capsys.readouterr().out

    assert "没有发现视频文件" in stdout
    assert "批量处理完成" not in stdout
    assert not output_dir.exists(), "空输入不应创建输出目录"
    for name in REPORT_NAMES:
        assert not (output_dir / name).exists()


def test_missing_input_directory_returns_clear_error(
    run_pipeline,
    tmp_path,
    capsys,
):
    input_dir = tmp_path / "does_not_exist"
    output_dir = tmp_path / "output"

    run_pipeline(input_dir, output_dir)
    stdout = capsys.readouterr().out

    assert "目录扫描失败" in stdout
    assert "目录不存在" in stdout
    assert "批量处理完成" not in stdout
    for name in REPORT_NAMES:
        assert not (output_dir / name).exists()


def test_input_path_that_is_a_file_returns_clear_error(
    run_pipeline,
    tmp_path,
    capsys,
):
    input_dir = tmp_path / "input_is_a_file.mp4"
    input_dir.write_bytes(b"placeholder")
    output_dir = tmp_path / "output"

    run_pipeline(input_dir, output_dir)
    stdout = capsys.readouterr().out

    assert "目录扫描失败" in stdout
    assert "不是文件夹" in stdout
    assert "批量处理完成" not in stdout
    for name in REPORT_NAMES:
        assert not (output_dir / name).exists()
