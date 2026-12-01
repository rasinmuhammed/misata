"""A key neither loader knows is refused, never silently dropped.

Both doors, ``misata.yaml`` and the dict schema, refuse an unknown key at every
level with one :class:`SchemaValidationError` naming each key, where it is and
the closest key that exists. Keys starting with ``x-`` are the documented place
for the author's own metadata: accepted and ignored everywhere.
"""

from __future__ import annotations

import copy

import pytest
import yaml

import misata
from misata import _schemas
from misata.compat import from_dict_schema
from misata.errors import SchemaValidationError
from misata.yaml_schema import load_schema, load_yaml_schema

jsonschema = pytest.importorskip("jsonschema")

DOC = {
    "seed": 3,
    "tables": {
        "customers": {"rows": 10, "columns": {
            "customer_id": {"type": "int", "unique": True},
            "city": {"type": "text", "text_type": "city"},
        }},
        "orders": {"rows": 30, "columns": {
            "order_id": {"type": "int", "unique": True},
            "customer_id": {"type": "foreign_key"},
            "amount": {"type": "float", "min": 1, "max": 100},
        }},
    },
    "relationships": [{"parent": "customers.customer_id", "child": "orders.customer_id"}],
}


def _doc(**edits):
    doc = copy.deepcopy(DOC)
    for path, value in edits.items():
        node = doc
        *parents, last = path.split(".")
        for part in parents:
            node = node[int(part)] if isinstance(node, list) else node[part]
        node[last] = value
    return doc


def _from_yaml(tmp_path, doc):
    path = tmp_path / "shop.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return load_yaml_schema(path)


def _from_dict(_tmp_path, doc):
    return from_dict_schema(copy.deepcopy(doc))


LOADERS = pytest.mark.parametrize("load", [_from_yaml, _from_dict], ids=["yaml", "dict"])


def _refusal(load, tmp_path, doc) -> SchemaValidationError:
    with pytest.raises(SchemaValidationError) as caught:
        load(tmp_path, doc)
    return caught.value


@LOADERS
@pytest.mark.parametrize("path,key,where,hint", [
    ("foo", 2, "the top level", None),
    ("sed", 2, "the top level", "seed"),
    ("tables.orders.bogus", 1, "tables.orders", None),
    ("tables.orders.rowz", 1, "tables.orders", "rows"),
    ("tables.orders.columns.amount.nullabel", True, "tables.orders.columns.amount", "nullable"),
    ("tables.orders.columns.order_id.uniqe", True, "tables.orders.columns.order_id", "unique"),
    ("tables.orders.columns.amount.wat", 3, "tables.orders.columns.amount", None),
    ("relationships.0.min_childs", 1, "relationships[0]", "min_children"),
])
def test_an_unknown_key_is_refused_with_where_it_is_and_a_suggestion(
        load, tmp_path, path, key, where, hint):
    name = path.rsplit(".", 1)[-1]
    message = str(_refusal(load, tmp_path, _doc(**{path: key})))
    assert f"'{name}'" in message
    assert where in message
    if hint:
        assert f"did you mean '{hint}'?" in message


def test_the_yaml_refusal_names_the_file(tmp_path):
    message = str(_refusal(_from_yaml, tmp_path, _doc(foo=1)))
    assert "shop.yaml" in message


@LOADERS
def test_every_unknown_key_is_reported_at_once(load, tmp_path):
    doc = _doc(**{"foo": 1, "tables.orders.bogus": 1,
                  "tables.orders.columns.amount.nullabel": True})
    error = _refusal(load, tmp_path, doc)
    assert len(error.issues) == 3


@LOADERS
def test_a_declaration_entry_with_an_unknown_field_is_refused(load, tmp_path):
    doc = _doc(group_shares=[{"table": "orders", "measure": "amount",
                              "group_column": "city", "shares": {"a": 1.0},
                              "share_of": "x"}])
    assert "'share_of'" in str(_refusal(load, tmp_path, doc))


@LOADERS
def test_table_level_noise_points_to_the_top_level(load, tmp_path):
    message = str(_refusal(load, tmp_path, _doc(**{"tables.orders.noise": {"null_rate": 0.1}})))
    assert "top level" in message and "noise:" in message


@LOADERS
def test_extension_keys_are_accepted_and_ignored_everywhere(load, tmp_path):
    marked = _doc(**{"x-owner": "data team",
                     "tables.orders.x-source": "billing",
                     "tables.orders.columns.amount.x-unit": "USD",
                     "relationships.0.x-note": "one customer per order"})
    plain = load(tmp_path, copy.deepcopy(DOC))
    loaded = load(tmp_path, marked)
    assert loaded.model_dump() == plain.model_dump()
    assert (misata.fingerprint(misata.generate_from_schema(loaded))["__all__"]
            == misata.fingerprint(misata.generate_from_schema(plain))["__all__"])


def test_the_json_schema_accepts_extension_keys_and_refuses_unknown_ones():
    validator = jsonschema.Draft202012Validator(_schemas.load("misata.schema.json"))
    marked = _doc(**{"x-owner": "me", "tables.orders.x-source": "billing",
                     "tables.orders.columns.amount.x-unit": "USD",
                     "relationships.0.x-note": "n"})
    assert list(validator.iter_errors(marked)) == []
    for path in ("foo", "tables.orders.bogus", "tables.orders.columns.amount.wat",
                 "relationships.0.wat"):
        assert list(validator.iter_errors(_doc(**{path: 1}))), path


def test_generate_from_a_dict_refuses_an_unknown_key():
    with pytest.raises(SchemaValidationError, match="nullabel"):
        misata.generate_from_schema(_doc(**{"tables.orders.columns.amount.nullabel": True}))


def test_load_schema_of_a_mapping_refuses_an_unknown_key():
    with pytest.raises(SchemaValidationError, match="bogus"):
        load_schema(_doc(**{"tables.orders.bogus": 1}))


def test_a_flat_dict_schema_refuses_unknown_keys():
    flat = {
        "__sedd__": 4,
        "orders": {"__rows__": 5, "__bogus__": 1,
                   "order_id": {"type": "int", "unique": True, "nullabel": False}},
    }
    error = _refusal(_from_dict, None, flat)
    message = str(error)
    assert len(error.issues) == 3
    assert "did you mean '__seed__'?" in message
    assert "orders.order_id" in message


def test_the_dict_door_honours_table_scoped_declarations_like_the_yaml_door(tmp_path):
    shares = [{"measure": "amount", "group_column": "tier",
               "shares": {"gold": 0.6, "basic": 0.4}}]
    doc = _doc(**{"tables.orders.columns.tier": {"type": "categorical",
                                                 "choices": ["gold", "basic"]},
                  "tables.orders.group_shares": shares,
                  "tables.orders.correlations": [{"col_a": "amount", "col_b": "order_id",
                                                  "r": 0.5}]})
    from_yaml = _from_yaml(tmp_path, doc)
    from_dict = _from_dict(tmp_path, doc)
    assert from_dict.group_shares == from_yaml.group_shares
    assert from_dict.group_shares[0].table == "orders"
    orders = next(t for t in from_dict.tables if t.name == "orders")
    assert orders.correlations == [{"col_a": "amount", "col_b": "order_id", "r": 0.5}]


def test_the_cli_reports_an_unknown_key_as_a_usage_error(tmp_path):
    from click.testing import CliRunner

    from misata.cli import main
    from misata.cli_output import EXIT_USAGE

    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(_doc(**{"tables.orders.columns.order_id.uniqe": True})))
    result = CliRunner().invoke(main, ["generate", "-c", str(path), "-o", str(tmp_path / "out")])
    assert result.exit_code == EXIT_USAGE
    assert "did you mean 'unique'?" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("command", [["dbt-seed"], ["dbt-fixture"]])
def test_the_dbt_commands_report_an_unknown_key_as_a_usage_error(tmp_path, command):
    from click.testing import CliRunner

    from misata.cli import main
    from misata.cli_output import EXIT_USAGE

    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(_doc(**{"tables.orders.columns.order_id.uniqe": True})))
    result = CliRunner().invoke(main, [*command, "-c", str(path)])
    assert result.exit_code == EXIT_USAGE, result.output
    assert "bad.yaml: tables.orders.columns.order_id: unknown key 'uniqe'" in result.output
    assert "Traceback" not in result.output
