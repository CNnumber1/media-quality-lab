"""Fixtures for the end-to-end CLI tests.

These tests drive the real command line in a separate process, so they need the
two things the unit tests deliberately fake: a working FFmpeg/FFprobe pair and
real media. Both come from ``config/toolchain.local.json`` -- the same file the
CLI reads -- and every module here skips when that configuration is missing or
points at binaries that are not there. CI has no media toolchain installed, so
the skip is the normal path there, not a failure being hidden.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
TOOLCHAIN_CONFIG = REPO_ROOT / "config" / "toolchain.local.json"


def _ffmpeg_pair() -> tuple[Path, Path]:
    if not TOOLCHAIN_CONFIG.is_file():
        pytest.skip(f"{TOOLCHAIN_CONFIG.name} is missing; configure the local toolchain first")
    try:
        payload = json.loads(TOOLCHAIN_CONFIG.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        pytest.skip(f"{TOOLCHAIN_CONFIG.name} cannot be read: {error}")
    ffmpeg = Path(str(payload.get("ffmpeg_path", "")))
    ffprobe = Path(str(payload.get("ffprobe_path", "")))
    if not (ffmpeg.is_file() and ffprobe.is_file()):
        pytest.skip("the toolchain configuration does not point at usable FFmpeg/FFprobe binaries")
    return ffmpeg, ffprobe


@pytest.fixture(scope="session")
def ffmpeg_pair() -> tuple[Path, Path]:
    return _ffmpeg_pair()


@pytest.fixture(scope="session")
def cli_runner() -> Callable[..., subprocess.CompletedProcess[str]]:
    """Run ``python -m media_quality_lab`` and return the finished process.

    Nothing about the invocation is simulated: the child interpreter imports the
    package from ``src`` exactly as an installed ``-e .`` entry point does, and
    the caller only ever sees ``returncode``, stdout and stderr.
    """

    def run(*args: str, timeout: float = 300.0) -> subprocess.CompletedProcess[str]:
        environment = dict(os.environ)
        path_parts = [str(SRC_DIR)]
        inherited = environment.get("PYTHONPATH")
        if inherited:
            path_parts.append(inherited)
        environment["PYTHONPATH"] = os.pathsep.join(path_parts)
        environment["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            [sys.executable, "-m", "media_quality_lab", *args],
            cwd=str(REPO_ROOT),
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )

    return run


def _encode(ffmpeg: Path, target: Path, args: list[str]) -> Path:
    command = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", *args, str(target)]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=180)
    if completed.returncode != 0:
        pytest.fail(f"FFmpeg could not synthesise {target.name}: {completed.stderr.strip()}")
    return target


@pytest.fixture(scope="session")
def colored_clip(ffmpeg_pair: tuple[Path, Path], tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Three seconds of moving colour at 320x240: never black, never frozen.

    Small on purpose - the point of these tests is the process boundary, not
    image content - but encoded with a real encoder so FFprobe reports genuine
    stream properties rather than a fixture's opinion of them.
    """
    directory = tmp_path_factory.mktemp("colored")
    return _encode(
        ffmpeg_pair[0],
        directory / "colored.mp4",
        [
            "-f", "lavfi",
            "-i", "testsrc=size=320x240:rate=10",
            "-t", "3",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-pix_fmt", "yuv420p",
        ],
    )


@pytest.fixture(scope="session")
def black_burst_clip(
    ffmpeg_pair: tuple[Path, Path], tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """3.5 s of video: 1 s colour, 1.5 s black, 1 s colour.

    The black interval is chosen to sit between the two detection thresholds a
    profile can ask for: longer than 0.5 s, shorter than the reviewed 2.0 s
    default. A profile that leaves the parameter alone and a profile that sets it
    can therefore only disagree if the registry default really reached the
    analyzer.
    """
    directory = tmp_path_factory.mktemp("black_burst")
    graph = (
        "[0:v]trim=duration=1,setpts=PTS-STARTPTS[v0];"
        "[1:v]trim=duration=1.5,setpts=PTS-STARTPTS[v1];"
        "[2:v]trim=duration=1,setpts=PTS-STARTPTS[v2];"
        "[v0][v1][v2]concat=n=3:v=1:a=0[v]"
    )
    return _encode(
        ffmpeg_pair[0],
        directory / "black_burst.mp4",
        [
            "-f", "lavfi",
            "-i", "testsrc=size=320x240:rate=10",
            "-f", "lavfi",
            "-i", "color=black:size=320x240:rate=10",
            "-f", "lavfi",
            "-i", "testsrc=size=320x240:rate=10",
            "-filter_complex", graph,
            "-map", "[v]",
            "-t", "3.5",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-pix_fmt", "yuv420p",
        ],
    )


@pytest.fixture()
def write_profile(tmp_path: Path) -> Callable[..., Path]:
    """Write a profile whose ``checks`` block is supplied as pre-indented YAML."""

    def write(
        name: str, checks: str, *, profile_id: str = "integration", version: str = "1.0.0"
    ) -> Path:
        document = (
            'profile_schema_version: "1"\n'
            f"profile_id: {profile_id}\n"
            f'profile_version: "{version}"\n'
            f"name: {name}\n"
            "checks:\n"
            f"{checks}"
        )
        path = tmp_path / f"{name}.yaml"
        path.write_text(document, encoding="utf-8")
        return path

    return write


@pytest.fixture()
def report_of() -> Callable[[Path, str], dict]:
    """Read the run report a CLI invocation wrote, as JSON."""

    def read(output_root: Path, run_id: str) -> dict:
        path = output_root / run_id / "run_report.json"
        assert path.is_file(), f"expected a run report at {path}"
        return json.loads(path.read_text(encoding="utf-8"))

    return read
