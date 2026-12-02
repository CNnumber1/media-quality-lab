"""Guards for the legacy JSON -> Profile migration (S1-3.2).

The migration claims something falsifiable: ``profiles/default.yaml`` runs the
same rule set, with the same thresholds and the same loudness, as
``config/quality_rules.json`` did. Three things must stay true for that claim to
mean anything:

1. Parity is *recomputed* from both files by ``scripts/emit_migration_report.py``
   rather than trusted from prose, and the committed report is not allowed to go
   stale.
2. The profile identity (``effective_config_sha256``) is pinned, so a change to a
   threshold, to a ``criteria`` block or to a registry default cannot slip in
   without a visible diff in this file.
3. The legacy document survives only as an archived artefact under
   ``docs/migration/``: it is no longer loadable code, but it must stay
   byte-identical, because the parity report is recomputed from it.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from media_quality_lab import paths
from media_quality_lab.rules.loader import load_profile

ROOT = Path(__file__).resolve().parents[1]
LEGACY_RULES = ROOT / "docs" / "migration" / "legacy_quality_rules.json"
DEFAULT_PROFILE = ROOT / "profiles" / "default.yaml"
MIGRATION_REPORT = ROOT / "docs" / "migration" / "migration_report.json"

#: Rules the default profile must run: the eight legacy ones plus the three
#: event measurements that used to be hard-wired inside the analyzer.
EXPECTED_RULE_IDS = {
    "file.allowed_extension",
    "file.video_stream_required",
    "file.audio_stream_required",
    "video.resolution",
    "video.frame_rate",
    "video.duration",
    "video.codec",
    "video.bitrate",
    "video.black_screen",
    "video.freeze",
    "video.blur",
}

#: Identity of the migrated configuration. If this moves, either a threshold
#: changed (bump ``profile_version`` and regenerate the report) or the registry
#: defaults changed (say so in the commit message). Never update it silently.
EXPECTED_EFFECTIVE_CONFIG_SHA256 = (
    "a886412b2701c8bd525feecaf051a3aaece3b2d9e736b8eb35ad53a42c21f975"
)
EXPECTED_REGISTRY_DIGEST = "acff73e352c653e54755cb6be350b47e25325eb912c238f3522a4e95d3f115b6"


def _load_migration_script():
    """Import the report builder without making ``scripts/`` a package."""
    spec = importlib.util.spec_from_file_location(
        "emit_migration_report", ROOT / "scripts" / "emit_migration_report.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIGRATION = _load_migration_script()


@pytest.fixture(scope="module")
def report() -> dict:
    return MIGRATION.build_report(LEGACY_RULES, DEFAULT_PROFILE)


@pytest.fixture(scope="module")
def profile():
    return load_profile(str(DEFAULT_PROFILE))


def test_default_profile_runs_the_expected_rule_set(profile) -> None:
    assert profile.profile_id == "short_video_upload"
    assert {check.rule_id for check in profile.checks} == EXPECTED_RULE_IDS
    # Order is execution order, and the legacy document's order is the one the
    # batch flow used: container, geometry, encode, then the event measurements.
    assert [check.rule_id for check in profile.checks][:8] == [
        "file.allowed_extension",
        "file.video_stream_required",
        "file.audio_stream_required",
        "video.resolution",
        "video.frame_rate",
        "video.duration",
        "video.codec",
        "video.bitrate",
    ]


def test_every_legacy_rule_migrated_with_identical_thresholds(report) -> None:
    assert report["mismatches"] == []
    assert report["summary"]["behavior_parity"] is True
    assert report["summary"]["migrated_rules"] == report["summary"]["legacy_rules"] == 8
    for entry in report["rules"]:
        assert entry["verdict"] == "identical", entry["rule_id"]
        for field in entry["criteria"]:
            assert field["matched"], f"{entry['rule_id']}.{field['criteria_field']}"


def test_loudness_matches_the_legacy_document(report) -> None:
    for entry in report["rules"]:
        expected = MIGRATION.LEGACY_SEVERITY[entry["legacy_severity"]]
        assert entry["severity"] == expected, entry["rule_id"]
    # The two warning-level rules keep warning; a FAIL rule must never arrive as
    # a warning, which is the failure mode that would quietly unblock bad assets.
    warning_rules = {entry["rule_id"] for entry in report["rules"] if entry["severity"] == "warning"}
    assert warning_rules == {"file.audio_stream_required", "video.codec", "video.bitrate"}


def test_event_parameters_are_declared_not_borrowed(report) -> None:
    """The analyzer defaults must be visible in the file, not inherited silently."""
    assert report["summary"]["added_declarations"] == 3
    for entry in report["added_declarations"]:
        assert entry["params"], entry["rule_id"]
        for param in entry["params"]:
            assert param["declared"], f"{entry['rule_id']}.{param['profile_param']}"
            assert param["value"] is not None


def test_event_rules_measure_without_judging(profile) -> None:
    """Carrying the old detection knobs must not invent acceptance criteria."""
    for rule_id in ("video.black_screen", "video.freeze", "video.blur"):
        assert dict(profile.check(rule_id).criteria) == {}, rule_id


def test_profile_identity_is_frozen(profile) -> None:
    assert profile.effective_config_sha256 == EXPECTED_EFFECTIVE_CONFIG_SHA256
    assert profile.registry_digest == EXPECTED_REGISTRY_DIGEST


def test_committed_report_is_current(report) -> None:
    committed = json.loads(MIGRATION_REPORT.read_text(encoding="utf-8"))
    assert committed == report, (
        "docs/migration/migration_report.json is stale; "
        "run python scripts/emit_migration_report.py"
    )


def test_legacy_document_is_archived_and_no_longer_loadable() -> None:
    """S1-3.3 retired the JSON entry point; only the archive may remain."""
    legacy = json.loads(LEGACY_RULES.read_text(encoding="utf-8-sig"))
    assert legacy["_deprecated"] is True
    assert legacy["_deprecated_by"] == "profiles/default.yaml"

    # The archive is documentation, not configuration: nothing may still expose
    # a reader for it, and the original location must be gone.
    assert not (ROOT / "config" / "quality_rules.json").exists()
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("media_quality_lab.core.quality_analyzer")
    assert not hasattr(paths, "DEFAULT_QUALITY_RULES")
