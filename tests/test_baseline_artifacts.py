"""Guards for the published characterisation baseline.

``tests/baseline/`` is committed to a public repository. Two things must stay
true:

1. No machine-local absolute path may ever appear in a published snapshot
   (``known_gaps.md`` G4 documents that the *engine* leaks paths; the published
   evidence must not). The capture script redacts on write, and this test fails
   the build if anything slips through.
2. The manifest must keep declaring what was redacted, so the baseline stays
   auditable instead of looking suspiciously clean.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

BASELINE_DIR = Path(__file__).resolve().parent / "baseline"

#: Windows drive-letter absolute paths are what leaked before (C:\Users\...),
#: but POSIX-style absolute paths are caught by the same review habit.
ABSOLUTE_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|/home/|/Users/|/tmp/)")


def _published_files() -> list[Path]:
    files = sorted(BASELINE_DIR.glob("manifest.json"))
    files += sorted(BASELINE_DIR.glob("current/*.csv"))
    files += sorted(BASELINE_DIR.glob("current/*.log"))
    return files


PUBLISHED_FILES = _published_files()


def test_baseline_snapshots_exist() -> None:
    assert PUBLISHED_FILES, "no published baseline snapshots found; run scripts/capture_baseline.py"
    names = {path.name for path in PUBLISHED_FILES}
    assert {"manifest.json", "video_report.csv", "quality_report.csv"} <= names


@pytest.mark.parametrize("path", PUBLISHED_FILES, ids=lambda item: item.name)
def test_published_snapshot_has_no_absolute_path(path: Path) -> None:
    text = path.read_text(encoding="utf-8-sig")
    hits = sorted(set(ABSOLUTE_PATH_RE.findall(text)))
    assert not hits, (
        f"{path.name} publishes machine-local absolute paths: {hits[:5]}. "
        "Redact them in scripts/capture_baseline.py instead of committing them."
    )


def test_manifest_declares_redaction() -> None:
    manifest = json.loads((BASELINE_DIR / "manifest.json").read_text(encoding="utf-8"))
    sanitization = manifest.get("sanitization")
    assert sanitization, "manifest.json lost its sanitization block"
    assert sanitization["applied"] is True
    counts = sanitization["redaction_counts"]
    assert counts, "nothing was redacted, yet the CLI always leaks an absolute input path"
    assert any(token.startswith("${INPUT_DIR}") for token in counts), (
        "the input directory should have been replaced by ${INPUT_DIR}; "
        f"redaction tokens were {sorted(counts)}"
    )
    assert "verification" in sanitization


def test_manifest_keeps_hash_contract() -> None:
    manifest = json.loads((BASELINE_DIR / "manifest.json").read_text(encoding="utf-8"))
    outputs = {item["name"]: item for item in manifest["outputs"]}
    for name in ("video_report.csv", "quality_report.csv", "anomaly_report.csv", "cli_console.log"):
        assert outputs[name]["captured"] is True
        assert len(outputs[name]["sha256"]) == 64
    assert manifest["baseline_type"] == "characterization"
