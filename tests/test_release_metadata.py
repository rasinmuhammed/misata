"""Release metadata agrees with the code it describes.

The trove classifier, the MCP registry manifest, the CLI reference, the
changelog's deprecations and the stability policy are read by people and tools
that never import Misata, so each is checked here against the package itself.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Iterator, Tuple

import click
import pytest

import misata
from misata import _tiers
from misata.cli import main

if sys.version_info >= (3, 11):
    import tomllib
else:  # pytest depends on tomli below 3.11
    import tomli as tomllib

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
CLI_DOC = (ROOT / "docs" / "cli.md").read_text(encoding="utf-8")


def _load_tool():
    spec = importlib.util.spec_from_file_location("api_tiers", ROOT / "tools" / "api_tiers.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _release(version: str) -> Tuple[int, ...]:
    return tuple(int(part) for part in re.match(r"\d+(?:\.\d+)*", version)[0].split("."))


def _unreleased() -> str:
    return CHANGELOG.split("## Unreleased", 1)[1].split("\n## ", 1)[0]


def _section(text: str, heading: str) -> str:
    return text.split(f"\n### {heading}\n", 1)[1].split("\n### ", 1)[0]


def _leaf_commands(group: click.Group, prefix: str = "") -> Iterator[str]:
    for name, command in group.commands.items():
        path = f"{prefix}{name}"
        if isinstance(command, click.Group):
            yield from _leaf_commands(command, f"{path} ")
        else:
            yield path


def test_pyproject_version_is_the_package_version():
    assert PYPROJECT["project"]["version"] == misata.__version__


def test_classifier_is_not_stable_before_1_0():
    classifiers = PYPROJECT["project"]["classifiers"]
    status = [c for c in classifiers if c.startswith("Development Status ::")]
    if _release(misata.__version__) < (1,):
        assert status == ["Development Status :: 4 - Beta"]
    else:
        assert status == ["Development Status :: 5 - Production/Stable"]


def test_mcp_server_manifest_names_the_package_version():
    manifest = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    assert manifest["version"] == misata.__version__
    assert [p["version"] for p in manifest["packages"]] == [misata.__version__]


@pytest.mark.parametrize("path", sorted(_leaf_commands(main)))
def test_every_command_is_in_the_cli_reference(path):
    assert re.search(rf"\bmisata {re.escape(path)}(?![\w-])", CLI_DOC), \
        f"`misata {path}` is not described in docs/cli.md"


def test_changelog_lists_every_moved_name_under_deprecated():
    deprecated = _section(_unreleased(), "Deprecated")
    experimental = re.search(r"^- \*\*Experimental\*\*.*?(?=^- )", deprecated, re.M | re.S)[0]
    for name, (module, _) in _tiers.EXPERIMENTAL.items():
        if module != "misata" and name not in _tiers.NOT_AT_ROOT:
            assert f"`{name}`" in experimental, name
    for name, (module, attribute) in _tiers.INTERNAL.items():
        listed = f"`{name}`" if name == attribute else f"`{name}` (as `{attribute}`)"
        assert re.search(rf"^  - `{re.escape(module)}`:(?:(?!\n  - ).)*{re.escape(listed)}",
                         deprecated, re.M | re.S), name
    moved = set(misata._MOVED)
    named = set(re.findall(r"`(\w+)`", deprecated))
    assert moved <= named


def test_changelog_deprecations_are_generated_from_the_tiers():
    tool = _load_tool()
    assert tool.deprecations() in _section(_unreleased(), "Deprecated")


def test_stability_page_mirrors_the_policy():
    policy = (ROOT / "STABILITY.md").read_text(encoding="utf-8")
    page = (ROOT / "docs" / "stability.md").read_text(encoding="utf-8")
    body = page.split("<!-- Mirrors STABILITY.md at the repository root. Edit both together. -->\n\n",
                      1)[1]
    assert body == policy.replace("](docs/", "](")


def test_release_checklist_is_published():
    nav = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    for page in ("0.9.9.md", "1.0-checklist.md"):
        assert (ROOT / "docs" / "release" / page).is_file()
        assert f"release/{page}" in nav
