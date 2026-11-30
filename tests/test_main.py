from pathlib import Path
from types import SimpleNamespace

from media_quality_lab import cli as app


def sample_metadata():
    return {
        "filename": "sample.mp4",
        "video_codec": "h264",
        "width": 1280,
        "height": 720,
        "fps": 30.0,
    }


def sample_quality():
    return {
        "filename": "sample.mp4",
        "overall_status": "PASS",
        "pass_count": 8,
        "warning_count": 0,
        "fail_count": 0,
        "checks": [],
    }


def sample_anomaly():
    return {
        "filename": "sample.mp4",
        "analysis_status": "SUCCESS",
        "black_screen": {
            "detected": True,
            "event_count": 1,
            "total_duration_seconds": 3.0,
            "events": [
                {
                    "start_seconds": 4.0,
                    "end_seconds": 7.0,
                    "duration_seconds": 3.0,
                }
            ],
        },
        "freeze": {
            "detected": False,
            "event_count": 0,
            "total_duration_seconds": 0,
            "events": [],
        },
        "blur": {
            "sample_fps": 1.0,
            "sampled_frames": 10,
            "score_mean": 5.8,
            "score_min": 5.5,
            "score_max": 6.0,
            "metric": "FFmpeg blurdetect",
        },
        "signal_stats": {
            "sampled_frames": 10,
            "yavg_mean": 120.0,
            "ymin_min": 0.0,
            "ymax_max": 235.0,
            "uavg_mean": 128.0,
            "vavg_mean": 127.0,
        },
    }


def setup_main_mocks(monkeypatch, tmp_path):
    video = tmp_path / "sample.mp4"

    tools = SimpleNamespace(
        ffmpeg_path=tmp_path / "ffmpeg.exe",
        ffprobe_path=tmp_path / "ffprobe.exe",
    )

    exported = {}

    monkeypatch.setattr(
        app,
        "scan_videos",
        lambda input_dir: [video],
    )

    monkeypatch.setattr(
        app,
        "load_quality_rules",
        lambda: {"rules": {}},
    )

    monkeypatch.setattr(
        app,
        "load_toolchain",
        lambda: tools,
    )

    monkeypatch.setattr(
        app,
        "VIDEO_REPORT_PATH",
        tmp_path / "video_report.csv",
    )

    monkeypatch.setattr(
        app,
        "QUALITY_REPORT_PATH",
        tmp_path / "quality_report.csv",
    )

    monkeypatch.setattr(
        app,
        "ANOMALY_REPORT_PATH",
        tmp_path / "anomaly_report.csv",
    )

    def fake_export(results, output_path):
        output_path = Path(output_path)
        exported[output_path.name] = results
        return output_path

    monkeypatch.setattr(app, "export_to_csv", fake_export)

    return video, tools, exported


def test_flatten_anomaly_result():
    row = app.flatten_anomaly_result(sample_anomaly())

    assert row["filename"] == "sample.mp4"
    assert row["analysis_status"] == "SUCCESS"

    assert row["black_screen_event_count"] == 1
    assert row["black_screen_total_duration_seconds"] == 3.0
    assert '"start_seconds": 4.0' in row["black_screen_events_json"]

    assert row["freeze_event_count"] == 0
    assert row["blur_score_mean"] == 5.8
    assert row["signal_sampled_frames"] == 10
    assert row["yavg_mean"] == 120.0


def test_make_failed_anomaly_row_has_consistent_fields():
    failed = app.make_failed_anomaly_row(
        "sample.mp4",
        "FFmpeg timeout",
    )

    success = app.flatten_anomaly_result(sample_anomaly())

    assert set(failed.keys()) == set(success.keys())
    assert failed["analysis_status"] == "FAILED"
    assert failed["analysis_error"] == "FFmpeg timeout"
    assert failed["black_screen_events_json"] == "[]"


def test_quality_error_is_not_misclassified_as_media_failure():
    row = app.make_quality_error_row(
        "sample.mp4",
        "configuration error",
    )

    assert row["overall_status"] == "NOT_EVALUATED"
    assert row["fail_count"] == 0
    assert "质检执行失败" in row["inspection_error"]


def test_main_exports_three_reports(monkeypatch, tmp_path):
    video, tools, exported = setup_main_mocks(
        monkeypatch,
        tmp_path,
    )

    def fake_probe(path, ffprobe_path):
        assert path == video
        assert ffprobe_path == tools.ffprobe_path
        return sample_metadata()

    def fake_anomaly(video_path, ffmpeg_path, timeout):
        assert video_path == video
        assert ffmpeg_path == tools.ffmpeg_path
        assert timeout == app.ANALYSIS_TIMEOUT_SECONDS
        return sample_anomaly()

    monkeypatch.setattr(app, "probe_video", fake_probe)
    monkeypatch.setattr(app, "analyze_quality", lambda metadata, rules: sample_quality())
    monkeypatch.setattr(app, "analyze_video", fake_anomaly)

    app.main()

    assert set(exported) == {
        "video_report.csv",
        "quality_report.csv",
        "anomaly_report.csv",
    }

    assert len(exported["video_report.csv"]) == 1
    assert len(exported["quality_report.csv"]) == 1
    assert len(exported["anomaly_report.csv"]) == 1

    assert exported["quality_report.csv"][0]["overall_status"] == "PASS"
    assert exported["anomaly_report.csv"][0]["black_screen_event_count"] == 1


def test_probe_failure_does_not_block_anomaly_analysis(
    monkeypatch,
    tmp_path,
):
    video, tools, exported = setup_main_mocks(
        monkeypatch,
        tmp_path,
    )

    anomaly_called = []

    def fake_probe(path, ffprobe_path):
        raise RuntimeError("FFprobe execution failed")

    def fake_anomaly(video_path, ffmpeg_path, timeout):
        anomaly_called.append(video_path)
        return sample_anomaly()

    monkeypatch.setattr(app, "probe_video", fake_probe)
    monkeypatch.setattr(app, "analyze_video", fake_anomaly)

    app.main()

    assert anomaly_called == [video]

    assert "video_report.csv" not in exported
    assert exported["quality_report.csv"][0]["overall_status"] == "FAIL"
    assert exported["anomaly_report.csv"][0]["analysis_status"] == "SUCCESS"


def test_quality_failure_does_not_become_media_failure(
    monkeypatch,
    tmp_path,
):
    video, tools, exported = setup_main_mocks(
        monkeypatch,
        tmp_path,
    )

    monkeypatch.setattr(
        app,
        "probe_video",
        lambda path, ffprobe_path: sample_metadata(),
    )

    def failed_quality(metadata, rules):
        raise RuntimeError("quality analyzer internal error")

    monkeypatch.setattr(app, "analyze_quality", failed_quality)
    monkeypatch.setattr(
        app,
        "analyze_video",
        lambda video_path, ffmpeg_path, timeout: sample_anomaly(),
    )

    app.main()

    assert len(exported["video_report.csv"]) == 1

    quality_row = exported["quality_report.csv"][0]

    assert quality_row["overall_status"] == "NOT_EVALUATED"
    assert quality_row["fail_count"] == 0
    assert "质检执行失败" in quality_row["inspection_error"]

    assert exported["anomaly_report.csv"][0]["analysis_status"] == "SUCCESS"


def test_anomaly_failure_does_not_change_quality_result(
    monkeypatch,
    tmp_path,
):
    video, tools, exported = setup_main_mocks(
        monkeypatch,
        tmp_path,
    )

    monkeypatch.setattr(
        app,
        "probe_video",
        lambda path, ffprobe_path: sample_metadata(),
    )

    monkeypatch.setattr(
        app,
        "analyze_quality",
        lambda metadata, rules: sample_quality(),
    )

    def failed_anomaly(video_path, ffmpeg_path, timeout):
        raise RuntimeError("FFmpeg anomaly analysis timeout")

    monkeypatch.setattr(app, "analyze_video", failed_anomaly)

    app.main()

    assert exported["quality_report.csv"][0]["overall_status"] == "PASS"

    anomaly_row = exported["anomaly_report.csv"][0]

    assert anomaly_row["analysis_status"] == "FAILED"
    assert "timeout" in anomaly_row["analysis_error"]


def test_failed_anomaly_rows_are_csv_compatible():
    success = app.flatten_anomaly_result(sample_anomaly())
    failed = app.make_failed_anomaly_row("failed.mp4", "test error")

    assert list(success.keys()) == list(failed.keys())
