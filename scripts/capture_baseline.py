"""Capture the S1-0 characterization baseline of the current CLI.

This script is **not** part of the test suite. It records what the current
implementation actually does, so that later S1 refactors can be compared
against it. It never touches ``data/`` and never needs private footage: every
sample is synthesised with FFmpeg ``lavfi`` sources.

What it produces (all under ``tests/baseline/``)::

    README.md          design notes + target behaviour contract (hand-written)
    manifest.json      environment, git HEAD, sample hashes, output hashes
    known_gaps.md      known defects of the current implementation (hand-written)
    current/           the three CSVs + the captured console log

Usage::

    python scripts/capture_baseline.py

The captured CSVs are characterization data, not a correctness oracle. See
``tests/baseline/README.md``.
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import media_quality_lab.cli as app  # noqa: E402

BASELINE_DIR = ROOT / "tests" / "baseline"
CURRENT_DIR = BASELINE_DIR / "current"
REPORT_NAMES = ("video_report.csv", "quality_report.csv", "anomaly_report.csv")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def first_line(command: list[str]) -> str:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
    except OSError as error:  # pragma: no cover - environment problem
        return f"unavailable: {error}"
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    return lines[0] if lines else f"unavailable (exit={result.returncode})"


def git_head() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except OSError:
        return ""
    return result.stdout.strip()


def git_dirty() -> bool:
    result = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return bool(result.stdout.strip())


ABSOLUTE_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"',;\)\]\}]*")
USER_HOME_RE = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"'<>]+")


class Sanitizer:
    """Replace machine-local paths with stable placeholders.

    The published baseline must preserve the *semantics* of an observed defect
    ("the report leaks an absolute input path"), never the actual local
    directory strings. See known_gaps.md G4.
    """

    def __init__(self, tokens: dict[str, str]) -> None:
        self._tokens = sorted(
            ((raw, token) for raw, token in tokens.items() if raw),
            key=lambda item: len(item[0]),
            reverse=True,
        )
        self.counts: dict[str, int] = {}

    def _bump(self, token: str, times: int) -> None:
        if times:
            self.counts[token] = self.counts.get(token, 0) + times

    def __call__(self, text: str) -> str:
        for raw, token in self._tokens:
            for variant in {raw, raw.replace("\\", "/"), raw.replace("/", "\\")}:
                if variant and variant in text:
                    self._bump(token, text.count(variant))
                    text = text.replace(variant, token)
        text, hits = USER_HOME_RE.subn("<USER_HOME>", text)
        self._bump("<USER_HOME>", hits)
        text, hits = ABSOLUTE_PATH_RE.subn("<ABS_PATH>", text)
        self._bump("<ABS_PATH>", hits)
        return text


def residual_absolute_paths(text: str) -> list[str]:
    return ABSOLUTE_PATH_RE.findall(text)


def video_encoder_args(ffmpeg: Path) -> list[str]:
    result = subprocess.run(
        [str(ffmpeg), "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    if "libx264" in (result.stdout or ""):
        return ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    return ["-c:v", "mpeg4", "-pix_fmt", "yuv420p"]


def encode(ffmpeg: Path, args: list[str]) -> None:
    command = [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error", *args]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(
            "FFmpeg sample synthesis failed:\n"
            f"command: {' '.join(command)}\n"
            f"output: {(result.stderr or '')[-2000:]}"
        )


# ---------------------------------------------------------------------------
# sample set (fixed generation parameters, recorded in manifest.json)
# ---------------------------------------------------------------------------


def build_samples(ffmpeg: Path, workdir: Path) -> list[dict]:
    encoder = video_encoder_args(ffmpeg)
    records: list[dict] = []

    def add(name: str, note: str, args: list[str]) -> None:
        target = workdir / name
        encode(ffmpeg, args)
        records.append({
            "name": name,
            "note": note,
            "generator": "ffmpeg lavfi",
            "generator_args": args,
            "size_bytes": target.stat().st_size,
            "sha256": sha256_of(target),
        })

    add(
        "normal_720p.mp4",
        "compliant 720p clip with a 1 kHz sine audio track",
        [
            "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=44100:duration=3",
            *encoder,
            "-b:v", "2M",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest",
            str(workdir / "normal_720p.mp4"),
        ],
    )

    add(
        "small_360p.mp4",
        "parseable clip that violates the resolution/fps/audio rules",
        [
            "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15:duration=3",
            *encoder,
            str(workdir / "small_360p.mp4"),
        ],
    )

    add(
        "defective_black_freeze.mp4",
        "2.5 s pure black, 3 s frozen blue frame, 1.5 s motion",
        [
            "-f", "lavfi", "-i", "color=black:size=320x240:rate=25:duration=2.5",
            "-f", "lavfi", "-i", "color=blue:size=320x240:rate=25:duration=3",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=1.5",
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
            "-map", "[v]",
            *encoder,
            "-g", "25",
            str(workdir / "defective_black_freeze.mp4"),
        ],
    )

    add(
        "audio_only.mp4",
        "valid container with an audio stream but no video stream",
        [
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2",
            "-c:a", "aac", "-b:a", "96k",
            str(workdir / "audio_only.mp4"),
        ],
    )

    corrupted = workdir / "corrupted.mp4"
    corrupted.write_bytes(b"\x00\x01\x02\x03not-a-real-mp4-payload" * 64)
    records.append({
        "name": corrupted.name,
        "note": "corrupted payload wearing a supported .mp4 extension",
        "generator": "python bytes",
        "generator_args": [],
        "size_bytes": corrupted.stat().st_size,
        "sha256": sha256_of(corrupted),
    })

    return records


# ---------------------------------------------------------------------------
# capture
# ---------------------------------------------------------------------------


def main() -> int:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise SystemExit("FFmpeg/FFprobe not found on PATH; cannot capture baseline")

    ffmpeg_path = Path(ffmpeg)
    ffprobe_path = Path(ffprobe)

    workdir = Path(tempfile.mkdtemp(prefix="mql_baseline_"))
    input_dir = workdir / "input"
    output_dir = workdir / "output"
    input_dir.mkdir(parents=True)

    print(f"[1/3] synthesising samples in {input_dir}")
    samples = build_samples(ffmpeg_path, input_dir)

    # Redirect the CLI's module-level locations, exactly like the integration
    # tests do. The CLI itself takes no arguments, so this is the only way to
    # drive it against a throw-away directory.
    app.INPUT_DIR = input_dir
    app.OUTPUT_DIR = output_dir
    app.VIDEO_REPORT_PATH = output_dir / "video_report.csv"
    app.QUALITY_REPORT_PATH = output_dir / "quality_report.csv"
    app.ANOMALY_REPORT_PATH = output_dir / "anomaly_report.csv"
    app.ANALYSIS_TIMEOUT_SECONDS = 600.0

    # The toolchain config is local-only; pin it explicitly so the capture does
    # not depend on a stray config/toolchain.local.json.
    from media_quality_lab.core import toolchain as toolchain_module

    local_toolchain = workdir / "toolchain.baseline.json"
    local_toolchain.write_text(
        json.dumps(
            {"ffmpeg_path": str(ffmpeg_path), "ffprobe_path": str(ffprobe_path)},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    toolchain_module.DEFAULT_CONFIG = local_toolchain

    print("[2/3] running the real CLI pipeline")
    console = StringIO()
    exit_code: int | None = None
    with redirect_stdout(console), redirect_stderr(console):
        try:
            app.main()
        except SystemExit as error:  # the CLI does not normally raise
            exit_code = error.code if isinstance(error.code, int) else 1
        except Exception as error:  # pragma: no cover - recorded, not raised
            console.write(f"\n[capture] unhandled exception: {error!r}\n")
            exit_code = 1

    console_text = console.getvalue()

    sanitize = Sanitizer({
        str(workdir): "${WORKDIR}",
        str(input_dir): "${INPUT_DIR}",
        str(output_dir): "${OUTPUT_DIR}",
        str(ROOT): "${REPO_ROOT}",
        str(Path(ffmpeg).resolve()): "<FFMPEG_PATH>",
        str(Path(ffprobe).resolve()): "<FFPROBE_PATH>",
        str(ffmpeg_path): "<FFMPEG_PATH>",
        str(ffprobe_path): "<FFPROBE_PATH>",
    })

    print("[3/3] writing tests/baseline/ (machine-local paths redacted)")
    CURRENT_DIR.mkdir(parents=True, exist_ok=True)

    leaks: list[str] = []
    outputs = []
    for name in REPORT_NAMES:
        source = output_dir / name
        if not source.is_file():
            outputs.append({"name": name, "captured": False})
            continue
        with source.open("r", encoding="utf-8-sig", newline="") as handle:
            raw_text = handle.read()
        published = sanitize(raw_text.replace("\r\n", "\n"))
        leaks.extend(residual_absolute_paths(published))
        target = CURRENT_DIR / name
        target.write_text(published, encoding="utf-8-sig", newline="")
        rows = published.splitlines()
        outputs.append({
            "name": name,
            "captured": True,
            "sha256": sha256_of(target),
            "row_count_including_header": len(rows),
            "columns": rows[0].split(",") if rows else [],
        })

    console_published = sanitize(console_text.replace("\r\n", "\n"))
    leaks.extend(residual_absolute_paths(console_published))
    (CURRENT_DIR / "cli_console.log").write_text(console_published, encoding="utf-8")
    outputs.append({
        "name": "cli_console.log",
        "captured": True,
        "sha256": sha256_of(CURRENT_DIR / "cli_console.log"),
    })

    if leaks:
        raise SystemExit(
            "refusing to publish a baseline that still contains absolute paths: "
            + ", ".join(sorted(set(leaks))[:5])
        )

    manifest = {
        "baseline_type": "characterization",
        "warning": (
            "Characterization data only. It records how the current "
            "implementation behaves; it is NOT a correctness oracle. "
            "See tests/baseline/README.md."
        ),
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git_commit": git_head(),
        "git_worktree_dirty": git_dirty(),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "ffmpeg_version": sanitize(first_line([str(ffmpeg_path), "-version"])),
        "ffprobe_version": sanitize(first_line([str(ffprobe_path), "-version"])),
        "fixture_generator": "scripts/capture_baseline.py",
        "cli_entry_point": "python -m media_quality_lab",
        "cli_arguments": [],
        "cli_supports_arguments": False,
        "cli_exit_code": exit_code,
        "input_redirection": (
            "media_quality_lab.cli module attributes INPUT_DIR / OUTPUT_DIR / "
            "*_REPORT_PATH were rebound; the CLI hardcodes data/input and "
            "data/output and accepts no arguments."
        ),
        "quality_rules": "config/quality_rules.json",
        "sample_count": len(samples),
        "samples": samples,
        "outputs": outputs,
        "sanitization": {
            "applied": True,
            "reason": (
                "tests/baseline/ is published; machine-local absolute paths must "
                "not leak (see known_gaps.md G4). Defect semantics are preserved, "
                "local directory strings are not."
            ),
            "placeholders": {
                "<FFMPEG_PATH>": "resolved ffmpeg executable location",
                "<FFPROBE_PATH>": "resolved ffprobe executable location",
                "<USER_HOME>": "any drive:/Users/<name> prefix",
                "<ABS_PATH>": "any remaining drive-letter absolute path",
                "${WORKDIR}": "temporary capture directory",
                "${INPUT_DIR}": "synthetic sample input directory",
                "${OUTPUT_DIR}": "CLI output directory",
                "${REPO_ROOT}": "repository root",
            },
            "redaction_counts": dict(sorted(sanitize.counts.items())),
            "verification": (
                "capture aborts with a non-zero exit if any absolute path pattern "
                "survives sanitisation in a published file"
            ),
        },
        "reproduce": "python scripts/capture_baseline.py",
    }

    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    manifest_published = sanitize(manifest_text)
    manifest_leaks = residual_absolute_paths(manifest_published)
    if manifest_leaks:
        raise SystemExit(
            "refusing to publish manifest.json with absolute paths: "
            + ", ".join(sorted(set(manifest_leaks))[:5])
        )

    (BASELINE_DIR / "manifest.json").write_text(manifest_published, encoding="utf-8")

    shutil.rmtree(workdir, ignore_errors=True)

    print(f"done: {BASELINE_DIR}")
    print(f"git_commit={manifest['git_commit'][:7]} dirty={manifest['git_worktree_dirty']}")
    for item in outputs:
        state = "captured" if item.get("captured") else "MISSING"
        print(f"  {item['name']}: {state}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
