"""Write the generated copies of the format schemas from ``spec/``.

``spec/*.schema.json`` is the one hand-edited source. Editors and SchemaStore
fetch the schemas from ``schema/`` on the main branch, so that directory holds
byte-identical copies, and each schema keeps the ``$id`` of that URL.

Each released version of the misata.yaml format is also published at
``spec/v<N>/misata.schema.json``: the current schema with that location as its
``$id``. While a version is current its copy follows ``spec/``; additive changes
keep the version, so the copy grows with them.

    python tools/sync_spec.py --check   # exit 1 if any copy differs from spec/
    python tools/sync_spec.py --write   # rewrite the copies

``--spec`` and ``--mirror`` point at other directories, for testing.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parents[1]

#: The schemas served from ``schema/``. The CLI envelope schema is packaged
#: but has no published URL.
MIRRORED = ("misata.schema.json", "rule-pack.schema.json")

#: The version of the misata.yaml format ``spec/misata.schema.json`` describes.
CURRENT_VERSION = 1

PUBLISHED = "https://raw.githubusercontent.com/rasinmuhammed/misata/main/"


def versioned(text: str, version: int) -> str:
    """``text``, the current misata.yaml schema, with the ``$id`` of its versioned copy."""
    current = f'"$id": "{PUBLISHED}schema/misata.schema.json"'
    if text.count(current) != 1:
        raise ValueError(f"spec/misata.schema.json must carry {current} exactly once")
    return text.replace(current, f'"$id": "{PUBLISHED}spec/v{version}/misata.schema.json"')


def expected_files(spec: Path, mirror: Path) -> Dict[Path, str]:
    """Every generated file, mapped to the text it must hold."""
    files = {mirror / name: (spec / name).read_text(encoding="utf-8") for name in MIRRORED}
    current = files[mirror / "misata.schema.json"]
    files[spec / f"v{CURRENT_VERSION}" / "misata.schema.json"] = versioned(current, CURRENT_VERSION)
    return files


def stale_files(spec: Path, mirror: Path) -> list[Path]:
    """The generated files that are missing or differ from what ``spec`` gives."""
    return [target for target, text in expected_files(spec, mirror).items()
            if not target.is_file() or target.read_text(encoding="utf-8") != text]


def write_files(spec: Path, mirror: Path) -> list[Path]:
    """Rewrite every stale generated file; return the files written."""
    stale = stale_files(spec, mirror)
    expected = expected_files(spec, mirror)
    for target in stale:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(expected[target], encoding="utf-8", newline="\n")
    return stale


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="fail if a copy is stale")
    mode.add_argument("--write", action="store_true", help="rewrite stale copies")
    parser.add_argument("--spec", type=Path, default=ROOT / "spec")
    parser.add_argument("--mirror", type=Path, default=ROOT / "schema")
    args = parser.parse_args(argv)

    if args.write:
        for path in write_files(args.spec, args.mirror):
            print(f"wrote {path}")
        return 0
    stale = stale_files(args.spec, args.mirror)
    for path in stale:
        print(f"{path} differs from what spec/ gives; run python tools/sync_spec.py --write")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
