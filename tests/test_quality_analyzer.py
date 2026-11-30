import pytest

from media_quality_lab.core.quality_analyzer import (
    analyze_quality,
    load_quality_rules,
)


@pytest.fixture
def rules():
    """加载项目默认质量规则。"""
    return load_quality_rules()


@pytest.fixture
def valid_probe_result():
    """构造一份符合全部初始规则的模拟视频信息。"""
    return {
        "filename": "sample.mp4",
        "file_path": "D:/videos/sample.mp4",
        "format": "mov,mp4,m4a,3gp,3g2,mj2",
        "duration": 60.0,
        "size": 20_000_000,
        "bit_rate": 3_000_000,
        "video_codec": "h264",
        "width": 1920,
        "height": 1080,
        "fps": 30.0,
        "video_bit_rate": 2_500_000,
        "audio_codec": "aac",
        "sample_rate": 44100,
        "channels": 2,
        "has_video": True,
        "has_audio": True,
    }


def get_check(result, check_name):
    """根据检测项名称获取对应结果。"""
    return next(
        item for item in result["checks"]
        if item["check"] == check_name
    )


def test_all_rules_pass(valid_probe_result, rules):
    """所有检测项符合要求时，最终状态应为 PASS。"""
    result = analyze_quality(valid_probe_result, rules)

    assert result["overall_status"] == "PASS"
    assert result["pass_count"] == 8
    assert result["warning_count"] == 0
    assert result["fail_count"] == 0
    assert len(result["checks"]) == 8


def test_unsupported_extension_fails(valid_probe_result, rules):
    """不支持的文件格式应触发 FAIL。"""
    valid_probe_result["filename"] = "sample.webm"
    valid_probe_result["file_path"] = "D:/videos/sample.webm"

    result = analyze_quality(valid_probe_result, rules)

    assert result["overall_status"] == "FAIL"
    assert get_check(result, "allowed_extensions")["status"] == "FAIL"


def test_low_resolution_fails(valid_probe_result, rules):
    """分辨率不足应触发 FAIL。"""
    valid_probe_result["width"] = 640
    valid_probe_result["height"] = 480

    result = analyze_quality(valid_probe_result, rules)

    assert result["overall_status"] == "FAIL"
    assert get_check(result, "resolution")["status"] == "FAIL"


@pytest.mark.parametrize("fps", [23.9, 60.1])
def test_frame_rate_out_of_range_fails(valid_probe_result, rules, fps):
    """低于24或高于60 FPS应触发 FAIL。"""
    valid_probe_result["fps"] = fps

    result = analyze_quality(valid_probe_result, rules)

    assert result["overall_status"] == "FAIL"
    assert get_check(result, "frame_rate")["status"] == "FAIL"


@pytest.mark.parametrize("fps", [24, 60])
def test_frame_rate_boundary_passes(valid_probe_result, rules, fps):
    """24和60 FPS两个边界值应通过。"""
    valid_probe_result["fps"] = fps

    result = analyze_quality(valid_probe_result, rules)

    assert get_check(result, "frame_rate")["status"] == "PASS"


@pytest.mark.parametrize("duration", [1, 180])
def test_duration_boundary_passes(valid_probe_result, rules, duration):
    """1秒和180秒两个时长边界值应通过。"""
    valid_probe_result["duration"] = duration

    result = analyze_quality(valid_probe_result, rules)

    assert get_check(result, "duration")["status"] == "PASS"


def test_missing_audio_produces_warning(valid_probe_result, rules):
    """缺少音频流应触发 WARNING，而不是 FAIL。"""
    valid_probe_result["has_audio"] = False

    result = analyze_quality(valid_probe_result, rules)

    assert result["overall_status"] == "WARNING"
    assert result["warning_count"] == 1
    assert get_check(result, "audio_stream")["status"] == "WARNING"


def test_unsupported_codec_produces_warning(valid_probe_result, rules):
    """不推荐的视频编码应触发 WARNING。"""
    valid_probe_result["video_codec"] = "mpeg4"

    result = analyze_quality(valid_probe_result, rules)

    assert result["overall_status"] == "WARNING"
    assert get_check(result, "video_codec")["status"] == "WARNING"


def test_low_video_bitrate_produces_warning(valid_probe_result, rules):
    """视频码率低于1 Mbps应触发 WARNING。"""
    valid_probe_result["video_bit_rate"] = 500_000

    result = analyze_quality(valid_probe_result, rules)

    assert result["overall_status"] == "WARNING"
    assert get_check(result, "video_bitrate")["status"] == "WARNING"


def test_fail_has_priority_over_warning(valid_probe_result, rules):
    """同时出现 FAIL 和 WARNING 时，最终状态应为 FAIL。"""
    valid_probe_result["width"] = 640
    valid_probe_result["height"] = 480
    valid_probe_result["has_audio"] = False

    result = analyze_quality(valid_probe_result, rules)

    assert result["overall_status"] == "FAIL"
    assert result["fail_count"] >= 1
    assert result["warning_count"] >= 1


def test_portrait_video_passes_resolution(valid_probe_result, rules):
    """720x1280竖屏视频应满足初始分辨率要求。"""
    valid_probe_result["width"] = 720
    valid_probe_result["height"] = 1280

    result = analyze_quality(valid_probe_result, rules)

    assert get_check(result, "resolution")["status"] == "PASS"
    assert result["overall_status"] == "PASS"


def test_missing_frame_rate_fails(valid_probe_result, rules):
    """缺失帧率不能被误判为合格。"""
    valid_probe_result["fps"] = None

    result = analyze_quality(valid_probe_result, rules)

    assert result["overall_status"] == "FAIL"
    assert get_check(result, "frame_rate")["status"] == "FAIL"


def test_missing_resolution_fails(valid_probe_result, rules):
    """缺失分辨率不能被误判为合格。"""
    valid_probe_result["width"] = None
    valid_probe_result["height"] = None

    result = analyze_quality(valid_probe_result, rules)

    assert result["overall_status"] == "FAIL"
    assert get_check(result, "resolution")["status"] == "FAIL"


def test_missing_video_stream_fails(valid_probe_result, rules):
    """缺少视频流应触发 FAIL。"""
    valid_probe_result["has_video"] = False

    result = analyze_quality(valid_probe_result, rules)

    assert result["overall_status"] == "FAIL"
    assert get_check(result, "video_stream")["status"] == "FAIL"
