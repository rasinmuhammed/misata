"""The schema files under ``spec/`` are the single source of the format.

``schema/`` mirrors them at the URL editors fetch, the wheel carries them as
package data, and a source checkout reads them from ``spec/`` directly.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from misata import _schemas
from misata.yaml_schema import JSON_SCHEMA_URL

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "spec"
MIRROR = ROOT / "schema"
SCHEMA_FILES = ("misata.schema.json", "rule-pack.schema.json", "cli-envelope.schema.json")


def _sync(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(ROOT / "tools" / "sync_spec.py"), *map(str, args)],
                          capture_output=True, text=True, cwd=ROOT)


@pytest.mark.parametrize("name", SCHEMA_FILES)
def test_every_schema_loads(name):
    assert _schemas.load(name)["$schema"].startswith("https://json-schema.org/")


def test_the_published_identity_is_unchanged():
    assert _schemas.load("misata.schema.json")["$id"] == JSON_SCHEMA_URL


def test_a_missing_schema_names_where_to_fetch_it():
    with pytest.raises(FileNotFoundError, match="raw.githubusercontent.com"):
        _schemas.load("absent.schema.json")


def test_the_mirror_matches_spec():
    done = _sync("--check")
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_drifted_mirror_fails_the_check(tmp_path):
    spec, mirror = tmp_path / "spec", tmp_path / "schema"
    shutil.copytree(SPEC, spec)
    shutil.copytree(MIRROR, mirror)
    assert _sync("--check", "--spec", spec, "--mirror", mirror).returncode == 0

    edited = mirror / "misata.schema.json"
    edited.write_text(edited.read_text(encoding="utf-8").replace('"title"', '"Title"', 1),
                      encoding="utf-8")
    done = _sync("--check", "--spec", spec, "--mirror", mirror)
    assert done.returncode == 1
    assert "misata.schema.json" in done.stdout

    assert _sync("--write", "--spec", spec, "--mirror", mirror).returncode == 0
    assert _sync("--check", "--spec", spec, "--mirror", mirror).returncode == 0


def test_the_versioned_copy_differs_from_spec_only_in_its_identity():
    current = json.loads((SPEC / "misata.schema.json").read_text(encoding="utf-8"))
    v1 = json.loads((SPEC / "v1" / "misata.schema.json").read_text(encoding="utf-8"))
    assert v1.pop("$id") == JSON_SCHEMA_URL.replace("schema/misata", "spec/v1/misata")
    current.pop("$id")
    assert v1 == current


def test_a_stale_versioned_copy_fails_the_check(tmp_path):
    spec, mirror = tmp_path / "spec", tmp_path / "schema"
    shutil.copytree(SPEC, spec)
    shutil.copytree(MIRROR, mirror)
    (spec / "v1" / "misata.schema.json").unlink()
    done = _sync("--check", "--spec", spec, "--mirror", mirror)
    assert done.returncode == 1
    assert "v1" in done.stdout


def test_the_package_commits_no_schema_copy():
    listed = subprocess.run(["git", "ls-files", "misata/_schemas"], capture_output=True,
                            text=True, cwd=ROOT, check=True).stdout.split()
    assert [p for p in listed if p.endswith(".json")] == []


@pytest.mark.slow
def test_the_wheel_built_from_the_sdist_carries_every_schema(tmp_path):
    """The sdist carries spec/, and the wheel built from it packages the schemas."""
    pytest.importorskip("build")
    done = subprocess.run([sys.executable, "-m", "build", "--outdir", str(tmp_path), str(ROOT)],
                          capture_output=True, text=True, cwd=tmp_path)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]

    sdist = tarfile.open(next(tmp_path.glob("misata-*.tar.gz")))
    in_sdist = {name.split("/", 1)[1] for name in sdist.getnames() if "/" in name}
    wheel = set(zipfile.ZipFile(next(tmp_path.glob("misata-*.whl"))).namelist())
    for name in SCHEMA_FILES:
        assert f"spec/{name}" in in_sdist
        assert f"misata/_schemas/{name}" in wheel


def _descriptions(node, where=""):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "description" and isinstance(value, str):
                yield where, value
            else:
                yield from _descriptions(value, f"{where}/{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _descriptions(value, f"{where}/{index}")


NARRATION = re.compile(r"used to|previously|before this|was refused|until now|no longer|"
                       r"``|::|\b0\.\d+\.\d+|\bthe old\b", re.IGNORECASE)


@pytest.mark.parametrize("name", SCHEMA_FILES)
def test_every_description_says_what_the_field_does_now(name):
    found = [(where, text[:80]) for where, text in _descriptions(_schemas.load(name))
             if NARRATION.search(text) or "\n" in text]
    assert found == []


def test_a_stray_copy_in_the_package_never_shadows_spec(tmp_path):
    stray = Path(_schemas.__file__).parent / "misata.schema.json"
    assert not stray.exists()
    stray.write_text('{"$id": "stale"}', encoding="utf-8")
    try:
        assert _schemas.load("misata.schema.json")["$id"] == JSON_SCHEMA_URL
    finally:
        stray.unlink()
