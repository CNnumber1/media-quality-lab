"""Repository-level filesystem locations shared by all package modules.

Every path is derived from this file's own position, so the package keeps
working no matter which directory the caller is in. ``PROJECT_ROOT`` points
at the repository root (the directory that contains ``config/`` and
``data/``), which is also what the CLI and the experiment scripts use.
"""

from __future__ import annotations

from pathlib import Path

# src/media_quality_lab/paths.py -> src/media_quality_lab -> src -> <repository root>
PROJECT_ROOT = Path(__file__).resolve().parents[2]

CONFIG_DIR = PROJECT_ROOT / "config"
SCHEMAS_DIR = PROJECT_ROOT / "schemas"
DATA_DIR = PROJECT_ROOT / "data"

INPUT_DIR = DATA_DIR / "input"
OUTPUT_DIR = DATA_DIR / "output"
EXPERIMENTS_DIR = DATA_DIR / "experiments"
REFERENCE_DIR = DATA_DIR / "reference"

#: Local toolchain configuration (not tracked by git).
DEFAULT_TOOLCHAIN_CONFIG = CONFIG_DIR / "toolchain.local.json"

#: Tracked template to copy from when creating the local configuration.
TOOLCHAIN_EXAMPLE_CONFIG = CONFIG_DIR / "toolchain.example.json"

#: Quality rules used by the rule-based inspection.
DEFAULT_QUALITY_RULES = CONFIG_DIR / "quality_rules.json"

__all__ = [
    "PROJECT_ROOT",
    "CONFIG_DIR",
    "SCHEMAS_DIR",
    "DATA_DIR",
    "INPUT_DIR",
    "OUTPUT_DIR",
    "EXPERIMENTS_DIR",
    "REFERENCE_DIR",
    "DEFAULT_TOOLCHAIN_CONFIG",
    "TOOLCHAIN_EXAMPLE_CONFIG",
    "DEFAULT_QUALITY_RULES",
]
