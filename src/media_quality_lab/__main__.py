"""Allow ``python -m media_quality_lab`` to run the CLI, subcommands included."""

from __future__ import annotations

from .cli import cli

if __name__ == "__main__":
    raise SystemExit(cli())
