"""tools/validate_specs.py checks every misata.yaml document against the JSON Schema."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("jsonschema")

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "validate_specs.py"

VALID = """\
tables:
  people:
    rows: 5
    columns:
      person_id: {type: int, unique: true}
"""
INVALID = """\
tables:
  people:
    rows: 0
    columns:
      person_id: {type: int, unique: true}
"""


def _run(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(TOOL), *map(str, args)],
                          capture_output=True, text=True, cwd=ROOT)


def _fenced(body: str) -> str:
    return f"Some prose.\n\n```python\nx = 1\n```\n\n```yaml\n{body}```\n"


def test_every_document_in_the_repository_is_valid():
    done = _run("--check")
    assert done.returncode == 0, done.stdout + done.stderr
    assert " 0 invalid" in done.stdout


def test_an_invalid_documentation_block_names_its_file_block_and_pointer(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text(_fenced(VALID) + "\n" + _fenced(INVALID))
    done = _run("--check", "--root", tmp_path)
    assert done.returncode == 1
    assert "docs/guide.md:block 2: #/tables/people/rows:" in done.stdout
    assert "block 1" not in done.stdout


def test_an_invalid_spec_file_is_reported(tmp_path):
    (tmp_path / "misata.yaml").write_text(INVALID)
    done = _run("--check", "--root", tmp_path)
    assert done.returncode == 1
    assert "misata.yaml: #/tables/people/rows:" in done.stdout


def test_without_check_problems_are_listed_but_do_not_fail(tmp_path):
    (tmp_path / "misata.yaml").write_text(INVALID)
    done = _run("--root", tmp_path)
    assert done.returncode == 0
    assert "1 invalid" in done.stdout


def test_notes_build_output_and_non_specs_are_not_checked(tmp_path):
    for skipped in ("docs/superpowers/plan.md", "blog/post.md", "research_notes/n.md"):
        path = tmp_path / skipped
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_fenced(INVALID))
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "misata.yaml").write_text(INVALID)
    (tmp_path / "dbt_project.yml").write_text("name: shop\nversion: '1.0'\n")
    (tmp_path / "mkdocs.yml").write_text("site_name: docs\nnav: []\n")
    done = _run("--check", "--root", tmp_path)
    assert done.returncode == 0, done.stdout
    assert "0 documents checked" in done.stdout


def test_an_indented_block_inside_a_list_is_checked(tmp_path):
    indented = "".join(f"   {line}\n" if line else "\n" for line in INVALID.splitlines())
    (tmp_path / "README.md").write_text(f"1. Write it:\n\n   ```yaml\n{indented}   ```\n")
    done = _run("--check", "--root", tmp_path)
    assert done.returncode == 1
    assert "README.md:block 1: #/tables/people/rows:" in done.stdout
