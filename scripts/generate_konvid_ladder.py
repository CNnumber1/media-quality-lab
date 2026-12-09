"""Build the HEVC ladder from the real KoNViD sources the RD experiment used.

``generate_hevc_ladder.py`` can only produce the legacy ladder: one reference,
969 frames, 1280x720, 30 fps. Those numbers do not match the sequences in this
repository - the KoNViD clips are 960x540 and run at 24, 25 and 30000/1001 fps -
so the old script can only be honoured by retiming and rescaling the sources,
which would make the "lossless reference" a manufactured one.

This script takes the other route. Every rung is produced from the sequence the
RD experiment already measured, at that sequence's own geometry and frame rate:

* the reference is transcoded to FFV1 and then proven pixel-identical in
  geometry, frame rate and frame count against the source;
* the four rungs use the same encoder, preset, bitrate list and two-pass
  settings as ``run_codec_rd_benchmark.py``, so the ladder and the RD curve
  describe the same encoding decisions;
* one manifest is written per sequence, which is the unit ``export-ladder``
  measures against a single reference.

Nothing here decides quality. It produces encoded files and records what they
are; the measurements happen in ``export-ladder``.

Typical use::

    python scripts/generate_konvid_ladder.py
    python scripts/generate_konvid_ladder.py --sequences 10008004183.mp4
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from media_quality_lab.core.toolchain import load_toolchain

SOURCE_DIR = PROJECT_ROOT / "data" / "input" / "datasets" / "konvid-1k"
POINTS_CSV = PROJECT_ROOT / "data" / "experiments" / "codec_rd_v1" / "codec_rd_points.csv"
REFERENCE_DIR = PROJECT_ROOT / "data" / "reference" / "konvid_ladder_v1"
EXPERIMENT_DIR = PROJECT_ROOT / "data" / "experiments" / "konvid_ladder_v1"
PASS_LOG_DIR = PROJECT_ROOT / "data" / "experiments" / "passlogs"
LOG_DIR = EXPERIMENT_DIR / "logs"

#: Same list the RD experiment measured, so the ladder is not a different
#: experiment wearing the same name.
DEFAULT_BITRATES_KBPS = [1500, 1000, 600, 300]
DEFAULT_PRESET = "medium"
PIXEL_FORMAT = "yuv420p"
ENCODER = "libx265"

#: Frame counts and durations must agree within this, or the rung is not
#: comparing the same content frame by frame.
DURATION_TOLERANCE_SECONDS = 0.05


def run_command(command: list[str], label: str, log_path: Path) -> None:
    """Run an FFmpeg command, keeping its output on disk and failing loudly.

    The output goes to a file rather than to the terminal: these runs are long,
    and a caller that pipes or truncates stdout must not be able to make FFmpeg
    fail silently halfway through a rung.
    """
    print(f"\n========== {label} ==========", flush=True)

    log_path.parent.mkdir(parents=True, exist_ok=True)

    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        log.write(" ".join(command) + "\n\n")
        log.flush()

        result = subprocess.run(
            command,
            cwd=PROJECT_ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )

    if result.returncode != 0:
        tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
        raise RuntimeError(f"{label}失败，FFmpeg 退出码：{result.returncode}\n{tail}")


def probe_video(ffprobe_path: Path, video_path: Path) -> dict:
    """Read the geometry a ladder comparison depends on, counting frames for real."""
    command = [
        str(ffprobe_path),
        "-v",
        "error",
        "-count_frames",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_name,width,height,pix_fmt,avg_frame_rate,nb_read_frames,bit_rate",
        "-show_entries",
        "format=duration,size,bit_rate",
        "-of",
        "json",
        str(video_path),
    ]

    result = subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(f"FFprobe 检查失败：{video_path}\n{result.stderr}")

    data = json.loads(result.stdout)

    if not data.get("streams"):
        raise RuntimeError(f"没有找到视频流：{video_path}")

    stream = data["streams"][0]
    fmt = data["format"]

    return {
        "codec": stream["codec_name"],
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "pixel_format": stream["pix_fmt"],
        "fps": stream["avg_frame_rate"],
        "frames": int(stream["nb_read_frames"]),
        "duration": float(fmt["duration"]),
        "size_bytes": int(fmt["size"]),
        "video_stream_bitrate": (int(stream["bit_rate"]) if stream.get("bit_rate") else None),
        "container_bitrate": int(fmt["bit_rate"]) if fmt.get("bit_rate") else None,
    }


def sequences_from_points(points_csv: Path) -> list[str]:
    """The exact sequences the RD experiment used, in the order it lists them."""
    if not points_csv.is_file():
        raise FileNotFoundError(f"找不到 RD 点表：{points_csv}")

    with points_csv.open(encoding="utf-8-sig", newline="") as file:
        stems: list[str] = []

        for row in csv.DictReader(file):
            sequence = (row.get("sequence") or "").strip()

            if sequence and sequence not in stems:
                stems.append(sequence)

    if not stems:
        raise RuntimeError(f"点表里没有任何序列：{points_csv}")

    return stems


def reference_path_for(stem: str) -> Path:
    return REFERENCE_DIR / f"{stem}_ffv1.mkv"


def encoded_path_for(stem: str, bitrate_kbps: int) -> Path:
    return EXPERIMENT_DIR / f"hevc_{bitrate_kbps}k_{stem}.mp4"


def manifest_path_for(stem: str) -> Path:
    return EXPERIMENT_DIR / f"manifest_{stem}.json"


def build_reference(tools, source_path: Path, reference_path: Path) -> dict:
    """Transcode the source to lossless FFV1 and prove nothing moved.

    The proof is the point. A reference that silently changed frame rate or
    dropped a frame would still produce a report, and every number in it would
    be a measurement of a comparison that never happened.
    """
    source_info = probe_video(tools.ffprobe_path, source_path)

    run_command(
        [
            str(tools.ffmpeg_path),
            "-hide_banner",
            "-y",
            "-i",
            str(source_path),
            "-map",
            "0:v:0",
            "-an",
            "-sn",
            "-c:v",
            "ffv1",
            "-level",
            "3",
            "-pix_fmt",
            PIXEL_FORMAT,
            "-fps_mode",
            "passthrough",
            str(reference_path),
        ],
        f"{source_path.name} 生成 FFV1 母版",
        LOG_DIR / f"{source_path.stem}_ffv1.log",
    )

    reference_info = probe_video(tools.ffprobe_path, reference_path)

    for key in ("width", "height", "pixel_format", "fps", "frames"):
        if reference_info[key] != source_info[key]:
            raise RuntimeError(
                f"母版与源不一致：{source_path.name} 的 {key}："
                f"源={source_info[key]} 母版={reference_info[key]}"
            )

    if abs(reference_info["duration"] - source_info["duration"]) > DURATION_TOLERANCE_SECONDS:
        raise RuntimeError(
            f"母版与源时长不一致：{source_path.name}："
            f"源={source_info['duration']:.3f} 母版={reference_info['duration']:.3f}"
        )

    if reference_info["codec"] != "ffv1":
        raise RuntimeError(f"{reference_path.name} 编码格式不是 FFV1")

    print(
        f"\n母版核验通过：{reference_path.name} "
        f"{reference_info['width']}x{reference_info['height']} "
        f"{reference_info['fps']} {reference_info['frames']} 帧"
    )

    return reference_info


def encode_rung(
    tools,
    stem: str,
    bitrate_kbps: int,
    preset: str,
    reference_path: Path,
    reference_info: dict,
    output_path: Path,
) -> dict:
    """Encode one rung with the RD experiment's settings and return its manifest row."""
    stats_path = PASS_LOG_DIR / f"{stem}_{ENCODER}_{bitrate_kbps}k"
    stats_relative = stats_path.relative_to(PROJECT_ROOT).as_posix()

    for leftover in PASS_LOG_DIR.glob(stats_path.name + "*"):
        raise FileExistsError(f"编码统计文件已经存在：{leftover}")

    common_options = [
        str(tools.ffmpeg_path),
        "-hide_banner",
        "-y",
        "-i",
        str(reference_path),
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-c:v",
        ENCODER,
        "-preset",
        preset,
        "-b:v",
        f"{bitrate_kbps}k",
        "-pix_fmt",
        PIXEL_FORMAT,
        "-frames:v",
        str(reference_info["frames"]),
        "-fps_mode",
        "passthrough",
    ]

    run_command(
        common_options
        + [
            "-x265-params",
            f"pass=1:stats={stats_relative}:log-level=error",
            "-f",
            "null",
            "NUL",
        ],
        f"{stem} HEVC {bitrate_kbps} kbps 第一遍编码",
        LOG_DIR / f"{stem}_{bitrate_kbps}k_pass1.log",
    )

    run_command(
        common_options
        + [
            "-x265-params",
            f"pass=2:stats={stats_relative}:log-level=error",
            "-tag:v",
            "hvc1",
            "-movflags",
            "+faststart",
            str(output_path),
        ],
        f"{stem} HEVC {bitrate_kbps} kbps 第二遍编码",
        LOG_DIR / f"{stem}_{bitrate_kbps}k_pass2.log",
    )

    output_info = probe_video(tools.ffprobe_path, output_path)

    if output_info["codec"] != "hevc":
        raise RuntimeError(f"{output_path.name} 编码格式不是 HEVC")

    for key in ("width", "height", "pixel_format", "fps", "frames"):
        if output_info[key] != reference_info[key]:
            raise RuntimeError(
                f"{output_path.name} 与母版不一致：{key}："
                f"母版={reference_info[key]} 输出={output_info[key]}"
            )

    if abs(output_info["duration"] - reference_info["duration"]) > DURATION_TOLERANCE_SECONDS:
        raise RuntimeError(
            f"{output_path.name} 时长不一致："
            f"{output_info['duration']:.3f} vs {reference_info['duration']:.3f}"
        )

    return {
        "filename": output_path.name,
        "codec": output_info["codec"],
        "target_video_bitrate_kbps": bitrate_kbps,
        "width": output_info["width"],
        "height": output_info["height"],
        "pixel_format": output_info["pixel_format"],
        "fps": output_info["fps"],
        "frames": output_info["frames"],
        "duration_seconds": output_info["duration"],
        "size_bytes": output_info["size_bytes"],
        "stream_bit_rate_bps": output_info["video_stream_bitrate"],
        "container_bit_rate_bps": output_info["container_bitrate"],
        "estimated_container_bitrate_bps": round(
            output_info["size_bytes"] * 8 / output_info["duration"]
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Encode the bitrate ladder for the real KoNViD sequences the RD experiment "
            "measured: build a proven FFV1 reference per sequence, encode every rung, "
            "and write one manifest per sequence for export-ladder to measure."
        )
    )
    parser.add_argument(
        "--sequences",
        default="",
        help="comma separated source filenames; defaults to every sequence in the RD point table",
    )
    parser.add_argument(
        "--bitrates",
        default=",".join(str(rate) for rate in DEFAULT_BITRATES_KBPS),
        help=f"comma separated target bitrates in kbps (default: {DEFAULT_BITRATES_KBPS})",
    )
    parser.add_argument(
        "--preset",
        default=DEFAULT_PRESET,
        help=f"x265 preset (default: {DEFAULT_PRESET})",
    )
    arguments = parser.parse_args(argv)

    bitrates = [int(value) for value in arguments.bitrates.split(",") if value.strip()]

    if not bitrates:
        raise SystemExit("没有给出任何档位")

    if arguments.sequences.strip():
        stems = [item.strip() for item in arguments.sequences.split(",") if item.strip()]
    else:
        stems = sequences_from_points(POINTS_CSV)

    REFERENCE_DIR.mkdir(parents=True, exist_ok=True)
    EXPERIMENT_DIR.mkdir(parents=True, exist_ok=True)
    PASS_LOG_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    tools = load_toolchain()

    print("FFmpeg：", tools.ffmpeg_path)
    print("FFprobe：", tools.ffprobe_path)
    print("序列：", ", ".join(stems))
    print("档位：", bitrates)

    # Refuse the whole run up front rather than half-writing it, so a retry
    # never has to guess which files belong to which attempt.
    planned: list[tuple[str, Path, Path, list[tuple[int, Path]]]] = []

    for stem in stems:
        source_path = SOURCE_DIR / stem

        if not source_path.is_file():
            raise FileNotFoundError(f"找不到源视频：{source_path}")

        reference_path = reference_path_for(Path(stem).stem)
        manifest_path = manifest_path_for(Path(stem).stem)

        if reference_path.exists():
            raise FileExistsError(f"母版已经存在，为避免覆盖：{reference_path}")

        if manifest_path.exists():
            raise FileExistsError(f"实验清单已存在，为避免覆盖：{manifest_path}")

        rungs: list[tuple[int, Path]] = []

        for bitrate_kbps in bitrates:
            output_path = encoded_path_for(Path(stem).stem, bitrate_kbps)

            if output_path.exists():
                raise FileExistsError(f"输出文件已经存在：{output_path}")

            rungs.append((bitrate_kbps, output_path))

        planned.append((stem, source_path, reference_path, rungs))

    for stem, source_path, reference_path, rungs in planned:
        print(f"\n\n########## {stem} ##########")

        reference_info = build_reference(tools, source_path, reference_path)

        samples = [
            encode_rung(
                tools,
                Path(stem).stem,
                bitrate_kbps,
                arguments.preset,
                reference_path,
                reference_info,
                output_path,
            )
            for bitrate_kbps, output_path in rungs
        ]

        manifest = {
            "experiment": "HEVC bitrate ladder on real KoNViD sources",
            "reference": reference_path.name,
            "source_sequence": stem,
            "encoder": ENCODER,
            "preset": arguments.preset,
            "pixel_format": PIXEL_FORMAT,
            "expected_frames": reference_info["frames"],
            "expected_fps": reference_info["fps"],
            "samples": samples,
        }

        manifest_path = manifest_path_for(Path(stem).stem)
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        print(f"\n清单写入：{manifest_path}")

        for sample in samples:
            print(
                f"{sample['filename']} | 目标 {sample['target_video_bitrate_kbps']} kbps | "
                f"{sample['size_bytes']:,} bytes | {sample['frames']} 帧"
            )

    print("\n========== 阶梯编码完成 ==========")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
