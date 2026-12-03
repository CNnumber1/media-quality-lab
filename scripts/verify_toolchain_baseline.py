"""Report which FFmpeg/FFprobe pair a machine actually has, against the baseline.

The integration suite is allowed to run on a developer's own build, but the
conclusions in ``docs/calibration/`` are only true for builds that were observed.
This script makes the difference explicit instead of silent: it prints the pair,
says whether it matches a declared entry, and -- with ``--strict`` -- exits
non-zero when it does not. CI runs the strict form, so an unlisted build cannot
turn into a green check; a developer can run the lenient form and see the warning.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE = REPO_ROOT / "config" / "ffmpeg-baseline.json"
INSTALL_ROOT_ENV = "MQL_PINNED_FFMPEG_BIN"


def version_line(binary: Path) -> str:
    """Return the first line of ``binary -version``."""

    completed = subprocess.run(
        [str(binary), "-version"], capture_output=True, text=True, timeout=60
    )
    output = (completed.stdout or completed.stderr).strip().splitlines()
    return output[0] if output else ""


def locate(binary: str, override: str | None) -> Path:
    """Resolve ``binary`` from an explicit path first, then from ``PATH``."""

    if override:
        candidate = Path(override).expanduser()
        if not candidate.is_file():
            raise SystemExit(f"{binary} was given as {candidate} but no such file exists")
        return candidate.resolve()
    found = shutil.which(binary)
    if not found:
        raise SystemExit(f"{binary} is not on PATH")
    return Path(found).resolve()


def match_entry(line: str, entries: list[dict]) -> dict | None:
    """Return the declared entry whose marker appears in ``line``."""

    for entry in entries:
        marker = str(entry.get("version_marker", "")).strip()
        if marker and marker in line:
            return entry
    return None


def outside_prefix(prefix: Path, binaries: list[Path]) -> list[Path]:
    """Return the binaries that are not inside ``prefix``.

    A version string is not an identity. If a runner already carries an FFmpeg
    whose banner looks like the baseline, matching the banner alone would let a
    build that was never installed pass as the pinned one, and the "pinned"
    claim would be a string comparison rather than a fact.
    """

    resolved = prefix.expanduser().resolve()
    return [binary for binary in binaries if not binary.resolve().is_relative_to(resolved)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--ffmpeg", help="explicit FFmpeg path (defaults to PATH lookup)")
    parser.add_argument("--ffprobe", help="explicit FFprobe path (defaults to PATH lookup)")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit non-zero when the pair is not one of the declared builds",
    )
    parser.add_argument(
        "--require-prefix",
        help=(
            "directory the resolved binaries must live in (defaults to "
            f"${INSTALL_ROOT_ENV}, which the install script publishes)"
        ),
    )
    arguments = parser.parse_args()

    payload = json.loads(arguments.baseline.read_text(encoding="utf-8-sig"))
    entries = list(payload.get("supported") or [])

    ffmpeg = locate("ffmpeg", arguments.ffmpeg)
    ffprobe = locate("ffprobe", arguments.ffprobe)
    ffmpeg_line = version_line(ffmpeg)
    ffprobe_line = version_line(ffprobe)

    print(f"ffmpeg:  {ffmpeg}")
    print(f"         {ffmpeg_line or '<no version output>'}")
    print(f"ffprobe: {ffprobe}")
    print(f"         {ffprobe_line or '<no version output>'}")

    problems: list[str] = []
    if ffmpeg.parent != ffprobe.parent:
        problems.append(
            "ffmpeg and ffprobe come from different directories, so the generator and the "
            "analyzer may not be the same build"
        )

    entry = match_entry(ffmpeg_line, entries) or match_entry(ffprobe_line, entries)
    if entry:
        print(f"declared baseline: {entry.get('id')} ({entry.get('role')})")
        if arguments.strict and entry.get("role") != "ci":
            problems.append(
                f"{entry.get('id')} is declared as role {entry.get('role')!r}, not 'ci'; a build "
                "that was accepted for local measurement is not automatically the build CI "
                "regresses against"
            )
    else:
        known = ", ".join(str(item.get("id")) for item in entries) or "<none declared>"
        problems.append(
            f"this pair is not one of the declared builds ({known}); measurements recorded on "
            "another build are not evidence for it"
        )

    if arguments.strict and entry and entry.get("role") == "ci":
        prefix = (arguments.require_prefix or os.environ.get(INSTALL_ROOT_ENV) or "").strip()
        if not prefix:
            problems.append(
                "strict mode cannot tell where this pair came from; set "
                f"{INSTALL_ROOT_ENV} (the install script publishes it) or pass "
                "--require-prefix, so a same-version build elsewhere on the runner "
                "cannot stand in for the pinned one"
            )
        else:
            stray = outside_prefix(Path(prefix), [ffmpeg, ffprobe])
            if stray:
                listed = ", ".join(str(item) for item in stray)
                problems.append(
                    f"{listed} is outside the pinned install directory {prefix}; the declared "
                    "build was not actually the one that ran"
                )

    if not problems:
        print("toolchain: declared and consistent")
        return 0

    for problem in problems:
        print(f"toolchain problem: {problem}")
    if arguments.strict:
        print("toolchain: strict mode rejects this pair")
        return 1
    print("toolchain: warning only (run with --strict to make this fatal)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
