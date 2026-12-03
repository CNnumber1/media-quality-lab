"""真机验证事件/音频边界样本：构造值 vs 生产链实测值。

``tests/fixtures/manifests/event_boundary_cases.json`` 记录的是"这份样本应该
测出什么"，本模块负责"实际测出了什么"。两者分开存放，是为了让不一致直接变成
失败断言，而不是变成一句写在文档里的结论。

这里只挑真正有标定价值的子集：黑屏的四条时长边界与 EOF 未闭合、冻结的时长与
EOF 未闭合、模糊的单调性、静音的三种位置、削波在有损链路上的表现、以及没有
音轨。每个样本都是 FFmpeg 现场合成（约 0.7 MB、不到 0.3 秒），不依赖任何
预置素材；没有可用工具链时整模块 skip，与 ``tests/integration`` 的其他模块
一致。
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from media_quality_lab.analysis.audio_analyzer import AudioAnalysisError, analyze_audio
from media_quality_lab.analysis.video_analyzer import analyze_video

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
GENERATOR_PATH = REPO_ROOT / "scripts" / "calibration" / "generate_event_fixtures.py"

#: 构造用的帧率，与生成器一致；14 / 15 / 24 帧分别等于 0.4667 / 0.5 / 0.8 秒。
FPS = 30
FRAME = 1 / FPS

#: 测量侧只允许半个帧的误差：多出来的部分意味着检测器改了口径，不是噪声。
TOLERANCE = FRAME / 2

CASES_UNDER_TEST = (
    "black_none",
    "black_1f_0p033",
    "black_14f_0p467",
    "black_15f_0p500",
    "black_24f_0p800",
    "black_eof_0p600",
    "freeze_none",
    "freeze_15f_0p500",
    "freeze_eof_0p600",
    "blur_sigma0",
    "blur_sigma3",
    "blur_sigma6",
    "silence_internal_2s",
    "silence_leading_1p5s",
    "silence_trailing_1p5s",
    "clip_reference",
    "clip_saturated",
    "clip_hard_clipped",
    "audio_absent",
)

#: 标定时用的检测参数：黑屏的 ``d`` 在这套工具链上不生效，冻结的 ``d`` 要低于
#: 最短样本（0.5s）才不会被自己过滤掉，所以两边都取一个"不拦样本"的值。
_CALIBRATION_KWARGS = {"freeze_min_duration": 0.4, "black_min_duration": 0.1}


@pytest.fixture(scope="module")
def generator() -> ModuleType:
    """按文件路径加载标定脚本，避免把 ``scripts`` 变成可导入包。"""
    spec = importlib.util.spec_from_file_location("_event_fixture_generator", GENERATOR_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def fixtures(
    generator: ModuleType,
    ffmpeg_pair: tuple[Path, Path],
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, Path]:
    """生成被测子集，返回 ``case_id -> 文件路径``。"""
    directory = tmp_path_factory.mktemp("event_fixtures")
    by_id = {case.case_id: case for case in generator.build_cases()}
    missing = [case_id for case_id in CASES_UNDER_TEST if case_id not in by_id]
    assert not missing, f"生成器缺少这些样本：{missing}"

    generated: dict[str, Path] = {}
    for case_id in CASES_UNDER_TEST:
        case = by_id[case_id]
        target = directory / case.filename
        command = [
            str(ffmpeg_pair[0]), "-hide_banner", "-loglevel", "error", "-y",
            *case.args, str(target),
        ]
        completed = subprocess.run(command, capture_output=True, text=True, timeout=180)
        assert completed.returncode == 0, (
            f"FFmpeg 无法生成 {case.filename}：{completed.stderr.strip()[-800:]}"
        )
        generated[case_id] = target
    return generated


def _video(path: Path, ffmpeg: Path) -> dict:
    return analyze_video(path, ffmpeg, **_CALIBRATION_KWARGS)


def _events(report: dict) -> list[dict]:
    return [event for event in report.get("events") or [] if isinstance(event, dict)]


def _closed_durations(report: dict) -> list[float]:
    return [
        float(event["duration_seconds"])
        for event in _events(report)
        if event.get("end_seconds") is not None and event.get("duration_seconds") is not None
    ]


@pytest.mark.parametrize(
    ("case_id", "expected_seconds"),
    [
        ("black_1f_0p033", 1 * FRAME),
        ("black_14f_0p467", 14 * FRAME),
        ("black_15f_0p500", 15 * FRAME),
        ("black_24f_0p800", 24 * FRAME),
    ],
)
def test_black_screen_duration_matches_construction(
    fixtures: dict[str, Path],
    ffmpeg_pair: tuple[Path, Path],
    case_id: str,
    expected_seconds: float,
) -> None:
    """黑段长度按帧精确构造，检测出的单段时长必须与构造值对齐。

    这条断言同时锁住一个已知事实：``blackdetect`` 的 ``d`` 参数在这套工具链上
    不过滤短黑段，所以 0.033s 这种"业务上不该算"的黑屏也会被原样报出来。
    """
    report = _video(fixtures[case_id], ffmpeg_pair[0])["black_screen"]
    durations = _closed_durations(report)
    assert len(durations) == 1, f"{case_id} 期望 1 段闭合黑屏，实测 {durations}"
    assert durations[0] == pytest.approx(expected_seconds, abs=TOLERANCE)


def test_black_screen_absent_has_no_event(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    report = _video(fixtures["black_none"], ffmpeg_pair[0])["black_screen"]
    assert _events(report) == []


def test_black_screen_at_eof_is_unclosed_and_uncounted(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    """写到片尾的黑屏没有结束时间，不能进累计时长，只能计成未闭合事件。

    这一条决定了"累计时长"类阈值的语义：如果被测素材整段变黑，累计时长会
    是 0，任何靠 ``max_total_seconds`` 拦黑屏的规则都会放过它。
    """
    report = _video(fixtures["black_eof_0p600"], ffmpeg_pair[0])["black_screen"]
    events = _events(report)
    assert len(events) == 1
    assert events[0].get("end_seconds") is None
    assert report["total_duration_seconds"] == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize(
    ("case_id", "expected_seconds"),
    [("freeze_15f_0p500", 15 * FRAME)],
)
def test_freeze_duration_matches_construction(
    fixtures: dict[str, Path],
    ffmpeg_pair: tuple[Path, Path],
    case_id: str,
    expected_seconds: float,
) -> None:
    """无损视频轨上的冻结时长必须与构造值对齐。

    这个样本只有在视频轨无损时才成立：同一段冻结用 ``ultrafast`` 有损编码会被
    ``freezedetect`` 切成两段并把起点推迟上百毫秒，那时测到的是编码噪声而不是
    冻结本身。
    """
    report = _video(fixtures[case_id], ffmpeg_pair[0])["freeze"]
    durations = _closed_durations(report)
    assert len(durations) == 1, f"{case_id} 期望 1 段闭合冻结，实测 {durations}"
    assert durations[0] == pytest.approx(expected_seconds, abs=TOLERANCE)


def test_freeze_absent_has_no_event(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    report = _video(fixtures["freeze_none"], ffmpeg_pair[0])["freeze"]
    assert _events(report) == []


def test_freeze_at_eof_is_unclosed(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    report = _video(fixtures["freeze_eof_0p600"], ffmpeg_pair[0])["freeze"]
    events = _events(report)
    assert len(events) == 1
    assert events[0].get("end_seconds") is None


def test_blur_score_increases_with_sigma(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    """``gblur`` 越强，``blurdetect`` 的分数越大——这是"方向"层面的证据。

    它只证明指标方向可信，不证明任何具体数值能当业务阈值：同一条素材换个
    分辨率或内容，绝对值就会漂移。
    """
    scores = [
        float(_video(fixtures[case_id], ffmpeg_pair[0])["blur"]["score_mean"])
        for case_id in ("blur_sigma0", "blur_sigma3", "blur_sigma6")
    ]
    assert scores[0] < scores[1] < scores[2]


@pytest.mark.parametrize(
    ("case_id", "position"),
    [
        ("silence_internal_2s", "internal"),
        ("silence_leading_1p5s", "leading"),
        ("silence_trailing_1p5s", "trailing"),
    ],
)
def test_silence_position_is_classified(
    fixtures: dict[str, Path],
    ffmpeg_pair: tuple[Path, Path],
    case_id: str,
    position: str,
) -> None:
    audio = analyze_audio(fixtures[case_id], ffmpeg_pair[0], duration_seconds=3.0)
    events = [event for event in audio["silence"]["events"] if isinstance(event, dict)]
    assert len(events) == 1
    assert events[0]["position"] == position


def test_clipping_ratio_is_blind_on_lossy_media(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    """有损链路下 ``clipping_ratio`` 抓不到削波，能抓到的是峰值过载。

    实测：真正被 s16 夹平过的 3s 素材装进 AAC 后，``clipping_ratio`` 仍是
    7e-06，与"过载但没有削平"的样本一模一样；而 ``true_peak`` 一个是 +0.7
    dBTP、一个是 +3.6 dBTP，参考样本是 -5.7 dBTP，区分度清晰。

    这个断言把缺陷固定成可回归的事实：将来若有人把 ``clipping_ratio`` 写进
    业务阈值，会先在这里被拦住。
    """
    reference = analyze_audio(fixtures["clip_reference"], ffmpeg_pair[0], duration_seconds=3.0)
    saturated = analyze_audio(fixtures["clip_saturated"], ffmpeg_pair[0], duration_seconds=3.0)
    hard_clipped = analyze_audio(fixtures["clip_hard_clipped"], ffmpeg_pair[0], duration_seconds=3.0)

    assert reference["samples"]["clipping_ratio"] == pytest.approx(0.0, abs=1e-9)
    assert reference["loudness"]["true_peak_dbfs"] < 0
    for sample in (saturated, hard_clipped):
        assert sample["samples"]["clipping_ratio"] < 1e-4, (
            "有损素材的 clipping_ratio 应当仍然是噪声量级；"
            "如果这条失败，说明测量口径变了，需要重新标定"
        )
        assert sample["loudness"]["true_peak_dbfs"] > 0


def test_absent_audio_track_raises_instead_of_returning_empty_metrics(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    """没有音轨时分析器抛 ``AudioAnalysisError``，而不是返回一套空指标。

    这是一个需要被记住的契约：调用链必须先探测音轨再调 ``analyze_audio``，
    否则一段纯视频素材会让整条分析抛异常。KoNViD 那 200 条里有 9 条无音轨、
    产出 67 条 ``not_applicable``，说明上游确实做了跳过——这条测试把这个前提
    钉住，避免以后有人在没有音轨探测的地方直接调用。
    """
    with pytest.raises(AudioAnalysisError):
        analyze_audio(fixtures["audio_absent"], ffmpeg_pair[0], duration_seconds=3.0)
