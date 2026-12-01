"""Misata's own code reads every name from its home, never a deprecated alias.

Names that left the top level (see ``misata._tiers``) still resolve there
with a ``MisataDeprecationWarning``. The library, its CLI, its MCP server and
its examples must never trigger that warning themselves: a user who turns it
into an error should only ever see it for their own code.

The run-time checks start a fresh interpreter for each entry point, since the
package warns about a name once per process. The static checks read the
package source: code through its syntax tree, and docstrings and generated
code through their text, since both are copied by readers.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Iterator, List, Tuple

import pytest

import misata
from misata._tiers import EXPERIMENTAL, INTERNAL, NOT_AT_ROOT

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGE = REPO_ROOT / "misata"
EXAMPLES = REPO_ROOT / "examples"

#: Every name that resolves at the top level only with a deprecation warning.
MOVED = frozenset(name for name, (module, _) in {**EXPERIMENTAL, **INTERNAL}.items()
                  if module != "misata" and name not in NOT_AT_ROOT)

#: Files that name the moved paths on purpose: the tier table and the package
#: that resolves and warns about them.
TIER_SOURCES = {PACKAGE / "_tiers.py", PACKAGE / "__init__.py"}

#: Text every deprecation warning carries, to catch one an entry point swallowed.
WARNING_TEXT = "is deprecated at the top level"

#: Scripts the examples test leaves out (tests/test_examples_run.py).
SKIPPED_EXAMPLES = {"provider_bakeoff.py"}

SMALL_SCHEMA = {
    "customers": {
        "__rows__": 30,
        "customer_id": {"type": "integer", "primary_key": True},
        "segment": {"type": "categorical", "choices": ["smb", "mid", "enterprise"]},
    },
    "orders": {
        "__rows__": 120,
        "order_id": {"type": "integer", "primary_key": True},
        "customer_id": {"type": "foreign_key", "foreign_key": {"table": "customers",
                                                               "column": "customer_id"}},
        "amount": {"type": "float", "min": 5, "max": 500},
    },
}


def test_moved_names_are_the_package_table():
    assert MOVED == frozenset(misata._MOVED)


# ---------------------------------------------------------------------------
# Run time: each entry point in a fresh interpreter with the warning an error
# ---------------------------------------------------------------------------


def _run(args: List[str], cwd: Path, timeout: int = 180) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    # ``-W`` resolves the category before site-packages path hooks run, so
    # the package must be importable from PYTHONPATH for the filter to apply.
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(REPO_ROOT),
                                                      env.get("PYTHONPATH")]))
    env["MPLBACKEND"] = "Agg"
    env.pop("PYTHONWARNINGS", None)
    return subprocess.run(
        [sys.executable, "-W", "error::misata.errors.MisataDeprecationWarning", *args],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout,
    )


def _assert_clean(result: subprocess.CompletedProcess, what: str,
                  exit_codes: Tuple[int, ...] = (0,)) -> None:
    output = result.stdout + result.stderr
    assert (result.returncode in exit_codes and WARNING_TEXT not in output
            and "Traceback" not in output), (
        f"{what} exited {result.returncode}:\n"
        f"--- stdout ---\n{result.stdout[-3000:]}\n--- stderr ---\n{result.stderr[-3000:]}"
    )


def test_the_warning_filter_reaches_the_subprocess(tmp_path):
    """The filter must turn a top-level read into an error, or the checks below prove nothing."""
    result = _run(["-c", "import misata; misata.mimic"], tmp_path)
    assert result.returncode != 0
    assert "MisataDeprecationWarning" in result.stderr


def test_cli_help(tmp_path):
    _assert_clean(_run(["-m", "misata.cli", "--help"], tmp_path), "misata --help")


def test_cli_story_generate_with_attestation(tmp_path):
    out = tmp_path / "out"
    result = _run(["-m", "misata.cli", "generate", "--story",
                   "A SaaS company with 200 customers", "--seed", "1",
                   "-o", str(out), "--attest"], tmp_path)
    # The run must reach the certificate; whether every invariant holds is the
    # attestation's own verdict (exit 1 reports a failed one), not this test's.
    _assert_clean(result, "misata generate --story ... --attest", exit_codes=(0, 1))
    assert (out / "attestation.intoto.json").exists()


def test_cli_explain(tmp_path):
    spec = EXAMPLES / "accounting_statements.yaml"
    _assert_clean(_run(["-m", "misata.cli", "explain", str(spec)], tmp_path),
                  "misata explain")


MCP_SCRIPT = textwrap.dedent("""
    import json, sys, warnings
    from pathlib import Path

    from misata.errors import MisataDeprecationWarning

    root = Path(sys.argv[1])
    schema = json.loads(sys.argv[2])
    yaml_text = Path(sys.argv[3]).read_text()

    with warnings.catch_warnings(record=True) as caught:
        # Recorded rather than raised: the tools return every exception as a
        # structured error, which would hide a raised warning.
        warnings.simplefilter("always", MisataDeprecationWarning)
        from misata.mcp import server as s

        data = str(root / "data")
        results = {
            "list_domains": s.list_domains(),
            "preview_story": s.preview_story("A SaaS company with 200 customers", rows=200),
            "inspect_schema": s.inspect_schema("An ecommerce store with 300 orders", rows=300),
            "generate_dataset": s.generate_dataset("A fintech with 200 customers", rows=200,
                                                   seed=1, output_dir=str(root / "story")),
            "generate_from_schema": s.generate_from_schema(schema, seed=1, output_dir=data),
            "explain_schema": s.explain_schema(schema, seed=1),
            "attest_dataset": s.attest_dataset(data, schema, seed=1),
            "validate_yaml": s.validate_yaml(yaml_text),
            "audit_dataset": s.audit_dataset(data),
            "check_realism": s.check_realism(data),
            "validate_domain": s.validate_domain(data, "financial"),
            "list_rules": s.list_rules(),
        }

    deprecations = [str(w.message) for w in caught
                    if issubclass(w.category, MisataDeprecationWarning)]
    failed = sorted(name for name in ("generate_from_schema", "explain_schema",
                                      "attest_dataset", "validate_yaml")
                    if results[name].get("ok") is False or results[name].get("valid") is False)
    print(json.dumps({"deprecations": deprecations, "failed": failed}))
""")


def test_mcp_tools(tmp_path):
    pytest.importorskip("mcp")
    pytest.importorskip("jsonschema")
    import json

    script = tmp_path / "mcp_probe.py"
    script.write_text(MCP_SCRIPT)
    result = _run([str(script), str(tmp_path), json.dumps(SMALL_SCHEMA),
                   str(EXAMPLES / "accounting_statements.yaml")], tmp_path, timeout=300)
    assert result.returncode == 0, result.stderr[-3000:]
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report == {"deprecations": [], "failed": []}


def _example_scripts() -> List[Path]:
    return sorted(p for p in EXAMPLES.glob("*.py") if p.name not in SKIPPED_EXAMPLES)


@pytest.mark.parametrize("script", _example_scripts(), ids=lambda p: p.name)
def test_example_scripts(script, tmp_path):
    _assert_clean(_run([str(script)], tmp_path), script.name)


# ---------------------------------------------------------------------------
# Source: no reader of a moved name inside the package
# ---------------------------------------------------------------------------


#: Code shipped or run beside the package: the pytest plugin and the tools.
COMPANION_CODE = ("misata_pytest", "tools")

#: Pages readers copy from. The changelog and the tier reference name the old
#: spellings on purpose, and design records describe the code as it was.
READER_PAGES = ("*.md", "plugin/**/*.md", "notebooks/*.ipynb", "docs/**/*.md", "examples/**/*.md")
PAGES_NAMING_OLD_SPELLINGS = {"CHANGELOG.md", "docs/reference/api-tiers.md"}


def _package_files() -> Iterator[Path]:
    for path in sorted(PACKAGE.rglob("*.py")):
        if path not in TIER_SOURCES:
            yield path
    for folder in COMPANION_CODE:
        yield from sorted((REPO_ROOT / folder).rglob("*.py"))


def _reader_pages() -> Iterator[Path]:
    for pattern in READER_PAGES:
        for path in sorted(REPO_ROOT.glob(pattern)):
            name = path.relative_to(REPO_ROOT).as_posix()
            if name not in PAGES_NAMING_OLD_SPELLINGS and not name.startswith("docs/superpowers/"):
                yield path


def _module_package(path: Path) -> List[str]:
    """The dotted package a file's relative imports resolve against."""
    parts = list(path.relative_to(REPO_ROOT).with_suffix("").parts)
    return parts[:-1] if parts[-1] != "__init__" else parts[:-1]


def _imported_from(node: ast.ImportFrom, path: Path) -> str:
    if not node.level:
        return node.module or ""
    package = _module_package(path)
    base = package[: len(package) - node.level + 1]
    return ".".join(base + ([node.module] if node.module else []))


def _package_aliases(tree: ast.AST) -> set:
    """Local names bound to the ``misata`` package by ``import`` statements."""
    aliases = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname is None and alias.name.split(".")[0] == "misata":
                    aliases.add("misata")
                elif alias.name == "misata":
                    aliases.add(alias.asname)
    return aliases


def _code_reads(path: Path) -> Iterator[Tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    aliases = _package_aliases(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and _imported_from(node, path) == "misata":
            for alias in node.names:
                if alias.name in MOVED:
                    yield node.lineno, f"from misata import {alias.name}"
        elif (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
              and node.value.id in aliases and node.attr in MOVED):
            yield node.lineno, f"{node.value.id}.{node.attr}"


_ATTRIBUTE_TEXT = re.compile(r"\bmisata\.([A-Za-z_]\w*)\b(?![.\w])")
_IMPORT_TEXT = re.compile(r"\bfrom\s+misata\s+import\s+\(?([^)\n]*)")


def _text_reads(path: Path) -> Iterator[Tuple[int, str]]:
    """Moved names in string literals: docstring examples, messages, generated code."""
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        for match in _ATTRIBUTE_TEXT.finditer(node.value):
            if match.group(1) in MOVED:
                yield node.lineno, f"misata.{match.group(1)}"
        for match in _IMPORT_TEXT.finditer(node.value):
            for item in match.group(1).split(","):
                name = item.strip().split(" as ")[0].strip()
                if name in MOVED:
                    yield node.lineno, f"from misata import {name}"


def _offenders(reader) -> List[str]:
    return [f"{path.relative_to(REPO_ROOT)}:{line}: {what}"
            for path in _package_files() for line, what in reader(path)]


def test_package_code_reads_no_moved_name_from_the_top_level():
    assert _offenders(_code_reads) == []


def test_package_text_shows_no_moved_name_at_the_top_level():
    assert _offenders(_text_reads) == []


def _page_reads(path: Path) -> Iterator[Tuple[int, str]]:
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        for match in _ATTRIBUTE_TEXT.finditer(line):
            if match.group(1) in MOVED:
                yield number, f"misata.{match.group(1)}"
        for match in _IMPORT_TEXT.finditer(line):
            for item in match.group(1).split(","):
                name = item.strip().split(" as ")[0].strip()
                if name in MOVED:
                    yield number, f"from misata import {name}"


def test_reader_pages_show_no_moved_name_at_the_top_level():
    offenders = [f"{path.relative_to(REPO_ROOT)}:{line}: {what}"
                 for path in _reader_pages() for line, what in _page_reads(path)]
    assert offenders == []


def test_the_source_checks_see_a_planted_read(tmp_path, monkeypatch):
    """Both readers flag each spelling, so an empty result above means something."""
    planted = PACKAGE / "sub" / "planted.py"
    source = textwrap.dedent('''
        """Example::

            from misata import mimic
            misata.DataSimulator(config)
        """
        import misata
        import misata.schema as sch
        from misata import DataSimulator, generate
        from .. import validate_domain
        misata.from_dict_schema({})
        misata.generate("x")
    ''')
    monkeypatch.setattr(Path, "read_text", lambda self, encoding=None: source)
    code = sorted(what for _, what in _code_reads(planted))
    text = sorted(what for _, what in _text_reads(planted))
    assert code == ["from misata import DataSimulator", "from misata import validate_domain",
                    "misata.from_dict_schema"]
    assert text == ["from misata import mimic", "misata.DataSimulator"]
