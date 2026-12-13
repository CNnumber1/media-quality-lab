"""W7 分辨率外推：网格口径与「上采样不等于真实 1080p」的回归测试。

W7 的结论只在一个很窄的口径下成立，这些断言把该口径钉死，避免以后有人
改了网格或改了文案，让「540p 训练 → 1080p 评估」被读成「真实 1080p 语料结论」：

1. 评估侧 CRF 与训练侧完全同值，不做 W6 那样的伪索引映射；
2. 「固定扫 3 点」对照取网格首/中/末（18/28/40）；
3. 1080p 内容由 960x540 经 bicubic 上采样得到，分辨率常量不可悄悄改动；
4. 报告 note 必须显式声明「不是真实采集的 1080p 素材」。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
for extra in (PROJECT_ROOT, PROJECT_ROOT / "scripts", PROJECT_ROOT / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import run_w5_curve_prediction_v4 as v4  # noqa: E402
import run_w7_resolution_extrapolation as w7  # noqa: E402
import run_w7_resolution_grid as w7grid  # noqa: E402


def test_eval_crf_equals_training_crf():
    assert w7.EVAL_CRF == v4.CRF_POINTS
    assert w7.EVAL_CRF == w7grid.CRF_POINTS


def test_fixed_three_points_are_first_middle_last():
    fixed = (18, 28, 40)
    assert fixed[0] == w7.EVAL_CRF[0]
    assert fixed[-1] == w7.EVAL_CRF[-1]
    # 6 点网格的中位点是下标 2（18/23/28/33/36/40 里的 28），不是下标 3
    assert fixed[1] == w7.EVAL_CRF[len(w7.EVAL_CRF) // 2 - 1]


def test_grid_is_bicubic_upscale_to_1080p():
    assert (w7grid.TARGET_WIDTH, w7grid.TARGET_HEIGHT) == (1920, 1080)
    assert w7grid.UPSCALE_FLAGS == "bicubic"
    assert w7grid.CONFIG_NAME == w7.EVAL_CONFIG
    assert w7grid.MODEL_V1 == "version=vmaf_v1.0.16_3d0h"


def test_load_features_accepts_custom_csv():
    """特征可以换成 1080p 参考上重算的那份，默认仍走 W5 的 540p 特征。"""
    import inspect

    sig = inspect.signature(v4.load_features)
    assert "csv_path" in sig.parameters
    assert sig.parameters["csv_path"].default is None


@pytest.mark.parametrize("name", ["w7_report.json", "w7_report_strict.json"])
def test_report_note_declares_upscale_origin(name: str):
    path = w7.EXP_DIR / name
    if not path.exists():
        pytest.skip(f"{name} 尚未生成")
    note = json.loads(path.read_text(encoding="utf-8"))["note"]
    assert "上采样" in note
    assert "不是真实采集的 1080p" in note
