"""钉住阈值影响面扫描的口径。

这个脚本的输出会被拿去和业务方讨论"阈值定多少合适"，所以它的数字必须能解释：

- 分位数不能用错插值方式，否则 p50 会偏移，影响面跟着错；
- `below` / `above` 两个方向不能写反，写反了"放宽"会变成"收紧"；
- 缺测量的资产不能混进分母，否则不合格占比会被稀释；
- 输出里不能出现"建议阈值"这类字样，不能替业务方做决定。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "threshold_sensitivity.py"


@pytest.fixture(scope="module")
def sensitivity():
    spec = importlib.util.spec_from_file_location("threshold_sensitivity", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _report(assets):
    """assets: [(asset_id, checks)]，checks 里带 measurements。"""
    return {"assets": [{"asset_id": aid, "checks": checks} for aid, checks in assets]}


def _resolution_check(width, height):
    return {
        "rule_id": "video.resolution",
        "measurements": [
            {"metric_name": "width", "value": width},
            {"metric_name": "height", "value": height},
        ],
    }


def _simple_check(rule_id, metric, value):
    return {"rule_id": rule_id, "measurements": [{"metric_name": metric, "value": value}]}


def test_quantile_matches_linear_interpolation(sensitivity):
    values = [1.0, 2.0, 3.0, 4.0]
    assert sensitivity.quantile(values, 0.0) == pytest.approx(1.0)
    assert sensitivity.quantile(values, 0.5) == pytest.approx(2.5)
    assert sensitivity.quantile(values, 1.0) == pytest.approx(4.0)
    assert sensitivity.quantile(values, 0.25) == pytest.approx(1.75)


def test_quantile_rejects_empty(sensitivity):
    with pytest.raises(ValueError):
        sensitivity.quantile([], 0.5)


def test_single_value_list_returns_that_value(sensitivity):
    assert sensitivity.quantile([7.0], 0.9) == pytest.approx(7.0)


def test_grid_deduplicates_and_sorts(sensitivity):
    assert sensitivity.quantile_grid([960.0, 960.0, 960.0]) == [960.0]
    grid = sensitivity.quantile_grid([1.0, 2.0, 3.0, 4.0, 5.0], points=3)
    assert grid == [1.0, 3.0, 5.0]
    assert sensitivity.quantile_grid([]) == []


def test_count_failures_below_is_strict(sensitivity):
    values = [100.0, 200.0, 300.0]
    # 严格小于：等于阈值的资产不算不合格。
    assert sensitivity.count_failures(values, 200.0, "below") == 1
    assert sensitivity.count_failures(values, 100.0, "below") == 0
    assert sensitivity.count_failures(values, 400.0, "below") == 3


def test_count_failures_above_is_strict(sensitivity):
    values = [100.0, 200.0, 300.0]
    assert sensitivity.count_failures(values, 200.0, "above") == 1
    assert sensitivity.count_failures(values, 300.0, "above") == 0
    assert sensitivity.count_failures(values, 50.0, "above") == 3


def test_direction_guard_rejects_unknown_value(sensitivity):
    with pytest.raises(ValueError):
        sensitivity.ThresholdSpec("video.bitrate", "min_bps", "video_bitrate_bps", "sideways")


def test_long_and_short_edge_derived_from_width_height(sensitivity):
    report = _report([("a1", [_resolution_check(540, 960)])])
    metrics = sensitivity.collect_metrics(report)
    assert metrics["a1"]["long_edge"] == pytest.approx(960.0)
    assert metrics["a1"]["short_edge"] == pytest.approx(540.0)


def test_missing_measurement_counts_as_unavailable(sensitivity):
    report = _report(
        [
            ("a1", [_simple_check("video.bitrate", "video_bitrate_bps", 1000000)]),
            ("a2", [{"rule_id": "video.bitrate", "measurements": []}]),
        ]
    )
    metrics = sensitivity.collect_metrics(report)
    spec = sensitivity.ThresholdSpec(
        "video.bitrate", "min_bps", "video_bitrate_bps", "below", "bit/s"
    )
    scanned = sensitivity.scan_spec(spec, metrics, grid_points=3)
    assert scanned["asset_total"] == 2
    assert scanned["measured"] == 1
    assert scanned["unavailable"] == 1
    for row in scanned["rows"]:
        # 分母只用测得的值，缺测量的资产不会把占比压低。
        assert row["fail_rate"] in {0.0, 1.0}


def test_reported_rates_use_measured_denominator(sensitivity):
    report = _report(
        [
            ("a1", [_simple_check("video.frame_rate", "frame_rate", 30)]),
            ("a2", [_simple_check("video.frame_rate", "frame_rate", 60)]),
            ("a3", [{"rule_id": "video.frame_rate", "measurements": []}]),
        ]
    )
    metrics = sensitivity.collect_metrics(report)
    spec = sensitivity.ThresholdSpec("video.frame_rate", "max_fps", "frame_rate", "above", "fps")
    scanned = sensitivity.scan_spec(spec, metrics, grid_points=2)
    top = scanned["rows"][-1]
    # 阈值取到观测最大值 60 时，严格大于不成立，所以 0 条不合格。
    assert top["fail_count"] == 0
    lowest = scanned["rows"][0]
    assert lowest["fail_count"] == 1
    assert lowest["fail_rate"] == pytest.approx(0.5)


def test_spec_without_measurements_reports_zero(sensitivity):
    report = _report([("a1", [_resolution_check(960, 540)])])
    metrics = sensitivity.collect_metrics(report)
    spec = sensitivity.ThresholdSpec(
        "video.bitrate", "min_bps", "video_bitrate_bps", "below", "bit/s"
    )
    scanned = sensitivity.scan_spec(spec, metrics)
    assert scanned["measured"] == 0
    assert scanned["rows"] == []


def test_distribution_summary(sensitivity):
    summary = sensitivity.describe_distribution([10.0, 20.0, 30.0, 40.0, 50.0])
    assert summary["count"] == 5
    assert summary["min"] == pytest.approx(10.0)
    assert summary["max"] == pytest.approx(50.0)
    assert summary["p50"] == pytest.approx(30.0)
    assert summary["distinct"] == 5
    assert sensitivity.describe_distribution([]) == {"count": 0}


def test_markdown_never_offers_a_recommended_threshold(sensitivity, tmp_path):
    report = _report([("a1", [_resolution_check(960, 540)])])
    result = sensitivity.build_result(report, report_path=tmp_path / "run_report.json")
    markdown = sensitivity.render_markdown(result)
    # 免责声明里明说"不是阈值建议"，且全文不出现反向表述"建议阈值"。
    assert "阈值建议" in markdown
    assert "建议阈值" not in markdown
    assert "不代表行业标准" in markdown
    assert "本脚本不写 Profile" in markdown


def test_markdown_states_full_failure_boundary(sensitivity, tmp_path):
    report = _report(
        [
            ("a1", [_resolution_check(960, 540)]),
            ("a2", [_resolution_check(960, 540)]),
        ]
    )
    result = sensitivity.build_result(report, report_path=tmp_path / "run_report.json")
    markdown = sensitivity.render_markdown(result)
    # 分辨率唯一值只有一个，必须说明为什么表里只有一行。
    assert "只有 1 个唯一值" in markdown
    # below 方向：阈值高于观测最大值时全量不合格。
    assert "全部 2 条资产不合格" in markdown
