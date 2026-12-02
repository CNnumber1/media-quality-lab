"""Media Quality Lab: video upload inspection driven by explicit profiles.

The package is organised by responsibility:

``media_quality_lab.core``
    Toolchain configuration, input scanning and FFprobe metadata parsing.
``media_quality_lab.analysis``
    Black-frame / freeze / blur anomaly analysis driven by FFmpeg filters.
``media_quality_lab.checks``
    Executable check implementations for the rules the registry declares.
``media_quality_lab.inspection``
    Planning, executing and judging one profile over one directory.
``media_quality_lab.commands``
    The CLI subcommands: ``inspect`` and ``profile validate``.
``media_quality_lab.rules``
    Profile loading, resolution and the rule registry.
``media_quality_lab.reporting``
    CSV export used by the bitrate-ladder experiment scripts.
``media_quality_lab.cli``
    The command-line entry point (``python -m media_quality_lab``).

The public API is the library surface the CLI is built from: probing, anomaly
analysis, scanning, the inspection runner and the report models. Rule
thresholds are never read from a hard-coded document - they come from the
profile handed to :func:`inspect_directory`.
"""

from __future__ import annotations

from .analysis.video_analyzer import analyze_video
from .core.probe import probe_video
from .core.scanner import scan_videos
from .core.toolchain import Toolchain, ToolchainError, load_toolchain
from .inspection.runner import inspect_directory
from .paths import PROJECT_ROOT
from .reporting.reporter import export_to_csv

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "PROJECT_ROOT",
    "Toolchain",
    "ToolchainError",
    "analyze_video",
    "export_to_csv",
    "inspect_directory",
    "load_toolchain",
    "probe_video",
    "scan_videos",
]
