"""Backward-compatible entry point for the bitrate-ladder experiment.

The measurement itself now lives in the package, so it is reachable as
``media-quality-lab export-ladder`` and is covered by tests. This wrapper stays
because the README, older notes and muscle memory all point at
``python scripts/run_quality_ladder.py``; it forwards to the same code path so
both spellings cannot drift apart.

Use ``--output`` to measure into a fresh directory: an existing run is never
overwritten, because that report is the evidence behind the published numbers.
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from media_quality_lab.cli import cli

if __name__ == "__main__":
    raise SystemExit(cli(["export-ladder", *sys.argv[1:]]))
