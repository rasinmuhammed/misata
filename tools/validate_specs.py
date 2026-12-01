"""Validate every misata.yaml document in the repository against the JSON Schema.

Two kinds of document are checked against ``spec/misata.schema.json``:

- every ``*.yaml`` and ``*.yml`` file whose top level is a mapping with a
  ``tables`` mapping;
- every fenced ``yaml`` block of the same shape in the Markdown files at the
  repository root and under ``docs/`` and ``examples/``.

Each problem is printed as ``path[:block N]: <json pointer>: <message>``.

    python tools/validate_specs.py           # list every document and problem
    python tools/validate_specs.py --check   # exit 1 if any document is invalid
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, List, Optional, Sequence

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError, best_match

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "spec" / "misata.schema.json"

#: Directories never searched: tooling, build output and installed packages.
SKIPPED_DIRS = frozenset({
    ".git", ".github", ".venv", "venv", "node_modules", "build", "dist", "site",
    "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "target", "dbt_packages",
})
#: dbt's own configuration files, which share the extension and never hold a schema.
DBT_FILES = frozenset({"dbt_project.yml", "profiles.yml", "packages.yml",
                       "selectors.yml", "dependencies.yml"})
#: Markdown that is notes, drafts or correspondence rather than documentation.
SKIPPED_MARKDOWN = ("docs/superpowers/", "blog/", "research", "grant-applications/")
MARKDOWN_ROOTS = ("docs", "examples")

FENCE = re.compile(r"^(?P<indent>[ \t]*)(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[^\n`]*)$")


@dataclass(frozen=True)
class Document:
    """One candidate document: a file, or one fenced block of a Markdown file."""

    path: Path
    block: Optional[int]
    data: Any

    def label(self, root: Path) -> str:
        where = self.path.relative_to(root).as_posix()
        return where if self.block is None else f"{where}:block {self.block}"


def _is_spec(data: Any) -> bool:
    return isinstance(data, dict) and isinstance(data.get("tables"), dict)


def _skipped(path: Path, root: Path) -> bool:
    parts = path.relative_to(root).parts
    return any(part in SKIPPED_DIRS or part.endswith(".egg-info") for part in parts[:-1])


def _load_yaml(text: str) -> Any:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        return None


def yaml_blocks(text: str) -> Iterator[str]:
    """The body of every fenced ``yaml`` or ``yml`` block in Markdown ``text``."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        opening = FENCE.match(lines[i])
        i += 1
        if not opening:
            continue
        indent, fence = opening["indent"], opening["fence"]
        language = opening["info"].strip().split(" ", 1)[0].lower()
        body: List[str] = []
        while i < len(lines):
            closing = FENCE.match(lines[i])
            if closing and closing["fence"].startswith(fence) and not closing["info"].strip():
                break
            line = lines[i]
            body.append(line[len(indent):] if line.startswith(indent) else line.lstrip())
            i += 1
        i += 1
        if language in ("yaml", "yml"):
            yield "\n".join(body)


def spec_files(root: Path) -> Iterator[Document]:
    """Every YAML file under ``root`` that holds a misata.yaml document."""
    for pattern in ("*.yaml", "*.yml"):
        for path in sorted(root.rglob(pattern)):
            if path.name in DBT_FILES or _skipped(path, root):
                continue
            data = _load_yaml(path.read_text(encoding="utf-8"))
            if _is_spec(data):
                yield Document(path, None, data)


def markdown_files(root: Path) -> Iterator[Path]:
    """The Markdown files whose examples are checked."""
    yield from sorted(root.glob("*.md"))
    for sub in MARKDOWN_ROOTS:
        for path in sorted((root / sub).rglob("*.md")):
            relative = path.relative_to(root).as_posix()
            if not _skipped(path, root) and not relative.startswith(SKIPPED_MARKDOWN):
                yield path


def doc_blocks(root: Path) -> Iterator[Document]:
    """Every fenced YAML block in the checked Markdown that holds a misata.yaml document."""
    for path in markdown_files(root):
        for number, block in enumerate(yaml_blocks(path.read_text(encoding="utf-8")), 1):
            data = _load_yaml(block)
            if _is_spec(data):
                yield Document(path, number, data)


def documents(root: Path) -> Iterator[Document]:
    yield from spec_files(root)
    yield from doc_blocks(root)


def pointer(error: ValidationError) -> str:
    """The JSON pointer of the failing value, as a URI fragment."""
    escaped = (str(part).replace("~", "~0").replace("/", "~1") for part in error.absolute_path)
    return "#" + "".join(f"/{part}" for part in escaped)


def problems(validator: Draft202012Validator, document: Document) -> List[ValidationError]:
    """The errors in ``document``, each narrowed to its most specific cause."""
    found = []
    for error in validator.iter_errors(document.data):
        found.append(best_match(error.context) if error.context else error)
    return sorted(found, key=lambda e: [str(p) for p in e.absolute_path])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if any document is invalid")
    parser.add_argument("--root", type=Path, default=ROOT, help="repository to search")
    parser.add_argument("--schema", type=Path, default=SCHEMA, help="JSON Schema to validate with")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    validator = Draft202012Validator(json.loads(args.schema.read_text(encoding="utf-8")))
    checked = failed = 0
    for document in documents(root):
        checked += 1
        errors = problems(validator, document)
        failed += bool(errors)
        for error in errors:
            print(f"{document.label(root)}: {pointer(error)}: {error.message}")
    print(f"{checked} documents checked, {failed} invalid.")
    return 1 if args.check and failed else 0


if __name__ == "__main__":
    sys.exit(main())
