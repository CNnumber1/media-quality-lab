"""Repository-root launcher kept for backwards compatibility.

``python main.py <args>`` and ``python -m media_quality_lab <args>`` run exactly
the same CLI, subcommands included. The real implementation lives in
``src/media_quality_lab/cli.py``.

There is no implicit batch command any more: pass a subcommand, e.g.
``python main.py inspect --profile profiles/default.yaml``.
"""

from __future__ import annotations

import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from media_quality_lab.cli import cli  # noqa: E402  (import after sys.path setup)

if __name__ == "__main__":
    raise SystemExit(cli())
