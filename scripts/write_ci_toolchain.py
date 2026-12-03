"""Write ``config/toolchain.local.json`` from the binaries found on ``PATH``.

The integration suite reads the same configuration file a developer uses. A
developer writes it once by hand; CI has no such history, so the media job runs
this script at build time instead of committing absolute paths that only exist on
one machine.

Nothing is guessed: if either binary is missing the script exits non-zero rather
than writing a configuration that would make every integration test skip.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPO_ROOT / "config" / "toolchain.local.json"


def locate(binary: str, override: str | None) -> Path:
    """Resolve ``binary`` from an explicit path first, then from ``PATH``."""
    if override:
        candidate = Path(override).expanduser()
        if not candidate.is_file():
            raise SystemExit(f"{binary} was given as {candidate} but no such file exists")
        return candidate.resolve()

    found = shutil.which(binary)
    if not found:
        raise SystemExit(f"{binary} is not on PATH; install the media toolchain first")
    return Path(found).resolve()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ffmpeg", help="explicit FFmpeg path (defaults to PATH lookup)")
    parser.add_argument("--ffprobe", help="explicit FFprobe path (defaults to PATH lookup)")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"configuration file to write (default: {DEFAULT_OUTPUT})",
    )
    arguments = parser.parse_args()

    payload = {
        "ffmpeg_path": str(locate("ffmpeg", arguments.ffmpeg)),
        "ffprobe_path": str(locate("ffprobe", arguments.ffprobe)),
    }

    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"wrote {arguments.output}")
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
