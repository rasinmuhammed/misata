"""Fingerprint snapshots a test suite commits beside its tests.

``misata_snapshot(tables)`` compares ``misata.fingerprint(tables)["__all__"]``
with ``__snapshots__/<module>/<test>.misata`` next to the test file (with the
test's class as a folder between, when it has one). The
file holds the fingerprint on its first line. ``pytest --misata-update``
writes or refreshes it; without the flag a missing or different snapshot
fails the test, saying which and how to accept the change.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Mapping, Optional

import pytest

UPDATE_OPTION = "--misata-update"


def _file_name(name: str) -> str:
    """``name`` as a file name; one changed by the cleaning gets a hash of the original.

    Two parametrize ids that clean to the same text (``a/b`` and ``a_b``)
    then still name different files.
    """
    cleaned = re.sub(r"[^\w.-]+", "_", name).strip("_")
    if cleaned != name:
        cleaned += "-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return cleaned


def snapshot_path(request: Any) -> Path:
    """Where the test's snapshot lives: ``__snapshots__/<module>[/<Class>]/<test>.misata``."""
    test_file = Path(request.node.path)
    folder = test_file.parent / "__snapshots__" / test_file.stem
    if request.node.cls is not None:
        folder = folder / _file_name(request.node.cls.__qualname__)
    return folder / f"{_file_name(request.node.name)}.misata"


class Snapshot:
    """Called with tables (or with none, for the test's marker tables) to check them."""

    def __init__(self, request: Any) -> None:
        self.request = request
        self.path = snapshot_path(request)
        self.update = bool(request.config.getoption("misata_update"))

    def __call__(self, tables: Optional[Mapping[str, Any]] = None) -> str:
        import misata

        if tables is None:
            from misata_pytest._data import generated, marker_kwargs

            tables = generated(marker_kwargs(self.request))[1]
        fingerprint = str(misata.fingerprint(dict(tables))["__all__"])
        if self.update:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(fingerprint + "\n", encoding="utf-8")
            return fingerprint
        if not self.path.exists():
            pytest.fail(f"No misata snapshot at {self.path}. The tables fingerprint "
                        f"{fingerprint}; run pytest {UPDATE_OPTION} to record it.",
                        pytrace=False)
        recorded = self.path.read_text(encoding="utf-8").splitlines()[0].strip()
        if recorded != fingerprint:
            pytest.fail(f"The tables no longer match {self.path}: recorded {recorded}, "
                        f"now {fingerprint}. If the change is intended, run "
                        f"pytest {UPDATE_OPTION} and commit the file.", pytrace=False)
        return fingerprint
