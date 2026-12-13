"""W1: VMAF v1 (vmaf_v1.0.16_3d0h) vs legacy VMAF v0 (vmaf_v0.6.1) comparison + CAMBI.

Re-measures every (source, bitrate rung) pair of the KoNViD-1k ladder with a
single, pinned FFmpeg/libvmaf build so that the only thing changing between the
two columns is the model, not the toolchain.

Three runs per point:

  A  model=vmaf_v0.6.1, native 8-bit input, feature=name=cambi
     -> legacy VMAF score (same convention as the published v0 report)
     -> standalone CAMBI score (default CAMBI configuration)
  B  model=vmaf_v1.0.16_3d0h, native 8-bit input
     -> VMAF v1 score, same-precision comparison against A
  C  model=vmaf_v1.0.16_3d0h, 10-bit input
     -> VMAF v1 score at the precision the Netflix v1 model is specified for

Outputs (never overwriting an existing run):

  <output>/points/<source>/<rung>/a_v0_cambi.json | b_v1_8bit.json | c_v1_10bit.json
  <output>/vmaf_v0_v1_comparison.csv
  <output>/vmaf_v0_v1_comparison.json
  <output>/summary.md

Usage::

    .venv\\Scripts\\python.exe scripts\\measure_vmaf_v1_comparison.py \\
        --ffmpeg <path>\\ffmpeg.exe --ffprobe <path>\\ffprobe.exe --output <dir>
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from media_quality_lab.ladder.export import fps_expression  # noqa: E402

MODEL_V0 = "version=vmaf_v0.6.1"
MODEL_V1 = "version=vmaf_v1.0.16_3d0h"

SOURCES_DIR = Path("data/reference/konvid_ladder_v1")
DIST_DIR = Path("data/experiments/konvid_ladder_v1")
DEFAULT_OUTPUT = Path("data/experiments/quality_metrics/konvid_vmaf_v1")

RUNGS = (1500, 1000, 600, 300)


def probe(ffprobe: Path, path: Path) -> dict:
    cmd = [
        str(ffprobe),
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-count_frames",
        "-show_entries",
        "stream=width,height,pix_fmt,avg_frame_rate,r_frame_rate,nb_frames,nb_read_frames:format=duration",
        "-of",
        "json",
        str(path),
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=120)
    if out.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {out.stderr[-300:]}")
    data = json.loads(out.stdout)
    stream = data["streams"][0]
    # Matroska does not store nb_frames, so fall back to the counted value; both
    # paths then mean "decoded frames", which is what libvmaf actually compares.
    raw_frames = stream.get("nb_frames")
    if raw_frames in (None, "N/A"):
        raw_frames = stream.get("nb_read_frames")
    return {
        "width": stream["width"],
        "height": stream["height"],
        "pixel_format": stream["pix_fmt"],
        # avg_frame_rate matches what the ladder manifest declares; the ladder
        # export reads it the same way, so both sides rebuild the same timeline.
        "fps": stream.get("avg_frame_rate") or stream["r_frame_rate"],
        "frames": int(raw_frames) if raw_frames not in (None, "N/A") else None,
        "decoded_frames": (
            int(stream["nb_read_frames"]) if stream.get("nb_read_frames") not in (None, "N/A") else None
        ),
        "duration": float(data["format"]["duration"]) if data["format"].get("duration") else None,
    }


def run_vmaf(
    ffmpeg: Path,
    cwd: Path,
    dist: Path,
    ref: Path,
    log_rel: str,
    model: str | None,
    ten_bit: bool,
    extra_feature: str | None,
    threads: int,
    fps_expr: str,
    timeout: int = 1800,
) -> dict:
    # Both timelines are rebuilt from frame index at the reference frame rate,
    # exactly as ladder/export.py does. KoNViD clips carry irregular source
    # timestamps: without setpts=N/(fps*TB) libvmaf compares frame N against
    # frame N+1 and PSNR/VMAF both collapse (44.1 dB -> 26.4 dB observed).
    pre = f"settb=AVTB,setpts=N/({fps_expr}*TB)"
    if ten_bit:
        pre += ",format=yuv420p10le"
    parts = []
    if model:
        parts.append(f"model={model}")
    if extra_feature:
        parts.append(f"feature=name={extra_feature}")
    parts.append("log_fmt=json")
    parts.append(f"log_path={log_rel}")
    parts.append(f"n_threads={threads}")
    filter_complex = (
        f"[0:v]{pre}[dist];[1:v]{pre}[ref];[dist][ref]libvmaf=" + ":".join(parts) + "[out]"
    )
    cmd = [
        str(ffmpeg),
        "-hide_banner",
        "-nostats",
        "-i",
        str(dist),
        "-i",
        str(ref),
        "-filter_complex",
        filter_complex,
        "-map",
        "[out]",
        "-an",
        "-sn",
        "-fps_mode",
        "passthrough",
        "-f",
        "null",
        "-",
    ]
    started = time.time()
    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd, timeout=timeout
    )
    elapsed = time.time() - started
    stderr = proc.stderr or ""
    score = None
    for line in stderr.splitlines():
        if "VMAF score:" in line:
            try:
                score = float(line.rsplit("VMAF score:", 1)[1].strip())
            except ValueError:
                score = None
    return {
        "status": "SUCCESS" if proc.returncode == 0 else "FAILED",
        "returncode": proc.returncode,
        "elapsed_seconds": round(elapsed, 3),
        "vmaf_score_reported": score,
        "filter": filter_complex,
        "stderr_tail": stderr[-800:] if proc.returncode != 0 else "",
    }


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = q * (len(ordered) - 1)
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    frac = pos - low
    return ordered[low] * (1 - frac) + ordered[high] * frac


def collect(log_path: Path, key_prefix: str) -> dict:
    """Extract pooled statistics for the first metric whose name starts with prefix."""
    if not log_path.exists():
        return {"available": False}
    data = json.loads(log_path.read_text(encoding="utf-8"))
    pooled = data.get("pooled_metrics", {})
    matches = [name for name in pooled if name.lower().startswith(key_prefix.lower())]
    if not matches:
        return {"available": False, "metric_names": list(pooled.keys())}
    # prefer the shortest name (plain "vmaf" over "vmaf_bagging"-style variants)
    name = sorted(matches, key=len)[0]
    stats = pooled[name]
    frames = data.get("frames", [])
    per_frame = []
    for frame in frames:
        value = frame.get("metrics", {}).get(name)
        if isinstance(value, (int, float)):
            per_frame.append(float(value))
    return {
        "available": True,
        "metric": name,
        "mean": stats.get("mean"),
        "min": stats.get("min"),
        "max": stats.get("max"),
        "harmonic_mean": stats.get("harmonic_mean"),
        "p05": _pct(per_frame, 0.05),
        "p95": _pct(per_frame, 0.95),
        "stdev": round(statistics.pstdev(per_frame), 6) if len(per_frame) > 1 else None,
        "frame_count": len(per_frame),
        "all_metric_names": list(pooled.keys()),
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", required=True)
    parser.add_argument("--ffprobe", required=True)
    parser.add_argument("--sources-dir", default=str(SOURCES_DIR))
    parser.add_argument("--dist-dir", default=str(DIST_DIR))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--sources", default="", help="comma separated source ids; empty means all")
    args = parser.parse_args(argv)

    ffmpeg = Path(args.ffmpeg).resolve()
    ffprobe = Path(args.ffprobe).resolve()
    cwd = PROJECT_ROOT
    out_dir = (cwd / args.output).resolve() if not Path(args.output).is_absolute() else Path(args.output)
    csv_path = out_dir / "vmaf_v0_v1_comparison.csv"
    if csv_path.exists():
        print(f"REFUSING to overwrite existing report: {csv_path}", file=sys.stderr)
        return 2
    (out_dir / "points").mkdir(parents=True, exist_ok=True)

    sources_dir = cwd / args.sources_dir
    dist_dir = cwd / args.dist_dir
    source_ids = sorted(p.stem.replace("_ffv1", "") for p in sources_dir.glob("*_ffv1.mkv"))
    if args.sources:
        wanted = {s.strip() for s in args.sources.split(",") if s.strip()}
        source_ids = [s for s in source_ids if s in wanted]
    if not source_ids:
        print("no sources found", file=sys.stderr)
        return 2

    version = subprocess.run(
        [str(ffmpeg), "-hide_banner", "-version"], capture_output=True, text=True, encoding="utf-8", errors="replace"
    ).stdout.splitlines()[0]

    rows: list[dict] = []
    for sid in source_ids:
        ref_path = sources_dir / f"{sid}_ffv1.mkv"
        ref_meta = probe(ffprobe, ref_path)
        for rung in RUNGS:
            dist_path = dist_dir / f"hevc_{rung}k_{sid}.mp4"
            point_dir_rel = f"points/{sid}/{rung}"
            point_dir = out_dir / "points" / sid / str(rung)
            point_dir.mkdir(parents=True, exist_ok=True)
            if not dist_path.exists():
                rows.append(
                    {
                        "source_id": sid,
                        "rung_kbps": rung,
                        "status": "MISSING_DIST",
                        "dist_file": str(dist_path.relative_to(cwd)),
                    }
                )
                continue
            dist_meta = probe(ffprobe, dist_path)
            fps_expr = fps_expression(ref_meta["fps"])
            alignment = "OK" if (
                dist_meta["width"] == ref_meta["width"]
                and dist_meta["height"] == ref_meta["height"]
                and dist_meta["decoded_frames"] == ref_meta["decoded_frames"]
            ) else "MISMATCH"

            # libvmaf log_path must stay relative: a Windows absolute path breaks
            # the filtergraph parser on the drive-letter colon.
            run_a = run_vmaf(
                ffmpeg, cwd, dist_path, ref_path, f"{args.output}/{point_dir_rel}/a_v0_cambi.json",
                MODEL_V0, False, "cambi", args.threads, fps_expr,
            )
            run_b = run_vmaf(
                ffmpeg, cwd, dist_path, ref_path, f"{args.output}/{point_dir_rel}/b_v1_8bit.json",
                MODEL_V1, False, None, args.threads, fps_expr,
            )
            run_c = run_vmaf(
                ffmpeg, cwd, dist_path, ref_path, f"{args.output}/{point_dir_rel}/c_v1_10bit.json",
                MODEL_V1, True, None, args.threads, fps_expr,
            )

            v0 = collect(point_dir / "a_v0_cambi.json", "vmaf")
            cambi = collect(point_dir / "a_v0_cambi.json", "cambi")
            v1_8 = collect(point_dir / "b_v1_8bit.json", "vmaf")
            v1_10 = collect(point_dir / "c_v1_10bit.json", "vmaf")
            cambi_v1 = collect(point_dir / "c_v1_10bit.json", "cambi")

            ok = all(r["status"] == "SUCCESS" for r in (run_a, run_b, run_c))
            delta = None
            delta_pct = None
            if v0.get("mean") is not None and v1_10.get("mean") is not None:
                delta = round(v1_10["mean"] - v0["mean"], 6)
                delta_pct = round(delta / v0["mean"] * 100, 4) if v0["mean"] else None

            row = {
                "source_id": sid,
                "rung_kbps": rung,
                "dist_file": str(dist_path.relative_to(cwd)),
                "ref_file": str(ref_path.relative_to(cwd)),
                "width": dist_meta["width"],
                "height": dist_meta["height"],
                "frames": dist_meta["frames"],
                "ref_decoded_frames": ref_meta["decoded_frames"],
                "dist_decoded_frames": dist_meta["decoded_frames"],
                "alignment": alignment,
                "status": "SUCCESS" if ok else "FAILED",
                "vmaf_v0_mean": v0.get("mean"),
                "vmaf_v0_min": v0.get("min"),
                "vmaf_v0_max": v0.get("max"),
                "vmaf_v1_8bit_mean": v1_8.get("mean"),
                "vmaf_v1_8bit_min": v1_8.get("min"),
                "vmaf_v1_8bit_max": v1_8.get("max"),
                "vmaf_v1_10bit_mean": v1_10.get("mean"),
                "vmaf_v1_10bit_min": v1_10.get("min"),
                "vmaf_v1_10bit_max": v1_10.get("max"),
                "delta_v1_10bit_minus_v0": delta,
                "delta_pct": delta_pct,
                "delta_v1_10bit_minus_v1_8bit": (
                    round(v1_10["mean"] - v1_8["mean"], 6)
                    if v1_10.get("mean") is not None and v1_8.get("mean") is not None
                    else None
                ),
                "cambi_mean": cambi.get("mean"),
                "cambi_p95": cambi.get("p95"),
                "cambi_metric": cambi.get("metric"),
                "cambi_v1_model_mean": cambi_v1.get("mean"),
                "cambi_v1_model_metric": cambi_v1.get("metric"),
                "vmaf_frames": v1_10.get("frame_count"),
                "elapsed_a_s": run_a["elapsed_seconds"],
                "elapsed_b_s": run_b["elapsed_seconds"],
                "elapsed_c_s": run_c["elapsed_seconds"],
            }
            rows.append(row)
            print(
                f"{sid} {rung:>5}k  v0={row['vmaf_v0_mean']}  v1_10b={row['vmaf_v1_10bit_mean']}  "
                f"d={row['delta_v1_10bit_minus_v0']}  cambi={row['cambi_mean']}  {row['status']}",
                flush=True,
            )

    fieldnames = [
        "source_id", "rung_kbps", "dist_file", "ref_file", "width", "height", "frames",
        "ref_decoded_frames", "dist_decoded_frames", "alignment", "status",
        "vmaf_v0_mean", "vmaf_v0_min", "vmaf_v0_max",
        "vmaf_v1_8bit_mean", "vmaf_v1_8bit_min", "vmaf_v1_8bit_max",
        "vmaf_v1_10bit_mean", "vmaf_v1_10bit_min", "vmaf_v1_10bit_max",
        "delta_v1_10bit_minus_v0", "delta_pct", "delta_v1_10bit_minus_v1_8bit",
        "cambi_mean", "cambi_p95", "cambi_metric", "cambi_v1_model_mean", "cambi_v1_model_metric",
        "vmaf_frames", "elapsed_a_s", "elapsed_b_s", "elapsed_c_s",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    per_rung: dict[int, dict] = {}
    for rung in RUNGS:
        subset = [r for r in rows if r["rung_kbps"] == rung and r["status"] == "SUCCESS"]
        if not subset:
            continue
        per_rung[rung] = {
            "points": len(subset),
            "vmaf_v0_mean": round(statistics.mean(r["vmaf_v0_mean"] for r in subset), 4),
            "vmaf_v1_8bit_mean": round(statistics.mean(r["vmaf_v1_8bit_mean"] for r in subset), 4),
            "vmaf_v1_10bit_mean": round(statistics.mean(r["vmaf_v1_10bit_mean"] for r in subset), 4),
            "delta_mean": round(statistics.mean(r["delta_v1_10bit_minus_v0"] for r in subset), 4),
            "cambi_mean": round(statistics.mean(r["cambi_mean"] for r in subset), 4),
        }
    report = {
        "experiment": "VMAF v1 vs v0 comparison with CAMBI on the KoNViD-1k 4-rung ladder",
        "toolchain": {"ffmpeg_first_line": version, "ffmpeg": str(ffmpeg), "ffprobe": str(ffprobe)},
        "models": {"v0": MODEL_V0, "v1": MODEL_V1},
        "precision_note": (
            "run A/B feed the decoded frames untouched (8-bit sources); run C converts both "
            "inputs to yuv420p10le, the precision the Netflix v1 model documents for SDR."
        ),
        "point_count": len(rows),
        "success_count": sum(1 for r in rows if r["status"] == "SUCCESS"),
        "per_rung": per_rung,
        "rows": rows,
    }
    (out_dir / "vmaf_v0_v1_comparison.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    lines = [
        "# VMAF v1 vs v0 + CAMBI (W1)",
        "",
        f"- toolchain: `{version}`",
        f"- v0 model: `{MODEL_V0}`, v1 model: `{MODEL_V1}`",
        f"- points: {report['point_count']} (success {report['success_count']})",
        "",
        "## Per-rung means (6 sources x 1 rung)",
        "",
        "| rung kbps | points | VMAF v0 | VMAF v1 (8-bit) | VMAF v1 (10-bit) | delta v1(10b)-v0 | CAMBI mean |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for rung, agg in per_rung.items():
        lines.append(
            f"| {rung} | {agg['points']} | {agg['vmaf_v0_mean']:.3f} | {agg['vmaf_v1_8bit_mean']:.3f} | "
            f"{agg['vmaf_v1_10bit_mean']:.3f} | {agg['delta_mean']:+.3f} | {agg['cambi_mean']:.3f} |"
        )
    lines += [
        "",
        "## Notes",
        "",
        "- delta columns are the model effect, measured on one pinned FFmpeg build; the"
        " legacy published `konvid_ladder_v1` numbers stay untouched in their own directory.",
        "- CAMBI is measured standalone (default configuration) in run A; VMAF v1 also"
        " reports its internal high-resolution CAMBI feature in the `cambi_v1_model_*` columns.",
    ]
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
