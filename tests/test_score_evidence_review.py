"""钉住人工复核统计的口径。

这份统计会被拿来说"感知类测量有人复核过、确认率多少"，所以它必须诚实：
- `UNCERTAIN` 与空白不能进分母，否则"没看清"会被算成"判错"；
- 没有已定论样本时必须明说"无法计算"，不能输出 0% 或 100%；
- 小样本必须给区间，且区间不能越出 [0, 1]。

Wilson 区间的数值用已知结果校验：n=10、成功 10 次时下界约 0.722，
这是教科书里常用的对照点。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "score_evidence_review.py"


@pytest.fixture(scope="module")
def score():
    spec = importlib.util.spec_from_file_location("score_evidence_review", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _row(rule_id, verdict=""):
    return {"case_id": f"{rule_id}-{verdict}", "rule_id": rule_id, "human_verdict": verdict}


def test_wilson_interval_rejects_empty_sample(score):
    assert score.wilson_interval(0, 0) is None
    assert score.wilson_interval(5, 0) is None


def test_wilson_interval_known_value(score):
    lower, upper = score.wilson_interval(10, 10)
    assert lower == pytest.approx(0.722, abs=0.002)
    assert upper == pytest.approx(1.0, abs=1e-9)


def test_wilson_interval_stays_in_unit_range(score):
    for successes, total in [(0, 5), (1, 20), (19, 20), (0, 1), (1, 1)]:
        lower, upper = score.wilson_interval(successes, total)
        assert 0.0 <= lower <= upper <= 1.0


def test_uncertain_and_blank_excluded_from_denominator(score):
    rows = [
        _row("video.blur", "CONFIRMED"),
        _row("video.blur", "REJECTED"),
        _row("video.blur", "UNCERTAIN"),
        _row("video.blur", ""),
    ]
    summary = score.summarize(rows)
    rule = summary["rules"][0]
    assert rule["decided"] == 2
    assert rule["confirmed"] == 1
    assert rule["rejected"] == 1
    assert rule["uncertain"] == 1
    assert rule["unreviewed"] == 1
    assert rule["precision"] == pytest.approx(0.5)


def test_all_unreviewed_reports_no_precision(score):
    rows = [_row("audio.silence", ""), _row("audio.silence", "")]
    summary = score.summarize(rows)
    assert summary["decided_total"] == 0
    assert summary["overall_precision"] is None
    assert summary["overall_precision_ci95"] is None
    assert summary["unreviewed_total"] == 2


def test_verdict_is_case_and_space_insensitive(score):
    rows = [_row("video.freeze", "  confirmed "), _row("video.freeze", "Rejected")]
    summary = score.summarize(rows)
    rule = summary["rules"][0]
    assert rule["confirmed"] == 1
    assert rule["rejected"] == 1


def test_invalid_verdict_recorded_not_counted(score):
    rows = [_row("video.blur", "MAYBE"), _row("video.blur", "CONFIRMED")]
    summary = score.summarize(rows)
    rule = summary["rules"][0]
    assert rule["confirmed"] == 1
    assert rule["decided"] == 1
    assert summary["invalid_verdicts"][0]["human_verdict"] == "MAYBE"
    # 非法值既不进已定论也不进未复核，只在 invalid 列表里单独暴露。
    assert rule["unreviewed"] == 0
    assert rule["total"] == 2


def test_rows_without_rule_id_ignored(score):
    rows = [{"case_id": "x", "rule_id": "", "human_verdict": "CONFIRMED"}]
    summary = score.summarize(rows)
    assert summary["cases_total"] == 0
    assert summary["rules"] == []


def test_overall_aggregates_across_rules(score):
    rows = [
        _row("video.blur", "CONFIRMED"),
        _row("video.freeze", "CONFIRMED"),
        _row("audio.silence", "REJECTED"),
    ]
    summary = score.summarize(rows)
    assert summary["decided_total"] == 3
    assert summary["confirmed_total"] == 2
    assert summary["rejected_total"] == 1
    assert summary["overall_precision"] == pytest.approx(2 / 3)


def test_markdown_states_no_conclusion_when_unfilled(score, tmp_path):
    rows = [_row("video.blur", "")]
    summary = score.summarize(rows)
    markdown = score.render_markdown(summary, tmp_path / "cases.csv")
    assert "无法计算确认率" in markdown
    assert "0.00%" not in markdown


def test_markdown_reports_interval(score, tmp_path):
    rows = [_row("video.blur", "CONFIRMED")] * 3 + [_row("video.blur", "REJECTED")]
    summary = score.summarize(rows)
    markdown = score.render_markdown(summary, tmp_path / "cases.csv")
    assert "75.00%" in markdown
    assert "95% 区间" in markdown
