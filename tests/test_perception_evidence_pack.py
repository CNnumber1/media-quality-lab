"""钉住感知类证据包的选取逻辑。

证据包本身不产生结论，但它决定"人看什么"。选错了案例，后面的确认率就是
在错误的样本上算的，所以这里把三件事钉死：

1. 只挑带精确区间的 measurement——没有 `time_range` 的事件（例如黑屏
   `sub_threshold` 只有计数）不能进证据包，否则会生成"区间未知"的空案例；
2. 模糊案例按 `blur_score_min` 升序取前 N，分最低的最可疑，这是唯一能排序
   的依据，不能按资产顺序取；
3. `case_id` 必须唯一且可追溯到资产，否则回填的结论会串行。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts" / "build_perception_evidence_pack.py"
)


@pytest.fixture(scope="module")
def pack():
    spec = importlib.util.spec_from_file_location("build_perception_evidence_pack", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _interval_measurement(start, end, event_index=1, metric="detected_duration_seconds", value=1.0):
    return {
        "metric_name": metric,
        "scope": "interval",
        "value": value,
        "unit": "seconds",
        "time_range": {"start_seconds": start, "end_seconds": end},
        "details": {"event_index": event_index},
    }


def _asset(asset_id, checks, display_name=None):
    return {
        "asset_id": asset_id,
        "display_name": display_name or f"{asset_id}.mp4",
        "checks": checks,
    }


def _event_check(rule_id, measurements):
    return {"rule_id": rule_id, "measurements": measurements}


def _blur_check(min_score, mean_score):
    return {
        "rule_id": "video.blur",
        "measurements": [
            {"metric_name": "blur_score_mean", "value": mean_score, "unit": "score"},
            {"metric_name": "blur_score_min", "value": min_score, "unit": "score"},
        ],
    }


def test_interval_events_are_selected(pack):
    report = {
        "assets": [
            _asset("a001", [_event_check("video.freeze", [_interval_measurement(0.0, 8.0)])]),
        ]
    }
    cases = pack.select_cases(report, max_blur_cases=0)
    assert len(cases) == 1
    case = cases[0]
    assert case["category"] == "event_interval"
    assert case["asset_id"] == "a001"
    assert case["start_seconds"] == 0.0
    assert case["end_seconds"] == 8.0


def test_events_without_time_range_are_skipped(pack):
    """黑屏 sub_threshold 只有计数没有区间，混进来会生成无法切片的空案例。"""

    report = {
        "assets": [
            _asset(
                "a001",
                [
                    _event_check(
                        "video.black_screen",
                        [
                            {
                                "metric_name": "sub_threshold_event_count",
                                "scope": "asset",
                                "value": 3,
                                "details": {"sub_threshold_events": 3},
                            }
                        ],
                    )
                ],
            )
        ]
    }
    cases = pack.select_cases(report, max_blur_cases=0)
    assert cases == []


def test_non_event_rules_are_ignored(pack):
    report = {
        "assets": [
            _asset(
                "a001",
                [
                    _event_check("video.resolution", [_interval_measurement(0.0, 1.0)]),
                ],
            )
        ]
    }
    assert pack.select_cases(report, max_blur_cases=0) == []


def test_blur_cases_sorted_by_min_score(pack):
    report = {
        "assets": [
            _asset("a001", [_blur_check(5.0, 6.0)]),
            _asset("a002", [_blur_check(2.0, 3.0)]),
            _asset("a003", [_blur_check(3.5, 4.0)]),
        ]
    }
    cases = pack.select_cases(report, max_blur_cases=2)
    assert [case["asset_id"] for case in cases] == ["a002", "a003"]
    assert all(case["category"] == "low_blur_score" for case in cases)


def test_blur_limit_is_respected(pack):
    report = {
        "assets": [_asset(f"a{index:03d}", [_blur_check(float(index), float(index) + 1)]) for index in range(1, 6)]
    }
    assert len(pack.select_cases(report, max_blur_cases=3)) == 3
    assert len(pack.select_cases(report, max_blur_cases=0)) == 0


def test_blur_without_min_score_is_skipped(pack):
    """缺 `blur_score_min` 就没有排序依据，不能拿 mean 顶替。"""

    report = {
        "assets": [
            _asset(
                "a001",
                [
                    {
                        "rule_id": "video.blur",
                        "measurements": [
                            {"metric_name": "blur_score_mean", "value": 4.0, "unit": "score"}
                        ],
                    }
                ],
            )
        ]
    }
    assert pack.select_cases(report, max_blur_cases=5) == []


def test_case_ids_are_unique_and_traceable(pack):
    report = {
        "assets": [
            _asset(
                "a092",
                [
                    _event_check(
                        "audio.silence",
                        [
                            _interval_measurement(1.0, 2.0, event_index=1),
                            _interval_measurement(3.0, 4.0, event_index=2),
                        ],
                    )
                ],
            ),
            _asset("a015", [_blur_check(2.795, 3.1)]),
        ]
    }
    cases = pack.select_cases(report, max_blur_cases=1)
    ids = [case["case_id"] for case in cases]
    assert len(ids) == len(set(ids))
    # 事件案例在前（按时间顺序），模糊案例在后；每条都能追溯到资产 ID。
    assert ids[0] == "a092-silence-e1"
    assert ids[1] == "a092-silence-e2"
    assert ids[2].startswith("a015-")


def test_event_timestamps_stay_inside_range(pack):
    timestamps = pack._event_timestamps(2.0, 10.0)
    assert len(timestamps) == 2
    assert 2.0 <= timestamps[0] < timestamps[1] <= 10.0


def test_event_timestamps_handle_zero_length(pack):
    """零长度区间（点事件）不能产生倒序或负值。"""

    timestamps = pack._event_timestamps(5.0, 5.0)
    assert timestamps == [5.0, 5.0]


def test_blur_timestamps_without_duration(pack):
    assert pack._blur_timestamps(None) == []
    assert pack._blur_timestamps(0.0) == []
    samples = pack._blur_timestamps(10.0)
    assert samples == [1.0, 5.0, 9.0]


def test_parse_psnr_null_is_infinite(pack):
    stderr = "[Parsed_psnr_0 @ 0000] PSNR y:inf u:inf v:inf average:inf min:inf max:inf"
    assert pack._parse_psnr_average(stderr) == float("inf")


def test_parse_psnr_numeric(pack):
    stderr = "[Parsed_psnr_0 @ 0000] PSNR y:53.76 u:55.10 v:54.02 average:53.76 min:49.1 max:58.2"
    assert pack._parse_psnr_average(stderr) == pytest.approx(53.76)


def test_parse_psnr_missing_line(pack):
    assert pack._parse_psnr_average("") is None
    assert pack._parse_psnr_average("[out#0/null] video:0kB audio:0kB") is None


def test_verdict_values_are_fixed(pack):
    """CSV 的结论列只接受这三个值，改这里必须同步文档与打分脚本。"""

    assert pack.VERDICT_VALUES == ("CONFIRMED", "REJECTED", "UNCERTAIN")
