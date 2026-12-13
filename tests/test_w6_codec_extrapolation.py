"""W6 跨编码器外推：网格映射与「等距三点失效」机制的回归测试。

这些断言用来固定 W6 结论成立的三条前提，避免以后改网格或改选点策略时
悄悄把结论改掉而没人发现：

1. 评估网格的 CRF 与 W5 伪索引是一一对应的升序双射；
2. 「固定扫 3 点」对照取的是网格首位、中点、末位，不会因为换了 CRF 数值而漂移；
3. 在 AV1 那种低码率端很陡的曲线上，等距三点插值会显著高估中间质量段的码率
   —— 也就是「少扫点必须由模型选址」的机制原因。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
for extra in (PROJECT_ROOT, PROJECT_ROOT / "scripts", PROJECT_ROOT / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import run_w5_curve_prediction_v4 as v4  # noqa: E402
import run_w6_codec_extrapolation as w6  # noqa: E402


def test_av1_eval_grid_matches_training_grid_length():
    assert len(w6.AV1_CRF_EVAL) == len(v4.CRF_POINTS)
    assert w6.AV1_CRF_EVAL == sorted(w6.AV1_CRF_EVAL)
    assert len(set(w6.AV1_CRF_EVAL)) == len(w6.AV1_CRF_EVAL)


def test_pseudo_crf_mapping_is_bijective_and_ordered():
    assert len(w6.PSEUDO_CRF) == len(w6.AV1_CRF_EVAL)
    assert set(w6.PSEUDO_CRF.values()) == set(v4.CRF_POINTS)
    # CRF 数值与伪索引必须同向递增：两者都是「越大质量越低」，否则曲线会被反着插
    crfs = sorted(w6.PSEUDO_CRF)
    pseudo = [w6.PSEUDO_CRF[c] for c in crfs]
    assert pseudo == sorted(pseudo)
    # 采集了 8 个点，评估只用其中 6 个，评估子集必须是采集集的子集
    assert set(w6.AV1_CRF_EVAL) < {20, 26, 32, 38, 44, 50, 56, 62}


def test_fixed_three_points_take_first_middle_last():
    fixed_pseudo = (18, 28, 40)
    inverse = {v: k for k, v in w6.PSEUDO_CRF.items()}
    picked = [inverse[p] for p in fixed_pseudo]
    assert picked[0] == w6.AV1_CRF_EVAL[0]
    # 6 点网格的中位点是下标 2（26/32/38/44/56/62 里的 38），不是下标 3
    assert picked[1] == w6.AV1_CRF_EVAL[len(w6.AV1_CRF_EVAL) // 2 - 1]
    assert picked[-1] == w6.AV1_CRF_EVAL[-1]


def _steep_curve(source_id: str):
    """按 AV1 低码率端的陡峭程度构造一条合成曲线（码率近似指数衰减）。"""
    points = [
        (1957.3, 92.1),
        (1292.5, 88.9),
        (839.6, 84.8),
        (549.8, 80.0),
        (229.0, 65.5),
        (95.5, 43.2),
    ]
    return v4.as_curve(source_id, points), v4.as_curve(source_id, [points[0], points[2], points[5]])


@pytest.mark.parametrize("target", [70.0, 75.0, 80.0])
def test_equidistant_three_points_overestimate_on_steep_curve(target):
    full, three = _steep_curve("synthetic_steep")
    full_rate = full.min_rate_for_quality(target)
    three_rate = three.min_rate_for_quality(target)
    assert full_rate is not None and three_rate is not None
    dev = three_rate.rate_kbps / full_rate.rate_kbps - 1.0
    # 三条 target 都落在 CRF 38~62 那段，等距三点会把码率高估 30% 以上
    assert dev > 0.30, f"target {target} 偏差 {dev:.1%}，等距三点插值应显著高估"


def test_strict_coverage_flag_only_adds_requirement():
    """require_coverage 默认关闭，W5/W5-G 的历史口径不能被改动。"""
    import inspect

    sig = inspect.signature(v4.evaluate)
    assert "require_coverage" in sig.parameters
    assert sig.parameters["require_coverage"].default is False
