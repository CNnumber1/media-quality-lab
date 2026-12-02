"""The publication-hygiene gate has to be trusted, so it is tested like code (S1-3.5).

Two failure modes matter and pull in opposite directions: a gate that misses a
stamp lets the artefact back in, and a gate that flags ordinary prose makes people
switch it off. Both are covered here, together with the formatting variations that
an editor is free to produce.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_publication_metadata.py"


@pytest.fixture(scope="module")
def hygiene():
    spec = importlib.util.spec_from_file_location("check_publication_metadata", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # dataclasses resolve their annotations through sys.modules, so the module has
    # to be registered before it runs.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write(directory: Path, name: str, content: str, *, encoding: str = "utf-8") -> Path:
    target = directory / name
    target.write_text(content, encoding=encoding, newline="")
    return target


def test_a_clean_document_passes(hygiene, tmp_path: Path) -> None:
    document = _write(
        tmp_path,
        "clean.md",
        "# Profile driven inspection\n\n"
        "The engine reads one YAML profile and executes exactly the rules it finds.\n",
    )

    assert hygiene.scan_markdown(document) == []
    assert hygiene.main([str(document), "--root", str(tmp_path)]) == 0


def test_prose_about_ai_is_not_a_publication_stamp(hygiene, tmp_path: Path) -> None:
    """The gate looks for a field, not for a topic - otherwise it would be unusable."""
    document = _write(
        tmp_path,
        "prose.md",
        "# Limitations\n\n"
        "AIGC material is increasingly common in uploads.\n"
        "The lab does not judge whether content was generated; it measures artefacts.\n\n"
        "Label: this sentence merely starts with a word the gate knows.\n",
    )

    assert hygiene.scan_markdown(document) == []


def test_the_yaml_header_stamp_is_rejected(hygiene, tmp_path: Path) -> None:
    document = _write(
        tmp_path,
        "stamped.md",
        "---\n"
        "AIGC:\n"
        "  Label: 1\n"
        "  ContentProducer: editor\n"
        "  ProduceID: abc\n"
        "  ReservedCode1: ''\n"
        "  ContentPropagator: editor\n"
        "  PropagateID: abc\n"
        "  ReservedCode2: ''\n"
        "---\n"
        "\n"
        "# Architecture\n",
    )

    violations = hygiene.scan_markdown(document)
    fields = {violation.detail for violation in violations}
    assert len(violations) >= 8
    assert any("'aigc'" in detail for detail in fields)
    assert any("'contentproducer'" in detail for detail in fields)
    assert any("'propagateid'" in detail for detail in fields)
    assert hygiene.main([str(document), "--root", str(tmp_path)]) == 1


def test_the_trailing_notice_is_rejected(hygiene, tmp_path: Path) -> None:
    document = _write(
        tmp_path,
        "notice.md",
        "# Usage\n\nRun `inspect --profile`.\n\n*（内容由AI生成，仅供参考）*\n",
    )

    violations = hygiene.scan_markdown(document)
    assert [violation.detail for violation in violations] == [
        "generated-content notice at the tail"
    ]
    assert violations[0].line == 5


@pytest.mark.parametrize(
    "header",
    [
        "AIGC:\r\n  Label: 1\r\n",  # CRLF
        "\ufeffAIGC:\n  Label: 1\n",  # byte order mark
        "aigc :\n  label: 1\n",  # lower case with a space before the colon
        "**AIGC:**\n  `Label`: 1\n",  # emphasis and backticks
        "AIGC：\n  Label：1\n",  # full width colon
    ],
)
def test_formatting_variations_do_not_hide_the_stamp(hygiene, tmp_path: Path, header: str) -> None:
    document = _write(tmp_path, "variant.md", f"{header}\n# Title\n", encoding="utf-8-sig")

    violations = hygiene.scan_markdown(document)
    assert violations, "the stamp slipped through a formatting variation"


def test_pre_commit_style_invocation_checks_only_named_files(hygiene, tmp_path: Path) -> None:
    clean = _write(tmp_path, "clean.md", "# Clean\n")
    stamped = _write(tmp_path, "stamped.md", "AIGC:\n  Label: 1\n\n# Title\n")

    assert hygiene.main([str(clean)]) == 0
    assert hygiene.main([str(clean), str(stamped)]) == 1


def test_the_repository_documents_are_clean(hygiene) -> None:
    """The gate is not theoretical: the committed documents must satisfy it today."""
    assert hygiene.main([]) == 0
