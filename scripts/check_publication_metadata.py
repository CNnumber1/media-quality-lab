#!/usr/bin/env python3
"""Reject publication metadata that a text editor injects into Markdown files.

Some editors stamp a YAML block at the top of a document and a one-line notice at
the bottom when they help write it. Both are artefacts of the tool, not of the
repository, and they do not belong in a commit: they say nothing about the
content, they churn the diff, and they travel into every downstream copy.

The check is deliberately narrow. It looks for the *shape* of that stamp - a
known field name at the head of the file, or the closing notice at the tail - and
not for the words "AI" or "AIGC" anywhere in the body. An architecture document
may discuss generative media for pages at a time; it must not be flagged for it.

Two entry points share this implementation:

* ``python scripts/check_publication_metadata.py`` - CI and manual runs.
* ``.pre-commit-config.yaml`` - the same script, run before a commit lands.

Exit codes: 0 when clean, 1 when a file carries the stamp, 2 when the invocation
itself is wrong.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

#: Field names the stamping editors write at the head of a Markdown file. Compared
#: case-insensitively and with all whitespace removed, so ``Content Producer`` and
#: ``contentproducer`` are the same violation.
PUBLICATION_FIELDS = frozenset(
    {
        "aigc",
        "label",
        "contentproducer",
        "produceid",
        "reservedcode1",
        "contentpropagator",
        "propagateid",
        "reservedcode2",
    }
)

#: The sentence appended below the content. Matched on the whitespace-stripped,
#: lowercased line so that ``（内容由 AI 生成，仅供参考）`` and
#: ``(内容由AI生成, 仅供参考)`` are both caught while prose about AI is not.
TRAILING_NOTICE = "内容由ai生成"

#: How far into the file the header stamp may appear. Editors put it first; a
#: document that mentions these words in its body is out of scope by design.
HEADER_LINES = 20

#: How many non-empty lines at the end of the file may hold the notice.
TRAILER_LINES = 3

DEFAULT_ROOTS = ("README.md", "CHANGELOG.md", "docs", "profiles", "schemas")
SKIP_DIRECTORIES = frozenset(
    {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".pytest_tmp", "node_modules"}
)


@dataclass(frozen=True)
class Violation:
    path: Path
    line: int
    detail: str

    def render(self, root: Path) -> str:
        try:
            shown = self.path.relative_to(root)
        except ValueError:
            shown = self.path
        return f"{shown}:{self.line}: {self.detail}"


def _normalise(line: str) -> str:
    """Strip decoration that editors vary: BOM, bullets, backticks, emphasis."""
    text = line.lstrip("\ufeff").strip()
    text = text.strip("*`_ ")
    return text


def _compact(text: str) -> str:
    """Drop every space and quote so formatting differences cannot hide a field."""
    return "".join(character for character in text if not character.isspace()).strip(
        "\"'"
    ).lower()


def _header_field(line: str) -> str | None:
    """Return the offending field name if this line is ``field: value``."""
    compact = _compact(_normalise(line))
    if not compact:
        return None
    for separator in (":", "："):
        if separator in compact:
            key = compact.split(separator, 1)[0].strip("\"'")
            if key in PUBLICATION_FIELDS:
                return key
            return None
    return None


def _looks_like_trailing_notice(line: str) -> bool:
    compact = _compact(_normalise(line))
    if TRAILING_NOTICE not in compact:
        return False
    return "仅供参考" in compact or "forreferenceonly" in compact


def scan_markdown(path: Path) -> list[Violation]:
    """Check one Markdown file for the injected header stamp and trailing notice."""
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as error:  # pragma: no cover - unreadable file is a real failure
        return [Violation(path, 0, f"cannot be read: {error}")]

    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    violations: list[Violation] = []

    header_hits: list[tuple[int, str]] = []
    for index, line in enumerate(lines[:HEADER_LINES], start=1):
        field = _header_field(line)
        if field is not None:
            header_hits.append((index, field))

    # A stamp is a *block*, and the fields it carries are the ones an editor owns.
    # A single generic field name is not enough: a document may legitimately open a
    # sentence with "Label: ...". The signature is either the AIGC field itself or
    # at least two editor-specific fields standing together.
    distinct = {field for _, field in header_hits}
    if "aigc" in distinct or len(distinct) >= 2:
        for index, field in header_hits:
            violations.append(
                Violation(path, index, f"publication metadata field '{field}' at the head")
            )

    non_empty = [(index, line) for index, line in enumerate(lines, start=1) if line.strip()]
    for index, line in non_empty[-TRAILER_LINES:]:
        if _looks_like_trailing_notice(line):
            violations.append(Violation(path, index, "generated-content notice at the tail"))

    return violations


def iter_markdown(roots: list[Path]) -> list[Path]:
    """Expand the requested roots into Markdown files, skipping generated trees."""
    found: list[Path] = []
    for root in roots:
        if root.is_file():
            found.append(root)
            continue
        if not root.is_dir():
            continue
        for candidate in sorted(root.rglob("*.md")):
            if SKIP_DIRECTORIES & set(candidate.parts):
                continue
            found.append(candidate)
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reject editor-injected publication metadata in Markdown files.",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help=(
            "Files or directories to check. Defaults to the repository documents; "
            "pre-commit passes the staged file names."
        ),
    )
    parser.add_argument(
        "--root",
        default=".",
        help="Repository root used to shorten reported paths (default: current directory).",
    )
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    requested = [Path(item) for item in args.paths] if args.paths else [
        root / name for name in DEFAULT_ROOTS
    ]
    targets = [path for path in iter_markdown(requested) if path.suffix.lower() == ".md"]

    if not targets:
        print("publication-metadata: no Markdown files to check", file=sys.stderr)
        return 0

    violations = [violation for path in targets for violation in scan_markdown(path)]
    if violations:
        print("publication-metadata: editor metadata found in committed documents", file=sys.stderr)
        for violation in violations:
            print(f"  {violation.render(root)}", file=sys.stderr)
        print(
            "Remove the injected YAML block at the head and the notice at the tail. "
            "Both come from the editor, not from the document.",
            file=sys.stderr,
        )
        return 1

    print(f"publication-metadata: {len(targets)} Markdown file(s) clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
