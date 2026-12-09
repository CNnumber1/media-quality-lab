"""``export-ladder``: measure every rung of the bitrate ladder in one command.

The command exists so the experiment stops depending on someone remembering
which script to run with which paths. It narrates progress while measuring, then
prints the rung table a reviewer reads and the files written.

It never decides what is "good enough". There is no quality threshold in this
command, by design: the ladder is a measurement, and the acceptance bar is a
product decision that belongs in a profile, not in an experiment script.

Exit codes follow the CLI-wide scheme: ``0`` every rung measured, ``1`` the run
completed but at least one rung failed measurement, ``2`` the request could not
be honoured (missing input, non-empty output, bad manifest).
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path
from typing import Any, TextIO

from ..ladder import (
    DEFAULT_MANIFEST,
    DEFAULT_MODEL,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_REFERENCE,
    LadderError,
    export_ladder,
)

#: Every rung measured.
EXIT_OK = 0
#: The run finished, but at least one rung did not yield a usable number.
EXIT_INCOMPLETE = 1
#: Nothing was measured: the request itself was wrong.
EXIT_CONFIG_ERROR = 2

_LABEL_WIDTH = 25
_FIELD_INDENT = 2
_DETAIL_INDENT = "    "
_NUMBER_WIDTH = 18


def _field(lines: list[str], label: str, value: str) -> None:
    lines.append(" " * _FIELD_INDENT + label.ljust(_LABEL_WIDTH) + value)


def _number(value: Any, digits: int = 3) -> str:
    """Render a measured value, keeping a missing measurement visibly missing."""
    return "n/a" if value is None else f"{value:.{digits}f}"


def format_ladder(report: dict[str, Any]) -> str:
    """Render the rung table plus the run summary."""
    reference = report["reference"]
    rows = report["summary"]

    lines: list[str] = [
        f"ladder: {report['manifest']}",
        f"reference: {reference['width']}x{reference['height']} "
        f"@ {reference['fps']} · {reference['frames']} frames · {reference['codec']}",
        f"output: {report['output_dir']}",
        "",
    ]

    lines.append(f"Rungs ({len(rows)})")
    header = (
        " " * len(_DETAIL_INDENT)
        + "level".ljust(7)
        + "target".rjust(_NUMBER_WIDTH)
        + "measured".rjust(_NUMBER_WIDTH)
        + "vmaf".rjust(_NUMBER_WIDTH)
        + "psnr".rjust(_NUMBER_WIDTH)
        + "ssim".rjust(_NUMBER_WIDTH)
        + "  status"
    )
    lines.append(header)

    for index, row in enumerate(rows, start=1):
        lines.append(
            f"{_DETAIL_INDENT}{str(index).ljust(7)}"
            f"{row['target_video_bitrate_kbps']:>13} kbps"
            f"{_number(row['actual_container_bitrate_kbps'], 1):>11} kbps"
            f"{_number(row['vmaf_mean'], 2):>{_NUMBER_WIDTH}}"
            f"{_number(row['psnr_average_db'], 2):>{_NUMBER_WIDTH}}"
            f"{_number(row['ssim_all'], 4):>{_NUMBER_WIDTH}}"
            f"  {row['sample_status']}"
        )
        lines.append(f"{_DETAIL_INDENT * 2}{row['filename']}")

    statuses = Counter(row["sample_status"] for row in rows)
    failures = [row["filename"] for row in rows if row["sample_status"] != "SUCCESS"]

    lines.append("")
    lines.append("Summary")
    _field(lines, "rungs", str(len(rows)))
    _field(lines, "status", ", ".join(f"{name}={count}" for name, count in sorted(statuses.items())))
    _field(lines, "vmaf_model", report["vmaf_model"])
    _field(lines, "frames_checked", str(report["expected_frames"] or reference["frames"]))
    _field(lines, "thresholds", "none applied (measurement only)")

    if failures:
        _field(lines, "failed", ", ".join(failures))

    paths = report.get("paths", {})

    if paths:
        lines.append("")
        lines.append("Written")
        for label in ("csv", "json", "ladder_summary"):
            if paths.get(label):
                _field(lines, label, str(paths[label]))

    return "\n".join(lines)


def run_export_ladder(
    *,
    manifest: str | Path | None = None,
    reference: str | Path | None = None,
    output: str | Path | None = None,
    model: str = DEFAULT_MODEL,
    expected_frames: int | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Measure the ladder and print what was written. Returns an exit code."""
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr

    try:
        report = export_ladder(
            manifest_path=manifest,
            reference_path=reference,
            output_dir=output,
            model=model,
            expected_frames=expected_frames,
            progress=lambda message: print(message, file=out),
        )

    except LadderError as error:
        print(f"export-ladder: FAILED: {manifest or DEFAULT_MANIFEST}", file=err)
        print(f"  {error}", file=err)
        print("  nothing was written; nothing was overwritten", file=err)
        return EXIT_CONFIG_ERROR

    except (OSError, ValueError) as error:
        # A malformed manifest surfaces as a decode error, not as a LadderError.
        print(f"export-ladder: FAILED: {manifest or DEFAULT_MANIFEST}", file=err)
        print(f"  {type(error).__name__}: {error}", file=err)
        print("  nothing was written; nothing was overwritten", file=err)
        return EXIT_CONFIG_ERROR

    print("", file=out)
    print(format_ladder(report), file=out)

    ok = all(row["sample_status"] == "SUCCESS" for row in report["summary"])

    return EXIT_OK if ok else EXIT_INCOMPLETE


__all__ = [
    "DEFAULT_MANIFEST",
    "DEFAULT_OUTPUT_DIR",
    "DEFAULT_REFERENCE",
    "EXIT_CONFIG_ERROR",
    "EXIT_INCOMPLETE",
    "EXIT_OK",
    "format_ladder",
    "run_export_ladder",
]
