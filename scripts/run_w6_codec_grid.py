"""W6：把 W5 的「SI/TI -> RD 曲线」预测链从 x265 外推到 SVT-AV1。

W5-G 已经验证了跨 preset（medium -> slow）外推；本实验回答更硬的一个追问：
换编码器（x265 -> SVT-AV1），同一个模型、同一套 SI/TI 特征还成立吗？

做法：
* 采集侧：对 W5 用的同一批 31 个源、同一份 FFV1 参考，用 libsvtav1 preset 6 在
  6 个 AV1 CRF 点上编码，用 libvmaf v1.0.16_3d0h @ yuv420p10le 测量。
* 与 W2 的 x265 网格相比，除编码器外所有变量（源、分辨率、帧率、参考、
  GOP 长度 250、测量口径）保持一致，因此差异只能归因于编码器。
* 输出 CSV 字段与 ``crf_gop_points.csv`` 对齐，config 记为 ``av1_p6_g250``，
  评估侧可直接复用 W5 的脚本（临时把 CRF 点切到 AV1 的那 6 个）。

用法：
    python scripts/run_w6_codec_grid.py --ffmpeg ... --ffprobe ...
    python scripts/run_w6_codec_grid.py --sources 10008004183,10500520233
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

SRC_DIR = PROJECT_ROOT / "data" / "input" / "datasets" / "konvid-1k"
REF_DIR = PROJECT_ROOT / "data" / "reference" / "konvid_ladder_v1"
EXP_DIR = PROJECT_ROOT / "data" / "experiments" / "w6_codec_extrapolation_v1"
POINTS_DIR = EXP_DIR / "points"
REPORT_CSV = EXP_DIR / "codec_points.csv"

CONFIG_NAME = "av1_p6_g250"
CODEC = "libsvtav1"
PRESET = "6"
KEYINT = 250
AV1_CRF = [20, 26, 32, 38, 44, 50, 56, 62]
MODEL_V1 = "version=vmaf_v1.0.16_3d0h"
TIMEOUT = 1800

CSV_FIELDS = [
    "source_id",
    "config",
    "codec",
    "preset",
    "keyint",
    "crf",
    "status",
    "bitrate_kbps",
    "dist_size_bytes",
    "vmaf_v1_10bit_mean",
    "frames",
    "fps",
    "encode_seconds",
    "measure_seconds",
    "error",
]


def run(cmd: list[str], cwd: Path | None = None) -> tuple[int, str, float]:
    started = time.time()
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=cwd, check=False
    )
    return proc.returncode, (proc.stderr or "").strip(), time.time() - started


def probe_fps(ffprobe: Path, path: Path) -> float:
    code, err, _ = run(
        [
            str(ffprobe), "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=r_frame_rate", "-of", "csv=p=0", str(path),
        ]
    )
    if code != 0:
        raise RuntimeError(f"ffprobe 失败：{err[-300:]}")
    raw = subprocess.run(
        [
            str(ffprobe), "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=r_frame_rate", "-of", "csv=p=0", str(path),
        ],
        capture_output=True, text=True, check=False,
    ).stdout.strip()
    if "/" in raw:
        numerator, denominator = raw.split("/")
        return float(numerator) / float(denominator) if float(denominator) else 25.0
    return float(raw) if raw else 25.0


def encode_point(ffmpeg: Path, source: Path, crf: int, dst: Path) -> tuple[int, str, float]:
    cmd = [
        str(ffmpeg), "-hide_banner", "-nostats", "-loglevel", "error", "-y",
        "-i", str(source),
        "-c:v", CODEC, "-preset", PRESET, "-crf", str(crf),
        "-g", str(KEYINT), "-svtav1-params", "scd=0",
        "-pix_fmt", "yuv420p", str(dst),
    ]
    return run(cmd)


def measure_point(
    ffmpeg: Path, dist: Path, ref: Path, log_path: Path, fps: float, threads: int
) -> tuple[float, int, float]:
    pre = f"settb=AVTB,setpts=N/({fps}*TB),format=yuv420p10le"
    # log_path 只传文件名：ffmpeg 滤镜参数会把 Windows 反斜杠当转义。
    filt = (
        f"[0:v]{pre}[dist];[1:v]{pre}[ref];"
        f"[dist][ref]libvmaf=model={MODEL_V1}:log_fmt=json:"
        f"log_path={log_path.name}:n_threads={threads}[out]"
    )
    cmd = [
        str(ffmpeg), "-hide_banner", "-nostats",
        "-i", str(dist), "-i", str(ref),
        "-filter_complex", filt, "-map", "[out]", "-an", "-sn",
        "-fps_mode", "passthrough", "-f", "null", "-",
    ]
    code, err, seconds = run(cmd, cwd=log_path.parent)
    if code != 0:
        raise RuntimeError(f"libvmaf 失败：{err[-600:]}")
    payload = json.loads(log_path.read_text(encoding="utf-8"))
    pooled = payload.get("pooled_metrics", {}).get("vmaf", {})
    return float(pooled["mean"]), len(payload.get("frames", [])), seconds


def load_existing(source_id: str, crf: int) -> dict | None:
    point = POINTS_DIR / f"{source_id}_{CONFIG_NAME}_crf{crf}.json"
    if not point.is_file():
        return None
    try:
        row = json.loads(point.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return row if row.get("status") == "SUCCESS" else None


def run_point(
    ffmpeg: Path, ffprobe: Path, source_id: str, crf: int, threads: int
) -> dict:
    source = SRC_DIR / f"{source_id}.mp4"
    reference = REF_DIR / f"{source_id}_ffv1.mkv"
    row: dict = {
        "source_id": source_id, "config": CONFIG_NAME, "codec": CODEC,
        "preset": PRESET, "keyint": KEYINT, "crf": crf, "status": "FAILED",
    }
    try:
        fps = probe_fps(ffprobe, source)
        dst = POINTS_DIR / f"{source_id}_{CONFIG_NAME}_crf{crf}.ivf"
        log = POINTS_DIR / f"{source_id}_{CONFIG_NAME}_crf{crf}_vmaf.json"
        code, err, enc_seconds = encode_point(ffmpeg, source, crf, dst)
        if code != 0:
            row.update(stage="encode", error=err[-2000:])
            return row
        mean, frames, meas_seconds = measure_point(
            ffmpeg, dst, reference, log, fps, threads
        )
        size = dst.stat().st_size
        row.update(
            status="SUCCESS",
            bitrate_kbps=round(size * 8 / 1000 / (frames / fps), 3) if frames else None,
            dist_size_bytes=size,
            vmaf_v1_10bit_mean=round(mean, 4),
            frames=frames,
            fps=round(fps, 4),
            encode_seconds=round(enc_seconds, 3),
            measure_seconds=round(meas_seconds, 3),
        )
    except Exception as exc:  # noqa: BLE001 - 单点失败不应中断整批
        row.update(stage="exception", error=f"{type(exc).__name__}: {exc}"[:2000])
    point = POINTS_DIR / f"{source_id}_{CONFIG_NAME}_crf{crf}.json"
    point.write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")
    return row


def collect_all() -> list[dict]:
    rows: list[dict] = []
    for point in sorted(POINTS_DIR.glob(f"*_{CONFIG_NAME}_crf*.json")):
        if point.name.endswith("_vmaf.json"):
            continue
        try:
            rows.append(json.loads(point.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            continue
    return rows


def write_csv(rows: list[dict]) -> None:
    with REPORT_CSV.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in CSV_FIELDS})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="W6：x265 -> SVT-AV1 编码器外推网格")
    parser.add_argument("--ffmpeg", required=True)
    parser.add_argument("--ffprobe", required=True)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--sources", default="", help="逗号分隔的源 ID，留空表示参考目录全部源")
    parser.add_argument("--crf", default="", help="逗号分隔 CRF，留空用 20,26,32,38,44,50,56,62")
    parser.add_argument("--force", action="store_true", help="已成功的点也重跑")
    args = parser.parse_args(argv)

    source_ids = (
        [item.strip() for item in args.sources.split(",") if item.strip()]
        if args.sources
        else sorted(p.name.replace("_ffv1.mkv", "") for p in REF_DIR.glob("*_ffv1.mkv"))
    )
    crf_values = (
        [int(item) for item in args.crf.split(",") if item.strip()]
        if args.crf
        else list(AV1_CRF)
    )

    EXP_DIR.mkdir(parents=True, exist_ok=True)
    POINTS_DIR.mkdir(parents=True, exist_ok=True)
    ffmpeg, ffprobe = Path(args.ffmpeg), Path(args.ffprobe)

    total = len(source_ids) * len(crf_values)
    done = 0
    for source_id in source_ids:
        if not (SRC_DIR / f"{source_id}.mp4").is_file():
            print(f"[skip] 缺源：{source_id}")
            done += len(crf_values)
            continue
        for crf in crf_values:
            done += 1
            existing = None if args.force else load_existing(source_id, crf)
            if existing:
                print(f"[{done}/{total}] {source_id} crf{crf} 跳过 "
                      f"(VMAF={existing['vmaf_v1_10bit_mean']})")
                continue
            row = run_point(ffmpeg, ffprobe, source_id, crf, args.threads)
            if row.get("status") == "SUCCESS":
                print(f"[{done}/{total}] {source_id} crf{crf} "
                      f"{row['bitrate_kbps']:.1f}kbps VMAF={row['vmaf_v1_10bit_mean']:.3f} "
                      f"enc={row['encode_seconds']:.1f}s")
            else:
                print(f"[{done}/{total}] {source_id} crf{crf} FAILED "
                      f"{str(row.get('error'))[:200]}")

    rows = collect_all()
    write_csv(rows)
    ok = sum(1 for row in rows if row.get("status") == "SUCCESS")
    print(f"\nwrote {REPORT_CSV}\npoints {ok}/{len(rows)} SUCCESS")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
