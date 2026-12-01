"""Each domain page describes the tables its template builds, and its code runs.

``docs/domains.md``, the overview of every template, lists each template's
tables and columns as built, and its code runs too.

A page's ``| Table | Columns |`` tables list what the page's sentence template
generates; an ``| Example table | Columns |`` table lists what the page's
runnable example builds. Every Python block on a page runs, in order, in one
namespace, as a reader pasting them into one session would run them. A
block preceded by a ``<!-- stranger: skip ... -->`` comment is a fragment and
is not run.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

import pytest

import misata

ROOT = Path(__file__).resolve().parents[1]
PAGES = sorted((ROOT / "docs" / "domains").glob("*.md"))

_spec = importlib.util.spec_from_file_location("snapshot_goldens", ROOT / "tools" / "snapshot_goldens.py")
SNAPSHOT = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SNAPSHOT)

# The runnable example each page's ``Example table`` describes.
EXAMPLES = {"healthcare": ROOT / "examples" / "healthcare_hospital.py"}

_TABLE = re.compile(r"^\| (Table|Example table) \| Columns \|\n\|:--\|:--\|\n((?:\|.*\|\n)+)", re.M)
_ROW = re.compile(r"^\| `(\w+)` \|(.*)\|$")
_PYTHON = re.compile(r"^```python\n(.*?)^```", re.M | re.S)
_SKIP = "stranger: skip"


def column_tables(text: str) -> Iterator[Tuple[str, str, List[str]]]:
    """``(kind, table, columns)`` for each row of each column table on a page."""
    for match in _TABLE.finditer(text):
        for line in match.group(2).splitlines():
            row = _ROW.match(line)
            assert row, f"unreadable column-table row: {line}"
            yield match.group(1), row.group(1), re.findall(r"`(\w+)`", row.group(2))


def python_blocks(text: str) -> Iterator[Tuple[int, str]]:
    """``(line, source)`` of each Python block a reader would run."""
    for match in _PYTHON.finditer(text):
        before = text[:match.start()].rstrip("\n").rsplit("\n", 1)[-1]
        if _SKIP in before:
            continue
        yield text.count("\n", 0, match.start()) + 2, match.group(1)


def _example_columns(path: Path) -> Dict[str, List[str]]:
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _, tables = module.build()
    finally:
        sys.path.remove(str(path.parent))
    return {name: list(frame.columns) for name, frame in tables.items()}


def _template_columns(domain: str) -> Dict[str, List[str]]:
    tables = misata.generate(SNAPSHOT.SENTENCES[domain], rows=60, seed=42)
    return {name: list(frame.columns) for name, frame in tables.items()}


TEMPLATE_PAGES = [p for p in PAGES if p.stem in SNAPSHOT.SENTENCES]


def test_every_template_has_a_page():
    assert {p.stem for p in TEMPLATE_PAGES} == set(SNAPSHOT.SENTENCES)


@pytest.mark.parametrize("page", TEMPLATE_PAGES, ids=lambda p: p.stem)
def test_column_tables_name_only_columns_that_are_built(page: Path):
    text = page.read_text(encoding="utf-8")
    rows = list(column_tables(text))
    assert any(kind == "Table" for kind, _, _ in rows), "the page has no column table"
    built = {"Table": _template_columns(page.stem)}
    if any(kind == "Example table" for kind, _, _ in rows):
        built["Example table"] = _example_columns(EXAMPLES[page.stem])
    absent = [f"{kind}: {table}.{column}" if table in built[kind] else f"{kind}: table {table}"
              for kind, table, columns in rows for column in columns
              if table not in built[kind] or column not in built[kind][table]]
    assert not absent, f"{page.name} names what is not built: {sorted(set(absent))}"
    listed = {table for kind, table, _ in rows if kind == "Table"}
    assert listed == set(built["Table"]), f"{page.name} lists {sorted(listed)}"


@pytest.mark.parametrize("page", [*PAGES, ROOT / "docs" / "domains.md"], ids=lambda p: p.stem)
def test_python_blocks_run(page: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    namespace: dict = {"__name__": f"docs_{page.stem.replace('-', '_')}"}
    for line, source in python_blocks(page.read_text(encoding="utf-8")):
        code = compile(source, f"{page.relative_to(ROOT)}:{line}", "exec")
        exec(code, namespace)


_OVERVIEW = ROOT / "docs" / "domains.md"
_SECTION = re.compile(r"^## (.+)$", re.M)
_KEY_TABLE = re.compile(r"^\| Table \| Key columns \|\n\|:--\|:--\|\n((?:\|.*\|\n)+)", re.M)


def overview_sections() -> Dict[str, str]:
    """The text of each template's section of ``docs/domains.md``, by template."""
    text = _OVERVIEW.read_text(encoding="utf-8")
    heads = list(_SECTION.finditer(text))
    out = {}
    for head, nxt in zip(heads, heads[1:] + [None]):
        key = re.sub(r"[^a-z]", "", head.group(1).split("/")[0].lower())
        key = {"socialmedia": "social"}.get(key, key)
        if key in SNAPSHOT.SENTENCES:
            out[key] = text[head.end():nxt.start() if nxt else len(text)]
    return out


def test_the_overview_has_a_section_per_template():
    assert set(overview_sections()) == set(SNAPSHOT.SENTENCES)


@pytest.mark.parametrize("domain", sorted(SNAPSHOT.SENTENCES))
def test_the_overview_lists_what_each_template_builds(domain: str):
    section = overview_sections()[domain]
    match = _KEY_TABLE.search(section)
    assert match, f"{domain} has no column table"
    rows = {}
    for line in match.group(1).splitlines():
        row = _ROW.match(line)
        assert row, f"unreadable row: {line}"
        rows[row.group(1)] = re.findall(r"`(\w+)`", row.group(2))
    built = _template_columns(domain)
    absent = [f"{t}.{c}" for t, cols in rows.items() for c in cols
              if t not in built or c not in built[t]]
    assert not absent, f"{domain} names what is not built: {absent}"
    assert set(rows) == set(built), f"{domain} lists {sorted(rows)}, builds {sorted(built)}"
    tables_line = re.search(r"^\*\*Tables:\*\* (.*)$", section, re.M)
    assert tables_line and set(re.findall(r"`(\w+)`", tables_line.group(1))) == set(built)
