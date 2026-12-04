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

#: Rules the default profile must run: the eight legacy ones, the three event
#: measurements that used to be hard-wired inside the analyzer, and the seven
#: checks S1-5 added (six audio rules plus the container A/V duration delta).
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
    "audio.integrated_loudness",
    "audio.loudness_range",
    "audio.sample_peak",
    "audio.true_peak",
    "audio.clipping",
    "audio.silence",
    "av_timing.stream_duration_consistency",
}

#: Rules the migration report must name as later-scope additions rather than as
#: parity claims. A threshold nobody calibrated may not arrive under the banner
#: of "same as before".
EXPECTED_SCOPE_ADDITIONS = {
    "audio.integrated_loudness",
    "audio.loudness_range",
    "audio.sample_peak",
    "audio.true_peak",
    "audio.clipping",
    "audio.silence",
    "av_timing.stream_duration_consistency",
}

#: Identity of the migrated configuration. If this moves, either a threshold
#: changed (bump ``profile_version`` and regenerate the report) or the registry
#: defaults changed (say so in the commit message). Never update it silently.
#: 1.1.0 moved it when S1-5 added the audio chain to the default profile.
#: It moved again without a version bump when the registry gained the
#: ``measurement_caveats`` field and ``audio.clipping`` declared ``pcm_source`` (G16):
#: no threshold and no check set changed, only what the rule admits about its input,
#: so ``profile_version`` stays 1.1.0 while the registry digest moves.
#: 1.2.0 is the opposite shape: the registry and the check set are untouched, but
#: G17 changed what a number in the report means - a black interval now has to
#: clear ``min_candidate_duration_seconds`` to be an event at all - so the version
#: moves while the registry digest does not.
EXPECTED_EFFECTIVE_CONFIG_SHA256 = (
    "81500ded49466dfbf3ef67ec3007ee5a1a52409a258072cf06ffc2cd4a38be4e"
)
EXPECTED_REGISTRY_DIGEST = "6141de807724d040aadf802893e48aeeefb58dba90b5c72d68a35bac5c03258f"
EXPECTED_PROFILE_VERSION = "1.2.0"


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


def test_scope_additions_are_named_and_uncalibrated(report) -> None:
    """Later-scope rules must be reported as additions, never as parity claims."""
    assert report["summary"]["scope_additions"] == len(EXPECTED_SCOPE_ADDITIONS)
    named = {entry["rule_id"] for entry in report["scope_additions"]}
    assert named == EXPECTED_SCOPE_ADDITIONS
    for entry in report["scope_additions"]:
        assert entry["reason"], entry["rule_id"]
        assert entry["criteria"] == {}, entry["rule_id"]
    # Parity stays a statement about the eight legacy rules only.
    assert report["summary"]["legacy_rules"] == 8
    assert report["summary"]["migrated_rules"] == 8


def test_audio_rules_measure_without_judging(profile) -> None:
    """S1-5 ships a measurement chain; the acceptance thresholds are still open."""
    for rule_id in EXPECTED_SCOPE_ADDITIONS:
        assert dict(profile.check(rule_id).criteria) == {}, rule_id
    # The silence gate and the minimum candidate duration are measurement
    # choices, so the profile must own them rather than inherit them silently.
    silence = profile.check("audio.silence")
    assert silence.params["silence_noise_threshold_db"] == -50.0
    assert silence.params["min_candidate_duration_seconds"] == 1.0
    assert set(silence.declared_params) == {
        "silence_noise_threshold_db",
        "min_candidate_duration_seconds",
    }


def test_profile_identity_is_frozen(profile) -> None:
    assert profile.profile_version == EXPECTED_PROFILE_VERSION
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
