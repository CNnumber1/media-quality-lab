"""BD-rate 是那份 RD 证据里唯一无法靠肉眼复核的数字，所以单独钉住它。

三件事必须成立，否则报告里的 -16% 就只是脚本的自述：数学口径正确（等质量
下码率减半要算出 -50%）、退化输入不静默给数（点数不足、质量区间不重叠、
长度不一致）、指标字段取错要暴露（SSIM 缺 ``all`` 必须落成 ``None`` 而不是
拿别的键凑一个值）。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts" / "run_codec_rd_benchmark.py"
)


# 4 个点做三次多项式拟合等于精确插值，numpy 必然提示条件数差。这不是本次
# 新增的缺陷：真实数据同样是 4 档码率，BD-rate 的经典算法就是三次拟合。
pytestmark = pytest.mark.filterwarnings(
    "ignore:Polyfit may be poorly conditioned"
)


@pytest.fixture(scope="module")
def benchmark():
    spec = importlib.util.spec_from_file_location(
        "run_codec_rd_benchmark", SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


METRICS = [30.0, 36.0, 41.0, 45.0]


def test_identical_curves_give_zero(benchmark):
    rate = [200.0, 400.0, 800.0, 1600.0]

    value = benchmark.bd_rate(rate, METRICS, rate, METRICS)

    assert value == pytest.approx(0.0, abs=1e-9)


def test_half_bitrate_at_equal_quality_gives_minus_fifty(benchmark):
    reference = [200.0, 400.0, 800.0, 1600.0]
    test = [100.0, 200.0, 400.0, 800.0]

    value = benchmark.bd_rate(reference, METRICS, test, METRICS)

    assert value == pytest.approx(-50.0, abs=0.5)


def test_double_bitrate_at_equal_quality_gives_plus_hundred(benchmark):
    reference = [100.0, 200.0, 400.0, 800.0]
    test = [200.0, 400.0, 800.0, 1600.0]

    value = benchmark.bd_rate(reference, METRICS, test, METRICS)

    assert value == pytest.approx(100.0, abs=1.0)


def test_separate_rate_axes_still_compare_at_equal_quality(benchmark):
    """两条曲线的码率不必落在同一组档位上，只在质量轴求积分。"""

    reference = [180.0, 420.0, 760.0, 1500.0]
    test = [90.0, 210.0, 380.0, 750.0]

    value = benchmark.bd_rate(reference, METRICS, test, METRICS)

    assert value == pytest.approx(-50.0, abs=1.0)


def test_fewer_than_four_points_returns_none(benchmark):
    value = benchmark.bd_rate(
        [200.0, 400.0, 800.0],
        [30.0, 35.0, 40.0],
        [100.0, 200.0, 400.0],
        [30.0, 35.0, 40.0],
    )

    assert value is None


def test_disjoint_quality_ranges_return_none(benchmark):
    value = benchmark.bd_rate(
        [200.0, 400.0, 800.0, 1600.0],
        [30.0, 35.0, 40.0, 45.0],
        [200.0, 400.0, 800.0, 1600.0],
        [60.0, 65.0, 70.0, 75.0],
    )

    assert value is None


def test_length_mismatch_raises_instead_of_truncating(benchmark):
    with pytest.raises(ValueError):
        benchmark.bd_rate(
            [200.0, 400.0, 800.0, 1600.0],
            [30.0, 35.0, 40.0],
            [100.0, 200.0, 400.0, 800.0],
            METRICS,
        )


def _point(sequence, codec, target, stream_rate, vmaf, psnr, ssim):
    metrics = {
        "vmaf": {"mean": vmaf},
        "psnr": {"average_db": psnr},
        "ssim": {"all": ssim},
    }

    return {
        "sequence": sequence,
        "codec": codec,
        "target_bitrate_kbps": target,
        "video_stream_bitrate_kbps": stream_rate,
        "metrics": metrics,
        "status": "SUCCESS",
    }


def _pair(sequence, half):
    """x264 与 x265 同质量不同码率，x265 码率是 x264 的 half 倍。"""

    avc = []
    hevc = []
    targets = [1500, 1000, 600, 300]

    for index, (target, metric) in enumerate(
        zip(targets, METRICS, strict=True)
    ):
        avc_rate = 200.0 * (2**index)
        hevc_rate = avc_rate * half
        avc.append(
            _point(sequence, "libx264", target, avc_rate, metric, metric, 0.95)
        )
        hevc.append(
            _point(sequence, "libx265", target, hevc_rate, metric, metric, 0.95)
        )

    return avc + hevc


def test_compute_bdrate_uses_stream_rate_not_target(benchmark):
    """x265 实测码率减半，就应该算出 -50%，与目标码率无关。"""

    result = benchmark.compute_bdrate(_pair("10008004183", half=0.5))

    per_sequence = result["per_sequence"]["10008004183"]

    assert per_sequence["vmaf"] == pytest.approx(-50.0, abs=0.5)

    summary = result["summary"]["vmaf"]

    assert summary["sequences"] == 1
    assert summary["mean_bdrate_percent"] == pytest.approx(-50.0, abs=0.5)
    assert summary["median_bdrate_percent"] == pytest.approx(-50.0, abs=0.5)


def test_compute_bdrate_isolates_missing_metric(benchmark):
    """SSIM 缺 ``all`` 字段时该指标落 None，其余指标照算。"""

    points = _pair("10008004183", half=0.5)

    for point in points:
        point["metrics"]["ssim"] = {}

    result = benchmark.compute_bdrate(points)

    per_sequence = result["per_sequence"]["10008004183"]

    assert per_sequence["ssim"] is None
    assert per_sequence["vmaf"] == pytest.approx(-50.0, abs=0.5)


def test_compute_bdrate_ignores_failed_points(benchmark):
    points = _pair("10008004183", half=0.5)

    for point in points:
        if point["codec"] == "libx265":
            point["status"] = "FAILED_VALIDATION"

    result = benchmark.compute_bdrate(points)

    assert result["per_sequence"] == {}
    assert result["summary"] == {"vmaf": None, "psnr": None, "ssim": None}
