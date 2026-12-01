"""The dbt contract reader: one translation from a dbt project to a schema.

The project YAML and the manifest dbt writes from it must give the same
schema, raw tables declared as ``sources:`` are generated while models never
are, and anything the reader cannot translate is reported rather than
invented. The manifest shapes below are those dbt-core 1.12 writes.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from misata.dbt import detect_dbt_project
from misata.dbt.contract import (
    ContractReport,
    build_schema_from_dbt,
    parse_dbt_properties,
    parse_manifest,
    read_project,
)

PROJECT_YML = """
name: shop
version: "1.0.0"
profile: shop
model-paths: ["models"]
seed-paths: ["seeds"]
"""

SOURCES_YML = """
version: 2
sources:
  - name: shop
    schema: raw
    tables:
      - name: customers
        identifier: raw_customers
        columns:
          - name: customer_id
            data_tests: [unique, not_null]
          - name: tier
            data_tests:
              - accepted_values:
                  arguments: {values: ['free', 'pro', 'enterprise']}
          - name: signed_up_on
            data_type: date
      - name: orders
        columns:
          - name: order_id
            data_tests: [unique, not_null]
          - name: customer_id
            data_tests:
              - not_null
              - relationships:
                  arguments: {to: "source('shop', 'customers')", field: customer_id}
          - name: region_code
            tests:
              - relationships:
                  to: ref('regions')
                  field: code
          - name: amount
            data_tests:
              - dbt_utils.accepted_range:
                  arguments: {min_value: 0, max_value: 500, inclusive: false}
          - name: status
            data_tests:
              - my_package.is_shipped_status
"""

SEEDS_YML = """
version: 2
seeds:
  - name: regions
    columns:
      - name: code
        data_tests: [unique, not_null]
      - name: label
"""

MODELS_YML = """
version: 2
models:
  - name: fct_orders
    config:
      contract: {enforced: true}
    constraints:
      - type: primary_key
        columns: [order_id]
      - type: check
        expression: "amount >= 0"
    columns:
      - name: order_id
        data_type: integer
      - name: customer_id
        data_type: integer
        constraints:
          - type: not_null
          - type: foreign_key
            to: source('shop', 'customers')
            to_columns: [customer_id]
      - name: tier
        data_type: varchar
        data_tests:
          - accepted_values:
              values: ['free', 'pro', 'enterprise']
      - name: amount
        data_type: numeric(10, 2)
        constraints:
          - type: check
            expression: "amount <= 500"
      - name: shipped_on
        data_type: date
      - name: ordered_on
        data_type: date
    data_tests:
      - dbt_utils.expression_is_true:
          arguments: {expression: "shipped_on >= ordered_on"}
      - dbt_utils.expression_is_true:
          expression: "amount < 10 or amount > 20"
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "dbt_project.yml").write_text(PROJECT_YML)
    (tmp_path / "models").mkdir()
    (tmp_path / "seeds").mkdir()
    (tmp_path / "models" / "sources.yml").write_text(SOURCES_YML)
    (tmp_path / "models" / "marts.yml").write_text(MODELS_YML)
    (tmp_path / "seeds" / "seeds.yml").write_text(SEEDS_YML)
    (tmp_path / "models" / "fct_orders.sql").write_text(
        "select * from {{ source('shop', 'orders') }}")
    return tmp_path


def _columns(schema, table):
    return {c.name: c for c in schema.columns[table]}


# --------------------------------------------------------------------------- #
# Sources are raw tables; models are never generated
# --------------------------------------------------------------------------- #


def test_sources_are_parsed_with_their_placement(project: Path):
    entities, _ = parse_dbt_properties(detect_dbt_project(project))
    by_key = {e.key: e for e in entities}
    customers = by_key["shop.customers"]
    assert customers.resource_type == "source"
    assert (customers.source_name, customers.schema, customers.identifier) == (
        "shop", "raw", "raw_customers")
    orders = by_key["shop.orders"]
    assert orders.identifier == "orders"


def test_generates_sources_and_seeds_but_never_models(project: Path):
    schema, report = read_project(project, rows=40, seed=1)
    assert sorted(t.name for t in schema.tables) == ["orders", "raw_customers", "regions"]
    assert "fct_orders" not in report.targets
    assert report.source == "yaml"


def test_a_source_is_named_after_the_table_it_lands_in(project: Path):
    schema, report = read_project(project, rows=40)
    placement = report.placements["raw_customers"]
    assert (placement.source_name, placement.name) == ("shop", "customers")
    assert (placement.schema, placement.identifier) == ("raw", "raw_customers")


def test_relationships_resolve_to_sources_and_seeds(project: Path):
    schema, report = read_project(project, rows=40)
    rels = {(r.child_table, r.child_key, r.parent_table, r.parent_key)
            for r in schema.relationships}
    assert ("orders", "customer_id", "raw_customers", "customer_id") in rels
    assert ("orders", "region_code", "regions", "code") in rels
    assert report.relationships_translated == 2


def test_a_project_with_only_models_has_nothing_to_generate(tmp_path: Path):
    (tmp_path / "dbt_project.yml").write_text(PROJECT_YML)
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "marts.yml").write_text(MODELS_YML)
    with pytest.raises(ValueError, match="sources"):
        read_project(tmp_path)


def test_asking_for_models_is_refused(project: Path):
    entities, _ = parse_dbt_properties(detect_dbt_project(project))
    with pytest.raises(ValueError, match="never generated"):
        build_schema_from_dbt(entities, target="models")


# --------------------------------------------------------------------------- #
# Translation, through the CHECK translator from_ddl uses
# --------------------------------------------------------------------------- #


def test_exclusive_accepted_range_is_strict(project: Path):
    schema, _ = read_project(project, rows=40)
    amount = _columns(schema, "orders")["amount"]
    assert amount.type in ("int", "float")
    assert amount.distribution_params["min"] > 0
    assert amount.distribution_params["max"] < 500


def test_untranslated_tests_are_reported_never_invented(project: Path):
    _, report = read_project(project, rows=40)
    reported = {(u.where, u.declaration) for u in report.untranslated}
    assert ("shop.orders.status", "my_package.is_shipped_status") in reported
    assert all(u.reason for u in report.untranslated)


def test_model_contracts_and_constraints_are_read(project: Path):
    entities, _ = parse_dbt_properties(detect_dbt_project(project))
    schema, report = build_schema_from_dbt(entities, relations=["fct_orders", "shop.customers"],
                                           rows=40)
    cols = _columns(schema, "fct_orders")
    assert cols["order_id"].unique and cols["order_id"].type == "int"
    assert cols["customer_id"].type == "foreign_key"
    assert cols["tier"].distribution_params["choices"] == ["free", "pro", "enterprise"]
    assert cols["amount"].distribution_params["min"] == 0
    assert cols["amount"].distribution_params["max"] == 500
    table = schema.get_table("fct_orders")
    pairs = {(c.column_a, c.operator, c.column_b) for c in table.constraints
             if c.type == "inequality"}
    assert ("shipped_on", ">=", "ordered_on") in pairs
    reported = {u.declaration for u in report.untranslated}
    assert any("amount < 10 or amount > 20" in d for d in reported)


def test_generated_rows_satisfy_the_contract(project: Path):
    from misata import generate_from_schema

    schema, report = read_project(project, rows=60, seed=5)
    tables = generate_from_schema(schema)
    customers, orders = tables["raw_customers"], tables["orders"]
    assert customers["customer_id"].is_unique and customers["customer_id"].notna().all()
    assert set(customers["tier"]) <= {"free", "pro", "enterprise"}
    assert set(orders["customer_id"]) <= set(customers["customer_id"])
    assert set(orders["region_code"]) <= set(tables["regions"]["code"])
    assert ((orders["amount"] > 0) & (orders["amount"] < 500)).all()


# --------------------------------------------------------------------------- #
# The manifest reads to the same schema as the YAML
# --------------------------------------------------------------------------- #


def _column(name, data_type=None, constraints=None):
    return {"name": name, "description": "", "data_type": data_type,
            "constraints": constraints or [], "meta": {}}


def _test(uid, name, column, model, namespace=None, attached=None, **kwargs):
    return uid, {
        "resource_type": "test", "name": uid.split(".")[2],
        "attached_node": attached, "column_name": column,
        "test_metadata": {"name": name, "namespace": namespace,
                          "kwargs": {"column_name": column,
                                     "model": "{{ get_where_subquery(" + model + ") }}",
                                     **kwargs}},
    }


def _manifest() -> dict:
    tests = dict([
        _test("test.shop.u1", "unique", "customer_id", "source('shop', 'customers')"),
        _test("test.shop.n1", "not_null", "customer_id", "source('shop', 'customers')"),
        _test("test.shop.a1", "accepted_values", "tier", "source('shop', 'customers')",
              values=["free", "pro", "enterprise"]),
        _test("test.shop.u2", "unique", "order_id", "source('shop', 'orders')"),
        _test("test.shop.r1", "relationships", "customer_id", "source('shop', 'orders')",
              to="source('shop', 'customers')", field="customer_id"),
        _test("test.shop.r2", "relationships", "region_code", "source('shop', 'orders')",
              to="ref('regions')", field="code"),
        _test("test.shop.ar", "accepted_range", "amount", "source('shop', 'orders')",
              namespace="dbt_utils", min_value=0, max_value=500, inclusive=False),
        _test("test.shop.x1", "is_shipped_status", "status", "source('shop', 'orders')",
              namespace="my_package"),
        _test("test.shop.u3", "unique", "code", "ref('regions')",
              attached="seed.shop.regions"),
    ])
    return {
        "metadata": {"project_name": "shop", "dbt_version": "1.12.7"},
        "sources": {
            "source.shop.shop.customers": {
                "resource_type": "source", "source_name": "shop", "name": "customers",
                "identifier": "raw_customers", "schema": "raw", "database": "shop",
                "columns": {"customer_id": _column("customer_id"),
                            "tier": _column("tier"),
                            "signed_up_on": _column("signed_up_on", "date")},
            },
            "source.shop.shop.orders": {
                "resource_type": "source", "source_name": "shop", "name": "orders",
                "identifier": "orders", "schema": "raw", "database": "shop",
                "columns": {n: _column(n) for n in
                            ("order_id", "customer_id", "region_code", "amount", "status")},
            },
        },
        "nodes": {
            "seed.shop.regions": {
                "resource_type": "seed", "name": "regions", "schema": "main",
                "alias": "regions", "config": {},
                "columns": {"code": _column("code"), "label": _column("label")},
            },
            "model.shop.fct_orders": {
                "resource_type": "model", "name": "fct_orders", "language": "sql",
                "config": {"materialized": "table"},
                "depends_on": {"nodes": ["source.shop.shop.orders"]},
                "contract": {"enforced": True}, "constraints": [],
                "columns": {"order_id": _column("order_id", "integer")},
            },
            **tests,
        },
    }


def test_manifest_and_yaml_give_the_same_schema(project: Path):
    from_yaml, _ = read_project(project, rows=40, seed=3)
    entities = parse_manifest(_manifest())
    from_manifest, report = build_schema_from_dbt(entities, rows=40, seed=3)

    def shape(schema):
        return (
            sorted((t.name, tuple(c.name for c in schema.columns[t.name])) for t in schema.tables),
            sorted((r.child_table, r.child_key, r.parent_table, r.parent_key)
                   for r in schema.relationships),
            sorted((t, c.name, c.type, c.unique, str(sorted(c.distribution_params.items())))
                   for t, cols in schema.columns.items() for c in cols),
        )

    assert shape(from_manifest) == shape(from_yaml)
    assert {(u.where, u.declaration) for u in report.untranslated} >= {
        ("shop.orders.status", "my_package.is_shipped_status")}


def test_catalog_supplies_types_and_undocumented_columns():
    catalog = {"nodes": {}, "sources": {"source.shop.shop.orders": {"columns": {
        "order_id": {"type": "INTEGER", "index": 1},
        "customer_id": {"type": "INTEGER", "index": 2},
        "ordered_at": {"type": "TIMESTAMP", "index": 3},
        "region_code": {"type": "VARCHAR", "index": 4},
        "amount": {"type": "DECIMAL(10,2)", "index": 5},
        "status": {"type": "VARCHAR", "index": 6},
    }}}}
    entities = parse_manifest(_manifest(), catalog)
    schema, _ = build_schema_from_dbt(entities, rows=20)
    cols = schema.columns["orders"]
    assert [c.name for c in cols] == [
        "order_id", "customer_id", "ordered_at", "region_code", "amount", "status"]
    assert {c.name: c.type for c in cols}["ordered_at"] in ("datetime", "date")


def test_a_stale_manifest_is_reported(project: Path, tmp_path: Path):
    import json
    import os

    target = project / "target"
    target.mkdir()
    (target / "manifest.json").write_text(json.dumps(_manifest()))
    os.utime(target / "manifest.json", (1, 1))
    schema, report = read_project(project, rows=10)
    assert report.source == "manifest"
    assert any("older than" in w for w in report.warnings)


def test_report_is_a_contract_report(project: Path):
    _, report = read_project(project, rows=10)
    assert isinstance(report, ContractReport)
    assert "shop.orders.status" in report.summary()


def test_date_only_columns_are_written_without_a_time(project: Path):
    from misata import generate_from_schema
    from misata.dbt.contract import apply_date_only_columns

    schema, report = read_project(project, rows=20, seed=2)
    tables = generate_from_schema(schema)
    apply_date_only_columns(tables, report)
    assert pd.Series(tables["raw_customers"]["signed_up_on"]).astype(str).str.fullmatch(
        r"\d{4}-\d{2}-\d{2}").all()


def test_a_package_seed_is_left_to_dbt_and_seed_column_types_are_read():
    manifest = _manifest()
    manifest["nodes"]["seed.dbt_date.holidays"] = {
        "resource_type": "seed", "name": "holidays", "package_name": "dbt_date",
        "config": {}, "columns": {"day": _column("day", "date")},
    }
    manifest["nodes"]["seed.shop.regions"].update(
        package_name="shop", config={"column_types": {"code": "integer"}})
    schema, _ = build_schema_from_dbt(parse_manifest(manifest), rows=10)
    assert "holidays" not in {t.name for t in schema.tables}
    assert _columns(schema, "regions")["code"].type == "int"


def test_a_rule_never_turns_a_key_into_a_list(tmp_path: Path):
    (tmp_path / "dbt_project.yml").write_text(PROJECT_YML)
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "sources.yml").write_text("""
version: 2
sources:
  - name: shop
    tables:
      - name: customers
        columns:
          - name: id
            data_tests: [unique]
      - name: orders
        columns:
          - name: customer_id
            data_tests:
              - relationships: {to: "source('shop', 'customers')", field: id}
              - dbt_utils.expression_is_true: {expression: "in (1, 2)"}
          - name: status
            data_tests:
              - accepted_values: {values: [a, b, c]}
              - dbt_utils.expression_is_true: {expression: "in ('b', 'c', 'z')"}
""")
    schema, report = read_project(tmp_path, rows=10)
    cols = _columns(schema, "orders")
    assert cols["customer_id"].type == "foreign_key"
    assert cols["status"].distribution_params["choices"] == ["b", "c"]
    assert any(u.where == "shop.orders.customer_id" for u in report.untranslated)
