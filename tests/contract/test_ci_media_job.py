"""Guards for the one CI job that is allowed to touch real media.

`docs/characterization/known_gaps.md` G12 recorded that CI never exercised the
real pipeline: no job installed FFmpeg, so all integration tests skipped in every
matrix combination and a broken media chain could not turn a build red. The
`media-integration` job closes that gap, but a job is easy to weaken later -- drop
the FFmpeg install, drop the gate step, let the pytest step skip silently -- and
each of those changes would restore the original blindness without any test
noticing. These tests pin the properties that make the job meaningful.
"""

from __future__ import annotations

import importlib.util
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from types import ModuleType

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
GATE_SCRIPT = REPO_ROOT / "scripts" / "check_integration_skips.py"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _gate_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_integration_skips", GATE_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_media_job_installs_ffmpeg_and_runs_the_integration_suite() -> None:
    job = _workflow()["jobs"]["media-integration"]
    script = "\n".join(step.get("run", "") for step in job["steps"])

    assert "ffmpeg" in script, "the job is pointless without a real media toolchain"
    assert "pytest -m integration" in script, "the job must select the integration suite"
    assert "--junitxml" in script, "the skip gate reads the JUnit report"


def test_the_media_job_fails_when_the_toolchain_is_not_pointed_at_ffmpeg() -> None:
    """The configuration step must run before pytest, and it must be able to fail."""
    job = _workflow()["jobs"]["media-integration"]
    names = [step.get("name", "") for step in job["steps"]]

    configure = next(
        index for index, name in enumerate(names) if name.lower().startswith("point the toolchain")
    )
    run_suite = next(index for index, name in enumerate(names) if "integration suite" in name)
    assert configure < run_suite, "the toolchain has to exist before the suite reads it"

    step = job["steps"][configure]
    assert "write_ci_toolchain.py" in step["run"]
    assert not step.get("continue-on-error"), "a missing FFmpeg must fail the job"


def test_the_skip_gate_runs_even_after_a_failed_suite() -> None:
    job = _workflow()["jobs"]["media-integration"]
    gate = next(
        step for step in job["steps"] if "check_integration_skips.py" in step.get("run", "")
    )
    assert gate.get("if") == "always()", "a failed suite must still be judged for skips"


def _report(tmp_path: Path, *, tests: int, skipped: int) -> Path:
    directory = tmp_path / "report"
    directory.mkdir()
    path = directory / "integration-report.xml"
    ElementTree.ElementTree(
        ElementTree.fromstring(
            f'<testsuites><testsuite name="pytest" tests="{tests}" skipped="{skipped}" '
            'failures="0" errors="0"></testsuite></testsuites>'
        )
    ).write(path, encoding="utf-8")
    return path


def test_the_gate_passes_only_when_every_integration_test_ran(tmp_path: Path) -> None:
    gate = _gate_module()
    passing = _report(tmp_path, tests=13, skipped=0)
    assert gate.main(["check", str(passing)]) == 0


def test_the_gate_fails_when_a_test_skipped_itself(tmp_path: Path) -> None:
    gate = _gate_module()
    skipped = _report(tmp_path, tests=13, skipped=2)
    assert gate.main(["check", str(skipped)]) == 1


def test_the_gate_fails_when_nothing_ran(tmp_path: Path) -> None:
    """A suite that collected nothing is the exact failure mode G12 described."""
    gate = _gate_module()
    empty = _report(tmp_path, tests=0, skipped=0)
    assert gate.main(["check", str(empty)]) == 1


def test_the_gate_refuses_a_missing_report(tmp_path: Path) -> None:
    gate = _gate_module()
    assert gate.main(["check", str(tmp_path / "not-there.xml")]) == 1


@pytest.mark.parametrize("suite_count", [1, 2])
def test_the_gate_sums_every_suite_in_the_report(tmp_path: Path, suite_count: int) -> None:
    gate = _gate_module()
    directory = tmp_path / f"multi{suite_count}"
    directory.mkdir()
    path = directory / "integration-report.xml"
    root = ElementTree.Element("testsuites")
    for _ in range(suite_count):
        ElementTree.SubElement(
            root, "testsuite", tests="4", skipped="1", failures="0", errors="0"
        )
    ElementTree.ElementTree(root).write(path, encoding="utf-8")

    assert gate.summarise(path) == (4 * suite_count, suite_count, 0, 0)
    assert gate.main(["check", str(path)]) == 1
