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

#: 长事件的宽松容差：帧级精度依赖 FFmpeg 构建版本，跨版本断言的只有量级和
#: 闭合性，不是最后一位小数（见 known_gaps 中关于工具链基线的记录）。
LOOSE_TOLERANCE = 0.1

CASES_UNDER_TEST = (
    "black_none",
    "black_1f_0p033",
    "black_14f_0p467",
    "black_15f_0p500",
    "black_24f_0p800",
    "black_eof_0p600",
    "freeze_none",
    "freeze_15f_0p500",
    "freeze_45f_1p500",
    "freeze_eof_0p600",
    "blur_sigma0",
    "blur_sigma1",
    "blur_sigma3",
    "blur_sigma6",
    "silence_none",
    "silence_internal_2s",
    "silence_leading_1p5s",
    "silence_trailing_1p5s",
    "silence_whole_3s",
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


def test_black_screen_at_eof_is_closed_at_media_end(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    """写到片尾的黑屏由媒体 EOF 闭合，累计时长必须等于"片尾减起点"。

    ``blackdetect`` 只在事件闭合时打印结束时间，所以这类区间检测器永远给不出
    end。语义上它并不是零长事件：异常一直持续到文件结束。G19 的修复让分析层
    用媒体时长闭合它，因此整段变黑的素材不会再报 0s 累计时长。
    """
    report = _video(fixtures["black_eof_0p600"], ffmpeg_pair[0])["black_screen"]
    events = _events(report)
    assert len(events) == 1
    assert events[0]["end_source"] == "media_eof"
    # 样本构造成 1.5s 彩 + 0.6s 黑到片尾，所以闭合点应贴着 2.1s 的媒体末尾。
    assert events[0]["end_seconds"] == pytest.approx(2.1, abs=LOOSE_TOLERANCE)
    assert events[0]["end_seconds"] == pytest.approx(
        events[0]["start_seconds"] + events[0]["duration_seconds"], abs=1e-6
    )
    assert report["total_duration_seconds"] == pytest.approx(
        0.6, abs=LOOSE_TOLERANCE
    )
    assert report["media_eof_event_count"] == 1
    assert report["unclosed_event_count"] == 0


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


def test_freeze_at_eof_is_closed_at_media_end(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    """片尾仍在冻结的区间同样以媒体 EOF 闭合，并且只闭合一次、不重复累计。"""
    report = _video(fixtures["freeze_eof_0p600"], ffmpeg_pair[0])["freeze"]
    events = _events(report)
    assert len(events) == 1
    assert events[0]["end_source"] == "media_eof"
    # 样本构造成 1.0s 运动 + 0.6s 冻结到片尾，所以闭合点应贴着 1.6s 的媒体末尾。
    assert events[0]["end_seconds"] == pytest.approx(1.6, abs=LOOSE_TOLERANCE)
    assert events[0]["end_seconds"] == pytest.approx(
        events[0]["start_seconds"] + events[0]["duration_seconds"], abs=1e-6
    )
    assert report["total_duration_seconds"] == pytest.approx(
        events[0]["duration_seconds"], abs=1e-9
    )
    assert report["media_eof_event_count"] == 1


def test_freeze_long_duration_is_a_single_closed_event(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    """1.5 秒（45 帧）冻结必须报成一段闭合事件，且只锁定量级而非帧级边界。

    这条与 ``freeze_15f_0p500`` 分开写，是因为它验证的是另一类事实：长冻结
    不会被检测器自己拆成多段。起止点的帧级精度依赖 FFmpeg 构建版本，写死
    会让 CI 在换构建时误报（见 P2 与工具链基线记录）。
    """
    report = _video(fixtures["freeze_45f_1p500"], ffmpeg_pair[0])["freeze"]
    durations = _closed_durations(report)
    assert len(durations) == 1, f"45 帧冻结期望 1 段闭合事件，实测 {durations}"
    assert durations[0] == pytest.approx(1.5, abs=LOOSE_TOLERANCE)
    assert report["event_count"] == 1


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


def test_blur_sigma1_is_measured_and_sits_between_neighbours(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    """弱模糊（sigma=1）必须真的测出分数，并落在清晰基线与更强模糊之间。

    断言的是"有效且有序"，不是具体数值：6.10 只在这套 320x240、testsrc2
    素材上成立，换分辨率或内容绝对值就会漂移——这也是 KoNViD 上的绝对值
    不能直接当业务阈值的原因。分数在下沿位置同时说明一件事：合成样本对
    弱模糊的敏感度有限，``blur`` 的分辨能力不能靠这一条外推到真实素材。
    """
    score = float(_video(fixtures["blur_sigma1"], ffmpeg_pair[0])["blur"]["score_mean"])
    reference = float(_video(fixtures["blur_sigma0"], ffmpeg_pair[0])["blur"]["score_mean"])
    stronger = float(_video(fixtures["blur_sigma3"], ffmpeg_pair[0])["blur"]["score_mean"])
    assert score > 0.0, "弱模糊样本没有测出有效分数"
    assert reference < score < stronger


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


def test_silence_absent_has_no_event_but_metrics_are_measured(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    """全程有声的素材不许报静音，同时音频侧必须真的测出了东西。

    第二条和第一条同等重要：一份"零静音事件"的报告如果是靠测量失败换来的，
    它和"真的没有静音"在报告里长得一模一样，但结论完全不可信。
    """
    audio = analyze_audio(fixtures["silence_none"], ffmpeg_pair[0], duration_seconds=3.0)
    silence = audio["silence"]
    assert silence["event_count"] == 0
    assert [event for event in silence["events"] if isinstance(event, dict)] == []
    assert silence["total_duration_seconds"] == pytest.approx(0.0, abs=1e-9)
    assert audio["loudness"]["integrated_lufs"] == pytest.approx(-23.7, abs=1.0)
    assert audio["loudness"]["true_peak_dbfs"] is not None
    assert audio["samples"]["clipping_ratio"] == pytest.approx(0.0, abs=1e-9)


def test_silence_whole_file_is_one_interval_covering_the_file(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    """整段无声必须报成一段覆盖全片的区间，且累计时长就是片长。

    只要累计时长掉到 0，任何靠 ``max_total_seconds`` 拦静音的规则都会放过
    一份全片无声的素材——这正是 EOF 未闭合事件在视频侧暴露的同一类语义。
    """
    audio = analyze_audio(fixtures["silence_whole_3s"], ffmpeg_pair[0], duration_seconds=3.0)
    silence = audio["silence"]
    events = [event for event in silence["events"] if isinstance(event, dict)]
    assert silence["event_count"] == 1
    assert len(events) == 1
    event = events[0]
    assert event["start_seconds"] == pytest.approx(0.0, abs=LOOSE_TOLERANCE / 2)
    assert event["end_seconds"] == pytest.approx(3.0, abs=LOOSE_TOLERANCE)
    assert event["duration_seconds"] == pytest.approx(3.0, abs=LOOSE_TOLERANCE)
    assert silence["total_duration_seconds"] == pytest.approx(3.0, abs=LOOSE_TOLERANCE)


def test_silence_whole_file_position_is_leading_only_known_gap(
    fixtures: dict[str, Path], ffmpeg_pair: tuple[Path, Path]
) -> None:
    """已知缺口 G18 的回归锁：全片静音当前只被标成 ``leading``。

    这不是期望行为，是当前行为，写在这里是为了不让它静默漂移。覆盖 0 到片尾
    的区间在语义上同时贴着片头和片尾，只标 ``leading`` 会让"只看 ``trailing``
    的规则"漏掉整段无声的素材，属于可能产出错误 PASS 的测量语义缺陷。

    修法要动 ``position`` 的枚举与判定口径（是否新增 whole、是否在 leading 和
    trailing 两侧双算），那是需要裁决的设计变更，工程侧不擅自改；本条断言一旦
    变红，说明位置语义已经动了，应同步改写 ``test_silence_whole_file_is_one_
    interval_covering_the_file`` 并更新 G18 的登记状态。
    """
    audio = analyze_audio(fixtures["silence_whole_3s"], ffmpeg_pair[0], duration_seconds=3.0)
    events = [event for event in audio["silence"]["events"] if isinstance(event, dict)]
    assert len(events) == 1
    assert events[0]["position"] == "leading", (
        "全片静音的位置分类变了：请确认是否已修复 G18，并同步更新覆盖整段的断言"
    )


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
