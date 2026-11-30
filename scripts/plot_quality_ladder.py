import json
import math
import shutil
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

REPORT_PATH = (
    PROJECT_ROOT / "data" / "experiments"
    / "quality_metrics" / "hevc_ladder_v1"
    / "quality_ladder_report.json"
)

OUTPUT_DIR = (
    PROJECT_ROOT / "data" / "experiments"
    / "quality_metrics" / "hevc_ladder_v1"
    / "charts"
)

EXPECTED_FRAMES = 969


def load_experiment_data():
    if not REPORT_PATH.is_file():
        raise FileNotFoundError(
            f"实验报告不存在：{REPORT_PATH}"
        )

    report = json.loads(
        REPORT_PATH.read_text(encoding="utf-8")
    )

    rows = report.get("summary", [])

    if len(rows) != 4:
        raise ValueError(
            f"预期四档实验数据，实际读取到 {len(rows)} 档。"
        )

    required_fields = {
        "target_video_bitrate_kbps",
        "video_stream_bitrate_kbps",
        "sample_status",
        "psnr_status",
        "psnr_average_db",
        "psnr_frames",
        "ssim_status",
        "ssim_all",
        "ssim_frames",
        "vmaf_status",
        "vmaf_mean",
        "vmaf_frames",
    }

    data = []

    for row in rows:
        missing = required_fields - row.keys()

        if missing:
            raise ValueError(
                f"{row.get('filename')} 缺少字段：{missing}"
            )

        if row["sample_status"] != "SUCCESS":
            raise ValueError(
                f"{row['filename']} 样本状态不是 SUCCESS。"
            )

        if row["video_stream_bitrate_kbps"] is None:
            raise ValueError(
                f"{row['filename']} 缺少实际视频流码率。"
            )

        for name in ("psnr", "ssim", "vmaf"):
            if row[f"{name}_status"] != "SUCCESS":
                raise ValueError(
                    f"{row['filename']} 的 {name.upper()} 计算失败。"
                )

            if row[f"{name}_frames"] != EXPECTED_FRAMES:
                raise ValueError(
                    f"{row['filename']} 的 {name.upper()} 帧数不正确。"
                )

        point = {
            "filename": row["filename"],
            "target_bitrate": float(
                row["target_video_bitrate_kbps"]
            ),
            "actual_bitrate": float(
                row["video_stream_bitrate_kbps"]
            ),
            "psnr": float(row["psnr_average_db"]),
            "ssim": float(row["ssim_all"]),
            "vmaf": float(row["vmaf_mean"]),
        }

        if not all(
            math.isfinite(value)
            for value in point.values()
            if isinstance(value, (int, float))
        ):
            raise ValueError(
                f"{row['filename']} 存在非有限数值。"
            )

        data.append(point)

    data.sort(key=lambda item: item["actual_bitrate"])

    actual_bitrates = [
        item["actual_bitrate"] for item in data
    ]

    if len(set(actual_bitrates)) != len(actual_bitrates):
        raise ValueError("实际视频流码率存在重复值。")

    return report, data


def draw_chart(data, metric, filename, title, ylabel,
               value_format, ylim=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    x = [item["actual_bitrate"] for item in data]
    y = [item[metric] for item in data]

    fig, ax = plt.subplots(figsize=(10, 6))

    ax.plot(
        x,
        y,
        marker="o",
        linewidth=2,
        markersize=7,
    )

    ax.set_title(title, fontsize=14)
    ax.set_xlabel(
        "Actual Video Stream Bitrate (kbps)",
        fontsize=11,
    )
    ax.set_ylabel(ylabel, fontsize=11)

    ax.grid(True, alpha=0.3)

    if ylim is not None:
        ax.set_ylim(*ylim)

    x_range = max(x) - min(x)
    padding = max(x_range * 0.08, 10)
    ax.set_xlim(
        max(0, min(x) - padding),
        max(x) + padding,
    )

    for item in data:
        ax.annotate(
            (
                f"Target {item['target_bitrate']:.0f} kbps\n"
                f"{item[metric]:{value_format}}"
            ),
            xy=(item["actual_bitrate"], item[metric]),
            xytext=(8, 9),
            textcoords="offset points",
            fontsize=8,
        )

    fig.text(
        0.5,
        0.015,
        (
            "Single source clip | 720p FFV1 reference | "
            "969 aligned frames | HEVC"
        ),
        ha="center",
        fontsize=8,
    )

    fig.tight_layout(rect=(0, 0.05, 1, 1))

    output_path = OUTPUT_DIR / filename

    if output_path.exists():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = output_path.with_name(
            f"{output_path.stem}.bak_{stamp}{output_path.suffix}"
        )
        shutil.copy2(output_path, backup_path)
        print(f"Existing chart backed up: {backup_path.name}")

    fig.savefig(
        output_path,
        dpi=300,
        bbox_inches="tight",
    )

    plt.close(fig)

    print(f"CHART_CREATED: {output_path}")


def main():
    report, data = load_experiment_data()

    try:
        # Availability probe only; the backend is configured right after.
        import matplotlib  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "当前 Python 环境没有安装 matplotlib。"
            "请执行：python -m pip install matplotlib"
        ) from exc

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("===== 实验数据核验 =====")
    print(f"Experiment: {report.get('experiment')}")
    print(f"Sample count: {len(data)}")
    print(f"Expected frames: {EXPECTED_FRAMES}")

    for item in data:
        print(
            f"{item['filename']} | "
            f"actual video bitrate={item['actual_bitrate']:.3f} kbps | "
            f"PSNR={item['psnr']:.6f} dB | "
            f"SSIM={item['ssim']:.6f} | "
            f"VMAF={item['vmaf']:.6f}"
        )

    print("\n===== 开始生成质量评价曲线 =====")

    draw_chart(
        data,
        metric="psnr",
        filename="bitrate_vs_psnr.png",
        title="HEVC Bitrate vs PSNR",
        ylabel="PSNR (dB)",
        value_format=".3f",
    )

    draw_chart(
        data,
        metric="ssim",
        filename="bitrate_vs_ssim.png",
        title="HEVC Bitrate vs SSIM",
        ylabel="SSIM",
        value_format=".6f",
        ylim=(0, 1),
    )

    draw_chart(
        data,
        metric="vmaf",
        filename="bitrate_vs_vmaf.png",
        title="HEVC Bitrate vs VMAF",
        ylabel="VMAF",
        value_format=".3f",
        ylim=(0, 100),
    )

    print("\n===== 绘图完成 =====")
    print("CHART_COUNT=3")
    print("STATUS=SUCCESS")


if __name__ == "__main__":
    main()
