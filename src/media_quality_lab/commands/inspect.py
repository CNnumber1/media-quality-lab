"""``inspect`` - run a profile over the input directory.

This is the command that replaces reading ``config/quality_rules.json``. It
requires ``--profile`` on purpose: a default would be a silent fallback, and the
whole point of S1-3.3 is that the executed rule set is always the one somebody
named.

The JSON report is the normative output. Exit codes are:

* ``0`` - inspected and nothing failed;
* ``1`` - inspected and something failed a criterion;
* ``2`` - the command or the profile was wrong, or there was nothing to inspect;
* ``3`` - the inspection did not complete (missing toolchain, blocked or failed
  checks, a rule this build cannot execute).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TextIO

from media_quality_lab.inspection.runner import (
    EXIT_CONFIG_ERROR,
    EXIT_INCOMPLETE,
    EXIT_OK,
    InspectionError,
    InspectionOutcome,
    inspect_directory,
)
from media_quality_lab.inspection.silence_coverage import collect_silence_coverage
from media_quality_lab.inspection.verdict import run_judgement
from media_quality_lab.paths import INPUT_DIR, OUTPUT_DIR
from media_quality_lab.rules.loader import ProfileError

REPORT_FILENAME = "run_report.json"


def run_inspect(
    *,
    profile_path: str | Path,
    input_dir: str | Path | None = None,
    output_dir: str | Path | None = None,
    run_id: str | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Inspect ``input_dir`` with ``profile_path`` and write the JSON report."""
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    reports_root = Path(output_dir) if output_dir else OUTPUT_DIR

    try:
        outcome = inspect_directory(
            profile_path=profile_path,
            input_dir=input_dir or INPUT_DIR,
            run_id=run_id,
        )
    except ProfileError as error:
        print(f"inspect: FAILED: {error}", file=err)
        return EXIT_CONFIG_ERROR
    except InspectionError as error:
        print(f"inspect: FAILED: {error.message}", file=err)
        return error.exit_code
    except Exception as error:  # noqa: BLE001 - the toolchain raises its own hierarchy
        print(f"inspect: FAILED: {type(error).__name__}: {error}", file=err)
        return EXIT_INCOMPLETE

    try:
        report_path = _write_report(outcome, reports_root)
    except OSError as error:
        # The inspection finished but its result could not be handed over. A
        # caller reading only the exit code must not be told the run completed,
        # and an uncaught traceback would report 1 - "inspected and failed" -
        # which is the wrong story entirely.
        print(f"inspect: FAILED: cannot write run report: {error}", file=err)
        return EXIT_INCOMPLETE

    _print_summary(outcome, report_path, out)
    return outcome.exit_code


def _write_report(outcome: InspectionOutcome, reports_root: Path) -> Path:
    run_id = outcome.report.context.run_id
    run_dir = reports_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    report_path = run_dir / REPORT_FILENAME
    report_path.write_text(
        json.dumps(outcome.report.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report_path


def _print_summary(outcome: InspectionOutcome, report_path: Path, out: TextIO) -> None:
    report = outcome.report
    context = report.context
    coverage = report.coverage
    findings = outcome.findings_by_severity

    print(f"run: {context.run_id}", file=out)
    print(
        "profile: "
        f"{context.profile_ref.profile_id} {context.profile_ref.profile_version} "
        f"(sha256 {context.profile_ref.profile_sha256[:12]}…)",
        file=out,
    )
    print(f"effective_config_sha256: {context.effective_config_sha256}", file=out)
    print(
        f"assets: {len(report.assets)}  execution: {report.execution_status.value}  "
        f"verdict: {report.quality_verdict.value}",
        file=out,
    )
    # Human-readable only: which kind of "not_evaluated" this is. The JSON report
    # keeps schema 1.0, where the status is normative and the reason is not.
    print(f"verdict_reason: {run_judgement(report.assets).reason.value}", file=out)
    print(
        "checks: planned {planned} completed {completed} failed {failed} "
        "not_applicable {not_applicable} blocked {blocked} unsupported {unsupported}".format(
            **coverage.to_dict()
        ),
        file=out,
    )
    print(
        f"findings: error {findings['error']} warning {findings['warning']} "
        f"info {findings['info']}",
        file=out,
    )
    # Human-readable only, and deliberately outside the report: the silence check
    # already records these numbers per asset, but a reader has to sum them by
    # hand to see that silence was (or was not) fully measurable (G18). Absent
    # when the run never completed an ``audio.silence`` check that reports them -
    # printing 0 / 0 there would claim a completeness nothing measured.
    silence_coverage = collect_silence_coverage(report)
    if silence_coverage is not None:
        print(silence_coverage.render(), file=out)
    if report.warnings:
        print("warnings:", file=out)
        for warning in report.warnings:
            print(f"- {warning}", file=out)
    print(f"report: {report_path}", file=out)


__all__ = ["EXIT_OK", "REPORT_FILENAME", "run_inspect"]
