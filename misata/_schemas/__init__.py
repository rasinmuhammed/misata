"""The JSON Schemas that define Misata's file formats.

The schemas are maintained under ``spec/`` at the repository root. A source
checkout or an editable install reads them from ``spec/`` directly; a built
wheel carries them in this package.
"""

from __future__ import annotations

import json
import sys
from importlib import resources
from pathlib import Path
from typing import Any, Dict, Union

if sys.version_info >= (3, 11):
    from importlib.resources.abc import Traversable
else:
    from importlib.abc import Traversable

PUBLISHED_BASE = "https://raw.githubusercontent.com/rasinmuhammed/misata/main/spec/"
_CHECKOUT = Path(__file__).resolve().parents[2]
SPEC_DIR = _CHECKOUT / "spec"


def _in_checkout() -> bool:
    """Whether the package runs from a source checkout, beside the repository's ``spec/``."""
    return (_CHECKOUT / "pyproject.toml").is_file() and SPEC_DIR.is_dir()


def path(name: str) -> Union[Traversable, Path]:
    """The location of the schema file ``name``, such as ``misata.schema.json``.

    In a source checkout or an editable install the file comes from the
    repository's ``spec/`` directory, so a copy left in the package by a
    local build never shadows it; an installed wheel reads the copy packaged
    with it.

    Raises:
        ValueError: ``name`` is a path rather than a file name.
        FileNotFoundError: neither location holds the file.
    """
    if not name or Path(name).name != name:
        raise ValueError(f"a schema is named by its file name, not a path: {name!r}")
    source = SPEC_DIR / name
    if _in_checkout() and source.is_file():
        return source
    packaged = resources.files(__name__).joinpath(name)
    if packaged.is_file():
        return packaged
    raise FileNotFoundError(
        f"{name} is not installed with misata. Reinstall misata, or fetch it from "
        f"{PUBLISHED_BASE}{name}")


def load(name: str) -> Dict[str, Any]:
    """The schema file ``name``, parsed."""
    return dict(json.loads(path(name).read_text(encoding="utf-8")))
