"""The JSON Schemas that define Misata's file formats.

The schemas are maintained under ``spec/`` at the repository root. A built
wheel carries them in this package; a source checkout or an editable install
reads them from ``spec/`` directly.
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
SPEC_DIR = Path(__file__).resolve().parents[2] / "spec"


def path(name: str) -> Union[Traversable, Path]:
    """The location of the schema file ``name``, such as ``misata.schema.json``.

    The copy packaged with the wheel is preferred; otherwise the file comes
    from the repository's ``spec/`` directory.

    Raises:
        ValueError: ``name`` is a path rather than a file name.
        FileNotFoundError: neither location holds the file.
    """
    if not name or Path(name).name != name:
        raise ValueError(f"a schema is named by its file name, not a path: {name!r}")
    packaged = resources.files(__name__).joinpath(name)
    if packaged.is_file():
        return packaged
    source = SPEC_DIR / name
    if source.is_file():
        return source
    raise FileNotFoundError(
        f"{name} is not installed with misata. Reinstall misata, or fetch it from "
        f"{PUBLISHED_BASE}{name}")


def load(name: str) -> Dict[str, Any]:
    """The schema file ``name``, parsed."""
    return dict(json.loads(path(name).read_text(encoding="utf-8")))
