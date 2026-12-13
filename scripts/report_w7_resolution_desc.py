"""W7 描述统计：同一批源在 540p（原始采集）与 1080p（bicubic 上采样）网格上的码率/VMAF 对照。

只做描述，不参与任何策略评估：回答「把 540p 内容放大到 1080p 后，同 CRF 与同 VMAF
下码率抬升多少」。输出 data/experiments/w7_resolution_extrapolation_v1/w7_resolution_desc.json。
"""

from __future__ import annotations

import csv
import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT / "data/experiments"
SRC_CSV = EXP / "crf_gop_grid_v1/crf_gop_points.csv"
DST_CSV = EXP / "w7_resolution_extrapolation_v1/resolution_points.csv"
OUT = EXP / "w7_resolution_extrapolation_v1/w7_resolution_desc.json"

SRC_CONFIG = "g250_medium"
DST_CONFIG = "x265_medium_1080p_g250"
CRF = [18, 23, 28, 33, 36, 40]
TARGETS = [75.0, 80.0, 85.0]


def load(path: Path, config: str) -> dict[str, dict[int, tuple[float, float]]]:
    per: dict[str, dict[int, tuple[float, float]]] = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row.get("config") != config or row.get("status") != "SUCCESS":
                continue
            crf = int(float(row["crf"]))
            if crf not in CRF:
                continue
            per.setdefault(row["source_id"], {})[crf] = (
                float(row["bitrate_kbps"]),
                float(row["vmaf_v1_10bit_mean"]),
            )
    return {sid: pts for sid, pts in per.items() if len(pts) == len(CRF)}


def rate_at(points: dict[int, tuple[float, float]], target: float) -> float | None:
    pts = sorted((vmaf, bitrate) for bitrate, vmaf in points.values())
    for (q0, b0), (q1, b1) in zip(pts, pts[1:]):
        if q0 <= target <= q1 and q1 > q0:
            return b0 + (b1 - b0) * (target - q0) / (q1 - q0)
    return None


def main() -> int:
    src = load(SRC_CSV, SRC_CONFIG)
    dst = load(DST_CSV, DST_CONFIG)
    common = sorted(set(src) & set(dst))

    per_crf = []
    for crf in CRF:
        ratios = [dst[sid][crf][0] / src[sid][crf][0] for sid in common]
        dvmaf = [dst[sid][crf][1] - src[sid][crf][1] for sid in common]
        q = statistics.quantiles(ratios, n=4)
        per_crf.append(
            {
                "crf": crf,
                "n": len(ratios),
                "bitrate_ratio_median": round(statistics.median(ratios), 3),
                "bitrate_ratio_p25": round(q[0], 3),
                "bitrate_ratio_p75": round(q[2], 3),
                "vmaf_delta_median": round(statistics.median(dvmaf), 3),
            }
        )

    same_quality = []
    for target in TARGETS:
        ratios = []
        for sid in common:
            base = rate_at(src[sid], target)
            up = rate_at(dst[sid], target)
            if base and up:
                ratios.append(up / base)
        same_quality.append(
            {
                "target_vmaf": target,
                "n": len(ratios),
                "bitrate_ratio_median": round(statistics.median(ratios), 3) if ratios else None,
            }
        )

    payload = {
        "note": (
            "1080p 内容由 960x540 源经 bicubic 上采样得到，不是真实采集的 1080p 素材；"
            "本表只描述放大后的码率抬升，不作为分辨率选型或编码参数建议。"
        ),
        "source_config": SRC_CONFIG,
        "target_config": DST_CONFIG,
        "source_count_540p": len(src),
        "source_count_1080p": len(dst),
        "common_sources": len(common),
        "per_crf": per_crf,
        "same_quality": same_quality,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"540p 源 {len(src)}，1080p 源 {len(dst)}，交集 {len(common)}")
    for row in per_crf:
        print(f"CRF{row['crf']}: 码率比 {row['bitrate_ratio_median']}x "
              f"(IQR {row['bitrate_ratio_p25']}~{row['bitrate_ratio_p75']}) "
              f"VMAF 差 {row['vmaf_delta_median']:+.2f}")
    for row in same_quality:
        print(f"同 VMAF {row['target_vmaf']:.0f}: n={row['n']} "
              f"码率比中位 {row['bitrate_ratio_median']}x")
    print(f"已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
