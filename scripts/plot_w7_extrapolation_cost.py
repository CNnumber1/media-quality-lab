"""外推代价随「配置差异维度」的变化：W5 / W5-G / W7 / W6 四组实验并列成图。

只读各实验已落盘的报告 JSON，不重算任何指标。两条曲线：
- 预测引导选 3 点（唯一可用方案）的总码率代价；
- 固定等距扫 3 点（对照）的总码率代价。

用途：说明代价上升与「编码器族是否改变」相关，而不是与「分辨率是否改变」相关。
"""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# 图内需要中文标签，指定 Windows 自带字体，避免缺字退化成方框
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT / "data/experiments"
OUT_CHART = EXP / "w7_resolution_extrapolation_v1/charts/w7_extrapolation_cost.png"

CASES = [
    ("medium\n同 preset\n(W5)", EXP / "w5_crf_prediction_v1/w5_report.json", "G2_content_meta"),
    ("medium→slow\n跨 preset\n(W5-G)", EXP / "w5_generalization_v1/w5g_report.json", "G2_content_meta"),
    ("540p→1080p\n跨分辨率\n(W7)", EXP / "w7_resolution_extrapolation_v1/w7_report_strict.json", "G2_content_meta"),
    ("x265→AV1\n跨编码器\n(W6)", EXP / "w6_codec_extrapolation_v1/w6_report_strict.json", "G2_content_meta"),
]


def pick(payload: dict, arm: str, group: str) -> float:
    for scheme in payload["schemes"]:
        if scheme["arm"] == arm and scheme["feature_group"] == group:
            return float(scheme["rate_loss_total_median_pct"])
    raise KeyError(f"{arm}/{group} not found")


def main() -> int:
    labels, guided, fixed = [], [], []
    for label, path, group in CASES:
        payload = json.loads(path.read_text(encoding="utf-8"))
        labels.append(label)
        guided.append(pick(payload, "S1d_guided_3pt", group))
        fixed.append(pick(payload, "S1b_fixed_3pt", "-"))

    fig, ax = plt.subplots(figsize=(7.2, 4.0), dpi=160)
    x = range(len(labels))
    width = 0.36
    bars_fixed = ax.bar([i - width / 2 for i in x], fixed, width, label="固定等距扫 3 点",
                        color="#9aa5b1")
    bars_guided = ax.bar([i + width / 2 for i in x], guided, width, label="预测引导选 3 点",
                         color="#2f6fb5")
    for bar in list(bars_fixed) + list(bars_guided):
        ax.annotate(f"{bar.get_height():.1f}%",
                    xy=(bar.get_x() + bar.get_width() / 2, bar.get_height()),
                    xytext=(0, 3), textcoords="offset points", ha="center", fontsize=8)
    ax.set_xticks(list(x))
    ax.set_xticklabels(labels, fontsize=8)
    ax.set_ylabel("Ladder 总码率偏差中位 (%)", fontsize=9)
    ax.set_title("扫描 6 点 → 3 点的码率代价：随配置差异维度变化", fontsize=10)
    ax.legend(fontsize=8, frameon=False, loc="upper left")
    ax.grid(axis="y", linestyle=":", alpha=0.5)
    ax.set_axisbelow(True)
    ax.set_ylim(0, max(fixed + guided) * 1.22)
    ax.text(0.99, -0.30, "measurement only；W7 评估侧为 bicubic 上采样的 1080p，非真实采集素材",
            transform=ax.transAxes, ha="right", fontsize=7, color="#666666")
    fig.tight_layout()
    OUT_CHART.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT_CHART, bbox_inches="tight")

    payload = {
        "note": "只读各实验报告，不重算；percentages are median total bitrate cost of the same quality target.",
        "cases": [
            {"case": label.replace("\n", " "), "guided_3pt_pct": round(g, 2), "fixed_3pt_pct": round(f, 2)}
            for label, g, f in zip(labels, guided, fixed)
        ],
    }
    (OUT_CHART.parent / "w7_extrapolation_cost.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for item in payload["cases"]:
        print(item)
    print(f"已写入 {OUT_CHART}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
