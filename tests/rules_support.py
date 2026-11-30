"""Shared fixtures for the rules test suites.

``packs_dir`` points the rule loader at a temporary copy of the shipped
packs, so a test can add a pack beside them and resolve its rule ids through
the same loader production code uses.
"""

import shutil

import pytest


@pytest.fixture
def packs_dir(tmp_path, monkeypatch):
    """A temporary packs directory holding the shipped packs, installed as the loader's."""
    from misata.rules import loader

    packs = tmp_path / "packs"
    packs.mkdir()
    for path in loader.PACKS_DIR.glob("*.yaml"):
        shutil.copy(path, packs / path.name)
    monkeypatch.setattr(loader, "PACKS_DIR", packs)
    loader.builtin_packs.cache_clear()
    yield packs
    loader.builtin_packs.cache_clear()
