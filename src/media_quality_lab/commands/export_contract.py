"""``export-contract``: publish the measured RD points as a versioned contract.

``export-ladder`` measures the HEVC ladder from a manifest. This command answers
a different question: the RD benchmark (``data/experiments/codec_rd_v1``) has
already measured six sequences across two codecs and four target bitrates, and a
downstream project - the playback experiment that decides which rung a network
can actually carry - needs those numbers in a stable, machine-readable shape.

So this command is an *export*, not a measurement: it reads the point table,
aggregates it per (codec, target bitrate), and writes a contract whose field
names and units are pinned. The consumer must be able to read it without
knowing anything about this repository's directory layout.

Two rules carry over from the rest of the project:

* it invents nothing - no threshold, no "recommended" rung, no interpolation
  between the measured bitrates. If a rung was not measured, it is not in the
  contract;
* it never overwrites a previous contract unless ``--force`` is given, so a
  consumer that pins a contract hash cannot be silently invalidated.

Exit codes follow the CLI-wide scheme: ``0`` the contract was written, ``1`` the
table was readable but every row was unusable, ``2`` the request could not be
honoured (missing table, non-empty target, bad schema).
"""

from __future__ import annotations

import csv
import hashlib
import json
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any, TextIO

from ..paths import EXPERIMENTS_DIR

#: The RD benchmark this export reads by default, and the contract it writes.
DEFAULT_POINT_TABLE = EXPERIMENTS_DIR / "codec_rd_v1" / "codec_rd_points.csv"
DEFAULT_CONTRACT = EXPERIMENTS_DIR / "codec_rd_v1" / "ladder_contract.json"

#: The contract was written.
EXIT_OK = 0
#: The table was read, but no row carried a usable measurement.
EXIT_NO_POINTS = 1
#: Nothing was written: the request itself was wrong.
EXIT_CONFIG_ERROR = 2

CONTRACT_VERSION = "1.0"
PRODUCER = "MediaQualityLab"

_LABEL_WIDTH = 25
_FIELD_INDENT = 2
_NUMBER_WIDTH = 14

#: Columns every point must carry. A row missing any of them is skipped, not
#: guessed: a contract with an invented number is worse than a short contract.
_REQUIRED_COLUMNS = (
    "sequence",
    "codec",
    "target_bitrate_kbps",
    "actual_container_bitrate_kbps",
    "vmaf_mean",
    "vmaf_min",
    "psnr_db",
    "ssim",
    "status",
)

_CAVEATS = (
    "参考片是 KoNViD-1k 源文件本身（已压缩件），不是无损母版，绝对 VMAF 偏保守/偏乐观都不可比。",
    "每个点只覆盖该数据集的 6 个序列，码率点是 300/600/1000/1500 kbps，档与档之间不做插值。",
    "VMAF 为逐帧全量评分后的均值；vmaf_min 是单次编码内的最低帧分，跨序列只在契约里聚合出最差值。",
    "编码侧质量，不含网络传输、缓冲、播放器行为；下游不能拿这里的 VMAF 直接当用户体验。",
    "实际码率取容器实测值，不是目标值；容差见 measured_vs_target_ratio。",
)


class ContractError(RuntimeError):
    """The request cannot be honoured; the message is safe to show a user."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _float(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def read_points(csv_path: Path) -> tuple[list[dict[str, Any]], list[dict[str, str]], int]:
    """Read the point table, returning usable rows, skipped rows and the row count."""
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [c for c in _REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ContractError(f"点表缺少必需列：{', '.join(missing)}")
        rows = list(reader)

    usable: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for row in rows:
        if (row.get("status") or "").strip().upper() != "SUCCESS":
            skipped.append({"sequence": row.get("sequence", ""), "reason": f"status={row.get('status')}"})
            continue
        target = _float(row["target_bitrate_kbps"])
        measured = _float(row["actual_container_bitrate_kbps"])
        vmaf = _float(row["vmaf_mean"])
        vmaf_min = _float(row["vmaf_min"])
        psnr = _float(row["psnr_db"])
        ssim = _float(row["ssim"])
        if None in (target, measured, vmaf, vmaf_min, psnr, ssim):
            skipped.append({"sequence": row.get("sequence", ""), "reason": "numeric column empty"})
            continue
        usable.append(
            {
                "sequence": row["sequence"],
                "codec": row["codec"],
                "target_kbps": int(round(target)),
                "measured_kbps": measured,
                "vmaf_mean": vmaf,
                "vmaf_min": vmaf_min,
                "psnr_db": psnr,
                "ssim": ssim,
            }
        )
    return usable, skipped, len(rows)


def _mean(values: Iterable[float]) -> float:
    vals = list(values)
    return sum(vals) / len(vals)


def aggregate(usable: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate per (codec, target bitrate), keeping the per-sequence detail."""
    groups: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for row in usable:
        groups[(row["codec"], row["target_kbps"])].append(row)

    points: list[dict[str, Any]] = []
    for (codec, target) in sorted(groups, key=lambda k: (k[0], k[1])):
        rows = groups[(codec, target)]
        measured = _mean(r["measured_kbps"] for r in rows)
        points.append(
            {
                "codec": codec,
                "target_bitrate_kbps": target,
                "n_sequences": len(rows),
                "measured_bitrate_kbps": round(measured, 3),
                "measured_vs_target_ratio": round(measured / target, 4),
                "vmaf_mean": round(_mean(r["vmaf_mean"] for r in rows), 3),
                "vmaf_min_worst": round(min(r["vmaf_min"] for r in rows), 3),
                "psnr_db_mean": round(_mean(r["psnr_db"] for r in rows), 3),
                "ssim_mean": round(_mean(r["ssim"] for r in rows), 4),
                "per_sequence": [
                    {
                        "sequence": r["sequence"],
                        "measured_bitrate_kbps": round(r["measured_kbps"], 3),
                        "vmaf_mean": round(r["vmaf_mean"], 3),
                        "vmaf_min": round(r["vmaf_min"], 3),
                    }
                    for r in sorted(rows, key=lambda r: r["sequence"])
                ],
            }
        )
    return points


def build_contract(csv_path: Path) -> dict[str, Any]:
    usable, skipped, row_count = read_points(csv_path)
    points = aggregate(usable)
    return {
        "contract_version": CONTRACT_VERSION,
        "producer": PRODUCER,
        "produced_by": "media-quality-lab export-contract",
        "source": {
            "point_table": str(csv_path),
            "sha256": _sha256(csv_path),
            "rows": row_count,
            "used_rows": len(usable),
            "skipped_rows": skipped,
        },
        "scope": {
            "dimension": "encoding",
            "description": "同一组序列在不同目标码率下的实测编码质量；不含网络、缓冲与播放器行为。",
            "bitrate_basis": "actual_container_bitrate_kbps",
            "aggregation": "按 (codec, target_bitrate_kbps) 分组，跨序列算术平均；vmaf_min_worst 取跨序列最小值。",
        },
        "quality_metrics": {
            "vmaf_mean": "逐帧 VMAF 均值，再跨序列平均；模型与版本随原始实验固定。",
            "vmaf_min_worst": "各序列单次编码内最低帧分的最小值，用于看最坏帧而非平均。",
            "psnr_db": "逐帧 PSNR 均值，跨序列平均。",
            "ssim": "逐帧 SSIM 均值，跨序列平均。",
        },
        "points": points,
        "caveats": list(_CAVEATS),
    }


def _field(lines: list[str], label: str, value: str) -> None:
    lines.append(" " * _FIELD_INDENT + label.ljust(_LABEL_WIDTH) + value)


def format_contract(contract: dict[str, Any]) -> str:
    """Render the contract as the table a reviewer actually reads."""
    lines: list[str] = [
        f"contract: {contract['producer']} v{contract['contract_version']}",
    ]
    _field(lines, "point table", contract["source"]["point_table"])
    _field(lines, "rows used", f"{contract['source']['used_rows']} / {contract['source']['rows']}")
    if contract["source"]["skipped_rows"]:
        _field(lines, "rows skipped", str(len(contract["source"]["skipped_rows"])))
    lines.append("")
    header = (
        "codec".ljust(10)
        + "target".rjust(_NUMBER_WIDTH)
        + "measured".rjust(_NUMBER_WIDTH)
        + "n".rjust(4)
        + "vmaf".rjust(_NUMBER_WIDTH)
        + "vmaf_min".rjust(_NUMBER_WIDTH)
        + "psnr".rjust(_NUMBER_WIDTH)
        + "ssim".rjust(_NUMBER_WIDTH)
    )
    lines.append(header)
    lines.append("-" * len(header))
    for point in contract["points"]:
        lines.append(
            point["codec"].ljust(10)
            + f"{point['target_bitrate_kbps']}".rjust(_NUMBER_WIDTH)
            + f"{point['measured_bitrate_kbps']:.1f}".rjust(_NUMBER_WIDTH)
            + f"{point['n_sequences']}".rjust(4)
            + f"{point['vmaf_mean']:.2f}".rjust(_NUMBER_WIDTH)
            + f"{point['vmaf_min_worst']:.2f}".rjust(_NUMBER_WIDTH)
            + f"{point['psnr_db_mean']:.2f}".rjust(_NUMBER_WIDTH)
            + f"{point['ssim_mean']:.4f}".rjust(_NUMBER_WIDTH)
        )
    lines.append("")
    lines.append("单位：码率 kbps；VMAF/PSNR/SSIM 为无阈值原始测量，本命令不做任何「合格」判定。")
    return "\n".join(lines)


def run_export_contract(
    point_table: str | Path | None = None,
    output: str | Path | None = None,
    force: bool = False,
    stream: TextIO | None = None,
) -> int:
    """Write the contract and print the table; return the process exit code."""
    stream = stream or sys.stdout
    csv_path = Path(point_table) if point_table else DEFAULT_POINT_TABLE
    out_path = Path(output) if output else DEFAULT_CONTRACT

    if not csv_path.exists():
        print(f"点表不存在：{csv_path}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    if out_path.exists() and not force:
        print(
            f"目标已存在，未覆盖：{out_path}\n"
            "  契约一旦被下游按哈希引用，静默重写会让引用失效；确需刷新请显式加 --force。",
            file=sys.stderr,
        )
        return EXIT_CONFIG_ERROR

    contract = build_contract(csv_path)
    if not contract["points"]:
        print("点表里没有一条可用测量，未写出契约。", file=sys.stderr)
        return EXIT_NO_POINTS

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(contract, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(format_contract(contract), file=stream)
    print("", file=stream)
    print(" " * _FIELD_INDENT + "contract".ljust(_LABEL_WIDTH) + str(out_path), file=stream)
    return EXIT_OK
