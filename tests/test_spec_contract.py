"""The misata.yaml JSON Schema and the YAML loader describe the same format.

Every key the schema publishes is read by the loader, and every key the loader
reads is published. The loader's side is observed, not listed: each test hands
the loader mappings that record which keys it looks up.
"""

from __future__ import annotations

import json
import re
import typing
from pathlib import Path
from typing import Any, Set

import numpy as np
import pytest

import misata
from misata import _schemas
from misata.compat import _ENVELOPE_KEYS, HANDLED_TOP_LEVEL_KEYS, UNHANDLED_TOP_LEVEL_KEYS
from misata.schema import Relationship, SchemaConfig
from misata.simulator.columns.text import _LEGACY_ONLY, _REALISTIC_TYPE_MAP
from misata.yaml_schema import (
    _parse_relationship,
    _STRUCTURAL_COLUMN_KEYS,
    _schema_from_yaml,
    load_yaml_schema,
)

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = _schemas.load("misata.schema.json")
TOP = set(SCHEMA["properties"])
TABLE = set(SCHEMA["$defs"]["table"]["properties"])
COLUMN = SCHEMA["$defs"]["column"]["properties"]
RELATIONSHIP = next(form for form in SCHEMA["$defs"]["relationship"]["oneOf"]
                    if form.get("type") == "object")


class Recording(dict):
    """A mapping that records every key looked up in it."""

    def __init__(self, data: dict, seen: Set[str]) -> None:
        super().__init__(data)
        self.seen = seen

    def get(self, key: Any, default: Any = None) -> Any:
        self.seen.add(key)
        return super().get(key, default)

    def __getitem__(self, key: Any) -> Any:
        self.seen.add(key)
        return super().__getitem__(key)

    def __contains__(self, key: Any) -> bool:
        self.seen.add(key)
        return super().__contains__(key)


def _keys_read() -> tuple[Set[str], Set[str]]:
    """The top-level and table-level keys the YAML loader looks up."""
    top: Set[str] = set()
    table: Set[str] = set()
    people = Recording({"rows": 3, "columns": {"person_id": {"type": "int"}}}, table)
    _schema_from_yaml(Recording({"tables": {"people": people}}, top), name="n", source="n")
    return top, table


# ── Top level ────────────────────────────────────────────────────────────────

def test_the_yaml_loader_reads_every_published_top_level_key():
    top, _ = _keys_read()
    assert TOP - top == set(), "published but never read by the YAML loader"


def test_every_top_level_key_the_yaml_loader_reads_is_published():
    top, _ = _keys_read()
    assert top - TOP == set(), "read by the YAML loader but not published"


def test_every_key_the_dict_loader_handles_is_published():
    """Each dict-schema key is published, in at least one of its spellings."""
    spellings: dict[str, Set[str]] = {}
    for key, dunder in _ENVELOPE_KEYS:
        spellings.setdefault(dunder, set()).add(key)
    unpublished = sorted(dunder for dunder, keys in spellings.items() if not keys & TOP)
    assert unpublished == []
    aliases = {key for keys in spellings.values() if len(keys) > 1 for key in keys} - TOP
    assert HANDLED_TOP_LEVEL_KEYS - aliases - TOP == set()


def test_the_dict_loader_accounts_for_every_published_key():
    assert TOP - HANDLED_TOP_LEVEL_KEYS - UNHANDLED_TOP_LEVEL_KEYS == set()


# ── Tables ───────────────────────────────────────────────────────────────────

def test_the_yaml_loader_reads_every_published_table_key():
    _, table = _keys_read()
    assert TABLE - table == set(), "published but never read by the YAML loader"


def test_every_table_key_the_yaml_loader_reads_is_published():
    _, table = _keys_read()
    assert table - TABLE == set(), "read by the YAML loader but not published"


def _declaration_models() -> dict[str, type]:
    models = {}
    for key in TABLE & set(SchemaConfig.model_fields):
        annotation = SchemaConfig.model_fields[key].annotation
        if typing.get_origin(annotation) is list:
            (models[key],) = typing.get_args(annotation)
    return models


def test_every_table_scoped_declaration_names_its_table():
    """A declaration nested in a table takes that table, so its model has one."""
    missing = sorted(key for key, model in _declaration_models().items()
                     if "table" not in model.model_fields)
    assert missing == []


# ── Columns and relationships ────────────────────────────────────────────────

def test_every_column_key_the_loader_consumes_is_published():
    assert set(_STRUCTURAL_COLUMN_KEYS) - set(COLUMN) == set()


def test_every_published_column_key_is_read_by_the_engine():
    """Keys the loader passes through reach the engine, which names each one."""
    source = "\n".join(path.read_text(encoding="utf-8")
                       for path in (ROOT / "misata").rglob("*.py"))
    unread = sorted(key for key in set(COLUMN) - set(_STRUCTURAL_COLUMN_KEYS)
                    if not re.search(rf"[\"']{re.escape(key)}[\"']", source))
    assert unread == []


def test_every_text_type_the_engine_maps_is_published():
    engine = set(_REALISTIC_TYPE_MAP) | _LEGACY_ONLY | {"uuid", "json"}
    assert engine - set(COLUMN["text_type"]["enum"]) == set()


def test_relationship_fields_match_the_loader():
    """The published relationship keys are the model's fields and the short
    spellings the parser looks up, no more and no fewer."""
    read: Set[str] = set()
    _parse_relationship(Recording({"parent": "a.id", "child": "b.a_id"}, read))
    published = set(RELATIONSHIP["properties"])
    assert published - set(Relationship.model_fields) == read - set(Relationship.model_fields)
    assert set(Relationship.model_fields) <= published


# ── Table-scoped declarations are honoured ───────────────────────────────────

ORDERS = """
seed: 5
tables:
  orders:
    rows: 400
{extra}    columns:
      order_id: {{type: int, unique: true}}
      category: {{type: text, choices: [Electronics, Home]}}
      amount: {{type: float, min: 10, max: 500}}
      tax: {{type: float, min: 1, max: 50}}
"""

SHARES = """
  - measure: amount
    group_column: category
    shares: {Electronics: 0.7, Home: 0.3}
"""


def _load(tmp_path, text):
    path = tmp_path / "orders.yaml"
    path.write_text(text, encoding="utf-8")
    return load_yaml_schema(path)


def test_a_declaration_nested_in_its_table_matches_one_at_the_top(tmp_path):
    nested = _load(tmp_path, ORDERS.format(extra="    group_shares:" + SHARES.replace("\n  ", "\n      ")))
    top = _load(tmp_path, ORDERS.format(extra="") + "group_shares:" + SHARES.replace(
        "  - measure", "  - table: orders\n    measure"))
    assert nested.group_shares == top.group_shares
    assert nested.group_shares[0].table == "orders"
    assert "group_shares" not in nested.model_dump()["tables"][0]
    orders = misata.generate_from_schema(nested)["orders"]
    share = orders.groupby("category")["amount"].sum() / orders["amount"].sum()
    assert share["Electronics"] == pytest.approx(0.7, abs=1e-6)


def test_table_correlations_are_honoured(tmp_path):
    extra = "    correlations:\n      - {col_a: amount, col_b: tax, r: 0.9}\n"
    schema = _load(tmp_path, ORDERS.format(extra=extra))
    assert schema.tables[0].correlations == [{"col_a": "amount", "col_b": "tax", "r": 0.9}]
    orders = misata.generate_from_schema(schema)["orders"]
    assert np.corrcoef(orders["amount"], orders["tax"])[0, 1] > 0.7


def test_inline_reference_rows_are_used_as_written(tmp_path):
    text = """
tables:
  regions:
    is_reference: true
    inline_data:
      - {region_id: 1, label: North}
      - {region_id: 2, label: South}
    columns:
      region_id: {type: int, unique: true}
      label: {type: text}
"""
    schema = _load(tmp_path, text)
    assert schema.tables[0].is_reference and schema.tables[0].row_count == 2
    regions = misata.generate_from_schema(schema)["regions"]
    assert regions.to_dict("records") == [{"region_id": 1, "label": "North"},
                                          {"region_id": 2, "label": "South"}]


# ── Every key the engine reads is a published key ───────────────────────────

_PARAM_READ = re.compile(
    r"\b(?:params|distribution_params)(?:\.get\(\s*|\[\s*)[\"']([a-z][a-z0-9_]*)[\"']"
    r"|[\"']([a-z][a-z0-9_]*)[\"'] in (?:params|distribution_params)\b")


def test_every_column_parameter_the_engine_reads_is_published():
    """The loaders refuse a column key the schema does not list, so a parameter
    the engine reads and the schema omits could never be declared."""
    source = "\n".join(path.read_text(encoding="utf-8")
                       for path in (ROOT / "misata" / "simulator").rglob("*.py"))
    read = {a or b for a, b in _PARAM_READ.findall(source)}
    assert read - set(COLUMN) == set()


def test_every_declaration_entry_publishes_exactly_its_model_fields():
    from misata.format_keys import declaration_fields
    from misata.schema import Constraint

    for key, fields in declaration_fields().items():
        items = SCHEMA["properties"][key]["items"]
        if "$ref" in items:
            items = SCHEMA["$defs"][items["$ref"].rsplit("/", 1)[-1]]
        assert set(items["properties"]) == set(fields), key
    constraint = set(SCHEMA["$defs"]["constraint"]["properties"])
    assert constraint == set(Constraint.model_fields) | {"table"}


@pytest.mark.parametrize("name", ["misata.schema.json", "rule-pack.schema.json",
                                  "cli-envelope.schema.json", "v1/misata.schema.json"])
def test_every_closed_object_accepts_extensions(name):
    """An object that refuses unknown keys still takes ``x-`` keys, in every spec schema."""
    schema = json.loads((ROOT / "spec" / name).read_text(encoding="utf-8"))
    missing = []

    def walk(node, where):
        if isinstance(node, dict):
            if node.get("additionalProperties") is False:
                if node.get("patternProperties") != {"^x-": {}}:
                    missing.append(where)
            for key, value in node.items():
                walk(value, f"{where}/{key}")
        elif isinstance(node, list):
            for i, value in enumerate(node):
                walk(value, f"{where}/{i}")

    walk(schema, "#")
    assert missing == []


def test_every_dunder_key_the_dict_loader_reads_is_known():
    from misata import compat

    source = (ROOT / "misata" / "compat.py").read_text(encoding="utf-8")
    read = set(re.findall(r"[\"'](__[a-z_]+__)[\"']", source))
    known = compat.TOP_LEVEL_DUNDER_KEYS | compat.TABLE_DUNDER_KEYS
    assert read - known == set()


def test_the_table_dunder_keys_are_exactly_what_a_table_is_read_with():
    from misata import compat

    read: Set[str] = set()
    table = Recording({"__rows__": None, "id": {"type": "int"}}, read)
    compat._table_from_def({}, "t", table, 10, [])
    compat._table_vocabulary(table)
    assert {key for key in read if key.startswith("__")} == set(compat._TABLE_DIRECT_DUNDER_KEYS)


def _model_nodes(model, node, where):
    """Each pydantic model reachable from ``model`` paired with its schema object."""
    from misata.format_keys import branch, resolve

    node = branch(SCHEMA, resolve(SCHEMA, node), "object")
    yield where, model, node
    for name, info in model.model_fields.items():
        sub = (node.get("properties") or {}).get(name)
        if sub is None:
            continue
        for nested, nested_node in _nested(info.annotation, sub):
            yield from _model_nodes(nested, nested_node, f"{where}.{name}")


def _nested(annotation, node):
    from pydantic import BaseModel

    from misata.format_keys import branch, resolve

    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        yield annotation, node
        return
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin is list and args:
        items = branch(SCHEMA, resolve(SCHEMA, node), "array").get("items")
        if items is not None:
            yield from _nested(args[0], items)
    elif origin is dict and len(args) == 2:
        values = branch(SCHEMA, resolve(SCHEMA, node), "object").get("additionalProperties")
        if isinstance(values, dict):
            yield from _nested(args[1], values)
    else:
        for arg in args:
            yield from _nested(arg, node)


def test_every_nested_model_publishes_exactly_its_fields():
    """A closed object in the schema lists exactly the fields its model reads, at
    every depth, so the document check and the model agree."""
    from misata.format_keys import declaration_fields
    from misata.schema import SchemaConfig

    mismatched = []
    for key in declaration_fields():
        (model,) = typing.get_args(SchemaConfig.model_fields[key].annotation)
        items = SCHEMA["properties"][key]["items"]
        for where, nested, node in _model_nodes(model, items, key):
            if node.get("additionalProperties") is False:
                if set(node.get("properties") or {}) != set(nested.model_fields):
                    mismatched.append(where)
            else:
                mismatched.append(f"{where} (open)")
    assert mismatched == []
