"""``load_schema`` reads a seed however the documented schema forms write it.

``__seed__`` is the dict-schema spelling AGENTS.md documents, and
``generate_from_schema`` accepts it on a mapping with ``tables``; the one
loader accepts the same mapping. A ``seed`` passed to ``load_schema``
overrides the document's, as its signature states.
"""

from __future__ import annotations

import pytest

import misata
from misata.errors import SchemaValidationError


def _yaml_shape(**top) -> dict:
    return {**top, "tables": {"a": {"rows": 5, "columns": {"id": {"type": "int", "unique": True}}}}}


def test_dunder_seed_on_a_tables_mapping():
    assert misata.load_schema(_yaml_shape(__seed__=42)).seed == 42


def test_dunder_seed_matches_generate_from_schema():
    schema = _yaml_shape(__seed__=7)
    loaded = misata.generate_from_schema(misata.load_schema(schema))
    direct = misata.generate_from_schema(schema)
    assert misata.fingerprint(loaded)["__all__"] == misata.fingerprint(direct)["__all__"]


def test_disagreeing_seeds_are_refused():
    with pytest.raises(SchemaValidationError, match="__seed__"):
        misata.load_schema(_yaml_shape(seed=1, __seed__=2))


@pytest.mark.parametrize("top", [{"seed": 3}, {"__seed__": 3}, {}])
def test_argument_overrides_the_document(top: dict):
    assert misata.load_schema(_yaml_shape(**top), seed=5).seed == 5
