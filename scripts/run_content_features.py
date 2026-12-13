"""W5：零编码成本的内容复杂度特征（SI/TI 及其派生量）。

动机：W3 已经证明「求解器不是瓶颈，曲线获取成本才是瓶颈」——
6 源 × 6 个 CRF 点共 77.6s（medium preset）。W5 要回答的是：
能否用不解码编码过程的低成本内容特征，去减少甚至替代 CRF 扫描点。

本脚本只做特征提取，不做任何判定、不内置任何阈值：
1. SI / TI 严格按 ITU-T P.910 定义（Sobel 梯度幅度 std、帧差 std，帧间取最大）；
2. 统一把画面缩放到 480x270 灰度后再算，保证不同分辨率、不同 fps 的源可比；
3. 附带若干同为零成本的派生量（亮度均值/标准差、边缘占比、运动能量），
   以及来自容器元数据的源自身码率与帧率——后者不参与编码，仅用于对照
   「内容特征组」与「元数据特征组」各自的解释力。

输出：
  data/experiments/content_features_v1/content_features.json
  data/experiments/content_features_v1/content_features.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "data" / "input" / "datasets" / "konvid-1k"
EXP_DIR = PROJECT_ROOT / "data" / "experiments" / "content_features_v1"

# P.910 要求在同一标准化几何下比较，这里固定为 480x270（16:9，KonViD 源为 960x540）。
WORK_WIDTH = 480
WORK_HEIGHT = 270
FRAME_BYTES = WORK_WIDTH * WORK_HEIGHT

# Sobel 核（P.910 附录给出的经典 3x3 算子）。
SOBEL_X = np.array([[1, 2, 1], [0, 0, 0], [-1, -2, -1]], dtype=np.float32)
SOBEL_Y = np.array([[1, 0, -1], [2, 0, -2], [1, 0, -1]], dtype=np.float32)

CSV_FIELDS = [
    "source_id",
    "frames",
    "width",
    "height",
    "fps",
    "duration_seconds",
    "source_bitrate_kbps",
    "si_max",
    "si_mean",
    "si_std",
    "ti_max",
    "ti_mean",
    "ti_std",
    "motion_ratio",
    "luma_mean",
    "luma_std",
    "edge_density",
    "spatial_entropy",
]


def _sobel_magnitude(frame: np.ndarray) -> np.ndarray:
    """对单帧做 Sobel 滤波，返回梯度幅度图（内部像素，忽略 1 像素边框）。"""
    h, w = frame.shape
    # 用切片拼出 9 个平移视图，等价于零填充 valid 卷积，但比逐像素循环快两个数量级。
    windows = np.empty((3, 3, h - 2, w - 2), dtype=np.float32)
    for i in range(3):
        for j in range(3):
            windows[i, j] = frame[i : i + h - 2, j : j + w - 2]

    gx = np.zeros((h - 2, w - 2), dtype=np.float32)
    gy = np.zeros((h - 2, w - 2), dtype=np.float32)
    for i in range(3):
        for j in range(3):
            gx += SOBEL_X[i, j] * windows[i, j]
            gy += SOBEL_Y[i, j] * windows[i, j]
    return np.sqrt(gx * gx + gy * gy)


def _probe(ffprobe: str, path: Path) -> dict:
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,avg_frame_rate,nb_frames,duration:format=bit_rate,duration",
        "-of",
        "json",
        str(path),
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    stream = (data.get("streams") or [{}])[0]
    fmt = data.get("format") or {}

    def _ratio(text: str) -> float:
        if not text or "/" not in text:
            return float(text) if text else 0.0
        num, den = text.split("/", 1)
        den_f = float(den)
        return float(num) / den_f if den_f else 0.0

    fps = _ratio(stream.get("avg_frame_rate", "0/1"))
    duration = float(stream.get("duration") or fmt.get("duration") or 0.0)
    bytes_rate = float(fmt.get("bit_rate") or 0.0)
    return {
        "width": int(stream.get("width") or 0),
        "height": int(stream.get("height") or 0),
        "fps": round(fps, 6),
        "duration_seconds": round(duration, 4),
        # 容器给的 bit_rate 是 bit/s，统一换成 kbps，口径与 W1/W2/W3 一致。
        "source_bitrate_kbps": round(bytes_rate / 1000.0, 3) if bytes_rate else 0.0,
    }


def _decode_gray(ffmpeg: str, path: Path) -> np.ndarray:
    """解码为固定几何的灰度帧序列，返回 (n, H, W) uint8 数组。"""
    cmd = [
        ffmpeg,
        "-v",
        "error",
        "-i",
        str(path),
        "-vf",
        f"scale={WORK_WIDTH}:{WORK_HEIGHT}:flags=bilinear,format=gray",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "-",
    ]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    n = len(raw) // FRAME_BYTES
    if n <= 0:
        raise RuntimeError(f"解码没有产生任何完整帧: {path}")
    return np.frombuffer(raw[: n * FRAME_BYTES], dtype=np.uint8).reshape(n, WORK_HEIGHT, WORK_WIDTH)


def _entropy(frame_u8: np.ndarray) -> float:
    """灰度直方图香农熵（bit），作为 SI/TI 之外的静态复杂度补充量。"""
    hist = np.bincount(frame_u8.ravel(), minlength=256).astype(np.float64)
    total = hist.sum()
    if total <= 0:
        return 0.0
    p = hist[hist > 0] / total
    return float(-(p * np.log2(p)).sum())


def extract(ffmpeg: str, ffprobe: str, path: Path, id_split: str = "") -> dict:
    meta = _probe(ffprobe, path)
    frames = _decode_gray(ffmpeg, path)

    si_values: list[float] = []
    ti_values: list[float] = []
    edge_ratios: list[float] = []
    luma_means: list[float] = []
    luma_stds: list[float] = []
    entropies: list[float] = []

    prev = frames[0].astype(np.float32)
    for index in range(frames.shape[0]):
        current = frames[index].astype(np.float32)
        magnitude = _sobel_magnitude(current)
        si_values.append(float(magnitude.std()))
        # 边缘占比：Sobel 幅度超过 20（0-255 尺度上的中等梯度）的像素比例。
        edge_ratios.append(float((magnitude > 20.0).mean()))
        luma_means.append(float(current.mean()))
        luma_stds.append(float(current.std()))
        if index == 0:
            ti_values.append(0.0)
            entropies.append(_entropy(frames[index]))
        else:
            ti_values.append(float(np.abs(current - prev).std()))
            entropies.append(_entropy(frames[index]))
        prev = current

    si_arr = np.array(si_values, dtype=np.float64)
    ti_arr = np.array(ti_values[1:], dtype=np.float64)  # 首帧的 TI 无前一帧，不参与统计

    row = {
        "source_id": path.stem.split(id_split)[0] if id_split else path.stem,
        "frames": int(frames.shape[0]),
        **meta,
        "si_max": round(float(si_arr.max()), 6),
        "si_mean": round(float(si_arr.mean()), 6),
        "si_std": round(float(si_arr.std()), 6),
        "ti_max": round(float(ti_arr.max()), 6),
        "ti_mean": round(float(ti_arr.mean()), 6),
        "ti_std": round(float(ti_arr.std()), 6),
        # 运动占比：TI 超过自身均值 2 倍的帧比例，刻画「静止为主 + 偶发剧烈运动」这类源。
        "motion_ratio": round(float((ti_arr > 2.0 * ti_arr.mean()).mean()), 6),
        "luma_mean": round(float(np.mean(luma_means)), 6),
        "luma_std": round(float(np.mean(luma_stds)), 6),
        "edge_density": round(float(np.mean(edge_ratios)), 6),
        "spatial_entropy": round(float(np.mean(entropies)), 6),
    }
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="提取 SI/TI 等内容复杂度特征")
    parser.add_argument("--ffmpeg", required=True)
    parser.add_argument("--ffprobe", required=True)
    parser.add_argument("--sources", default="", help="逗号分隔的源 ID，留空表示全目录")
    parser.add_argument("--limit", type=int, default=0, help="仅处理前 N 个源（0 表示不限制）")
    parser.add_argument("--source-dir", default="", help="源目录，留空用默认 KonViD 源目录")
    parser.add_argument("--out-dir", default="", help="输出目录，留空用默认 content_features_v1")
    parser.add_argument("--suffix", default="", help="源文件扩展名，默认按目录里第一个匹配的文件推断")
    parser.add_argument("--id-split", default="", help="源 ID 取文件名去扩展名后按该分隔符切分的第一段，留空用整个文件名")
    args = parser.parse_args(argv)

    global SRC_DIR, EXP_DIR  # noqa: PLW0603 - CLI 覆盖默认路径，保持旧调用方式不变
    if args.source_dir.strip():
        SRC_DIR = Path(args.source_dir).resolve()
    if args.out_dir.strip():
        EXP_DIR = Path(args.out_dir).resolve()
    pattern = f"*{args.suffix}" if args.suffix.strip() else "*.mp4"

    if args.sources.strip():
        targets = [SRC_DIR / f"{sid.strip()}{pattern[1:]}" for sid in args.sources.split(",") if sid.strip()]
    else:
        targets = sorted(SRC_DIR.glob(pattern))
    if args.limit and args.limit > 0:
        targets = targets[: args.limit]
    if not targets:
        print("没有找到任何源文件", file=sys.stderr)
        return 2

    EXP_DIR.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    for index, path in enumerate(targets, start=1):
        row = extract(args.ffmpeg, args.ffprobe, path, args.id_split)
        rows.append(row)
        print(
            f"[{index}/{len(targets)}] {row['source_id']} "
            f"SI={row['si_max']:.2f} TI={row['ti_max']:.2f} "
            f"src={row['source_bitrate_kbps']:.0f}kbps",
            flush=True,
        )

    csv_path = EXP_DIR / "content_features.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in CSV_FIELDS})

    payload = {
        "experiment": "W5 content complexity features (SI/TI, zero encode cost)",
        "metric": "ITU-T P.910 SI/TI on 480x270 gray, frame-wise max",
        "note": (
            "纯特征提取，不做任何判定，不内置任何阈值。SI = Sobel 梯度幅度 std 的帧间最大值；"
            "TI = 相邻帧差 std 的帧间最大值；两者均在 480x270 灰度下计算以保证跨源可比。"
            "source_bitrate_kbps 来自容器元数据，不涉及重新编码。"
        ),
        "source_dir": str(SRC_DIR),
        "work_resolution": f"{WORK_WIDTH}x{WORK_HEIGHT}",
        "count": len(rows),
        "rows": rows,
    }
    json_path = EXP_DIR / "content_features.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"写出 {json_path}")
    print(f"写出 {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
