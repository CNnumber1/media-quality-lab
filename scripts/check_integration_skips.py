"""Fail when the real-media integration job skipped a test instead of running it.

The integration suite is designed to skip when no FFmpeg/FFprobe pair is
configured, which is right for a developer laptop but wrong for the CI job whose
entire purpose is to exercise real media. Without this check a broken toolchain
step would silently turn that job green while measuring nothing, and the gap it
was added to close would quietly reopen.

The job therefore runs pytest with ``--junitxml`` and this script reads the
report back: zero tests is a failure, and so is any skipped test.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path


def summarise(report: Path) -> tuple[int, int, int, int]:
    """Return ``(tests, skipped, failures, errors)`` summed over every suite."""
    root = ElementTree.parse(report).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    totals = [0, 0, 0, 0]
    for suite in suites:
        for index, key in enumerate(("tests", "skipped", "failures", "errors")):
            totals[index] += int(suite.get(key, "0"))
    return totals[0], totals[1], totals[2], totals[3]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check_integration_skips.py <junit-xml-report>", file=sys.stderr)
        return 2

    report = Path(argv[1])
    if not report.is_file():
        print(f"integration report not found: {report}", file=sys.stderr)
        return 1

    tests, skipped, failures, errors = summarise(report)
    print(
        f"integration report: {tests} test(s), {skipped} skipped, "
        f"{failures} failure(s), {errors} error(s)"
    )

    problems: list[str] = []
    if tests == 0:
        problems.append("no integration test ran at all")
    if skipped:
        problems.append(f"{skipped} integration test(s) skipped instead of running")
    if failures or errors:
        problems.append(f"{failures} failure(s) and {errors} error(s) in the integration suite")

    if problems:
        for problem in problems:
            print(f"::error::{problem}")
        return 1

    print("every integration test ran against real media")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
