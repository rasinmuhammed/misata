"""Every mapping of a schema document is checked against the published schema.

One walk over the JSON Schema decides, for both loaders, which keys each
mapping may hold: a closed object refuses any other key, ``x-`` keys are
removed, and maps keyed by name keep every name. Files Misata writes load back.
"""

from __future__ import annotations

import copy
import json
import warnings

import pytest
import yaml

import misata
from misata import _schemas
from misata.compat import from_dict_schema
from misata.errors import SchemaValidationError
from misata.yaml_schema import load_schema, load_yaml_schema, save_yaml_schema

jsonschema = pytest.importorskip("jsonschema")

COLUMNS = {"id": {"type": "int", "unique": True}, "amount": {"type": "float", "min": 1, "max": 9}}


def _envelope(**extra):
    return {"seed": 2, "tables": {"t": {"rows": 20, "columns": copy.deepcopy(COLUMNS)}}, **extra}


def _yaml(tmp_path, doc, name="doc.yaml"):
    path = tmp_path / name
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return load_yaml_schema(path)


def _dict(_tmp_path, doc):
    return from_dict_schema(copy.deepcopy(doc))


LOADERS = pytest.mark.parametrize("load", [_yaml, _dict], ids=["yaml", "dict"])


# ── Saved files load back ────────────────────────────────────────────────────

def test_lam_is_read_as_lambda_and_the_saved_file_loads(tmp_path):
    schema = from_dict_schema({"t": {"__rows__": 10,
                                     "id": {"type": "integer", "primary_key": True},
                                     "n": {"type": "integer", "distribution": "poisson",
                                           "lam": 3}}})
    params = schema.get_columns("t")[1].distribution_params
    assert params["lambda"] == 3 and "lam" not in params
    reloaded = load_yaml_schema(save_yaml_schema(schema, tmp_path / "t.yaml"))
    assert reloaded.get_columns("t")[1].distribution_params["lambda"] == 3


def test_saving_a_parameter_misata_yaml_does_not_define_is_refused(tmp_path):
    schema = load_yaml_schema(_write(tmp_path, _envelope()))
    schema.get_columns("t")[1].distribution_params["bogus"] = 1
    target = tmp_path / "out.yaml"
    with pytest.raises(SchemaValidationError, match=r"tables\.t\.columns\.amount: unknown key 'bogus'"):
        save_yaml_schema(schema, target)
    assert not target.exists()


def _write(tmp_path, doc):
    path = tmp_path / "in.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


def _round_trips(schema, tmp_path, name):
    path = save_yaml_schema(schema, tmp_path / f"{name}.yaml")
    reloaded = load_yaml_schema(path)
    assert [t.name for t in reloaded.tables] == [t.name for t in schema.tables]


@pytest.mark.parametrize("story", [
    "A SaaS company with 500 users and 20% churn",
    "An ecommerce store with 2000 orders",
    "A hospital with 300 patients and doctors",
    "A fintech with payments and fraud detection",
    "A logistics fleet with drivers and shipments",
    "An HR system with employees and payroll",
])
def test_a_story_schema_round_trips(tmp_path, story):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        _round_trips(misata.parse(story), tmp_path, "story")


def test_every_template_round_trips(tmp_path):
    from misata.templates import list_templates, template_to_schema

    for name in list_templates():
        _round_trips(template_to_schema(name), tmp_path, name)


def test_a_ddl_schema_round_trips(tmp_path):
    ddl = """
    CREATE TABLE customers (id INTEGER PRIMARY KEY, email VARCHAR(80) UNIQUE NOT NULL,
                            tier VARCHAR(10) CHECK (tier IN ('free', 'pro')));
    CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(id),
                         total NUMERIC(10,2) CHECK (total >= 0));
    """
    _round_trips(misata.from_ddl(ddl), tmp_path, "ddl")


def test_a_dict_schema_in_every_dialect_spelling_round_trips(tmp_path):
    dialect = {
        "__seed__": 4,
        "parents": {"__rows__": 5, "pid": {"type": "integer", "primary_key": True},
                    "label": {"type": "string", "subtype": "name"}},
        "kids": {"__row_count__": 12,
                 "kid": {"type": "integer", "primary_key": True},
                 "pid": {"type": "integer", "foreign_key": {"table": "parents", "column": "pid"}},
                 "kind": {"type": "string", "enum": ["a", "b"], "weights": [0.4, 0.6]},
                 "born": {"type": "date", "min_date": "2024-01-01", "max_date": "2024-06-30"},
                 "visits": {"type": "integer", "distribution": "poisson", "lam": 2},
                 "flag": {"type": "boolean", "probability": 0.3}},
    }
    _round_trips(from_dict_schema(dialect), tmp_path, "dialect")


# ── noise and realism are checked in both loaders ───────────────────────────

@pytest.mark.parametrize("doc,key", [
    (_envelope(noise={"nul_rate": 0.1}), "nul_rate"),
    ({"t": {"__rows__": 5, **COLUMNS}, "__noise__": {"null_rat": 0.1}}, "null_rat"),
    ({"t": {"__rows__": 5, **COLUMNS}, "__realism__": {"locle": "x"}}, "locle"),
    (_envelope(realism={"locle": "x"}), "locle"),
])
def test_noise_and_realism_keys_are_checked_by_the_dict_loader(doc, key):
    with pytest.raises(SchemaValidationError, match=f"'{key}'"):
        from_dict_schema(doc)


# ── Nested mappings are checked ──────────────────────────────────────────────

LIFECYCLE = {"name": "l", "table": "t", "state_column": "s", "initial": "a",
             "states": [{"name": "a"}, {"name": "b", "terminal": True}],
             "transitions": [["a", "b"]]}


def _with_column(**params):
    doc = _envelope()
    doc["tables"]["t"]["columns"]["amount"].update(params)
    return doc


@LOADERS
@pytest.mark.parametrize("doc,where", [
    (_envelope(waterfalls=[{"table": "t", "starting_value": 1,
                            "points": [{"period": "2024-01", "ending_value": 2, "bogus": 1}]}]),
     "waterfalls[0].points[0]"),
    (_envelope(lifecycles=[{**LIFECYCLE, "states": [{"name": "a", "bogus": 1}]}]),
     "lifecycles[0].states[0]"),
    (_envelope(stock_flows=[{"table": "t", "sku_column": "id", "period_column": "p",
                             "open_column": "o", "received_column": "r",
                             "shipped_column": "s", "close_column": "c",
                             "entity": {"table": "t", "key": "id", "bogus": 1}}]),
     "stock_flows[0].entity"),
    (_envelope(outcome_curves=[{"table": "t", "column": "amount", "time_column": "d",
                                "curve_points": [{"month": 1, "target_value": 3, "bogus": 1}]}]),
     "outcome_curves[0].curve_points[0]"),
    (_with_column(null_if={"colum": "id", "values": [1]}), "tables.t.columns.amount.null_if"),
    (_with_column(rollup={"from_table": "t", "bogus": 1}), "tables.t.columns.amount.rollup"),
])
def test_an_unknown_nested_key_is_refused(load, tmp_path, doc, where):
    with pytest.raises(SchemaValidationError) as caught:
        load(tmp_path, doc)
    assert f"{where}: unknown key" in str(caught.value)


@LOADERS
def test_unknown_keys_in_scd2_and_correlations_are_refused(load, tmp_path):
    doc = _envelope()
    doc["tables"]["t"]["scd2"] = {"entity_column": "id", "bogus": 1}
    doc["tables"]["t"]["correlations"] = [{"col_a": "id", "col_b": "amount", "rr": 0.3}]
    with pytest.raises(SchemaValidationError) as caught:
        load(tmp_path, doc)
    assert len(caught.value.issues) == 2


def test_a_misspelt_foreign_key_mapping_is_refused_with_a_suggestion():
    doc = {"p": {"__rows__": 3, "id": {"type": "integer", "primary_key": True}},
           "c": {"__rows__": 3, "pid": {"type": "integer",
                                        "foreign_key": {"tabel": "p", "colum": "id"}}}}
    with pytest.raises(SchemaValidationError, match="did you mean 'table'"):
        from_dict_schema(doc)


def test_a_foreign_key_mapping_without_a_table_is_refused():
    doc = {"c": {"__rows__": 3, "pid": {"type": "integer", "foreign_key": {"column": "id"}}}}
    with pytest.raises(SchemaValidationError, match="names no parent table"):
        from_dict_schema(doc)


# ── Names starting with x- are names ─────────────────────────────────────────

def test_a_column_called_x_is_kept_in_both_dict_forms(tmp_path):
    column = {"type": "integer", "min": 0, "max": 3}
    flat = {"scans": {"__rows__": 5, "x-ray_count": column, "x-note": "metadata"}}
    envelope = {"tables": {"scans": {"rows": 5, "columns": {"x-ray_count": column}}}}
    for doc in (flat, envelope):
        schema = from_dict_schema(copy.deepcopy(doc))
        assert [c.name for c in schema.get_columns("scans")] == ["x-ray_count"]
    assert [c.name for c in _yaml(tmp_path, envelope).get_columns("scans")] == ["x-ray_count"]


def test_a_table_called_x_is_kept():
    schema = from_dict_schema({"tables": {"x-rays": {"rows": 4, "columns": COLUMNS}}})
    assert [t.name for t in schema.tables] == ["x-rays"]


# ── Each shape reads as what it is ───────────────────────────────────────────

def test_an_envelope_of_flat_tables_is_read_as_tables():
    """``tables`` keyed by name, each table written in the flat dict form."""
    schema = from_dict_schema({"name": "n", "tables": {"t": copy.deepcopy(COLUMNS)}})
    assert [t.name for t in schema.tables] == ["t"]
    assert [c.name for c in schema.get_columns("t")] == ["id", "amount"]


@pytest.mark.parametrize("key,value,check", [
    ("noise", {"mode": "custom", "null_rate": 0.1}, lambda s: s.noise_config.null_rate == 0.1),
    ("realism", {"locale": "de_DE"}, lambda s: s.realism.locale == "de_DE"),
    ("vocabularies", {"city": ["Oslo", "Bergen"]}, lambda s: s.vocabularies["city"]),
])
def test_a_flat_schema_reads_document_mappings_as_document_keys(key, value, check):
    schema = from_dict_schema({"t": {"__rows__": 5, **copy.deepcopy(COLUMNS)}, key: value})
    assert [t.name for t in schema.tables] == ["t"]
    assert check(schema)


def test_generate_from_schema_takes_a_schema_dump():
    schema = load_schema(_envelope())
    tables = misata.generate_from_schema(schema.model_dump(mode="json"))
    assert len(tables["t"]) == 20


@pytest.mark.parametrize("edit,key", [
    (lambda d: d.update(bogus_top=1), "bogus_top"),
    (lambda d: d["tables"][0].update(bogus_t=1), "bogus_t"),
    (lambda d: d["columns"]["t"][0].update(bogus_c=1), "bogus_c"),
])
def test_a_schema_dump_with_an_unknown_key_is_refused(tmp_path, edit, key):
    dump = load_schema(_envelope()).model_dump(mode="json")
    edit(dump)
    path = tmp_path / "schema.solved.json"
    path.write_text(json.dumps(dump), encoding="utf-8")
    with pytest.raises(SchemaValidationError, match=f"'{key}'"):
        load_schema(path)
    with pytest.raises(SchemaValidationError, match=f"'{key}'"):
        misata.generate_from_schema(dump)


# ── Correlation matrices ─────────────────────────────────────────────────────

MATRIX = {"method": "cholesky",
          "matrix": {"columns": ["id", "amount"], "values": {"id": [1.0, 0.8],
                                                             "amount": [0.8, 1.0]}}}


@LOADERS
def test_a_correlation_matrix_is_read_by_both_loaders(load, tmp_path):
    doc = _envelope()
    doc["tables"]["t"]["correlations"] = copy.deepcopy(MATRIX)
    schema = load(tmp_path, doc)
    assert schema.tables[0].correlations == [{"col_a": "id", "col_b": "amount", "r": 0.8}]
    validator = jsonschema.Draft202012Validator(_schemas.load("misata.schema.json"))
    assert list(validator.iter_errors(doc)) == []


# ── Column types ─────────────────────────────────────────────────────────────

def test_the_published_column_types_are_the_types_the_loaders_read():
    from misata.compat import _NATIVE_TYPES, _TYPE_MAP

    column = _schemas.load("misata.schema.json")["$defs"]["column"]
    assert set(column["properties"]["type"]["enum"]) == _NATIVE_TYPES | set(_TYPE_MAP)
    assert "type" not in column.get("required", [])


def test_a_column_without_a_type_is_text_and_valid(tmp_path):
    doc = _envelope()
    doc["tables"]["t"]["columns"]["note"] = {"text_type": "sentence"}
    validator = jsonschema.Draft202012Validator(_schemas.load("misata.schema.json"))
    assert list(validator.iter_errors(doc)) == []
    assert _yaml(tmp_path, doc).get_columns("t")[-1].type == "text"


@pytest.mark.parametrize("alias", ["varchar", "bigint", "timestamp", "decimal", "list"])
def test_a_type_alias_validates(alias):
    doc = _envelope()
    doc["tables"]["t"]["columns"]["x"] = {"type": alias}
    validator = jsonschema.Draft202012Validator(_schemas.load("misata.schema.json"))
    assert list(validator.iter_errors(doc)) == []
