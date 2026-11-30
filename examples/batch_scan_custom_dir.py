"""Run the metadata + quality pipelines over an arbitrary directory.

Unlike the CLI (which is hard-wired to ``data/input`` and writes to
``data/output``), this example points at any folder and writes its CSV to a
path of your choice — useful for one-off batches and for scripted checks.

Usage
-----
    python examples/batch_scan_custom_dir.py path/to/folder --output report.csv
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Allow running the example straight from a checkout, without installing.
try:
    import media_quality_lab  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - checkout convenience only
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from media_quality_lab import (
    analyze_quality,
    export_to_csv,
    load_toolchain,
    probe_video,
    scan_videos,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch-probe a folder of videos.")
    parser.add_argument("folder", type=Path, help="folder containing videos (non-recursive)")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("video_report.csv"),
        help="CSV output path (default: ./video_report.csv)",
    )
    parser.add_argument(
        "--toolchain",
        type=Path,
        default=None,
        help="toolchain config JSON (default: config/toolchain.local.json)",
    )
    args = parser.parse_args()

    videos = scan_videos(args.folder)
    if not videos:
        print(f"没有找到视频文件：{args.folder}", file=sys.stderr)
        return 1

    toolchain = load_toolchain(args.toolchain)
    rows = []

    for video in videos:
        try:
            metadata = probe_video(video, ffprobe_path=toolchain.ffprobe_path)
        except Exception as error:  # noqa: BLE001 - demo keeps going on bad files
            print(f"FAIL {video.name}: {error}", file=sys.stderr)
            continue
        quality = analyze_quality(metadata)
        rows.append(
            {
                "filename": metadata.get("filename"),
                "width": metadata.get("width"),
                "height": metadata.get("height"),
                "fps": metadata.get("fps"),
                "video_codec": metadata.get("video_codec"),
                "video_bit_rate": metadata.get("video_bit_rate"),
                "overall_status": quality.get("overall_status"),
            }
        )
        print(f"OK   {video.name}: {quality.get('overall_status')}")

    if not rows:
        print("没有任何文件解析成功，未生成 CSV。", file=sys.stderr)
        return 1

    written = export_to_csv(rows, args.output)
    print(f"报告已写入：{written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
