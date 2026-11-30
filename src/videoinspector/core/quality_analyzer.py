import json
import math
from pathlib import Path

from ..paths import DEFAULT_QUALITY_RULES

#: Default quality rule configuration file.
DEFAULT_RULES_PATH = DEFAULT_QUALITY_RULES


class QualityConfigError(Exception):
    """质量规则配置错误。"""


def load_quality_rules(config_path=None):
    """读取并验证质量规则 JSON。"""
    path = Path(config_path) if config_path else DEFAULT_RULES_PATH

    if not path.is_file():
        raise QualityConfigError(f"规则配置文件不存在：{path}")

    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise QualityConfigError(f"无法读取质量规则配置：{exc}") from exc

    if not isinstance(config, dict):
        raise QualityConfigError("规则配置根节点必须是 JSON 对象")

    rules = config.get("rules")
    if not isinstance(rules, dict) or not rules:
        raise QualityConfigError("配置中缺少有效的 rules 对象")

    return config


def _to_number(value):
    """将输入转换为有限数值；无效时返回 None。"""
    if value is None or isinstance(value, bool):
        return None

    try:
        number = float(value)
    except (TypeError, ValueError):
        return None

    return number if math.isfinite(number) else None


def analyze_quality(probe_result, rules_config=None):
    """
    根据质量规则分析单个视频。

    参数：
        probe_result: probe_video() 返回的字典
        rules_config: load_quality_rules() 返回的配置；
                      不传时自动读取默认配置

    返回：
        包含 overall_status、checks 和统计数量的字典
    """
    if not isinstance(probe_result, dict):
        raise TypeError("probe_result 必须是字典")

    config = rules_config if rules_config is not None else load_quality_rules()

    if not isinstance(config, dict) or not isinstance(config.get("rules"), dict):
        raise QualityConfigError("rules_config 格式无效")

    rules = config["rules"]
    checks = []

    def add_check(name, passed, actual, expected, rule):
        if not rule.get("enabled", True):
            return

        severity = str(rule.get("severity", "WARNING")).upper()

        if severity not in {"FAIL", "WARNING"}:
            raise QualityConfigError(
                f"规则 {name} 的 severity 必须是 FAIL 或 WARNING"
            )

        status = "PASS" if passed else severity

        checks.append({
            "check": name,
            "status": status,
            "actual": actual,
            "expected": expected,
            "message": (
                "符合要求"
                if passed
                else rule.get("message", "未满足质量要求")
            )
        })

    # 1. 文件格式
    rule = rules["allowed_extensions"]
    source = probe_result.get("file_path") or probe_result.get("filename") or ""
    extension = Path(str(source)).suffix.lower()
    allowed = [str(item).lower() for item in rule.get("values", [])]

    add_check(
        "allowed_extensions",
        bool(extension) and extension in allowed,
        extension or "无法识别",
        allowed,
        rule
    )

    # 2. 视频流
    rule = rules["video_stream"]
    has_video = probe_result.get("has_video")

    add_check(
        "video_stream",
        has_video is True,
        has_video,
        True,
        rule
    )

    # 3. 分辨率
    rule = rules["resolution"]
    width = _to_number(probe_result.get("width"))
    height = _to_number(probe_result.get("height"))

    resolution_valid = (
        width is not None
        and height is not None
        and width > 0
        and height > 0
    )

    if resolution_valid:
        long_edge = max(width, height)
        short_edge = min(width, height)
        resolution_passed = (
            long_edge >= rule["min_long_edge"]
            and short_edge >= rule["min_short_edge"]
        )
        actual_resolution = f"{width:g}x{height:g}"
    else:
        resolution_passed = False
        actual_resolution = "无法识别"

    add_check(
        "resolution",
        resolution_passed,
        actual_resolution,
        f"长边至少 {rule['min_long_edge']}，短边至少 {rule['min_short_edge']}",
        rule
    )

    # 4. 帧率
    rule = rules["frame_rate"]
    fps = _to_number(probe_result.get("fps"))

    fps_passed = (
        fps is not None
        and rule["min_fps"] <= fps <= rule["max_fps"]
    )

    add_check(
        "frame_rate",
        fps_passed,
        fps,
        f"{rule['min_fps']}～{rule['max_fps']} FPS",
        rule
    )

    # 5. 时长
    rule = rules["duration"]
    duration = _to_number(probe_result.get("duration"))

    duration_passed = (
        duration is not None
        and rule["min_seconds"] <= duration <= rule["max_seconds"]
    )

    add_check(
        "duration",
        duration_passed,
        duration,
        f"{rule['min_seconds']}～{rule['max_seconds']} 秒",
        rule
    )

    # 6. 音频流
    rule = rules["audio_stream"]
    has_audio = probe_result.get("has_audio")

    add_check(
        "audio_stream",
        has_audio is True,
        has_audio,
        True,
        rule
    )

    # 7. 视频编码
    rule = rules["video_codec"]
    codec = probe_result.get("video_codec")
    codec_normalized = str(codec).strip().lower() if codec else ""
    allowed_codecs = [
        str(item).strip().lower()
        for item in rule.get("allowed", [])
    ]

    add_check(
        "video_codec",
        bool(codec_normalized) and codec_normalized in allowed_codecs,
        codec or "无法识别",
        allowed_codecs,
        rule
    )

    # 8. 视频码率
    rule = rules["video_bitrate"]
    bitrate = _to_number(probe_result.get("video_bit_rate"))

    add_check(
        "video_bitrate",
        bitrate is not None and bitrate >= rule["min_bps"],
        bitrate,
        f"至少 {rule['min_bps']} bps",
        rule
    )

    statuses = [item["status"] for item in checks]

    if "FAIL" in statuses:
        overall_status = "FAIL"
    elif "WARNING" in statuses:
        overall_status = "WARNING"
    else:
        overall_status = "PASS"

    return {
        "filename": probe_result.get("filename") or Path(str(source)).name,
        "overall_status": overall_status,
        "pass_count": statuses.count("PASS"),
        "warning_count": statuses.count("WARNING"),
        "fail_count": statuses.count("FAIL"),
        "checks": checks
    }
