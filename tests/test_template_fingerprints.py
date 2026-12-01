"""Every story-domain template generates the rows it generated when the golden was recorded.

The golden is ``tests/golden/templates.json``: one sentence per domain the
story parser recognises, fingerprinted at each recorded seed. Regenerate it
with ``python tools/snapshot_goldens.py --write`` only when a change to the
generated rows is intended.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((ROOT / "tests" / "golden" / "templates.json").read_text(encoding="utf-8"))


def _load_tool():
    spec = importlib.util.spec_from_file_location("snapshot_goldens", ROOT / "tools" / "snapshot_goldens.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


snapshot = _load_tool()

CASES = [
    pytest.param(domain, seed, id=f"{domain}-seed{seed}")
    for domain, entry in GOLDEN["domains"].items()
    for seed in entry["fingerprints"]
]


def test_every_parser_domain_is_pinned():
    from misata.story_parser import StoryParser

    assert sorted(GOLDEN["domains"]) == sorted(StoryParser._DOMAIN_BUILDERS)


@pytest.mark.parametrize("domain, seed", CASES)
def test_template_fingerprints_unchanged(domain: str, seed: str):
    entry = GOLDEN["domains"][domain]
    assert snapshot.detected_domain(entry["sentence"]) == domain, \
        f"{entry['sentence']!r} no longer reads as the {domain} domain"
    got = snapshot.template_fingerprint(entry["sentence"], int(seed), GOLDEN["rows"])
    assert got == entry["fingerprints"][seed], \
        f"{domain} at seed {seed} generates different rows than the golden"
