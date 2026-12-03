"""Install the pinned FFmpeg build declared in ``config/ffmpeg-baseline.json``.

The media integration job used to install whatever ``apt-get`` resolved to that
day. That made the runner's FFmpeg an undeclared variable: the suite could go red
because the distribution shipped a new build, and the numbers measured in
``docs/calibration/`` had no anchor in CI at all.

This script removes the variable. It downloads one named archive from a fixed
release tag, checks its SHA-256 against the declaration, unpacks it and puts its
``bin`` directory on ``PATH`` -- and it exits non-zero on any deviation. Falling
back to a system FFmpeg is deliberately not implemented: a silent fallback would
put a different build behind the same green check.

Only Linux runners are supported, because the pinned archive is a Linux build.
Local developers are not expected to run this; they point
``config/toolchain.local.json`` at the build they already have.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE = REPO_ROOT / "config" / "ffmpeg-baseline.json"
DEFAULT_DESTINATION = REPO_ROOT / ".ffmpeg-pinned"
CHUNK_BYTES = 1 << 20


def load_ci_entry(baseline: Path, entry_id: str | None) -> dict:
    """Return the baseline entry to install, defaulting to the CI role."""

    payload = json.loads(baseline.read_text(encoding="utf-8-sig"))
    entries = payload.get("supported") or []
    if entry_id:
        for entry in entries:
            if entry.get("id") == entry_id:
                return entry
        raise SystemExit(f"{baseline} declares no entry with id {entry_id!r}")

    for entry in entries:
        if entry.get("role") == "ci":
            return entry
    raise SystemExit(f"{baseline} declares no entry with role 'ci'")


def download(url: str, target: Path) -> Path:
    """Stream ``url`` into ``target`` and return the written path."""

    target.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "media-quality-lab-ci"})
    with urllib.request.urlopen(request, timeout=120) as response, target.open("wb") as handle:
        shutil.copyfileobj(response, handle, CHUNK_BYTES)
    return target


def sha256_of(path: Path) -> str:
    """Hash ``path`` without loading it into memory."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(CHUNK_BYTES), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_archive(path: Path, entry: dict) -> None:
    """Fail loudly when the archive is not the declared bytes."""

    expected = str(entry.get("sha256", "")).strip().lower()
    if not expected:
        raise SystemExit(f"baseline entry {entry.get('id')!r} declares no sha256")
    actual = sha256_of(path)
    if actual != expected:
        path.unlink(missing_ok=True)
        raise SystemExit(
            f"sha256 mismatch for {entry.get('archive')!r}: "
            f"expected {expected}, downloaded {actual}. The archive was deleted and nothing was installed."
        )


def unpack(archive: Path, destination: Path) -> Path:
    """Extract ``archive`` and return the directory holding the binaries."""

    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:xz") as handle:
        handle.extractall(destination)  # noqa: S202 - fixed, hashed archive from a pinned release
    for candidate in sorted(destination.rglob("ffmpeg")):
        if candidate.is_file() and (candidate.parent / "ffprobe").is_file():
            return candidate.parent.resolve()
    raise SystemExit(f"{archive.name} contains no directory holding both ffmpeg and ffprobe")


def report_pair(bin_dir: Path) -> None:
    """Print the versions actually installed, for the CI log and job summary."""

    for binary in ("ffmpeg", "ffprobe"):
        executable = bin_dir / binary
        completed = subprocess.run(
            [str(executable), "-version"], capture_output=True, text=True, timeout=60
        )
        first_line = (completed.stdout or completed.stderr).splitlines()
        print(f"{binary}: {executable}")
        print(f"  {first_line[0] if first_line else '<no version output>'}")


def export_path(bin_dir: Path) -> None:
    """Put ``bin_dir`` on PATH for later CI steps."""

    github_path = os.environ.get("GITHUB_PATH")
    if github_path:
        with open(github_path, "a", encoding="utf-8") as handle:
            handle.write(f"{bin_dir}\n")
    path = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{path}"
    print(f"added {bin_dir} to PATH")


def export_install_root(bin_dir: Path) -> None:
    """Record where this install landed, so later steps can prove provenance.

    ``PATH`` alone is not enough evidence: a runner may already carry an FFmpeg
    of the same version elsewhere, and a version string cannot tell the two
    apart. Publishing the directory lets the verification step assert that the
    binaries it resolved actually came out of this archive.
    """

    github_env = os.environ.get("GITHUB_ENV")
    if github_env:
        with open(github_env, "a", encoding="utf-8") as handle:
            handle.write(f"MQL_PINNED_FFMPEG_BIN={bin_dir}\n")
    os.environ["MQL_PINNED_FFMPEG_BIN"] = str(bin_dir)
    print(f"install root: {bin_dir}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--entry", help="baseline entry id (defaults to the entry with role 'ci')")
    parser.add_argument("--destination", type=Path, default=DEFAULT_DESTINATION)
    parser.add_argument("--cache", type=Path, default=REPO_ROOT / ".ffmpeg-cache")
    arguments = parser.parse_args()

    if not sys.platform.startswith("linux"):
        raise SystemExit(
            "the pinned archive is a Linux build; run this only on a Linux runner "
            "and point config/toolchain.local.json at your own build elsewhere"
        )

    entry = load_ci_entry(arguments.baseline, arguments.entry)
    url = str(entry.get("url", ""))
    archive_name = str(entry.get("archive", ""))
    if not url or not archive_name:
        raise SystemExit(f"baseline entry {entry.get('id')!r} declares no url/archive")

    archive = arguments.cache / archive_name
    try:
        if not archive.is_file():
            print(f"downloading {url}")
            download(url, archive)
        verify_archive(archive, entry)
    except urllib.error.URLError as error:
        archive.unlink(missing_ok=True)
        raise SystemExit(
            f"could not download the pinned toolchain: {error}. "
            "Refusing to fall back to a different FFmpeg build."
        ) from error

    bin_dir = unpack(archive, arguments.destination)
    report_pair(bin_dir)
    export_path(bin_dir)
    export_install_root(bin_dir)
    print(f"installed {entry.get('id')} from {entry.get('release_tag')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
