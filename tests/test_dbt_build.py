"""``dbt build`` passes the project's own tests on data Misata generated.

Each test writes a small jaffle-shop-style project, generates its raw tables
with the ``misata`` command line and runs real dbt on DuckDB. They need
``dbt-duckdb`` and are skipped without it; CI's pipelines job installs it.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from misata.cli import main


def _dbt_executable() -> str | None:
    """dbt on PATH or beside this interpreter, if it runs."""
    found = shutil.which("dbt") or shutil.which("dbt", path=str(Path(sys.executable).parent))
    if found is None:
        return None
    try:
        ok = subprocess.run([found, "--version"], capture_output=True, timeout=120).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return None
    return found if ok else None


DBT = _dbt_executable()
pytestmark = pytest.mark.skipif(DBT is None, reason="needs dbt with dbt-duckdb on PATH")

PROFILES = """
jaffle:
  target: dev
  outputs:
    dev: {type: duckdb, path: jaffle.duckdb, threads: 1}
"""

PROJECT = """
name: jaffle
version: "1.0.0"
profile: jaffle
model-paths: ["models"]
seed-paths: ["seeds"]
macro-paths: ["macros"]
models:
  jaffle:
    +materialized: table
"""

SOURCES = """
version: 2
sources:
  - name: ecom
    schema: raw
    tables:
      - name: customers
        identifier: raw_customers
        columns:
          - name: id
            data_tests: [unique, not_null]
          - name: name
            data_tests: [not_null]
      - name: orders
        identifier: raw_orders
        columns:
          - name: id
            data_tests: [unique, not_null]
          - name: customer
            data_tests:
              - not_null
              - relationships:
                  arguments: {to: "source('ecom', 'customers')", field: id}
          - name: ordered_at
            data_type: date
          - name: status
            data_tests:
              - accepted_values:
                  arguments: {values: [placed, shipped, completed, returned]}
          - name: order_total
            data_type: numeric(10, 2)
            data_tests:
              - not_null
      - name: payments
        identifier: raw_payments
        columns:
          - name: id
            data_tests: [unique, not_null]
          - name: order_id
            data_tests:
              - relationships:
                  to: source('ecom', 'orders')
                  field: id
          - name: payment_method
            data_tests:
              - accepted_values:
                  values: [credit_card, coupon, bank_transfer, gift_card]
"""

MODELS = """
version: 2
models:
  - name: stg_customers
    columns:
      - name: customer_id
        data_tests: [unique, not_null]
  - name: stg_orders
    columns:
      - name: order_id
        data_tests: [unique, not_null]
      - name: customer_id
        data_tests:
          - relationships:
              arguments: {to: "ref('stg_customers')", field: customer_id}
      - name: status
        data_tests:
          - accepted_values:
              arguments: {values: [placed, shipped, completed, returned]}
  - name: customers
    columns:
      - name: customer_id
        data_tests: [unique, not_null]
"""

SQL = {
    "stg_customers.sql": "select id as customer_id, name from {{ source('ecom', 'customers') }}",
    "stg_orders.sql": ("select id as order_id, customer as customer_id, "
                       "cast(ordered_at as date) as ordered_at, status, order_total "
                       "from {{ source('ecom', 'orders') }}"),
    "stg_payments.sql": ("select id as payment_id, order_id, payment_method "
                         "from {{ source('ecom', 'payments') }}"),
    "customers.sql": (
        "select c.customer_id, c.name, count(o.order_id) as orders, "
        "coalesce(sum(o.order_total), 0) as lifetime_value "
        "from {{ ref('stg_customers') }} c "
        "left join {{ ref('stg_orders') }} o using (customer_id) group by 1, 2"),
}


def _project(root: Path) -> Path:
    (root / "models").mkdir(parents=True)
    (root / "seeds").mkdir()
    (root / "dbt_project.yml").write_text(PROJECT)
    (root / "profiles.yml").write_text(PROFILES)
    (root / "models" / "sources.yml").write_text(SOURCES)
    (root / "models" / "schema.yml").write_text(MODELS)
    for name, sql in SQL.items():
        (root / "models" / name).write_text(sql)
    return root


def dbt(project: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
           "DBT_VERSION_CHECK": "false", "DBT_PROFILES_DIR": str(project)}
    return subprocess.run([str(DBT), *args, "--project-dir", str(project)], cwd=project,
                          env=env, capture_output=True, text=True, timeout=600)


def assert_green(done: subprocess.CompletedProcess) -> None:
    assert done.returncode == 0, done.stdout[-4000:] + done.stderr[-2000:]
    if "Done." in done.stdout:
        assert "ERROR=0" in done.stdout, done.stdout[-4000:]


def misata(project: Path, *args: str, monkeypatch) -> None:
    monkeypatch.chdir(project)
    result = CliRunner().invoke(main, list(args))
    assert result.exit_code == 0, result.output


def test_sources_written_as_seeds_build_green(tmp_path, monkeypatch):
    project = _project(tmp_path / "jaffle")
    misata(project, "dbt-seed", "--from-project", "--rows", "60", monkeypatch=monkeypatch)
    assert not (project / "seeds" / "customers.csv").exists(), "a model was generated"
    assert_green(dbt(project, "seed"))
    done = dbt(project, "build")
    assert_green(done)
    assert "source_accepted_values_ecom_orders_status" in done.stdout


def test_sources_read_from_the_manifest_build_green(tmp_path, monkeypatch):
    project = _project(tmp_path / "jaffle")
    assert_green(dbt(project, "parse"))
    misata(project, "dbt-seed", "--from-project", "--rows", "60", monkeypatch=monkeypatch)
    assert_green(dbt(project, "seed"))
    assert_green(dbt(project, "build"))


def test_sources_written_into_a_schema_build_green(tmp_path, monkeypatch):
    pytest.importorskip("duckdb")
    project = _project(tmp_path / "jaffle")
    url = f"duckdb:///{project / 'jaffle.duckdb'}"
    misata(project, "dbt-seed", "--from-project", "--rows", "60", "--target-schema", "raw",
           "--db-url", url, monkeypatch=monkeypatch)
    assert not list((project / "seeds").glob("*.csv"))
    assert_green(dbt(project, "build"))


SEEDS_PROJECT = """
version: 2
seeds:
  - name: raw_customers
    columns:
      - name: id
        data_tests: [unique, not_null]
  - name: raw_orders
    columns:
      - name: id
        data_tests: [unique, not_null]
      - name: customer_id
        data_tests:
          - relationships:
              arguments: {to: "ref('raw_customers')", field: id}
      - name: status
        data_tests:
          - accepted_values:
              arguments: {values: [placed, shipped, completed]}
"""


def test_raw_tables_declared_as_seeds_build_green(tmp_path, monkeypatch):
    project = tmp_path / "seeded"
    (project / "models").mkdir(parents=True)
    (project / "seeds").mkdir()
    (project / "dbt_project.yml").write_text(PROJECT)
    (project / "profiles.yml").write_text(PROFILES)
    (project / "seeds" / "properties.yml").write_text(SEEDS_PROJECT)
    (project / "models" / "orders.sql").write_text(
        "select o.id as order_id, o.status, c.id as customer_id "
        "from {{ ref('raw_orders') }} o join {{ ref('raw_customers') }} c "
        "on c.id = o.customer_id")
    misata(project, "dbt-seed", "--from-project", "--rows", "40", monkeypatch=monkeypatch)
    assert not (project / "seeds" / "_misata_sources.yml").exists()
    assert_green(dbt(project, "build"))


# --------------------------------------------------------------------------- #
# Known answers: the shipped examples, run as their pages say
# --------------------------------------------------------------------------- #

ROOT = Path(__file__).resolve().parent.parent
RECIPE = ROOT / "examples" / "usecases" / "dbt-known-answer-tests"
EXAMPLE = ROOT / "examples" / "dbt"
BUILT = shutil.ignore_patterns("target", "logs", "*.duckdb", "dbt_packages", ".user.yml")


def _misata_lines(text: str) -> list[list[str]]:
    """The ``misata`` commands in a shell script or a page's bash blocks."""
    joined = re.sub(r"\\\n\s*", " ", text)
    return [shlex.split(line.strip())[1:] for line in joined.splitlines()
            if line.strip().startswith("misata ")]


def _recipe_commands() -> list[list[str]]:
    page = (RECIPE / "README.md").read_text()
    blocks = re.findall(r"```bash\n(.*?)```", page, re.S)
    return [c for block in blocks for c in _misata_lines(block) if c[0] != "attest"]


def _run_recipe(project: Path, monkeypatch) -> None:
    for command in _recipe_commands():
        misata(project, *command, monkeypatch=monkeypatch)


def _june_total(project: Path) -> float:
    import duckdb

    con = duckdb.connect(str(project / "shop.duckdb"), read_only=True)
    try:
        return float(con.execute("select sum(revenue) from fct_monthly_revenue "
                                 "where month = date '2025-06-01'").fetchone()[0])
    finally:
        con.close()


def test_the_recipe_builds_green_and_stays_green_when_a_curve_moves(tmp_path, monkeypatch):
    project = Path(shutil.copytree(RECIPE, tmp_path / "shop", ignore=BUILT))
    assert [c[0] for c in _recipe_commands()] == ["generate", "dbt-known-answer",
                                                  "dbt-known-answer"]
    _run_recipe(project, monkeypatch)
    assert_green(dbt(project, "build", "--profiles-dir", "."))

    spec = project / "misata.yaml"
    spec.write_text(spec.read_text().replace("target_value: 125000", "target_value: 131500"))
    _run_recipe(project, monkeypatch)
    assert_green(dbt(project, "build", "--profiles-dir", "."))
    assert _june_total(project) == 131500.0


def test_the_recipe_fails_when_the_month_boundary_breaks(tmp_path, monkeypatch):
    project = Path(shutil.copytree(RECIPE, tmp_path / "shop", ignore=BUILT))
    _run_recipe(project, monkeypatch)
    model = project / "models" / "fct_monthly_revenue.sql"
    model.write_text(model.read_text().replace(
        "group by 1, 2", "where ordered_at < date '2025-06-30'\ngroup by 1, 2"))
    done = dbt(project, "build", "--profiles-dir", ".")
    assert done.returncode != 0
    assert "FAIL 1 assert_declared_revenue" in re.sub(r"\x1b\[[0-9;]*m", "", done.stdout)
    assert "FAIL 3 assert_declared_channel_revenue" in re.sub(r"\x1b\[[0-9;]*m", "", done.stdout)
    assert _june_total(project) == 121853.68


def test_the_dbt_example_builds_green(tmp_path, monkeypatch):
    project = Path(shutil.copytree(EXAMPLE, tmp_path / "example", ignore=BUILT))
    commands = _misata_lines((project / "generate_seeds.sh").read_text())
    assert [c[0] for c in commands] == ["dbt-seed", "dbt-known-answer"]
    for command in commands:
        misata(project, *command, monkeypatch=monkeypatch)
    assert_green(dbt(project, "build"))
