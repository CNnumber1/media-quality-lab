"""Media Quality Lab: batch video upload inspection and media quality experiments.

The package is organised by responsibility:

``media_quality_lab.core``
    Toolchain configuration, input scanning, FFprobe metadata parsing and
    rule-based quality inspection.
``media_quality_lab.analysis``
    Black-frame / freeze / blur anomaly analysis driven by FFmpeg filters.
``media_quality_lab.reporting``
    CSV report export.
``media_quality_lab.cli``
    The batch inspection entry point (``python -m media_quality_lab``).
"""

from __future__ import annotations

from .analysis.video_analyzer import analyze_video
from .core.probe import probe_video
from .core.quality_analyzer import analyze_quality, load_quality_rules
from .core.scanner import scan_videos
from .core.toolchain import Toolchain, ToolchainError, load_toolchain
from .paths import PROJECT_ROOT
from .reporting.reporter import export_to_csv

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "PROJECT_ROOT",
    "Toolchain",
    "ToolchainError",
    "analyze_quality",
    "analyze_video",
    "export_to_csv",
    "load_quality_rules",
    "load_toolchain",
    "probe_video",
    "scan_videos",
]
