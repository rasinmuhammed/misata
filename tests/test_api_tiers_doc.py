"""The API tier reference is rendered from the tier tables, and the pages readers
copy from read every name from its current home.

A name that left the top level still resolves there with a deprecation
warning, so an example written against the old spelling keeps running and
keeps steering readers to it. These tests hold the README, the quickstart,
AGENTS.md and ``docs/`` to the homes in :mod:`misata._tiers`.
"""

from __future__ import annotations

import ast
import re
import sys
import textwrap
from pathlib import Path
from typing import Iterator, List, Set, Tuple

import pytest

import misata

ROOT = Path(__file__).resolve().parent.parent
TIERS_PAGE = ROOT / "docs" / "reference" / "api-tiers.md"

#: Every former top-level name that now warns when read from the package root.
MOVED: Set[str] = set(misata._MOVED)

_FENCE = re.compile(r"^(?P<indent>[ \t]*)```(?P<lang>[\w+-]*)[^\n]*\n(?P<body>.*?)^(?P=indent)```",
                    re.M | re.S)
_PYTHON = {"python", "py", "python3", "pycon"}
_PROMPT = re.compile(r"^(>>>|\.\.\.)( |$)")
_TOP_LEVEL = re.compile(r"(?<![\w.])misata\.(?P<name>\w+)\b(?!\.)")
_FROM_IMPORT = re.compile(r"\bfrom\s+misata\s+import\s+\(?(?P<names>[\w\s,]+)\)?")


#: The files agents read instead of the site, in Markdown with fenced code.
LLMS_FILES = [ROOT / "llms.txt", ROOT / "llms-full.txt", ROOT / "docs" / "llms.txt"]


def _pages() -> List[Path]:
    docs = ROOT / "docs"
    pages = [p for p in docs.rglob("*.md")
             if "superpowers" not in p.relative_to(docs).parts and p != TIERS_PAGE]
    return [ROOT / "README.md", ROOT / "QUICKSTART.md", ROOT / "AGENTS.md", *LLMS_FILES,
            *sorted(pages)]


def _python_blocks(text: str) -> Iterator[Tuple[int, str]]:
    """``(line, source)`` for each fenced Python block, prompts removed."""
    for fence in _FENCE.finditer(text):
        if fence["lang"].lower() not in _PYTHON:
            continue
        body = textwrap.dedent(fence["body"])
        if fence["lang"].lower() == "pycon" or body.lstrip().startswith(">>>"):
            body = "\n".join(_PROMPT.sub("", line) for line in body.splitlines()
                             if _PROMPT.match(line))
        yield text.count("\n", 0, fence.start()) + 2, body


def _package_aliases(tree: ast.AST) -> Set[str]:
    """Local names bound to the ``misata`` package itself."""
    aliases = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases |= {alias.asname or alias.name for alias in node.names
                        if alias.name == "misata"}
    return aliases or {"misata"}


def _moved_reads(source: str) -> List[str]:
    """Moved names a block reads from the package root."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        names = [m["name"] for m in _TOP_LEVEL.finditer(source)]
        names += [n.strip() for m in _FROM_IMPORT.finditer(source) for n in m["names"].split(",")]
        return [name for name in names if name in MOVED]
    aliases = _package_aliases(tree)
    found = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id in aliases and node.attr in MOVED):
            found.append(node.attr)
        elif isinstance(node, ast.ImportFrom) and node.module == "misata" and node.level == 0:
            found += [alias.name for alias in node.names if alias.name in MOVED]
    return found


def _render_tiers_page() -> str:
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import api_tiers
    finally:
        sys.path.pop(0)
    return api_tiers.render()


def test_tier_page_is_rendered_from_the_tier_tables():
    assert TIERS_PAGE.is_file(), "run python tools/api_tiers.py"
    assert TIERS_PAGE.read_text(encoding="utf-8") == _render_tiers_page(), \
        "docs/reference/api-tiers.md is stale: run python tools/api_tiers.py"


def test_tier_page_names_every_tiered_name_once():
    from misata._tiers import CORE, EXPERIMENTAL, INTERNAL

    page = _render_tiers_page()
    rows = re.findall(r"^\| `(\w+)` \|", page, re.M)
    assert sorted(rows) == sorted([*CORE, *EXPERIMENTAL, *INTERNAL])


def test_internal_rows_give_an_import_that_works():
    page = _render_tiers_page()
    imports = re.findall(r"^\| `\w+` \| `(from [\w.]+ import \w+(?: as \w+)?)` \|", page, re.M)
    assert len(imports) == len(misata._tiers.INTERNAL)
    for statement in imports:
        exec(statement, {})


@pytest.mark.parametrize("page", _pages(), ids=lambda p: str(p.relative_to(ROOT)))
def test_python_examples_read_moved_names_from_their_homes(page: Path):
    text = page.read_text(encoding="utf-8")
    stale = [f"line {line}: {name}" for line, source in _python_blocks(text)
             for name in _moved_reads(source)]
    assert not stale, f"{page.relative_to(ROOT)} reads moved names at the top level: {stale}"


@pytest.mark.parametrize("page", _pages(), ids=lambda p: str(p.relative_to(ROOT)))
def test_prose_names_moved_names_by_their_homes(page: Path):
    text = _FENCE.sub("", page.read_text(encoding="utf-8"))
    stale = sorted({m["name"] for m in _TOP_LEVEL.finditer(text) if m["name"] in MOVED})
    assert not stale, f"{page.relative_to(ROOT)} names moved names at the top level: {stale}"


def test_site_llms_txt_is_the_root_llms_txt():
    assert (ROOT / "docs" / "llms.txt").read_text(encoding="utf-8") == \
        (ROOT / "llms.txt").read_text(encoding="utf-8")


def test_the_scan_finds_a_moved_read():
    assert _moved_reads("import misata\nmisata.mimic('a.csv')") == ["mimic"]
    assert _moved_reads("import misata as m\nm.to_parquet(t, 'out')") == ["to_parquet"]
    assert _moved_reads("from misata import (\n    parse,\n    Table,\n)") == ["Table"]
    assert _moved_reads("import misata\nmisata.experimental.mimic('a.csv')") == []
    assert _moved_reads("from misata.experimental import mimic") == []
    assert _moved_reads("misata.preview(<your story>)") == ["preview"]
