"""Emit the parity report for the legacy JSON -> Profile migration (S1-3.2).

The migration of ``config/quality_rules.json`` into ``profiles/default.yaml`` is
only credible if the equivalence can be re-checked, not just claimed in prose.
This script rebuilds that claim from the two files themselves and writes
``docs/migration/migration_report.json``. The legacy document now lives at
``docs/migration/legacy_quality_rules.json`` (archived when S1-3.3 retired the
JSON entry point); the archive is an artifact of this comparison, never config.

What it compares, per legacy rule:

* threshold values, field by field (``allowed_extensions.values`` ->
  ``file.allowed_extension.criteria.allowed_extensions`` and so on);
* the reported loudness, expressed as the new ``Severity``
  (legacy ``FAIL`` -> ``error``, legacy ``WARNING`` -> ``warning``);
* whether the profile pins that severity or inherits it from the registry.

It also lists what the legacy document carried but the profile does not
(``enabled``, free-text ``message``) and which knobs the profile declares that
the legacy document never had (the event-detection parameters that used to live
in ``analysis/video_analyzer.py`` function signatures).

Usage::

    python scripts/emit_migration_report.py            # writes the report
    python scripts/emit_migration_report.py --check     # exit 1 on any mismatch

The exit code is 1 when a threshold, a rule or a severity does not line up, or
when a profile check cannot be explained by the legacy document or by the
analyzer defaults. Writing the report still happens, so a failure leaves a
diffable artifact behind.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from media_quality_lab.rules.loader import load_profile  # noqa: E402

DEFAULT_LEGACY = ROOT / "docs" / "migration" / "legacy_quality_rules.json"
DEFAULT_PROFILE = ROOT / "profiles" / "default.yaml"
DEFAULT_OUT = ROOT / "docs" / "migration" / "migration_report.json"

#: Legacy rule key -> (new rule_id, {legacy field: criteria field}).
LEGACY_RULES: dict[str, tuple[str, dict[str, str]]] = {
    "allowed_extensions": ("file.allowed_extension", {"values": "allowed_extensions"}),
    "video_stream": ("file.video_stream_required", {"required": "required"}),
    "resolution": (
        "video.resolution",
        {"min_long_edge": "min_long_edge", "min_short_edge": "min_short_edge"},
    ),
    "frame_rate": ("video.frame_rate", {"min_fps": "min_fps", "max_fps": "max_fps"}),
    "duration": ("video.duration", {"min_seconds": "min_seconds", "max_seconds": "max_seconds"}),
    "audio_stream": ("file.audio_stream_required", {"required": "required"}),
    "video_codec": ("video.codec", {"allowed": "allowed"}),
    "video_bitrate": ("video.bitrate", {"min_bps": "min_bps"}),
}

#: Legacy severity name -> new severity value. The legacy document had two
#: levels only; "PASS" was never a severity, it was a check result.
LEGACY_SEVERITY = {"FAIL": "error", "WARNING": "warning"}

#: Legacy fields that deliberately do not survive the migration.
LEGACY_DROPPED = {
    "enabled": "checks[] 的存在与否就是开关，不需要显式字段",
    "message": "自由文本改由 Finding.message_code + 报告渲染层负责，配置不再持有文案",
    "severity": "拆成 severity_override：只有偏离 Registry 默认值时才写",
}

#: Rules the profile declares that the legacy document never parametrised,
#: because the values were function-signature defaults inside the analyzer.
ANALYZER_PARAMS: dict[str, dict[str, str]] = {
    "video.black_screen": {
        "min_candidate_duration_seconds": "black_min_duration",
        "black_picture_ratio": "black_picture_ratio",
        "black_pixel_threshold": "black_pixel_threshold",
    },
    "video.freeze": {
        "min_candidate_duration_seconds": "freeze_min_duration",
        "freeze_noise_threshold": "freeze_noise",
    },
    "video.blur": {"sample_interval_seconds": "sample_fps"},
}

#: Checks a later scope added to the default profile. They are not migration
#: claims, so they are named here instead of being silently tolerated: the report
#: has to say which rules the default profile runs that the legacy document never
#: had. They must also carry no criteria - an uncalibrated threshold riding into
#: the default profile under the banner of "same as before" is exactly the defect
#: this list exists to prevent.
SCOPE_ADDITIONS: dict[str, str] = {
    "audio.integrated_loudness": "S1-5 音频测量链：响度只报数值，目标与容差等数据集标定",
    "audio.loudness_range": "S1-5 音频测量链：LRA 描述动态，不与响度互换",
    "audio.sample_peak": "S1-5 音频测量链：样本峰值，与真峰值分开量",
    "audio.true_peak": "S1-5 音频测量链：真峰值，越界是转码风险信号而非削波证据",
    "audio.clipping": "S1-5 音频测量链：满幅样本比例与 flat factor",
    "audio.silence": "S1-5 音频测量链：静音按 leading/internal/trailing 三种位置报",
    "av_timing.stream_duration_consistency": "S1-5 容器时序观察：只报音视频流时长差",
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _same_value(left: Any, right: Any) -> bool:
    """Compare JSON/YAML values without punishing int/float spelling."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return abs(float(left) - float(right)) <= 1e-12
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _same_value(a, b) for a, b in zip(left, right, strict=False)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return set(left) == set(right) and all(_same_value(left[k], right[k]) for k in left)
    return left == right


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _declared_overrides(path: Path) -> set[str]:
    """rule_ids whose severity the profile pins explicitly.

    ``ResolvedCheck`` only carries the resulting severity, so a pin and an
    inherited default look identical there. Reading the document keeps the
    report honest about *who* decided the level.
    """
    document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {
        check.get("rule_id")
        for check in document.get("checks", [])
        if isinstance(check, dict) and "severity_override" in check
    }


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


def build_report(legacy_path: Path, profile_path: Path) -> dict[str, Any]:
    """Compare the legacy rule document against the resolved profile."""
    # ``utf-8-sig`` mirrors the legacy reader this document was written for: it
    # tolerated a BOM, so the comparison must read the same bytes.
    legacy = json.loads(legacy_path.read_text(encoding="utf-8-sig"))
    profile = load_profile(str(profile_path))

    resolved = {check.rule_id: check for check in profile.checks}
    pinned = _declared_overrides(profile_path)
    mismatches: list[str] = []
    rules: list[dict[str, Any]] = []

    for legacy_key, (rule_id, field_map) in LEGACY_RULES.items():
        legacy_rule = legacy.get("rules", {}).get(legacy_key)
        if legacy_rule is None:
            mismatches.append(f"legacy rule {legacy_key!r} disappeared from the profile")
            continue
        check = resolved.get(rule_id)
        if check is None:
            mismatches.append(f"{legacy_key} -> {rule_id}: rule missing from the profile")
            continue

        fields: list[dict[str, Any]] = []
        identical = True
        for legacy_field, criteria_field in field_map.items():
            expected = legacy_rule.get(legacy_field)
            actual = check.criteria.get(criteria_field)
            same = _same_value(expected, actual)
            identical = identical and same
            fields.append(
                {
                    "legacy_field": legacy_field,
                    "criteria_field": criteria_field,
                    "legacy_value": expected,
                    "profile_value": actual,
                    "matched": same,
                }
            )
            if not same:
                mismatches.append(
                    f"{rule_id}.{criteria_field}: legacy {expected!r} != profile {actual!r}"
                )

        legacy_severity = legacy_rule.get("severity")
        expected_severity = LEGACY_SEVERITY.get(legacy_severity)
        if expected_severity is None:
            mismatches.append(f"{legacy_key}: unmapped legacy severity {legacy_severity!r}")
        actual_severity = check.severity.value
        severity_matched = actual_severity == expected_severity
        if not severity_matched:
            mismatches.append(
                f"{rule_id}.severity: legacy {legacy_severity!r} implies "
                f"{expected_severity!r}, profile reports {actual_severity!r}"
            )

        rules.append(
            {
                "legacy_key": legacy_key,
                "rule_id": rule_id,
                "legacy_severity": legacy_severity,
                "severity": actual_severity,
                "severity_origin": (
                    "profile_override" if rule_id in pinned else "registry_default"
                ),
                "criteria": fields,
                "params": dict(check.params),
                "verdict": "identical" if identical and severity_matched else "changed",
            }
        )

    explained = (
        set(LEGACY_RULES[key][0] for key in LEGACY_RULES)
        | set(ANALYZER_PARAMS)
        | set(SCOPE_ADDITIONS)
    )
    for rule_id in resolved:
        if rule_id not in explained:
            mismatches.append(
                f"{rule_id}: present in the profile but neither migrated from the legacy "
                "document nor explained by an analyzer default"
            )

    scoped: list[dict[str, Any]] = []
    for rule_id, reason in SCOPE_ADDITIONS.items():
        check = resolved.get(rule_id)
        if check is None:
            mismatches.append(
                f"{rule_id}: named as a later-scope addition but the profile does not run it"
            )
            continue
        criteria = dict(check.criteria)
        if criteria:
            mismatches.append(
                f"{rule_id}: a later-scope addition carries criteria {sorted(criteria)}; "
                "an uncalibrated threshold must not enter the default profile"
            )
        scoped.append(
            {
                "rule_id": rule_id,
                "reason": reason,
                "criteria": criteria,
                "params": dict(check.params),
                "declared_params": sorted(check.declared_params),
            }
        )

    added: list[dict[str, Any]] = []
    for rule_id, param_map in ANALYZER_PARAMS.items():
        check = resolved.get(rule_id)
        if check is None:
            continue
        added.append(
            {
                "rule_id": rule_id,
                "reason": "legacy 流程未参数化，值来自 video_analyzer 的函数默认参数",
                "params": [
                    {
                        "analyzer_argument": argument,
                        "profile_param": param,
                        "value": check.params.get(param),
                        "declared": param in check.declared_params,
                    }
                    for param, argument in param_map.items()
                ],
                "criteria": dict(check.criteria),
            }
        )

    # A declared param that silently falls back to a registry default would make
    # the migration claim "the analyzer defaults are now in the file" untrue.
    for entry in added:
        for param in entry["params"]:
            if not param["declared"]:
                mismatches.append(
                    f"{entry['rule_id']}.{param['profile_param']}: not declared in the profile, "
                    "so the value is invisible to a reviewer"
                )

    migrated_ids = {rule[0] for rule in LEGACY_RULES.values()}
    missing = sorted(
        set(resolved) - migrated_ids - set(ANALYZER_PARAMS) - set(SCOPE_ADDITIONS)
    )
    return {
        "report_schema_version": "1",
        "generated_by": "scripts/emit_migration_report.py",
        "source": {
            "legacy_rules": _rel(legacy_path),
            "legacy_rules_sha256": _sha256(legacy_path),
            "profile": _rel(profile_path),
        },
        "profile_identity": {
            "profile_id": profile.profile_id,
            "profile_version": profile.profile_version,
            "profile_schema_version": profile.profile_schema_version,
            "profile_sha256": profile.profile_sha256,
            "effective_config_sha256": profile.effective_config_sha256,
            "registry_digest": profile.registry_digest,
        },
        "summary": {
            "legacy_rules": len(LEGACY_RULES),
            "migrated_rules": len(rules),
            "added_declarations": len(added),
            "scope_additions": len(scoped),
            "profile_checks": len(profile.checks),
            "unexplained_checks": missing,
            "behavior_parity": not mismatches,
            "mismatch_count": len(mismatches),
        },
        "mismatches": mismatches,
        "rules": rules,
        "added_declarations": added,
        "scope_additions": scoped,
        "dropped_legacy_fields": LEGACY_DROPPED,
        "known_differences": [
            {
                "area": "报告文案",
                "detail": (
                    "旧流程把 message 直接写进 CSV，新模型由 Finding.message_code 生成文案；"
                    "判定口径不变，文本措辞会变。基线 CSV 因此不可逐字符比对。"
                ),
            },
            {
                "area": "状态语义",
                "detail": (
                    "旧 overall_status 把“未检查”和“通过”混在一起；新模型拆成 "
                    "ExecutionStatus 与 EvaluationStatus，未执行不再计为 PASS。"
                ),
            },
            {
                "area": "规则生效范围",
                "detail": (
                    "旧流程固定执行 8 条规则；Profile 决定执行哪些规则。默认 Profile 当前"
                    f"执行 {len(profile.checks)} 条，其中 8 条来自迁移、3 条把分析器默认参数"
                    f"显式化、{len(scoped)} 条由后续阶段加入（见 scope_additions）。"
                ),
            },
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--legacy", type=Path, default=DEFAULT_LEGACY)
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="do not write the report, only fail on a mismatch",
    )
    args = parser.parse_args(argv)

    report = build_report(args.legacy, args.profile)

    if not args.check:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    summary = report["summary"]
    print(
        f"migrated {summary['migrated_rules']}/{summary['legacy_rules']} legacy rules, "
        f"{summary['added_declarations']} analyzer-default declarations, "
        f"{summary['profile_checks']} checks in the profile"
    )
    if report["mismatches"]:
        print("parity: FAILED")
        for item in report["mismatches"]:
            print(f"  - {item}")
        return 1
    print("parity: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
