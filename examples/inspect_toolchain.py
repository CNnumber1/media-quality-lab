"""Check that the configured FFmpeg/FFprobe pair is usable.

Reports the resolved binary paths, their versions, and whether the encoders /
filters required by the bitrate-ladder experiment are present
(``libx265``, ``libvmaf``, ``psnr``, ``ssim``).

Usage
-----
    python examples/inspect_toolchain.py
    python examples/inspect_toolchain.py --toolchain config/toolchain.local.json
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

# Allow running the example straight from a checkout, without installing.
try:
    import media_quality_lab  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - checkout convenience only
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from media_quality_lab import load_toolchain


def _list_output(executable: Path, flag: str) -> str:
    completed = subprocess.run(
        [str(executable), "-hide_banner", flag],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    return completed.stdout + completed.stderr


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the FFmpeg toolchain.")
    parser.add_argument(
        "--toolchain",
        type=Path,
        default=None,
        help="toolchain config JSON (default: config/toolchain.local.json)",
    )
    args = parser.parse_args()

    toolchain = load_toolchain(args.toolchain)
    print(f"config    : {toolchain.config_path}")
    print(f"ffmpeg    : {toolchain.ffmpeg_path}")
    print(f"ffprobe   : {toolchain.ffprobe_path}")

    filters = _list_output(toolchain.ffmpeg_path, "-filters")
    encoders = _list_output(toolchain.ffmpeg_path, "-encoders")

    checks = {
        "libx265 encoder": "libx265" in encoders,
        "libvmaf filter": "libvmaf" in filters,
        "psnr filter": " psnr " in filters,
        "ssim filter": " ssim " in filters,
    }

    for name, ok in checks.items():
        print(f"{name:<17}: {'OK' if ok else 'MISSING'}")

    missing = [name for name, ok in checks.items() if not ok]
    if missing:
        print()
        print("缺少以下能力，码率梯度实验将无法完整跑通：" + ", ".join(missing))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
