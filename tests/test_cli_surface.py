"""The ``misata`` command line keeps the commands, options, defaults and help it was recorded with.

The golden is ``tests/golden/cli_surface.json``, one entry per command path.
Regenerate it with ``python tools/snapshot_goldens.py --write`` only when a
change to the command line is intended.
"""

from __future__ import annotations

import importlib.util
import json
from functools import lru_cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((ROOT / "tests" / "golden" / "cli_surface.json").read_text(encoding="utf-8"))


def _load_tool():
    spec = importlib.util.spec_from_file_location("snapshot_goldens", ROOT / "tools" / "snapshot_goldens.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


snapshot = _load_tool()


@lru_cache(maxsize=1)
def _current() -> dict:
    return json.loads(json.dumps(snapshot.cli_surface()))


def test_command_paths_unchanged():
    assert sorted(_current()) == sorted(GOLDEN)


@pytest.mark.parametrize("path", sorted(GOLDEN), ids=sorted(GOLDEN))
def test_cli_surface_unchanged(path: str):
    current = _current().get(path)
    assert current is not None, f"`{path}` is gone from the command line"
    differences = snapshot.describe_command_change(path, GOLDEN[path], current)
    assert current == GOLDEN[path], f"`{path}` changed:\n" + "\n".join(differences)
