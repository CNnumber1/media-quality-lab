"""W7：把 W5 的「SI/TI -> RD 曲线」预测链从 960x540 外推到 1920x1080。

W5 验证了同 preset / 跨 preset，W6 验证了跨编码器（x265 -> SVT-AV1）。
剩下一个最容易被面试追问的维度是分辨率：换分辨率后，同一个模型、同一套
SI/TI 特征还成立吗？

口径（必须与报告一致，不得含糊）：
* 源仍是 W5 那批 KoNViD-1K 的 960x540 短片。1080p 内容由 bicubic 上采样
  得到（``scale=1920:1080:flags=bicubic``），**不是真实 1080p 采集内容**。
  上采样会抹掉高频，因此真实 1080p 的码率-质量曲线会比这里的更陡，
  本实验只能回答「网格口径在分辨率变化下的行为」，不能外推到真实 1080p 素材。
* 编码侧除分辨率外全部与 W2 的 ``g250_medium`` 一致：libx265 preset medium、
  keyint 250、min-keyint 25、yuv420p、mp4 faststart，CRF 18/23/28/33/36/40。
* 参考侧用 FFV1 无损存 1080p（``data/reference/konvid_1080p_v1``），
  VMAF 口径不变：vmaf_v1.0.16_3d0h @ yuv420p10le。
* 模型输入侧固定为 540p 上算好的 SI/TI（特征不改），只把评估网格换成 1080p，
  因此实验回答的是「同一模型跨分辨率预测的相对形态是否还准」。

用法：
    python scripts/run_w7_resolution_grid.py --ffmpeg <ffmpeg> --ffprobe <ffprobe>
    python scripts/run_w7_resolution_grid.py --sources 10008004183,10500520233 --workers 4
    python scripts/run_w7_resolution_grid.py --ref-only      # 只生成 1080p 参考
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

SRC_DIR = PROJECT_ROOT / "data" / "input" / "datasets" / "konvid-1k"
REF_DIR = PROJECT_ROOT / "data" / "reference" / "konvid_1080p_v1"
EXP_DIR = PROJECT_ROOT / "data" / "experiments" / "w7_resolution_extrapolation_v1"
POINTS_DIR = EXP_DIR / "points"
REPORT_CSV = EXP_DIR / "resolution_points.csv"

CONFIG_NAME = "x265_medium_1080p_g250"
CODEC = "libx265"
PRESET = "medium"
KEYINT = 250
MIN_KEYINT = 25
TARGET_WIDTH = 1920
TARGET_HEIGHT = 1080
UPSCALE_FLAGS = "bicubic"
CRF_POINTS = [18, 23, 28, 33, 36, 40]
MODEL_V1 = "version=vmaf_v1.0.16_3d0h"
TIMEOUT = 3600

CSV_FIELDS = [
    "source_id",
    "config",
    "codec",
    "preset",
    "keyint",
    "crf",
    "width",
    "height",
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


def probe(ffprobe: Path, path: Path) -> dict:
    proc = subprocess.run(
        [
            str(ffprobe), "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,r_frame_rate,nb_frames",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe 失败：{proc.stderr[-300:]}")
    stream = json.loads(proc.stdout)["streams"][0]
    raw_fps = stream.get("r_frame_rate", "25/1")
    if "/" in raw_fps:
        num, den = raw_fps.split("/")
        fps = float(num) / float(den) if float(den) else 25.0
    else:
        fps = float(raw_fps) if raw_fps else 25.0
    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "fps": fps,
    }


def make_reference(ffmpeg: Path, source: Path, reference: Path) -> tuple[float, int]:
    """540p -> 1080p bicubic 上采样，FFV1 无损存参考。"""
    cmd = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(source),
        "-vf", f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:flags={UPSCALE_FLAGS}",
        "-an", "-sn", "-dn",
        "-c:v", "ffv1", "-level", "3", "-pix_fmt", "yuv420p",
        "-f", "matroska", str(reference),
    ]
    code, err, seconds = run(cmd)
    if code != 0:
        raise RuntimeError(f"参考生成失败：{err[-800:]}")
    return seconds, reference.stat().st_size


def encode_point(ffmpeg: Path, reference: Path, crf: int, dst: Path) -> tuple[int, str, float]:
    x265_params = f"keyint={KEYINT}:min-keyint={MIN_KEYINT}:log-level=error"
    cmd = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(reference),
        "-an", "-sn", "-dn",
        "-c:v", CODEC, "-preset", PRESET, "-crf", str(crf),
        "-x265-params", x265_params,
        "-pix_fmt", "yuv420p",
        "-fps_mode", "passthrough",
        "-tag:v", "hvc1", "-movflags", "+faststart",
        "-f", "mp4", str(dst),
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


def run_point(ffmpeg: Path, ffprobe: Path, source_id: str, crf: int, threads: int) -> dict:
    source = SRC_DIR / f"{source_id}.mp4"
    reference = REF_DIR / f"{source_id}_1080p_ffv1.mkv"
    row: dict = {
        "source_id": source_id, "config": CONFIG_NAME, "codec": CODEC,
        "preset": PRESET, "keyint": KEYINT, "crf": crf,
        "width": TARGET_WIDTH, "height": TARGET_HEIGHT, "status": "FAILED",
    }
    try:
        if not reference.is_file():
            make_reference(ffmpeg, source, reference)
        info = probe(ffprobe, reference)
        fps = info["fps"]
        dst = POINTS_DIR / f"{source_id}_{CONFIG_NAME}_crf{crf}.mp4"
        log = POINTS_DIR / f"{source_id}_{CONFIG_NAME}_crf{crf}_vmaf.json"
        code, err, enc_seconds = encode_point(ffmpeg, reference, crf, dst)
        if code != 0:
            row.update(stage="encode", error=err[-2000:])
            return row
        mean, frames, meas_seconds = measure_point(ffmpeg, dst, reference, log, fps, threads)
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
    parser = argparse.ArgumentParser(description="W7：960x540 -> 1920x1080 分辨率外推网格")
    parser.add_argument("--ffmpeg", required=True)
    parser.add_argument("--ffprobe", required=True)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--workers", type=int, default=4, help="并行点数")
    parser.add_argument("--sources", default="", help="逗号分隔源 ID，留空表示参考目录全部源（540p 版）")
    parser.add_argument("--crf", default="", help="逗号分隔 CRF，留空用 18,23,28,33,36,40")
    parser.add_argument("--ref-only", action="store_true", help="只生成 1080p 参考，不编码")
    parser.add_argument("--force", action="store_true", help="已成功的点也重跑")
    args = parser.parse_args(argv)

    source_ids = (
        [item.strip() for item in args.sources.split(",") if item.strip()]
        if args.sources
        else sorted(
            p.name.replace("_ffv1.mkv", "")
            for p in (PROJECT_ROOT / "data" / "reference" / "konvid_ladder_v1").glob("*_ffv1.mkv")
        )
    )
    crf_values = (
        [int(item) for item in args.crf.split(",") if item.strip()]
        if args.crf
        else list(CRF_POINTS)
    )

    EXP_DIR.mkdir(parents=True, exist_ok=True)
    POINTS_DIR.mkdir(parents=True, exist_ok=True)
    REF_DIR.mkdir(parents=True, exist_ok=True)
    ffmpeg, ffprobe = Path(args.ffmpeg), Path(args.ffprobe)

    if args.ref_only:
        for source_id in source_ids:
            reference = REF_DIR / f"{source_id}_1080p_ffv1.mkv"
            if reference.is_file():
                print(f"[ref] {source_id} 已存在，跳过")
                continue
            try:
                seconds, size = make_reference(ffmpeg, SRC_DIR / f"{source_id}.mp4", reference)
                print(f"[ref] {source_id} {seconds:.2f}s {size / 1e6:.1f}MB")
            except Exception as exc:  # noqa: BLE001
                print(f"[ref] {source_id} FAILED {exc}")
        return 0

    tasks: list[tuple[str, int]] = []
    for source_id in source_ids:
        if not (SRC_DIR / f"{source_id}.mp4").is_file():
            print(f"[skip] 缺源：{source_id}")
            continue
        for crf in crf_values:
            if not args.force and load_existing(source_id, crf):
                continue
            tasks.append((source_id, crf))

    total = len(source_ids) * len(crf_values)
    print(f"总点数 {total}，待跑 {len(tasks)}，并行 {args.workers}，每点 {args.threads} 线程")
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {
            pool.submit(run_point, ffmpeg, ffprobe, sid, crf, args.threads): (sid, crf)
            for sid, crf in tasks
        }
        for future in as_completed(futures):
            sid, crf = futures[future]
            row = future.result()
            done += 1
            if row.get("status") == "SUCCESS":
                print(f"[{done}/{len(tasks)}] {sid} crf{crf} "
                      f"{row['bitrate_kbps']:.1f}kbps VMAF={row['vmaf_v1_10bit_mean']:.3f} "
                      f"enc={row['encode_seconds']:.1f}s meas={row['measure_seconds']:.1f}s",
                      flush=True)
            else:
                print(f"[{done}/{len(tasks)}] {sid} crf{crf} FAILED "
                      f"{str(row.get('error'))[:200]}", flush=True)

    rows = collect_all()
    write_csv(rows)
    ok = sum(1 for row in rows if row.get("status") == "SUCCESS")
    print(f"\nwrote {REPORT_CSV}\npoints {ok}/{len(rows)} SUCCESS")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
