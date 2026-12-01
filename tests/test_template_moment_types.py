"""Template builders declare a moment as a timestamp.

A column named ``*_at`` records a moment. The parser types such a column a
``datetime`` whatever a sentence's composed tables said, and the domain
templates declare it so themselves, so a template's source states what it
generates.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import pytest

from misata.story_parser import StoryParser

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from snapshot_goldens import SENTENCES  # noqa: E402


@pytest.mark.parametrize("domain", sorted(SENTENCES))
def test_a_template_declares_its_moments_as_timestamps(domain, monkeypatch):
    retyped: list[str] = []
    original = StoryParser._timestamps_for_moments

    def watch(schema):
        retyped.extend(f"{table}.{c.name}" for table, cols in (schema.columns or {}).items()
                       for c in cols if c.type == "date" and c.name.lower().endswith("_at"))
        original(schema)

    monkeypatch.setattr(StoryParser, "_timestamps_for_moments", staticmethod(watch))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        StoryParser().parse(SENTENCES[domain], default_rows=200)
    assert retyped == []
