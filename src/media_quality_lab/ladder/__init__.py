"""Bitrate-ladder quality export.

Encodes a reference clip at several target bitrates (already done, see
``scripts/generate_hevc_ladder.py``), then measures what each rung actually
costs and what it actually buys: real container bitrate plus PSNR, SSIM and
VMAF against the lossless reference.

The output is deliberately two-layered:

* the full report (``quality_ladder_report.json`` / ``.csv``) keeps every
  per-frame artefact path so a reviewer can re-derive any number;
* the condensed ladder (``ladder_summary.json``) is the machine-readable list a
  downstream experiment - a playback or ABR simulator - consumes. It carries
  measured bitrate and quality per rung, nothing else.

No threshold is invented here. A rung that fails measurement is marked failed
and keeps its number; nothing is dropped, interpolated or silently repaired.
"""

from __future__ import annotations

from .export import (
    DEFAULT_MANIFEST,
    DEFAULT_MODEL,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_REFERENCE,
    LadderError,
    build_ladder_summary,
    export_ladder,
)

__all__ = [
    "DEFAULT_MANIFEST",
    "DEFAULT_MODEL",
    "DEFAULT_OUTPUT_DIR",
    "DEFAULT_REFERENCE",
    "LadderError",
    "build_ladder_summary",
    "export_ladder",
]
