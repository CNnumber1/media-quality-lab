"""Repository-root launcher kept for backwards compatibility.

``python main.py`` and ``python -m videoinspector`` run exactly the same
batch inspection. The real implementation lives in
``src/videoinspector/cli.py``.
"""

from __future__ import annotations

import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from videoinspector.cli import main  # noqa: E402  (import after sys.path setup)

if __name__ == "__main__":
    main()
