"""Lock the toolchain the boundary measurements were taken on.

``docs/calibration/event_boundary_measurements.md`` contains exact figures --
``blackdetect`` reporting a 0.0333 s interval even with ``d=5.0``,
``freezedetect`` treating ``d`` as a closed lower bound. Those are properties of
one observed build, not of "FFmpeg" in general. Two things therefore have to be
true before anyone can trust the file: the generator and the analyzer must be the
same installation, and the build must be one that is declared.

The first is asserted everywhere. The second is asserted strictly only when
``MQL_STRICT_TOOLCHAIN=1``, which is what CI sets; a developer's own build is
reported rather than rejected, because rejecting it would encourage pointing the
configuration at whatever passes.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE = REPO_ROOT / "config" / "ffmpeg-baseline.json"
VERIFY_SCRIPT = REPO_ROOT / "scripts" / "verify_toolchain_baseline.py"
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install_pinned_ffmpeg.py"
INSTALL_ROOT_ENV = "MQL_PINNED_FFMPEG_BIN"


def _load_verify_module():
    spec = importlib.util.spec_from_file_location("verify_toolchain_baseline", VERIFY_SCRIPT)
    assert spec and spec.loader, f"{VERIFY_SCRIPT} is not importable"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_install_module():
    spec = importlib.util.spec_from_file_location("install_pinned_ffmpeg", INSTALL_SCRIPT)
    assert spec and spec.loader, f"{INSTALL_SCRIPT} is not importable"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _version_line(binary: Path) -> str:
    completed = subprocess.run(
        [str(binary), "-version"], capture_output=True, text=True, timeout=60
    )
    lines = (completed.stdout or completed.stderr).strip().splitlines()
    return lines[0] if lines else ""


def _declared_entries() -> list[dict]:
    payload = json.loads(BASELINE.read_text(encoding="utf-8-sig"))
    return list(payload.get("supported") or [])


def _matching_entry(line: str) -> dict | None:
    for entry in _declared_entries():
        marker = str(entry.get("version_marker", "")).strip()
        if marker and marker in line:
            return entry
    return None


def test_ffmpeg_and_ffprobe_come_from_one_installation(ffmpeg_pair: tuple[Path, Path]) -> None:
    """The fixture generator and the report reader must not be different builds.

    A mixed pair is the quiet version of the bug this file exists for: the
    fixture would be produced by one ``blackdetect`` and interpreted by another,
    so a regression could look like a measurement difference.
    """

    ffmpeg, ffprobe = ffmpeg_pair
    assert ffmpeg.parent == ffprobe.parent, (
        f"ffmpeg is {ffmpeg} but ffprobe is {ffprobe}; "
        "the generator and the analyzer must come from the same installation"
    )


def test_toolchain_build_is_declared(ffmpeg_pair: tuple[Path, Path]) -> None:
    """Report the build, and reject it outright when CI asks for strictness.

    Strict mode requires the *CI* entry specifically, not merely "some declared
    build": a build accepted as a local measurement baseline is not automatically
    what CI regresses against. Non-strict runs still assert that a version line
    exists and that the declaration file is readable, so the test is never a no-op
    -- it just does not turn a local, unlisted build into a failure.
    """

    ffmpeg, ffprobe = ffmpeg_pair
    ffmpeg_line = _version_line(ffmpeg)
    ffprobe_line = _version_line(ffprobe)
    assert ffmpeg_line, f"{ffmpeg} printed no version line"
    assert ffprobe_line, f"{ffprobe} printed no version line"

    entries = _declared_entries()
    assert entries, f"{BASELINE.name} declares no supported toolchain"

    strict = os.environ.get("MQL_STRICT_TOOLCHAIN") == "1"
    entry = _matching_entry(ffmpeg_line) or _matching_entry(ffprobe_line)

    if entry and entry.get("role") == "ci":
        print(f"toolchain matches the CI baseline {entry.get('id')}")
        return

    if entry and not strict:
        print(
            f"toolchain warning: {entry.get('id')} is declared as role "
            f"{entry.get('role')!r}, not 'ci'; a strict run would reject it"
        )
        return

    declared = ", ".join(str(item.get("id")) for item in entries)
    if entry:
        message = (
            f"{ffmpeg_line} matches {entry.get('id')} ({entry.get('role')}), not the declared CI "
            "baseline; CI must regress against the build named there"
        )
    else:
        message = (
            f"{ffmpeg_line} is not one of the declared builds ({declared}); "
            "any exact figure in docs/calibration is tied to a declared build"
        )
    print(f"toolchain warning: {message}")
    if strict:
        pytest.fail(message)


def test_declared_baseline_pins_a_hash_for_downloadable_builds() -> None:
    """A downloadable baseline entry without a hash is not a pinned entry.

    The CI entry is what the install script fetches; if it lost its hash the
    "pinned" claim would be false while every job stayed green.
    """

    entries = _declared_entries()
    downloadable = [entry for entry in entries if entry.get("url")]
    assert downloadable, "no baseline entry declares a download url, so CI has nothing to install"
    for entry in downloadable:
        digest = str(entry.get("sha256", "")).strip().lower()
        assert len(digest) == 64, f"{entry.get('id')} declares no 64-character sha256"
        assert all(character in "0123456789abcdef" for character in digest), (
            f"{entry.get('id')} declares a sha256 that is not hexadecimal"
        )


def test_outside_prefix_rejects_a_same_version_build_elsewhere(tmp_path: Path) -> None:
    """A matching version string must not stand in for the pinned install.

    The runner image may already carry an FFmpeg whose banner is identical to the
    baseline. Comparing banners alone would accept it, and the job would report
    that the pinned build ran when it did not.
    """

    module = _load_verify_module()
    pinned = tmp_path / "pinned" / "bin"
    elsewhere = tmp_path / "usr" / "bin"
    pinned.mkdir(parents=True)
    elsewhere.mkdir(parents=True)
    inside = pinned / "ffmpeg"
    outside = elsewhere / "ffmpeg"
    inside.write_bytes(b"")
    outside.write_bytes(b"")

    assert module.outside_prefix(pinned, [inside]) == []
    assert module.outside_prefix(pinned, [outside]) == [outside]


def test_strict_run_resolved_the_pinned_install_directory(ffmpeg_pair: tuple[Path, Path]) -> None:
    """Strict runs must be able to name where the pair came from.

    CI publishes the directory the pinned archive was unpacked into. Without it a
    strict run is only comparing version strings, so the check is fatal on CI
    rather than quietly downgraded to a warning.
    """

    ffmpeg, ffprobe = ffmpeg_pair
    prefix = os.environ.get(INSTALL_ROOT_ENV, "").strip()
    if not prefix:
        message = (
            f"no {INSTALL_ROOT_ENV} was published, so a strict run cannot prove the binaries "
            f"({ffmpeg}, {ffprobe}) came from the pinned install"
        )
        if os.environ.get("MQL_STRICT_TOOLCHAIN") == "1":
            pytest.fail(message)
        print(f"toolchain warning: {message}")
        return

    root = Path(prefix).expanduser().resolve()
    for binary in (ffmpeg, ffprobe):
        assert binary.resolve().is_relative_to(root), (
            f"{binary} is outside the pinned install directory {root}; "
            "the declared build was not the one that ran"
        )


def test_install_script_publishes_the_install_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The verification step can only check provenance if the path is published.

    ``$GITHUB_ENV`` is how a step hands a value to later steps; if the installer
    stopped writing it, strict verification would fall back to comparing version
    strings and the job would stay green while proving less.
    """

    module = _load_install_module()
    github_env = tmp_path / "github_env"
    monkeypatch.setenv("GITHUB_ENV", str(github_env))
    monkeypatch.delenv(INSTALL_ROOT_ENV, raising=False)
    bin_dir = tmp_path / "pinned" / "bin"

    module.export_install_root(bin_dir)

    written = github_env.read_text(encoding="utf-8")
    assert f"{INSTALL_ROOT_ENV}={bin_dir}" in written
    assert os.environ[INSTALL_ROOT_ENV] == str(bin_dir)
