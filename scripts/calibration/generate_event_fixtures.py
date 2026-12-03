"""生成"最小异常样本集"，把事件阈值从分布事实推进到边界事实。

KoNViD-1k 那 200 条自然素材给出的是"自然分布"，它能说明阈值不能设得比
自然转场更严（黑屏段最长 0.7674s），但给不出三个关键答案：

* 阈值正好落在边界上时，检测器报什么？黑段 0.4667s / 0.5s / 0.8s 分别落在
  候选上限的哪一侧？
* 冻结、静音、削波在 KoNViD 里几乎没有正向样本（冻结只有 1 个未闭合事件、
  削波全 0），没有正向样本就无法标定"超过上限"这件事；
* 到片尾仍未结束的事件（黑屏写满尾巴、冻结直到 EOF）会不会被算进累计时长？

因此本脚本用 FFmpeg 现场合成最小样本集：每个样本只含一种异常，时长、位置、
异常段长度都由构造式确定，等于自带 ground truth。产物分两半：

1. **视频**默认写到 ``data/input/calibration_event_fixtures/``，该目录在
   ``.gitignore`` 里（``data/input/``），不入库：样本含画面、可随时重生成，
   入库只会让仓库变大而不增加证据。
2. **manifest** 写到 ``tests/fixtures/manifests/event_boundary_cases.json``，
   入库。它记录每个样本的构造式与由构造式推出的物理事实（ground truth）；
   ``--measure`` 再跑一遍生产链的分析器，把真机实测值回填到 ``observation``。
   构造事实和实测值分两栏存放，是这份文件的重点：两者不一致就是缺陷。

本机实测记录（脚本不假设，只在 manifest 里复述）：

* ``blackdetect`` 的 ``d`` 参数在这套工具链上**不生效**——1 帧（0.0333s）的
  黑段在 ``d=5.0`` 下依旧上报 ``black_start``/``black_end``。这与
  ``profiles/default.yaml`` 里 ``video.black_screen`` 声明的
  ``min_candidate_duration_seconds: 2.0`` 形成冲突：那个参数并没有起过滤器
  的作用，黑屏的多长算超标只能由 ``max_single_interval_seconds`` 在 checks
  层决定。
* ``freezedetect`` 的 ``d`` **生效，且边界是闭区间**：0.5s 冻结在 ``d=0.5``
  上报、``d=0.51`` 不报；1.5s 冻结在 ``d=1.5`` 上报、``d=1.51`` 不报。所以
  ``d`` 可以当作"最短候选冻结时长"的可信过滤器。
* 一段连续冻结**会不会被切成多段，取决于素材的编码噪声，不是取决于 ``d``**：
  同一条 1.5s 冻结用 ``-preset ultrafast`` 有损编码时，``d=0.1`` 被切成
  0.233s + 1.2s 两段、起点推迟到 1.067s；换成无损后起点精确回到 1.000s、
  单段完整 1.5s。因此本脚本的样本一律无损编码，见 ``_LOSSLESS_ARGS``。
* ``blurdetect`` 的 ``lavfi.blur`` 越大越糊（清晰 4.58，``gblur`` sigma=1 为
  6.10、sigma=3 为 10.84、sigma=6 为 17.91）。指标方向与 Profile 里
  ``min_score_mean`` / ``min_score_min`` 这两个"低于即违规"的字段名相反。
* 削波用 ``1.5*sin`` 饱和构造时，``sample_peak`` 能升到 +3.56 dBFS、
  ``true_peak`` 到 +3.6 dBTP，但 ``clipping_ratio`` 只有 7e-06——AAC 编码后
  采样点不再落在同一满幅值上，"满幅样本占比"这个口径对 lossy 素材几乎恒为 0。

用法::

    .venv\\Scripts\\python.exe scripts\\calibration\\generate_event_fixtures.py
    .venv\\Scripts\\python.exe scripts\\calibration\\generate_event_fixtures.py --measure
    .venv\\Scripts\\python.exe scripts\\calibration\\generate_event_fixtures.py --only black_screen
    .venv\\Scripts\\python.exe scripts\\calibration\\generate_event_fixtures.py --clean
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from media_quality_lab.analysis.audio_analyzer import analyze_audio
from media_quality_lab.analysis.video_analyzer import analyze_video
from media_quality_lab.core.toolchain import load_toolchain

DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "data" / "input" / "calibration_event_fixtures"
MANIFEST_PATH = PROJECT_ROOT / "tests" / "fixtures" / "manifests" / "event_boundary_cases.json"

MANIFEST_VERSION = "1"

#: 30 帧/秒是有意的：候选边界 0.4667s / 0.5s / 0.8s 分别正好是 14 / 15 / 24
#: 帧，于是"边界值"可以被整数帧精确构造，不会因为帧率粗糙把 0.4667 变成
#: 0.5。10 帧/秒（既有集成测试用的帧率）做不到这一点。
FPS = 30
WIDTH = 320
HEIGHT = 240
SIZE = f"{WIDTH}x{HEIGHT}"
SOURCE = f"testsrc2=size={SIZE}:rate={FPS}"
BLACK = f"color=black:size={SIZE}:rate={FPS}"
SAMPLE_RATE = 48000
AUDIO_SECONDS = 3.0

#: 视频类样本统一 3.0s：1.5s 彩 + 异常段 + 1.5s 彩。异常段放中间，是为了让
#: 黑段和冻结段都能被"看到结束"——FFmpeg 的黑屏/冻结检测只在事件结束时才会
#: 打印结束时间，贴着片尾的事件会变成未闭合事件（这一点单独用 eof 样本覆盖）。
HALF_FRAMES = 45

#: 视频轨一律无损编码（``-crf 0``）。理由来自本机实测：同一段 1.5s 冻结在用
#: ``ultrafast`` 有损编码后，``freezedetect`` 会把起点推迟 0.07~0.3s 并把它切成
#: 2~3 段废段；换成无损后起点精确回到 1.000s。样本只应该包含"被标定的那个异常"，
#: 不应该把编码噪声也带进来当第二个变量。
_LOSSLESS_ARGS = ("-crf", "0", "-preset", "ultrafast")


@dataclass(frozen=True)
class Case:
    """一个样本：怎么生成、生成出来应该是什么。"""

    case_id: str
    kind: str
    filename: str
    args: tuple[str, ...]
    construction: dict[str, Any]
    ground_truth: dict[str, Any]


def _video_args(filter_complex: str, duration: float = 3.0) -> tuple[str, ...]:
    """把滤镜图包成一条 libx264 编码命令（221 之前的三路输入见各构造）。"""
    return (
        "-t", f"{duration:g}",
        "-c:v", "libx264",
        *_LOSSLESS_ARGS,
        "-pix_fmt", "yuv420p",
        "-filter_complex", filter_complex,
        "-map", "[v]",
    )


def _plain_moving_args(duration: float = 3.0) -> tuple[str, ...]:
    """一段没有任何异常的运动画面（阴性对照）。"""
    return (
        "-f", "lavfi", "-i", SOURCE,
        "-t", f"{duration:g}",
        "-c:v", "libx264",
        *_LOSSLESS_ARGS,
        "-pix_fmt", "yuv420p",
    )


def _black_case(case_id: str, filename: str, black_frames: int, *, eof: bool = False) -> Case:
    """1.5s 彩 + N 帧纯黑 + 1.5s 彩；``eof=True`` 时黑段直接写到片尾。"""
    tail = (
        f"[2:v]trim=start_frame=90:end_frame={90 + HALF_FRAMES},setpts=PTS-STARTPTS[c];"
        if not eof
        else ""
    )
    graph = (
        f"[0:v]trim=start_frame=0:end_frame={HALF_FRAMES},setpts=PTS-STARTPTS[a];"
        f"[1:v]trim=start_frame=0:end_frame={black_frames},setpts=PTS-STARTPTS[b];"
        f"{tail}"
        f"[a][b]{'[c]' if not eof else ''}concat=n={3 if not eof else 2}:v=1:a=0[v]"
    )
    total_frames = HALF_FRAMES + black_frames + (0 if eof else HALF_FRAMES)
    return Case(
        case_id=case_id,
        kind="black_screen",
        filename=filename,
        args=(
            "-f", "lavfi", "-i", SOURCE,
            "-f", "lavfi", "-i", BLACK,
            "-f", "lavfi", "-i", SOURCE,
            *_video_args(graph, total_frames / FPS),
        ),
        construction={
            "method": "concat(testsrc2, color=black, testsrc2) with frame-exact trims",
            "fps": FPS,
            "size": SIZE,
            "black_frames": black_frames,
            "black_start_seconds": round(HALF_FRAMES / FPS, 6),
            "black_end_seconds": (
                None if eof else round((HALF_FRAMES + black_frames) / FPS, 6)
            ),
            "tail_after_event_seconds": 0.0 if eof else round(HALF_FRAMES / FPS, 6),
        },
        ground_truth={
            "black_event_count": 1,
            "black_closed": not eof,
            "black_duration_seconds": round(black_frames / FPS, 6),
            "expected_unclosed_events": 1 if eof else 0,
        },
    )


def _freeze_case(case_id: str, filename: str, freeze_frames: int, *, eof: bool = False) -> Case:
    """1.0s 运动 + N 帧同一帧重复（冻结）+ 剩下一半运动；``eof=True`` 冻结到片尾。

    ``freeze_frames == 0`` 是阴性对照：整段都在运动，用来确认检测器不会在
    正常素材上凭空报冻结（``loop=0`` 没有意义，所以单独处理）。
    """
    if freeze_frames == 0:
        return Case(
            case_id=case_id,
            kind="freeze",
            filename=filename,
            args=_plain_moving_args(),
            construction={
                "method": "unmodified moving testsrc2",
                "fps": FPS,
                "size": SIZE,
                "freeze_frames": 0,
            },
            ground_truth={"freeze_event_count": 0, "expected_unclosed_events": 0},
        )

    first = 30
    tail = (
        f"[c]trim=start_frame={first + freeze_frames}:end_frame={60 + freeze_frames},"
        f"setpts=PTS-STARTPTS[vc];"
        if not eof
        else ""
    )
    graph = (
        # 到片尾就不需要第三段素材，split 只开两路，否则会留下未连接的输出。
        "[0:v]split=2[a][b];" if eof else "[0:v]split=3[a][b][c];"
    ) + (
        f"[a]trim=start_frame=0:end_frame={first},setpts=PTS-STARTPTS[va];"
        f"[b]trim=start_frame={first}:end_frame={first + 1},setpts=PTS-STARTPTS,"
        f"loop=loop={freeze_frames - 1}:size=1:start=0,setpts=N/{FPS}/TB[vb];"
        f"{tail}"
        f"[va][vb]{'[vc]' if not eof else ''}concat=n={3 if not eof else 2}:v=1:a=0[v]"
    )
    tail_frames = 0 if eof else 30
    total_frames = first + freeze_frames + tail_frames
    return Case(
        case_id=case_id,
        kind="freeze",
        filename=filename,
        args=(
            "-f", "lavfi", "-i", SOURCE,
            *_video_args(graph, total_frames / FPS),
        ),
        construction={
            "method": "loop one testsrc2 frame N times, then concat with moving footage",
            "fps": FPS,
            "size": SIZE,
            "freeze_frames": freeze_frames,
            "freeze_start_seconds": round(first / FPS, 6),
            "freeze_end_seconds": (
                None if eof else round((first + freeze_frames) / FPS, 6)
            ),
            "tail_after_event_seconds": 0.0 if eof else round(tail_frames / FPS, 6),
        },
        ground_truth={
            "freeze_event_count": 1,
            "freeze_closed": not eof,
            "freeze_duration_seconds": round(freeze_frames / FPS, 6),
            "expected_unclosed_events": 1 if eof else 0,
            # freezedetect 需要连续两帧相同才确认冻结开始，因此上报的开始时间
            # 会晚一帧。这是测量口径，不是构造错误。
            "freeze_detection_lag_frames": 1,
        },
    )


def _blur_case(case_id: str, filename: str, sigma: float) -> Case:
    """同一段运动画面加不同强度的高斯模糊，用来确认 blur 指标的方向与量级。"""
    graph = f"gblur=sigma={sigma:g}[v]"
    return Case(
        case_id=case_id,
        kind="blur",
        filename=filename,
        args=(
            "-f", "lavfi", "-i", SOURCE,
            *_video_args(graph, 3.0),
        ),
        construction={
            "method": "gblur applied to moving testsrc2, then encoded",
            "fps": FPS,
            "size": SIZE,
            "gblur_sigma": sigma,
        },
        ground_truth={
            "monotonic_order": "blur_score increases with sigma",
            "gblur_sigma": sigma,
        },
    )


def _audio_case(
    case_id: str,
    filename: str,
    expr: str | None,
    construction: dict[str, Any],
    ground_truth: dict[str, Any],
    *,
    silent_video_source: str = SOURCE,
    audio_filter: str | None = None,
) -> Case:
    """3s 运动画面 + 3s 合成音轨；``expr=None`` 表示不放音轨。

    ``audio_filter`` 用来区分"过载"和"真削顶"：``aevalsrc`` 的 1.5 倍幅值
    交给 AAC 编码器时并不会被限幅，解码回来仍是 +3.5 dBFS 的过载波形；只有
    先经 ``s16`` 饱和再编码，采样点才会真的被削平。
    """
    args = ["-f", "lavfi", "-i", silent_video_source, "-t", f"{AUDIO_SECONDS:g}"]
    if expr is not None:
        args += [
            "-f", "lavfi",
            "-i", f"aevalsrc={expr}:s={SAMPLE_RATE}:d={AUDIO_SECONDS:g}",
            "-c:a", "aac", "-b:a", "192k",
        ]
        if audio_filter is not None:
            args += ["-af", audio_filter]
    args += ["-c:v", "libx264", *_LOSSLESS_ARGS, "-pix_fmt", "yuv420p"]
    if expr is not None:
        args += ["-shortest"]
    return Case(
        case_id=case_id,
        kind="audio",
        filename=filename,
        args=tuple(args),
        construction={"fps": FPS, "size": SIZE, "duration_seconds": AUDIO_SECONDS, **construction},
        ground_truth=ground_truth,
    )


def build_cases() -> list[Case]:
    """按"一条规则一组边界"的顺序列出全部样本。"""
    tone = "0.1*sin(2*PI*440*t)"
    cases: list[Case] = []

    # ---------- 黑屏：候选上限 0.5s / 0.8s 的两侧，加 1 帧噪声与片尾未闭合 ----------
    cases.append(_black_case("black_none", "black_none.mp4", 0))
    cases.append(_black_case("black_1f_0p033", "black_1f_0p033.mp4", 1))
    cases.append(_black_case("black_14f_0p467", "black_14f_0p467.mp4", 14))
    cases.append(_black_case("black_15f_0p500", "black_15f_0p500.mp4", 15))
    cases.append(_black_case("black_24f_0p800", "black_24f_0p800.mp4", 24))
    cases.append(_black_case("black_eof_0p600", "black_eof_0p600.mp4", 18, eof=True))

    # ---------- 冻结：同一组边界（KoNViD 里冻结没有可用正向样本）----------
    cases.append(_freeze_case("freeze_none", "freeze_none.mp4", 0))
    cases.append(_freeze_case("freeze_15f_0p500", "freeze_15f_0p500.mp4", 15))
    cases.append(_freeze_case("freeze_45f_1p500", "freeze_45f_1p500.mp4", 45))
    cases.append(_freeze_case("freeze_eof_0p600", "freeze_eof_0p600.mp4", 18, eof=True))

    # ---------- 模糊：确认指标方向与三档量级 ----------
    cases.append(_blur_case("blur_sigma0", "blur_sigma0.mp4", 0.0))
    cases.append(_blur_case("blur_sigma1", "blur_sigma1.mp4", 1.0))
    cases.append(_blur_case("blur_sigma3", "blur_sigma3.mp4", 3.0))
    cases.append(_blur_case("blur_sigma6", "blur_sigma6.mp4", 6.0))

    # ---------- 静音：位置四态 + 全片 + 无音轨 ----------
    cases.append(
        _audio_case(
            "silence_none", "silence_none.mp4", tone,
            {"audio": "continuous 440Hz tone at -20 dBFS", "silence_position": None},
            {"silence_event_count": 0},
        )
    )
    cases.append(
        _audio_case(
            "silence_internal_2s", "silence_internal_2s.mp4",
            r"0.1*sin(2*PI*440*t)*(1-between(t\,0.5\,2.5))",
            {"audio": "440Hz tone, digitally muted between 0.5s and 2.5s",
             "silence_position": "internal", "silence_seconds": 2.0},
            {"silence_event_count": 1, "silence_leading": 0, "silence_internal": 1,
             "silence_trailing": 0},
        )
    )
    cases.append(
        _audio_case(
            "silence_leading_1p5s", "silence_leading_1p5s.mp4",
            r"0.1*sin(2*PI*440*t)*gte(t\,1.5)",
            {"audio": "440Hz tone gated off for the first 1.5s",
             "silence_position": "leading", "silence_seconds": 1.5},
            {"silence_event_count": 1, "silence_leading": 1, "silence_internal": 0,
             "silence_trailing": 0},
        )
    )
    cases.append(
        _audio_case(
            "silence_trailing_1p5s", "silence_trailing_1p5s.mp4",
            r"0.1*sin(2*PI*440*t)*lt(t\,1.5)",
            {"audio": "440Hz tone gated off after 1.5s",
             "silence_position": "trailing", "silence_seconds": 1.5},
            {"silence_event_count": 1, "silence_leading": 0, "silence_internal": 0,
             "silence_trailing": 1},
        )
    )
    cases.append(
        _audio_case(
            "silence_whole_3s", "silence_whole_3s.mp4", "0",
            {"audio": "digital silence for the whole file",
             "silence_position": "whole", "silence_seconds": 3.0},
            {"silence_event_count": 1, "silence_leading": 1, "silence_internal": 0,
             "silence_trailing": 1, "note": "整段无声是否违规属于业务口径"},
        )
    )
    cases.append(
        _audio_case(
            "audio_absent", "audio_absent.mp4", None,
            {"audio": "no audio stream at all", "silence_position": None},
            {"audio_rules": "not_applicable", "distinct_from_silence_whole": True},
        )
    )

    # ---------- 削波：满幅饱和 vs 同频参考 ----------
    cases.append(
        _audio_case(
            "clip_reference", "clip_reference.mp4", "0.5*sin(2*PI*997*t)",
            {"audio": "997Hz sine at 0.5 full scale", "clipping": "none"},
            {"sample_peak_dbfs": "< 0", "clipping_ratio": 0.0},
        )
    )
    cases.append(
        _audio_case(
            "clip_saturated", "clip_saturated.mp4", "1.5*sin(2*PI*997*t)",
            {"audio": "997Hz sine at 1.5 full scale, no limiter involved",
             "clipping": "overload, not hard-clipped"},
            {
                # 实测 +3.56 dBFS / +3.6 dBTP，而 clipping_ratio 只有 7e-06。
                "sample_peak_dbfs": "> 0 (overload survives AAC)",
                "true_peak_dbfs": "> 0",
                "clipping_ratio": "~0 (the ratio cannot see overload)",
            },
        )
    )
    cases.append(
        _audio_case(
            "clip_hard_clipped", "clip_hard_clipped.mp4", "1.5*sin(2*PI*997*t)",
            {"audio": "1.5 full-scale sine forced through an s16 clamp before encoding",
             "clipping": "hard-clipped"},
            {
                "sample_peak_dbfs": ">= 0",
                "clipping_ratio": "> 0.01",
            },
            audio_filter="aformat=sample_fmts=s16,aformat=sample_fmts=fltp",
        )
    )

    return cases


def _encode(ffmpeg: Path, target: Path, args: tuple[str, ...]) -> None:
    command = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", *args, str(target)]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=300)
    if completed.returncode != 0:
        raise SystemExit(f"FFmpeg 无法生成 {target.name}：{completed.stderr.strip()[-1500:]}")


def _flat_video(analysis: dict[str, Any], key: str) -> dict[str, Any]:
    report = analysis.get(key) or {}
    events = [event for event in report.get("events") or [] if isinstance(event, dict)]
    closed = [event for event in events if event.get("end_seconds") is not None]
    unclosed = [event for event in events if event.get("end_seconds") is None]
    durations = [float(event["duration_seconds"]) for event in closed
                 if event.get("duration_seconds") is not None]
    return {
        "event_count": len(events),
        "measured_intervals": len(closed),
        "unclosed_events": len(unclosed),
        "total_closed_seconds": round(sum(durations), 6),
        "max_single_seconds": round(max(durations), 6) if durations else None,
        "intervals": [
            {"start_seconds": event.get("start_seconds"), "end_seconds": event.get("end_seconds"),
             "duration_seconds": event.get("duration_seconds")}
            for event in events
        ],
    }


def measure(case: Case, path: Path, *, ffmpeg: Path, timeout: float) -> dict[str, Any]:
    """用生产链的分析器读这个样本，返回实测值（不判定，只测）。"""
    observation: dict[str, Any] = {}
    if case.kind in {"black_screen", "freeze", "blur"}:
        analysis = analyze_video(
            path,
            ffmpeg,
            # 标定时不沿用默认 2.0s 的候选时长过滤：黑屏在这套工具链上本来就
            # 不受 d 影响，冻结则会被 d=2.0 整段吃掉。取 0.4 是因为最短的冻结
            # 样本是 0.5s——门槛必须低于最短样本，否则样本本身就被过滤掉了。
            # 实测 d 是闭区间，0.5s 冻结在 d=0.5 时仍会上报。
            freeze_min_duration=0.4,
            black_min_duration=0.1,
        )
        if case.kind == "black_screen":
            observation["black_screen"] = _flat_video(analysis, "black_screen")
        elif case.kind == "freeze":
            observation["freeze"] = _flat_video(analysis, "freeze")
        else:
            blur = analysis.get("blur") or {}
            observation["blur"] = {
                "sampled_frames": blur.get("sampled_frames"),
                "score_mean": blur.get("score_mean"),
                "score_min": blur.get("score_min"),
                "score_max": blur.get("score_max"),
            }
        return observation

    has_audio = case.case_id != "audio_absent"
    if not has_audio:
        observation["audio"] = {"audio_stream": False, "rules": "not_applicable"}
        return observation

    audio = analyze_audio(
        path,
        ffmpeg,
        duration_seconds=AUDIO_SECONDS,
        silence_min_duration=0.5,
    )
    loudness = audio.get("loudness") or {}
    samples = audio.get("samples") or {}
    silence = audio.get("silence") or {}
    events = [event for event in silence.get("events") or [] if isinstance(event, dict)]
    closed = [event for event in events if event.get("position") is not None]
    durations = [float(event["duration_seconds"]) for event in closed
                 if event.get("duration_seconds") is not None]
    observation["audio"] = {
        "audio_stream": True,
        "integrated_loudness_lufs": loudness.get("integrated_lufs"),
        "loudness_range_lu": loudness.get("range_lu"),
        "true_peak_dbfs": loudness.get("true_peak_dbfs"),
        "sample_peak_dbfs": samples.get("peak_level_dbfs"),
        "clipping_ratio": samples.get("clipping_ratio"),
        "flat_factor": samples.get("flat_factor"),
        "full_scale": samples.get("full_scale"),
        "silence_events": silence.get("event_count"),
        "silence_unclosed_events": silence.get("unclosed_events"),
        "silence_positions": [event.get("position") for event in events],
        "silence_total_seconds": silence.get("total_duration_seconds"),
        "silence_max_single_seconds": round(max(durations), 6) if durations else None,
        "silence_intervals": [
            {"start_seconds": event.get("start_seconds"), "end_seconds": event.get("end_seconds"),
             "duration_seconds": event.get("duration_seconds"), "position": event.get("position")}
            for event in events
        ],
    }
    return observation


def _ffmpeg_version(ffmpeg: Path) -> str:
    completed = subprocess.run(
        [str(ffmpeg), "-hide_banner", "-version"], capture_output=True, text=True, timeout=60
    )
    first_line = (completed.stdout or "").splitlines()
    return first_line[0].strip() if first_line else "unknown"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成事件判定标定用的最小样本集")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR,
                        help="视频输出目录（默认 data/input，已被 .gitignore 忽略）")
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH,
                        help="manifest 路径（入库）")
    parser.add_argument("--only", action="append", default=None,
                        help="只处理某类样本（black_screen / freeze / blur / audio），可重复")
    parser.add_argument("--measure", action="store_true",
                        help="生成后跑生产链分析器，把实测值回填 manifest")
    parser.add_argument("--skip-generate", action="store_true",
                        help="跳过编码，只对已存在的样本做测量")
    parser.add_argument("--clean", action="store_true",
                        help="删除输出目录里本脚本生成的视频后再继续")
    parser.add_argument("--timeout", type=float, default=300.0)
    args = parser.parse_args(argv)

    tools = load_toolchain()
    ffmpeg = tools.ffmpeg_path
    output_dir: Path = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    cases = build_cases()
    if args.only:
        wanted = set(args.only)
        cases = [case for case in cases if case.kind in wanted or case.case_id in wanted]
    if not cases:
        print("没有匹配的样本类别：", ", ".join(args.only or []))
        return 2

    print(f"FFmpeg：{ffmpeg}")
    print(f"视频目录：{output_dir}")
    print(f"manifest：{args.manifest}")

    if args.clean:
        for case in cases:
            stale = output_dir / case.filename
            if stale.is_file():
                stale.unlink()
        print("已清理输出目录中本脚本生成的视频")

    records: list[dict[str, Any]] = []
    for case in cases:
        target = output_dir / case.filename
        if not args.skip_generate:
            _encode(ffmpeg, target, case.args)
            print(f"  生成 {case.filename}  ({target.stat().st_size / 1024:.1f} KiB)")
        elif not target.is_file():
            raise SystemExit(f"缺少样本且指定了 --skip-generate：{target}")

        record: dict[str, Any] = {
            "case_id": case.case_id,
            "kind": case.kind,
            "file": case.filename,
            "construction": case.construction,
            "ground_truth": case.ground_truth,
        }
        if args.measure:
            record["observation"] = measure(case, target, ffmpeg=ffmpeg, timeout=args.timeout)
            print(f"  实测 {case.filename}")
        records.append(record)

    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "generator": "scripts/calibration/generate_event_fixtures.py",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ffmpeg_version": _ffmpeg_version(ffmpeg),
        "media_in_repository": False,
        "media_note": (
            "视频不入库：默认输出目录 data/input/calibration_event_fixtures 在 .gitignore 里，"
            "样本可由本脚本无副作用重生成。manifest 记录构造式（ground_truth）与真机实测"
            "（observation），两者不一致即为缺陷。"
        ),
        "measurement_parameters": {
            "black_min_duration_seconds": 0.1,
            "freeze_min_duration_seconds": 0.4,
            "blur_sample_fps": 1.0,
            "silence_noise_threshold_db": -50.0,
            "silence_min_duration_seconds": 0.5,
        },
        "cases": records,
    }
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"已写 manifest：{args.manifest}（{len(records)} 个样本）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
