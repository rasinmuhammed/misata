"""``misata dbt-seed --from-project`` writes raw tables where the project's sources read them.

These run without dbt: they check the files and tables the command writes.
``tests/test_dbt_build.py`` runs ``dbt build`` on the result.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
import yaml
from click.testing import CliRunner

from misata.cli import main

PROJECT_YML = """
name: shop
version: "1.0.0"
profile: shop
model-paths: ["models"]
seed-paths: ["seeds"]
macro-paths: ["macros"]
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
      - name: orders
        columns:
          - name: order_id
            data_tests: [unique, not_null]
          - name: customer_id
            data_tests:
              - relationships:
                  arguments: {to: "source('shop', 'customers')", field: customer_id}
          - name: region_code
            data_tests:
              - relationships:
                  arguments: {to: "ref('regions')", field: code}
"""

SEEDS_YML = """
version: 2
seeds:
  - name: regions
    columns:
      - name: code
        data_tests: [unique, not_null]
"""

MODELS_YML = """
version: 2
models:
  - name: fct_orders
    columns:
      - name: order_id
        data_tests: [unique, not_null]
"""


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / "dbt_project.yml").write_text(PROJECT_YML)
    for d in ("models", "seeds", "macros"):
        (tmp_path / d).mkdir()
    (tmp_path / "models" / "sources.yml").write_text(SOURCES_YML)
    (tmp_path / "models" / "marts.yml").write_text(MODELS_YML)
    (tmp_path / "models" / "fct_orders.sql").write_text(
        "select * from {{ source('shop', 'orders') }}")
    (tmp_path / "seeds" / "seeds.yml").write_text(SEEDS_YML)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _run(*args: str):
    result = CliRunner().invoke(main, ["dbt-seed", "--from-project", "--rows", "30", *args])
    assert result.exit_code == 0, result.output
    return result


def test_sources_become_seeds_and_models_are_left_to_dbt(project: Path):
    _run()
    written = sorted(p.name for p in (project / "seeds").glob("*.csv"))
    assert written == ["orders.csv", "raw_customers.csv", "regions.csv"]
    assert not (project / "seeds" / "fct_orders.csv").exists()


def test_each_source_seed_lands_where_its_source_reads(project: Path):
    _run()
    props = yaml.safe_load((project / "seeds" / "_misata_sources.yml").read_text())
    by_name = {s["name"]: s["config"] for s in props["seeds"]}
    assert set(by_name) == {"raw_customers", "orders"}
    assert by_name["raw_customers"]["schema"] == "raw"
    assert by_name["raw_customers"]["alias"] == "raw_customers"
    assert by_name["raw_customers"]["meta"]["misata_source"] == "shop.customers"
    macro = (project / "macros" / "misata_source_schema.sql").read_text()
    assert "macro generate_schema_name" in macro
    assert "default__generate_schema_name" in macro


def test_generated_seeds_satisfy_the_source_tests(project: Path):
    _run()
    customers = pd.read_csv(project / "seeds" / "raw_customers.csv")
    orders = pd.read_csv(project / "seeds" / "orders.csv")
    regions = pd.read_csv(project / "seeds" / "regions.csv")
    assert customers["customer_id"].is_unique
    assert set(customers["tier"]) <= {"free", "pro", "enterprise"}
    assert set(orders["customer_id"]) <= set(customers["customer_id"])
    assert set(orders["region_code"]) <= set(regions["code"])


def test_a_project_schema_macro_is_left_alone(project: Path):
    own = "{% macro generate_schema_name(custom_schema_name, node) %}x{% endmacro %}"
    (project / "macros" / "schemas.sql").write_text(own)
    result = _run()
    assert not (project / "macros" / "misata_source_schema.sql").exists()
    assert "generate_schema_name" in result.output


def test_the_manifest_can_be_named(project: Path, tmp_path: Path):
    from test_dbt_contract import _manifest

    path = tmp_path / "elsewhere.json"
    path.write_text(json.dumps(_manifest()))
    result = CliRunner().invoke(main, ["dbt-seed", "--from-manifest", str(path), "--rows", "20",
                                       "--json"])
    envelope = json.loads(result.output)
    assert envelope["ok"], envelope
    assert envelope["data"]["source"] == "manifest"
    assert sorted(envelope["data"]["tables"]) == ["orders", "raw_customers", "regions"]
    untranslated = envelope["data"]["untranslated"]
    assert any(u["where"] == "shop.orders.status"
               and u["declaration"] == "my_package.is_shipped_status" for u in untranslated)


def test_target_schema_writes_sources_into_the_database(project: Path):
    duckdb = pytest.importorskip("duckdb")
    url = f"duckdb:///{project / 'warehouse.duckdb'}"
    _run("--target-schema", "raw", "--db-url", url)
    assert not (project / "seeds" / "raw_customers.csv").exists()
    assert (project / "seeds" / "regions.csv").exists()
    con = duckdb.connect(str(project / "warehouse.duckdb"))
    try:
        assert con.execute("select count(*) from raw.raw_customers").fetchone()[0] == 30
        orphans = con.execute(
            "select count(*) from raw.orders o left join raw.raw_customers c "
            "using (customer_id) where c.customer_id is null").fetchone()[0]
        assert orphans == 0
    finally:
        con.close()


def test_target_schema_refuses_tables_that_have_rows(project: Path):
    pytest.importorskip("duckdb")
    url = f"duckdb:///{project / 'warehouse.duckdb'}"
    _run("--target-schema", "raw", "--db-url", url)
    again = CliRunner().invoke(main, ["dbt-seed", "--from-project", "--rows", "30",
                                      "--target-schema", "raw", "--db-url", url])
    assert again.exit_code != 0
    assert "already" in again.output and "--truncate" in again.output
    forced = CliRunner().invoke(main, ["dbt-seed", "--from-project", "--rows", "30",
                                       "--target-schema", "raw", "--db-url", url, "--force"])
    assert forced.exit_code != 0, "--force overwrites files; it never empties tables"
    _run("--target-schema", "raw", "--db-url", url, "--truncate")


def test_target_schema_removes_only_the_seed_config_misata_wrote(project: Path):
    pytest.importorskip("duckdb")
    _run()
    written = project / "seeds" / "_misata_sources.yml"
    macro = project / "macros" / "misata_source_schema.sql"
    assert written.exists() and macro.exists()
    mine = project / "macros" / "mine.sql"
    mine.write_text("{% macro hello() %}hi{% endmacro %}")
    _run("--target-schema", "raw", "--db-url", f"duckdb:///{project / 'w.duckdb'}")
    assert not written.exists() and not macro.exists()
    assert mine.exists()


def test_a_generate_schema_name_from_an_installed_package_is_noticed(project: Path):
    package = project / "dbt_packages" / "helpers" / "macros"
    package.mkdir(parents=True)
    (package / "schemas.sql").write_text(
        "{% macro generate_schema_name(custom_schema_name, node) %}x{% endmacro %}")
    result = _run()
    assert "dbt_packages/helpers/macros/schemas.sql" in result.output
    assert not (project / "macros" / "misata_source_schema.sql").exists()


def test_target_schema_needs_a_database(project: Path):
    result = CliRunner().invoke(main, ["dbt-seed", "--from-project", "--target-schema", "raw"])
    assert result.exit_code == 2
    assert "--db-url" in result.output


def test_target_schema_writes_into_postgres(project: Path):
    import os

    url = os.environ.get("MISATA_TEST_PG_URL")
    if not url:
        pytest.skip("set MISATA_TEST_PG_URL to a scratch Postgres database")
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(url, autocommit=True) as con:
        con.execute("DROP SCHEMA IF EXISTS misata_dbt_test CASCADE")
    _run("--target-schema", "misata_dbt_test", "--db-url", url)
    _run("--target-schema", "misata_dbt_test", "--db-url", url, "--truncate")
    with psycopg.connect(url, autocommit=True) as con:
        try:
            orphans = con.execute(
                "select count(*) from misata_dbt_test.orders o "
                "left join misata_dbt_test.raw_customers c using (customer_id) "
                "where c.customer_id is null").fetchone()[0]
            count = con.execute("select count(*) from misata_dbt_test.raw_customers").fetchone()[0]
        finally:
            con.execute("DROP SCHEMA misata_dbt_test CASCADE")
    assert (orphans, count) == (0, 30)
