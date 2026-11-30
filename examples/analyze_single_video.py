"""Inspect one video: metadata, rule-based quality gate and anomaly summary.

Usage
-----
    python examples/analyze_single_video.py path/to/video.mp4
    python examples/analyze_single_video.py path/to/video.mp4 --json

Requires a working FFmpeg/FFprobe pair, configured the same way as the CLI
(``config/toolchain.local.json``, see docs/usage.md).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Allow running the example straight from a checkout, without installing.
try:
    import media_quality_lab  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - checkout convenience only
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from media_quality_lab import analyze_quality, analyze_video, load_toolchain, probe_video


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspect a single video and print a summary.",
    )
    parser.add_argument("video", type=Path, help="path to the video file")
    parser.add_argument(
        "--toolchain",
        type=Path,
        default=None,
        help="toolchain config JSON (default: config/toolchain.local.json)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the full result as JSON instead of a readable summary",
    )
    args = parser.parse_args()

    if not args.video.is_file():
        print(f"video not found: {args.video}", file=sys.stderr)
        return 2

    toolchain = load_toolchain(args.toolchain)

    metadata = probe_video(args.video, ffprobe_path=toolchain.ffprobe_path)
    quality = analyze_quality(metadata)
    anomalies = analyze_video(args.video, toolchain.ffmpeg_path)

    if args.json:
        print(
            json.dumps(
                {
                    "metadata": metadata,
                    "quality": quality,
                    "anomalies": anomalies,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"file      : {metadata.get('filename')}")
    print(
        "video     : {codec} {w}x{h} @ {fps} fps".format(
            codec=metadata.get("video_codec"),
            w=metadata.get("width"),
            h=metadata.get("height"),
            fps=metadata.get("fps"),
        )
    )
    print(f"bitrate   : {metadata.get('video_bit_rate')} bps (container {metadata.get('bit_rate')} bps)")
    print(f"duration  : {metadata.get('duration')} s")
    print(f"quality   : {quality.get('overall_status')}")
    for check in quality.get("checks", []):
        print(f"  - {check['check']:<20} {check['status']:<8} actual={check['actual']}")
    for label, key in (("black", "black_screen"), ("freeze", "freeze")):
        report = anomalies[key]
        print(
            f"{label:<10}: detected={report['detected']} "
            f"count={report['event_count']} "
            f"total={report['total_duration_seconds']} s"
        )
    blur = anomalies["blur"]
    print(f"blur      : mean={blur['score_mean']} min={blur['score_min']} max={blur['score_max']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
