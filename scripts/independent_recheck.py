"""对一份已完成的 run 报告做**独立复核**（independent recheck）。

为什么需要它
------------
``inspect`` 产出的 finding 是"工具自己的测量 + 工具自己的判定"。同一份代码
既测又判，报告内部自洽只能证明"没写错分支"，不能证明"读到的数字确实是
这个文件的事实"。本项目此前缺的正是这一层：一份报告可以逐条列出 477 条
finding，却没有任何独立于该实现的第二双眼睛确认过它们。

本脚本因此**不复用** ``media_quality_lab`` 的任何解析或判定代码：

- 自己调 ``ffprobe``（``-show_streams -show_format``），自己解析 JSON；
- 自己按 report 里 ``criteria_applied`` 记录的阈值重新判定；
- 只把 ``run_report.json`` 当作"待核对的主张"，不当作"事实来源"。

一致性怎么算
------------
两类核对分开统计，因为它们的失败含义完全不同：

1. **值级**（``value_checks``）：报告里的 measurement 数值是否等于独立重测值。
   不等意味着"读错了"或"文件已变"。
2. **判定级**（``decision_checks``）：报告里该规则是否报 finding，是否等于独立
   判定结果。不等意味着"判错了"。

文件身份先校验：用报告里的 ``sha256`` 与 ``size_bytes`` 对齐磁盘文件。不一致
的资产标 ``STALE_FILE`` 并排除在一致率之外——这既不是工具的问题，也不是
测量的不一致，而是"证据失效"，必须单独暴露，不能混进分母。

边界
----
- 能复核的只有**纯客观规则**：分辨率、帧率、码率、音轨存在性。这些事实在
  文件里，ffprobe 就能读。
- 黑屏 / 冻结 / 模糊 / 响度 / 静音这类**感知与信号层测量**不在本脚本范围内：
  换一条实现不等于独立，且它们的"对不对"最终要人看。这部分在
  ``docs/review/`` 的证据包里处理，不在这里冒充已复核。
- 本脚本只产出证据，不修改报告、不改 Profile、不产生 verdict。

用法
----
    python scripts/independent_recheck.py \\
        --report data/output/<run_id>/run_report.json \\
        --input data/input/datasets/konvid-1k \\
        --out data/output/<run_id>/recheck
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]

SCHEMA = "independent_recheck.v1"

# 本脚本只复核这四条规则的 finding。它们判定的都是"文件里写死的元数据"，
# 因此可以被一条完全独立的读取路径复现。
SUPPORTED_RULES = (
    "file.audio_stream_required",
    "video.resolution",
    "video.frame_rate",
    "video.bitrate",
)

# 帧率来自 ffprobe 的分数解析，两边都是 float 除法，理论上完全相等。
# 但报告侧会把帧率四舍五入到 3 位小数（23.976023976 → 23.976），因此判等要
# 分成两档：差值落在一个"四舍五入单位"内算 PRECISION_LOSS（口径不同，不是分歧），
# 超出才算 MISMATCH（真分歧）。把这两类混在一起会把 132 条精度截断报成错误。
FPS_REL_TOLERANCE = 1e-6

# 报告侧帧率保留的小数位。
FPS_REPORTED_DECIMALS = 3

FFPROBE_TIMEOUT = 120


# ---------------------------------------------------------------------------
# 独立测量
# ---------------------------------------------------------------------------


def parse_frame_rate(value: Any) -> float | None:
    """把 ffprobe 的 ``"24000/1001"`` 解析成 float，无法解析时返回 None。

    这是本脚本自己的实现，不导入项目里的同名函数：复核的价值来自路径独立。
    """

    if not isinstance(value, str) or not value:
        return None

    if "/" not in value:
        try:
            parsed = float(value)
        except ValueError:
            return None
        return parsed if parsed > 0 else None

    numerator, _, denominator = value.partition("/")

    try:
        num = float(numerator)
        den = float(denominator)
    except ValueError:
        return None

    if den == 0:
        return None

    result = num / den
    return result if result > 0 else None


def _to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def resolve_ffprobe(explicit: str | None) -> str:
    if explicit:
        return explicit

    found = shutil.which("ffprobe")
    if found:
        return found

    raise SystemExit(
        "找不到 ffprobe。用 --ffprobe 指定路径，或先让 PATH 里能直接调用 ffprobe。"
    )


def ffprobe_measure(ffprobe: str, path: Path) -> dict[str, Any]:
    """独立读一遍容器与流元数据。"""

    completed = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=FFPROBE_TIMEOUT,
        check=False,
    )

    if completed.returncode != 0:
        return {
            "probe_ok": False,
            "probe_error": (completed.stderr or "").strip()[:800],
        }

    try:
        payload = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as exc:
        return {"probe_ok": False, "probe_error": f"ffprobe JSON 解析失败: {exc}"}

    streams = payload.get("streams") or []
    format_info = payload.get("format") or {}

    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]

    primary_video = video_streams[0] if video_streams else {}

    avg_frame_rate = parse_frame_rate(primary_video.get("avg_frame_rate"))
    r_frame_rate = parse_frame_rate(primary_video.get("r_frame_rate"))

    if avg_frame_rate is not None:
        fps = avg_frame_rate
        fps_source = "avg_frame_rate"
    elif r_frame_rate is not None:
        fps = r_frame_rate
        fps_source = "r_frame_rate"
    else:
        fps = None
        fps_source = None

    return {
        "probe_ok": True,
        "probe_error": None,
        "width": _to_int(primary_video.get("width")),
        "height": _to_int(primary_video.get("height")),
        "video_stream_count": len(video_streams),
        "audio_stream_count": len(audio_streams),
        "fps": fps,
        "fps_source": fps_source,
        "video_stream_bit_rate": _to_int(primary_video.get("bit_rate")),
        "format_bit_rate": _to_int(format_info.get("bit_rate")),
        "duration_seconds": _to_float(format_info.get("duration")),
    }


# ---------------------------------------------------------------------------
# 独立判定（阈值只取报告里记录下来的 criteria_applied）
# ---------------------------------------------------------------------------


def expected_findings(rule_id: str, criteria: dict[str, Any], m: dict[str, Any]) -> tuple[set[str], str | None]:
    """按独立测量值 + 报告记录的阈值，推出这条规则"应该"报哪些 message_code。

    返回 ``(message_codes, undetermined_reason)``。``undetermined_reason`` 非空
    表示这条规则用独立测量无法判定（例如拿不到帧率），此时不计入一致率分母。
    """

    if not m.get("probe_ok"):
        return set(), "PROBE_FAILED"

    if rule_id == "file.audio_stream_required":
        required = bool(criteria.get("required", True))
        missing = m["audio_stream_count"] == 0
        if required and missing:
            return {"AUDIO_STREAM_MISSING"}, None
        return set(), None

    if rule_id == "video.resolution":
        width, height = m.get("width"), m.get("height")
        if not width or not height:
            return set(), "NO_VIDEO_DIMENSION"
        long_edge, short_edge = max(width, height), min(width, height)
        codes: set[str] = set()
        min_long = criteria.get("min_long_edge")
        if min_long is not None and long_edge < min_long:
            codes.add("RESOLUTION_LONG_EDGE_BELOW_MIN")
        min_short = criteria.get("min_short_edge")
        if min_short is not None and short_edge < min_short:
            codes.add("RESOLUTION_SHORT_EDGE_BELOW_MIN")
        return codes, None

    if rule_id == "video.frame_rate":
        fps = m.get("fps")
        if fps is None:
            return set(), "FRAME_RATE_UNKNOWN"
        codes = set()
        min_fps = criteria.get("min_fps")
        max_fps = criteria.get("max_fps")
        if min_fps is not None and float(fps) < float(min_fps):
            codes.add("FRAME_RATE_BELOW_MIN")
        if max_fps is not None and float(fps) > float(max_fps):
            codes.add("FRAME_RATE_ABOVE_MAX")
        return codes, None

    if rule_id == "video.bitrate":
        bit_rate = m.get("video_stream_bit_rate")
        if bit_rate is None:
            bit_rate = m.get("format_bit_rate")
        if bit_rate is None:
            return set(), "BITRATE_UNKNOWN"
        codes = set()
        min_bps = criteria.get("min_bps")
        max_bps = criteria.get("max_bps")
        if min_bps is not None and int(bit_rate) < int(min_bps):
            codes.add("BITRATE_BELOW_MIN")
        if max_bps is not None and int(bit_rate) > int(max_bps):
            codes.add("BITRATE_ABOVE_MAX")
        return codes, None

    return set(), "UNSUPPORTED_RULE"


# ---------------------------------------------------------------------------
# 值级核对
# ---------------------------------------------------------------------------


def reported_measurement(check: dict[str, Any], metric_name: str) -> Any:
    for measurement in check.get("measurements") or []:
        if measurement.get("metric_name") == metric_name:
            return measurement.get("value")
    return None


def compare_values(check: dict[str, Any], m: dict[str, Any]) -> list[dict[str, Any]]:
    """逐指标核对"报告值 vs 独立重测值"。只核对有独立来源的指标。

    每一行给一个 ``status``：

    - ``MATCH``：完全一致。
    - ``PRECISION_LOSS``：报告保存时做了四舍五入，差值在一个舍入单位内。
      这是**保存口径**差异，不是测量分歧，单列出来是为了不让真分歧被它冲淡。
    - ``MISMATCH``：超出舍入单位，需要人看。
    """

    rule_id = check.get("rule_id")
    rows: list[dict[str, Any]] = []

    def add(
        metric: str,
        reported: Any,
        recomputed: Any,
        *,
        rel_tolerance: float | None = None,
        decimals: int | None = None,
    ) -> None:
        if reported is None or recomputed is None:
            return

        if rel_tolerance is not None:
            scale = max(1.0, abs(float(recomputed)))
            delta = abs(float(reported) - float(recomputed))
            exact = delta <= rel_tolerance * scale
        else:
            delta = abs(float(reported) - float(recomputed))
            exact = reported == recomputed

        if exact:
            status = "MATCH"
        elif decimals is not None and delta <= 0.5 * 10 ** (-decimals) + 1e-12:
            status = "PRECISION_LOSS"
        else:
            status = "MISMATCH"

        rows.append(
            {
                "metric_name": metric,
                "reported": reported,
                "recomputed": recomputed,
                "delta": delta,
                "status": status,
            }
        )

    if rule_id == "file.audio_stream_required":
        add("stream_count", reported_measurement(check, "stream_count"), m["audio_stream_count"])
    elif rule_id == "video.resolution":
        add("width", reported_measurement(check, "width"), m.get("width"))
        add("height", reported_measurement(check, "height"), m.get("height"))
    elif rule_id == "video.frame_rate":
        add(
            "frame_rate",
            reported_measurement(check, "frame_rate"),
            m.get("fps"),
            rel_tolerance=FPS_REL_TOLERANCE,
            decimals=FPS_REPORTED_DECIMALS,
        )
    elif rule_id == "video.bitrate":
        bit_rate = m.get("video_stream_bit_rate")
        if bit_rate is None:
            bit_rate = m.get("format_bit_rate")
        add("video_bitrate_bps", reported_measurement(check, "video_bitrate_bps"), bit_rate)

    return rows


# ---------------------------------------------------------------------------
# 文件身份
# ---------------------------------------------------------------------------


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def locate_input(input_dir: Path, display_name: str, index: dict[str, Path]) -> Path | None:
    direct = input_dir / display_name
    if direct.is_file():
        return direct
    return index.get(display_name)


def build_input_index(input_dir: Path) -> dict[str, Path]:
    """按文件名建索引，允许素材散在子目录里。"""

    index: dict[str, Path] = {}
    if not input_dir.is_dir():
        return index
    for path in input_dir.rglob("*"):
        if path.is_file():
            index.setdefault(path.name, path)
    return index


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def recheck_asset(
    asset: dict[str, Any],
    *,
    ffprobe: str,
    input_dir: Path,
    index: dict[str, Path],
    verify_identity: bool,
) -> dict[str, Any]:
    display_name = asset.get("display_name") or ""
    record: dict[str, Any] = {
        "asset_id": asset.get("asset_id"),
        "display_name": display_name,
        "file_status": "UNKNOWN",
        "probe_ok": False,
        "probe_error": None,
        "value_checks": [],
        "decision_checks": [],
    }

    path = locate_input(input_dir, display_name, index)
    if path is None:
        record["file_status"] = "FILE_MISSING"
        return record

    if verify_identity:
        expected_sha = asset.get("sha256")
        expected_size = asset.get("size_bytes")
        actual_size = path.stat().st_size
        if expected_size is not None and actual_size != expected_size:
            record["file_status"] = "STALE_FILE"
            record["stale_detail"] = {
                "reason": "size_mismatch",
                "expected_size": expected_size,
                "actual_size": actual_size,
            }
            return record
        if expected_sha:
            actual_sha = sha256_of(path)
            if actual_sha != expected_sha:
                record["file_status"] = "STALE_FILE"
                record["stale_detail"] = {
                    "reason": "sha256_mismatch",
                    "expected_sha256": expected_sha,
                    "actual_sha256": actual_sha,
                }
                return record

    measured = ffprobe_measure(ffprobe, path)
    record["probe_ok"] = bool(measured.get("probe_ok"))
    record["probe_error"] = measured.get("probe_error")
    record["measured"] = {
        key: measured.get(key)
        for key in (
            "width",
            "height",
            "video_stream_count",
            "audio_stream_count",
            "fps",
            "fps_source",
            "video_stream_bit_rate",
            "format_bit_rate",
            "duration_seconds",
        )
    }

    if not measured.get("probe_ok"):
        record["file_status"] = "PROBE_FAILED"
        return record

    record["file_status"] = "OK"

    for check in asset.get("checks") or []:
        rule_id = check.get("rule_id")
        if rule_id not in SUPPORTED_RULES:
            continue

        criteria = check.get("criteria_applied") or {}
        reported_codes = {
            finding.get("message_code")
            for finding in check.get("findings") or []
            if finding.get("message_code")
        }
        recomputed_codes, undetermined = expected_findings(rule_id, criteria, measured)

        value_rows = compare_values(check, measured)
        record["value_checks"].extend(
            {"rule_id": rule_id, **row} for row in value_rows
        )

        record["decision_checks"].append(
            {
                "rule_id": rule_id,
                "reported_findings": sorted(reported_codes),
                "recomputed_findings": sorted(recomputed_codes),
                "agrees": None if undetermined else reported_codes == recomputed_codes,
                "undetermined_reason": undetermined,
                "criteria_applied": criteria,
            }
        )

    return record


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    file_status: dict[str, int] = {}
    for record in records:
        file_status[record["file_status"]] = file_status.get(record["file_status"], 0) + 1

    value_total = value_match = value_precision = value_mismatch = 0
    decision_total = decision_agree = decision_undetermined = 0
    decision_by_rule: dict[str, dict[str, int]] = {}

    contradictions: list[dict[str, Any]] = []
    value_mismatches: list[dict[str, Any]] = []
    value_precision_rows: list[dict[str, Any]] = []

    for record in records:
        for row in record["value_checks"]:
            value_total += 1
            if row["status"] == "MATCH":
                value_match += 1
            elif row["status"] == "PRECISION_LOSS":
                value_precision += 1
                value_precision_rows.append(
                    {
                        "asset_id": record["asset_id"],
                        "display_name": record["display_name"],
                        "rule_id": row["rule_id"],
                        "metric_name": row["metric_name"],
                        "reported": row["reported"],
                        "recomputed": row["recomputed"],
                        "delta": row["delta"],
                    }
                )
            else:
                value_mismatch += 1
                value_mismatches.append(
                    {
                        "asset_id": record["asset_id"],
                        "display_name": record["display_name"],
                        "rule_id": row["rule_id"],
                        "metric_name": row["metric_name"],
                        "reported": row["reported"],
                        "recomputed": row["recomputed"],
                        "delta": row["delta"],
                    }
                )

        for row in record["decision_checks"]:
            bucket = decision_by_rule.setdefault(
                row["rule_id"],
                {"checked": 0, "agreed": 0, "contradicted": 0, "undetermined": 0},
            )
            if row["agrees"] is None:
                decision_undetermined += 1
                bucket["undetermined"] += 1
                continue
            decision_total += 1
            bucket["checked"] += 1
            if row["agrees"]:
                decision_agree += 1
                bucket["agreed"] += 1
            else:
                bucket["contradicted"] += 1
                contradictions.append(
                    {
                        "asset_id": record["asset_id"],
                        "display_name": record["display_name"],
                        "rule_id": row["rule_id"],
                        "reported_findings": row["reported_findings"],
                        "recomputed_findings": row["recomputed_findings"],
                    }
                )

    def rate(numerator: int, denominator: int) -> float | None:
        return round(numerator / denominator, 6) if denominator else None

    return {
        "assets_total": len(records),
        "assets_by_file_status": dict(sorted(file_status.items())),
        "value_checks_total": value_total,
        "value_checks_matched": value_match,
        "value_checks_precision_loss": value_precision,
        "value_checks_mismatched": value_mismatch,
        "value_agreement_rate": rate(value_match + value_precision, value_total),
        "value_exact_match_rate": rate(value_match, value_total),
        "decision_checks_total": decision_total,
        "decision_checks_agreed": decision_agree,
        "decision_agreement_rate": rate(decision_agree, decision_total),
        "decision_checks_undetermined": decision_undetermined,
        "decision_by_rule": dict(sorted(decision_by_rule.items())),
        "contradiction_count": len(contradictions),
        "value_mismatch_count": len(value_mismatches),
        "value_precision_loss_count": len(value_precision_rows),
    }


def write_markdown(payload: dict[str, Any], path: Path) -> None:
    summary = payload["summary"]
    lines: list[str] = []

    lines.append("# 独立复核报告（independent recheck）")
    lines.append("")
    lines.append(f"- run_id：`{payload['run_id']}`")
    lines.append(f"- 报告文件：`{payload['report_path']}`")
    lines.append(f"- 素材目录：`{payload['input_dir']}`")
    lines.append(f"- 复核时刻：`{payload['generated_at']}`")
    lines.append(f"- ffprobe：`{payload['ffprobe']}`")
    lines.append("")

    lines.append("## 这份报告证明什么")
    lines.append("")
    lines.append(
        "报告里的 finding 是工具自己测、自己判。本复核用一条**不复用项目代码**的 "
        "ffprobe 读取路径重新测量，再用报告里记录的 `criteria_applied` 阈值重新判定，"
        "两者比对。"
    )
    lines.append("")
    lines.append(
        "它证明的是：**这些元数据类判定可以被独立复现**。它不证明感知类测量"
        "（黑屏 / 冻结 / 模糊 / 响度 / 静音）已经被复核，也不证明任何阈值本身合理。"
    )
    lines.append("")

    lines.append("## 总览")
    lines.append("")
    lines.append("| 项 | 数值 |")
    lines.append("| --- | ---: |")
    lines.append(f"| 报告内资产数 | {summary['assets_total']} |")
    for status, count in summary["assets_by_file_status"].items():
        lines.append(f"| 文件状态 `{status}` | {count} |")
    lines.append(f"| 值级核对（报告值 vs 独立重测） | {summary['value_checks_matched']} 精确一致 / "
                 f"{summary['value_checks_total']} 项 |")
    rate_value = summary["value_agreement_rate"]
    lines.append(f"| 值级一致率（含保存精度截断） | {'n/a' if rate_value is None else f'{rate_value:.4%}'} |")
    lines.append(f"| 其中精度截断（四舍五入，非分歧） | {summary['value_precision_loss_count']} |")
    lines.append(f"| 其中真数值分歧 | {summary['value_mismatch_count']} |")
    lines.append(
        f"| 判定级核对（报 finding 与否） | {summary['decision_checks_agreed']} / "
        f"{summary['decision_checks_total']} 一致 |"
    )
    rate_decision = summary["decision_agreement_rate"]
    lines.append(f"| 判定级一致率 | {'n/a' if rate_decision is None else f'{rate_decision:.4%}'} |")
    lines.append(f"| 无法判定（独立测量拿不到值） | {summary['decision_checks_undetermined']} |")
    lines.append(f"| 判定矛盾 | {summary['contradiction_count']} |")
    lines.append(f"| 数值不一致 | {summary['value_mismatch_count']} |")
    lines.append("")

    lines.append("## 按规则")
    lines.append("")
    lines.append("| 规则 | 已核对 | 一致 | 矛盾 | 无法判定 |")
    lines.append("| --- | ---: | ---: | ---: | ---: |")
    for rule_id, bucket in summary["decision_by_rule"].items():
        lines.append(
            f"| `{rule_id}` | {bucket['checked']} | {bucket['agreed']} | "
            f"{bucket['contradicted']} | {bucket['undetermined']} |"
        )
    lines.append("")

    if payload["contradictions"]:
        lines.append("## 判定矛盾明细")
        lines.append("")
        lines.append("| 资产 | 文件 | 规则 | 报告 | 独立复核 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in payload["contradictions"]:
            lines.append(
                f"| `{row['asset_id']}` | {row['display_name']} | `{row['rule_id']}` | "
                f"{', '.join(row['reported_findings']) or '（无）'} | "
                f"{', '.join(row['recomputed_findings']) or '（无）'} |"
            )
        lines.append("")
    else:
        lines.append("## 判定矛盾明细")
        lines.append("")
        lines.append("无。逐条核对未发现报告判定与独立判定不一致的资产。")
        lines.append("")

    if payload["value_mismatches"]:
        lines.append("## 数值不一致明细")
        lines.append("")
        lines.append("| 资产 | 规则 | 指标 | 报告值 | 独立重测值 |")
        lines.append("| --- | --- | --- | ---: | ---: |")
        for row in payload["value_mismatches"]:
            lines.append(
                f"| `{row['asset_id']}` | `{row['rule_id']}` | `{row['metric_name']}` | "
                f"{row['reported']} | {row['recomputed']} |"
            )
        lines.append("")

    precision_rows = payload.get("precision_loss") or []
    if precision_rows:
        lines.append("## 保存精度截断（不是分歧）")
        lines.append("")
        lines.append(
            "这些指标的报告值与独立重测值的差异全部落在一个四舍五入单位内，"
            "原因是报告侧保存时做了小数截断。逐条列出会淹没有效信息，所以按指标聚合："
        )
        lines.append("")
        lines.append("| 规则 | 指标 | 条数 | 最大绝对差 | 报告侧位数 |")
        lines.append("| --- | --- | ---: | ---: | ---: |")
        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for row in precision_rows:
            key = (row["rule_id"], row["metric_name"])
            bucket = grouped.setdefault(key, {"count": 0, "max_delta": 0.0})
            bucket["count"] += 1
            bucket["max_delta"] = max(bucket["max_delta"], float(row["delta"]))
        for (rule_id, metric_name), bucket in sorted(grouped.items()):
            lines.append(
                f"| `{rule_id}` | `{metric_name}` | {bucket['count']} | "
                f"{bucket['max_delta']:.3e} | {FPS_REPORTED_DECIMALS} |"
            )
        lines.append("")
        lines.append(
            "结论：这是**保存口径**差异。是否把帧率改为保存完整精度属于报告契约变更"
            "（会改变 `run_report.json` 的字节内容），不在本次复核里自行改动。"
        )
        lines.append("")

    stale = [r for r in payload["assets"] if r["file_status"] == "STALE_FILE"]
    missing = [r for r in payload["assets"] if r["file_status"] == "FILE_MISSING"]
    if stale or missing:
        lines.append("## 证据失效清单")
        lines.append("")
        lines.append("这些资产的文件身份与报告记录不符，因此**没有**被计入一致率。")
        lines.append("")
        lines.append("| 资产 | 文件 | 状态 | 说明 |")
        lines.append("| --- | --- | --- | --- |")
        for record in stale:
            detail = record.get("stale_detail") or {}
            lines.append(
                f"| `{record['asset_id']}` | {record['display_name']} | STALE_FILE | "
                f"{detail.get('reason')} |"
            )
        for record in missing:
            lines.append(
                f"| `{record['asset_id']}` | {record['display_name']} | FILE_MISSING | 输入目录中找不到同名文件 |"
            )
        lines.append("")

    lines.append("## 复核范围之外（不在本报告结论里）")
    lines.append("")
    lines.append("| 类别 | 为什么不在范围内 |")
    lines.append("| --- | --- |")
    lines.append("| 黑屏 / 冻结 / 模糊 | 感知与算法测量，换实现不等于独立，最终要人看 |")
    lines.append("| 响度 / 峰值 / 静音 | 解码与统计链路测量，需人工听感与专业工具交叉 |")
    lines.append("| 阈值是否合理 | 业务裁决，见 `docs/decisions/` |")
    lines.append("| verdict 是否可发布 | 业务裁决，工程侧不代替 |")
    lines.append("")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="对 run_report.json 做独立复核（元数据类判定）")
    parser.add_argument("--report", required=True, help="run_report.json 路径")
    parser.add_argument("--input", required=True, help="素材目录（按文件名定位）")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--ffprobe", default=None, help="ffprobe 可执行文件路径（默认从 PATH 找）")
    parser.add_argument("--limit", type=int, default=None, help="只复核前 N 个资产（快速自检用）")
    parser.add_argument(
        "--skip-identity",
        action="store_true",
        help="跳过 sha256 文件身份校验（仅用于快速自检，正式证据不要用）",
    )
    args = parser.parse_args(argv)

    report_path = Path(args.report).resolve()
    input_dir = Path(args.input).resolve()
    out_dir = Path(args.out).resolve()

    if not report_path.is_file():
        raise SystemExit(f"报告不存在：{report_path}")
    if not input_dir.is_dir():
        raise SystemExit(f"素材目录不存在：{input_dir}")

    payload_report = json.loads(report_path.read_text(encoding="utf-8"))
    assets = payload_report.get("assets") or []
    if args.limit is not None:
        assets = assets[: args.limit]

    ffprobe = resolve_ffprobe(args.ffprobe)
    index = build_input_index(input_dir)

    records: list[dict[str, Any]] = []
    total = len(assets)
    for position, asset in enumerate(assets, start=1):
        record = recheck_asset(
            asset,
            ffprobe=ffprobe,
            input_dir=input_dir,
            index=index,
            verify_identity=not args.skip_identity,
        )
        records.append(record)
        if position % 25 == 0 or position == total:
            print(f"[{position}/{total}] 已复核", flush=True)

    summary = summarize(records)
    context = payload_report.get("context") or {}

    payload = {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "run_id": context.get("run_id")
        or payload_report.get("context", {}).get("run_id")
        or report_path.parent.name,
        "report_path": str(report_path),
        "input_dir": str(input_dir),
        "ffprobe": ffprobe,
        "identity_verified": not args.skip_identity,
        "identity_skipped": bool(args.skip_identity),
        "scope": {
            "recheckable_rules": list(SUPPORTED_RULES),
            "out_of_scope": [
                "video.black_screen",
                "video.freeze",
                "video.blur",
                "audio.integrated_loudness",
                "audio.loudness_range",
                "audio.sample_peak",
                "audio.true_peak",
                "audio.clipping",
                "audio.silence",
                "av_timing.stream_duration_consistency",
            ],
            "note": "只复核元数据类客观事实；感知与信号层测量不在本报告结论内。",
        },
        "profile_ref": context.get("profile_ref"),
        "summary": summary,
        "contradictions": [],
        "value_mismatches": [],
        "assets": records,
    }

    # 明细由同一批记录产出，保证 md 与 json 用的是同一份数据。
    contradictions: list[dict[str, Any]] = []
    value_mismatches: list[dict[str, Any]] = []
    precision_loss_rows: list[dict[str, Any]] = []
    for record in records:
        for row in record["value_checks"]:
            if row["status"] == "MISMATCH":
                value_mismatches.append(
                    {
                        "asset_id": record["asset_id"],
                        "display_name": record["display_name"],
                        "rule_id": row["rule_id"],
                        "metric_name": row["metric_name"],
                        "reported": row["reported"],
                        "recomputed": row["recomputed"],
                        "delta": row["delta"],
                    }
                )
            elif row["status"] == "PRECISION_LOSS":
                precision_loss_rows.append(
                    {
                        "asset_id": record["asset_id"],
                        "display_name": record["display_name"],
                        "rule_id": row["rule_id"],
                        "metric_name": row["metric_name"],
                        "reported": row["reported"],
                        "recomputed": row["recomputed"],
                        "delta": row["delta"],
                    }
                )
        for row in record["decision_checks"]:
            if row["agrees"] is False:
                contradictions.append(
                    {
                        "asset_id": record["asset_id"],
                        "display_name": record["display_name"],
                        "rule_id": row["rule_id"],
                        "reported_findings": row["reported_findings"],
                        "recomputed_findings": row["recomputed_findings"],
                    }
                )

    payload["contradictions"] = contradictions
    payload["value_mismatches"] = value_mismatches
    payload["precision_loss"] = precision_loss_rows

    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "recheck.json"
    md_path = out_dir / "recheck.md"

    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    write_markdown(payload, md_path)

    print()
    print("复核完成")
    print(
        f"  值级：精确一致 {summary['value_checks_matched']}/{summary['value_checks_total']}，"
        f"精度截断 {summary['value_precision_loss_count']}，真分歧 {summary['value_mismatch_count']}"
    )
    print(
        "  判定一致："
        f"{summary['decision_checks_agreed']}/{summary['decision_checks_total']}"
        f"（无法判定 {summary['decision_checks_undetermined']}）"
    )
    print(f"  矛盾：{summary['contradiction_count']}；数值不一致：{summary['value_mismatch_count']}")
    print(f"  输出：{json_path}")
    print(f"        {md_path}")

    return 0 if summary["contradiction_count"] == 0 and summary["value_mismatch_count"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
