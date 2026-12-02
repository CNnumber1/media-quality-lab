"""Subcommands that answer questions about a run *before* the run exists.

Everything here is deliberately media-free: it works on configuration, so it can
run in CI, on a reviewer's machine, or on a host without FFmpeg. The batch
pipeline that actually decodes video stays in ``media_quality_lab.cli``.
"""

from __future__ import annotations

from .profile import (
    EXIT_CONFIG_ERROR,
    EXIT_OK,
    format_validation,
    run_validate,
)

__all__ = [
    "EXIT_CONFIG_ERROR",
    "EXIT_OK",
    "format_validation",
    "run_validate",
]
