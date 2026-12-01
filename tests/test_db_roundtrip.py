"""Introspect a database, seed it, and let the database itself find no violation.

One DDL per dialect declares what a real schema does: range, IN and
column-to-column CHECKs, a composite primary and foreign key, a
self-reference, identity and generated columns, NUMERIC(p,s) and
varchar(n), a default and a view. Each round trip reads the schema back
from the live database, seeds it in one transaction with every constraint
enforced, and then asks the database to re-check what it holds.

SQLite and DuckDB always run. Postgres runs when ``MISATA_TEST_PG_URL``
names a server this suite may create and drop databases on.
"""

from __future__ import annotations

import os
import sqlite3
import uuid
import warnings
from contextlib import contextmanager
from typing import Iterator

import pytest

import misata
from misata.db import seed_database, verify_referential_integrity
from misata.exceptions import ConfigurationError
from misata.introspect import schema_from_db

warnings.filterwarnings("ignore")

SQLITE_DDL = """
CREATE TABLE customers (
  customer_id INTEGER PRIMARY KEY,
  email VARCHAR(40) NOT NULL UNIQUE,
  tier TEXT NOT NULL CHECK (tier IN ('free', 'pro', 'enterprise')),
  credit_limit NUMERIC(10,2) NOT NULL CHECK (credit_limit >= 0 AND credit_limit <= 5000),
  discount NUMERIC(4,3) NOT NULL CHECK (discount >= 0 AND discount < 1),
  age INTEGER CHECK (age BETWEEN 18 AND 99),
  status TEXT NOT NULL DEFAULT 'active',
  created_at TIMESTAMP NOT NULL,
  closed_at TIMESTAMP,
  CHECK (closed_at IS NULL OR closed_at >= created_at)
);
CREATE TABLE employees (
  employee_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  manager_id INTEGER REFERENCES employees(employee_id)
);
CREATE TABLE orders (
  order_id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
  rep_id INTEGER REFERENCES employees(employee_id),
  quantity INTEGER NOT NULL CHECK (quantity > 0),
  total REAL GENERATED ALWAYS AS (quantity * 2.0) VIRTUAL
);
CREATE TABLE order_items (
  order_id INTEGER NOT NULL REFERENCES orders(order_id),
  line_no INTEGER NOT NULL,
  qty INTEGER NOT NULL CHECK (qty > 0),
  PRIMARY KEY (order_id, line_no)
);
CREATE TABLE shipments (
  ship_id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL,
  line_no INTEGER NOT NULL,
  FOREIGN KEY (order_id, line_no) REFERENCES order_items(order_id, line_no)
);
CREATE VIEW big_orders AS SELECT * FROM orders WHERE quantity > 5;
"""

DUCKDB_DDL = """
CREATE TABLE customers (
  customer_id BIGINT PRIMARY KEY,
  email VARCHAR(40) NOT NULL UNIQUE,
  tier VARCHAR NOT NULL CHECK (tier IN ('free', 'pro', 'enterprise')),
  credit_limit DECIMAL(10,2) NOT NULL CHECK (credit_limit >= 0 AND credit_limit <= 5000),
  discount DECIMAL(4,3) NOT NULL CHECK (discount >= 0 AND discount < 1),
  status VARCHAR NOT NULL DEFAULT 'active',
  created_at TIMESTAMP NOT NULL,
  closed_at TIMESTAMP,
  CHECK (closed_at IS NULL OR closed_at >= created_at)
);
COMMENT ON COLUMN customers.credit_limit IS 'USD credit limit';
CREATE TABLE employees (
  employee_id INTEGER PRIMARY KEY,
  name VARCHAR NOT NULL,
  manager_id INTEGER REFERENCES employees(employee_id)
);
CREATE TABLE orders (
  order_id INTEGER PRIMARY KEY,
  customer_id BIGINT NOT NULL REFERENCES customers(customer_id),
  quantity INTEGER NOT NULL CHECK (quantity > 0),
  total DOUBLE GENERATED ALWAYS AS (quantity * 2.0) VIRTUAL
);
CREATE TABLE order_items (
  order_id INTEGER NOT NULL REFERENCES orders(order_id),
  line_no INTEGER NOT NULL,
  qty INTEGER NOT NULL CHECK (qty > 0),
  PRIMARY KEY (order_id, line_no)
);
CREATE TABLE shipments (
  ship_id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL,
  line_no INTEGER NOT NULL,
  FOREIGN KEY (order_id, line_no) REFERENCES order_items(order_id, line_no)
);
CREATE VIEW big_orders AS SELECT * FROM orders WHERE quantity > 5;
"""

POSTGRES_DDL = """
CREATE TYPE tier_t AS ENUM ('free', 'pro', 'enterprise');
CREATE TABLE customers (
  customer_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  email VARCHAR(40) NOT NULL UNIQUE,
  tier tier_t NOT NULL,
  plan TEXT NOT NULL CHECK (plan IN ('basic', 'plus')),
  credit_limit NUMERIC(10,2) NOT NULL CHECK (credit_limit >= 0 AND credit_limit <= 5000),
  discount NUMERIC(4,3) NOT NULL CHECK (discount >= 0 AND discount < 1),
  status TEXT NOT NULL DEFAULT 'active',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at TIMESTAMPTZ,
  CHECK (closed_at IS NULL OR closed_at >= created_at)
);
COMMENT ON COLUMN customers.credit_limit IS 'USD credit limit';
CREATE TABLE employees (
  employee_id SERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  manager_id INTEGER REFERENCES employees(employee_id)
);
CREATE TABLE orders (
  order_id SERIAL PRIMARY KEY,
  customer_id BIGINT NOT NULL REFERENCES customers(customer_id),
  quantity INTEGER NOT NULL CHECK (quantity > 0),
  total NUMERIC GENERATED ALWAYS AS (quantity * 2.0) STORED
);
CREATE TABLE order_items (
  order_id INTEGER NOT NULL REFERENCES orders(order_id),
  line_no INTEGER NOT NULL,
  qty INTEGER NOT NULL CHECK (qty > 0),
  PRIMARY KEY (order_id, line_no)
);
CREATE TABLE shipments (
  ship_id SERIAL PRIMARY KEY,
  order_id INTEGER NOT NULL,
  line_no INTEGER NOT NULL,
  FOREIGN KEY (order_id, line_no) REFERENCES order_items(order_id, line_no)
);
CREATE VIEW big_orders AS SELECT * FROM orders WHERE quantity > 5;
"""

TABLES = {"customers", "employees", "orders", "order_items", "shipments"}

PG_URL = os.environ.get("MISATA_TEST_PG_URL")


# --------------------------------------------------------------------------- #
# Databases
# --------------------------------------------------------------------------- #

def _sqlite(tmp_path, ddl: str = SQLITE_DDL) -> str:
    path = tmp_path / "rt.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(ddl)
    return f"sqlite:///{path}"


def _duckdb(tmp_path, ddl: str = DUCKDB_DDL) -> str:
    duckdb = pytest.importorskip("duckdb")
    path = tmp_path / "rt.duckdb"
    conn = duckdb.connect(str(path))
    conn.execute(ddl)
    conn.close()
    return f"duckdb:///{path}"


@contextmanager
def _postgres_database() -> Iterator[str]:
    """A fresh, empty Postgres database on the test server, dropped afterwards."""
    psycopg = pytest.importorskip("psycopg")
    name = f"misata_rt_{uuid.uuid4().hex[:12]}"
    admin = psycopg.connect(PG_URL, autocommit=True)
    admin.execute(f"CREATE DATABASE {name}")
    try:
        from urllib.parse import urlsplit, urlunsplit
        parts = urlsplit(PG_URL)
        yield urlunsplit(parts._replace(path=f"/{name}"))
    finally:
        admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.close()


def _pg_apply(url: str, ddl: str) -> None:
    import psycopg

    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(ddl)


requires_pg = pytest.mark.skipif(
    not PG_URL, reason="MISATA_TEST_PG_URL is not set; it names a Postgres server this "
                       "suite may create and drop databases on")


# --------------------------------------------------------------------------- #
# Introspection
# --------------------------------------------------------------------------- #

def _check_introspected(schema) -> None:
    assert {t.name for t in schema.tables} == TABLES          # the view is not a table
    cols = {(t, c.name): c for t, cs in schema.columns.items() for c in cs}
    customers = schema.get_table("customers")
    assert any(c.type == "inequality" and c.column_a == "closed_at" for c in customers.constraints)
    assert cols[("customers", "tier")].distribution_params["choices"] == ["free", "pro", "enterprise"]
    limit = cols[("customers", "credit_limit")].distribution_params
    assert (limit["min"], limit["max"], limit["decimals"]) == (0, 5000, 2)
    assert cols[("customers", "discount")].distribution_params["max"] < 1
    assert cols[("orders", "total")].computed == "generated"
    items = schema.get_table("order_items")
    assert any(c.type == "unique_combination" and c.group_by == ["order_id", "line_no"]
               for c in items.constraints)
    keyed = {(r.child_table, r.child_key): r for r in schema.relationships}
    assert keyed[("shipments", "line_no")].partition_by == ["order_id"]
    assert keyed[("employees", "manager_id")].parent_table == "employees"
    assert schema.report.untranslated == []


def test_sqlite_introspection_reads_every_declared_constraint(tmp_path):
    schema = schema_from_db(_sqlite(tmp_path), default_rows=50)
    _check_introspected(schema)
    assert cols_of(schema, "customers", "email").distribution_params["max_length"] == 40
    assert "CREATE VIEW big_orders" in schema.ddl


def test_duckdb_introspection_reads_every_declared_constraint(tmp_path):
    schema = schema_from_db(_duckdb(tmp_path), default_rows=50)
    _check_introspected(schema)
    assert cols_of(schema, "customers", "credit_limit").description == "USD credit limit"
    assert schema.ddl is None


@requires_pg
def test_postgres_introspection_reads_every_declared_constraint():
    with _postgres_database() as url:
        _pg_apply(url, POSTGRES_DDL)
        schema = schema_from_db(url, default_rows=50)
    _check_introspected(schema)
    assert cols_of(schema, "customers", "customer_id").computed == "identity"
    assert cols_of(schema, "customers", "plan").distribution_params["choices"] == ["basic", "plus"]
    assert cols_of(schema, "customers", "email").distribution_params["max_length"] == 40
    assert cols_of(schema, "customers", "credit_limit").description == "USD credit limit"


def cols_of(schema, table, column):
    return next(c for c in schema.columns[table] if c.name == column)


# --------------------------------------------------------------------------- #
# Seeding: zero violations, checked by the database
# --------------------------------------------------------------------------- #

def _seed(url: str):
    schema = schema_from_db(url, default_rows=60)
    schema.seed = 11
    report = seed_database(schema, url, use_llm=False)
    assert set(report.table_rows) == TABLES
    assert all(n > 0 for n in report.table_rows.values()), report.table_rows
    integrity = verify_referential_integrity(schema, url)
    assert integrity.verified and integrity.complete, integrity.skipped
    return schema, report


def test_sqlite_round_trip_has_no_violation(tmp_path):
    url = _sqlite(tmp_path)
    _seed(url)
    with sqlite3.connect(url[len("sqlite:///"):]) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # The generated column holds the database's own value.
        bad = conn.execute("SELECT COUNT(*) FROM orders WHERE total <> quantity * 2.0").fetchone()
        assert bad[0] == 0
        shipped = conn.execute(
            "SELECT COUNT(*) FROM shipments s LEFT JOIN order_items i "
            "ON i.order_id = s.order_id AND i.line_no = s.line_no WHERE i.order_id IS NULL")
        assert shipped.fetchone()[0] == 0


def test_duckdb_round_trip_has_no_violation(tmp_path):
    import duckdb

    url = _duckdb(tmp_path)
    _seed(url)
    conn = duckdb.connect(url[len("duckdb:///"):])
    try:
        assert conn.execute("SELECT COUNT(*) FROM orders WHERE total <> quantity * 2.0").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM customers WHERE discount >= 1 OR credit_limit > 5000"
                            ).fetchone()[0] == 0
    finally:
        conn.close()


@requires_pg
def test_postgres_round_trip_has_no_violation():
    import psycopg

    with _postgres_database() as url:
        _pg_apply(url, POSTGRES_DDL)
        schema, report = _seed(url)
        with psycopg.connect(url) as conn:
            # Every constraint, re-validated by the server over the stored rows.
            for table, name in conn.execute(
                    "SELECT conrelid::regclass::text, conname FROM pg_constraint "
                    "WHERE connamespace = 'public'::regnamespace AND contype IN ('c', 'f')"):
                conn.execute(f'ALTER TABLE "{table}" DROP CONSTRAINT "{name}", '
                             f'ADD CONSTRAINT "{name}" '
                             + conn.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                                            "WHERE conname = %s", (name,)).fetchone()[0])
            conn.rollback()
            ids = conn.execute("SELECT min(customer_id), max(customer_id), count(*) FROM customers"
                               ).fetchone()
            assert ids == (1, report.table_rows["customers"], report.table_rows["customers"])
            # The application's next insert gets a fresh key.
            conn.execute("INSERT INTO employees (name) VALUES ('next')")


def test_an_untranslated_check_is_refused_unless_allowed(tmp_path):
    ddl = ("CREATE TABLE codes (code_id INTEGER PRIMARY KEY, "
           "code TEXT NOT NULL CHECK (code LIKE 'C%'));")
    url = _sqlite(tmp_path, ddl)
    schema = schema_from_db(url, default_rows=20)
    assert [i.expression for i in schema.report.untranslated] == ["code LIKE 'C%'"]
    with pytest.raises(ConfigurationError, match="allow_untranslated"):
        seed_database(schema, url, use_llm=False)
    assert misata_rows(url, "codes") == 0
    # Allowed, the database still checks every row: these violate, so nothing is written.
    with pytest.raises(sqlite3.IntegrityError):
        seed_database(schema, url, use_llm=False, allow_untranslated=True)
    assert misata_rows(url, "codes") == 0
    # Declared in the schema, the rule holds and the rows go in.
    code = cols_of(schema, "codes", "code")
    code.distribution_params["pattern"] = "C\\d{4}"
    seed_database(schema, url, use_llm=False, allow_untranslated=True)
    assert misata_rows(url, "codes") == 20


def misata_rows(url: str, table: str) -> int:
    from misata.db import table_row_counts

    return table_row_counts(url, [table])[table]


def test_a_heuristic_never_contradicts_a_declared_check(tmp_path):
    ddl = """CREATE TABLE products (
        product_id INTEGER PRIMARY KEY,
        price NUMERIC(5,2) NOT NULL CHECK (price BETWEEN 1 AND 50),
        quantity INTEGER NOT NULL CHECK (quantity >= 20),
        status TEXT NOT NULL CHECK (status IN ('live', 'retired')),
        state VARCHAR(2) NOT NULL
    );"""
    url = _sqlite(tmp_path, ddl)
    schema = schema_from_db(url, default_rows=300)
    price = cols_of(schema, "products", "price").distribution_params
    assert (price["min"], price["max"]) == (1, 50)
    assert cols_of(schema, "products", "status").distribution_params["choices"] == ["live", "retired"]
    state = cols_of(schema, "products", "state").distribution_params
    assert all(len(v) <= 2 for v in state.get("choices", []))
    schema.seed = 3
    seed_database(schema, url, use_llm=False)


# --------------------------------------------------------------------------- #
# create=True
# --------------------------------------------------------------------------- #

def test_create_runs_the_ddl_verbatim_on_sqlite(tmp_path):
    direct = _sqlite(tmp_path)
    schema = misata.from_ddl(SQLITE_DDL, default_rows=30)
    schema.seed = 2
    created = tmp_path / "created.db"
    report = seed_database(schema, f"sqlite:///{created}", create=True, use_llm=False)
    assert set(report.created_tables) == TABLES
    master = "SELECT type, name, sql FROM sqlite_master ORDER BY name"
    with sqlite3.connect(direct[len("sqlite:///"):]) as a, sqlite3.connect(created) as b:
        assert a.execute(master).fetchall() == b.execute(master).fetchall()


def test_create_runs_the_ddl_verbatim_on_duckdb(tmp_path):
    import duckdb

    direct = _duckdb(tmp_path)
    schema = misata.from_ddl(DUCKDB_DDL, default_rows=30)
    schema.seed = 2
    created = tmp_path / "created.duckdb"
    seed_database(schema, f"duckdb:///{created}", create=True, use_llm=False)
    query = ("SELECT table_name, constraint_type, constraint_text FROM duckdb_constraints() "
             "ORDER BY ALL")
    a = duckdb.connect(direct[len("duckdb:///"):])
    b = duckdb.connect(str(created))
    try:
        assert a.execute(query).fetchall() == b.execute(query).fetchall()
    finally:
        a.close()
        b.close()


@requires_pg
def test_create_gives_the_same_pg_constraint_set_as_applying_the_ddl():
    query = ("SELECT conrelid::regclass::text, conname, contype, pg_get_constraintdef(oid) "
             "FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 1, 2")
    import psycopg

    with _postgres_database() as direct:
        _pg_apply(direct, POSTGRES_DDL)
        with psycopg.connect(direct) as conn:
            expected = conn.execute(query).fetchall()
    with _postgres_database() as url:
        schema = misata.from_ddl(POSTGRES_DDL, default_rows=30)
        schema.seed = 2
        seed_database(schema, url, create=True, use_llm=False)
        with psycopg.connect(url) as conn:
            assert conn.execute(query).fetchall() == expected
            assert conn.execute("SELECT COUNT(*) FROM shipments").fetchone()[0] > 0


def test_create_with_some_tables_present_is_refused(tmp_path):
    url = _sqlite(tmp_path, "CREATE TABLE customers (customer_id INTEGER PRIMARY KEY);")
    schema = misata.from_ddl(SQLITE_DDL, default_rows=10)
    with pytest.raises(ConfigurationError, match="already"):
        seed_database(schema, url, create=True, use_llm=False)


def test_a_schema_without_ddl_creates_keys_types_and_checks(tmp_path):
    schema = misata.load_schema({
        "__seed__": 5,
        "products": {"__rows__": 20,
                     "sku": {"type": "text", "unique": True, "nullable": False,
                             "pattern": "SKU-####"},
                     "grade": {"type": "categorical", "choices": ["a", "b"]},
                     "price": {"type": "float", "distribution": "uniform", "min": 1, "max": 9}},
        "order_lines": {"__rows__": 40,
                        "order_no": {"type": "int", "distribution": "uniform", "min": 1,
                                     "max": 10**6, "nullable": False},
                        "line_no": {"type": "int", "distribution": "uniform", "min": 1,
                                    "max": 10**6, "nullable": False},
                        "sku": {"type": "foreign_key", "references": "products.sku"},
                        "__constraints__": [{"name": "pk", "type": "unique_combination",
                                             "group_by": ["order_no", "line_no"],
                                             "action": "drop"}]},
    })
    path = tmp_path / "plain.db"
    seed_database(schema, f"sqlite:///{path}", create=True, use_llm=False)
    with sqlite3.connect(path) as conn:
        sql = dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
        types = {r[1]: r[2] for r in conn.execute("PRAGMA table_info(order_lines)")}
    assert '"sku" TEXT PRIMARY KEY' in sql["products"]
    assert "CHECK (\"grade\" IN ('a', 'b'))" in sql["products"]
    assert 'CHECK ("price" >= 1 AND "price" <= 9)' in sql["products"]
    assert 'PRIMARY KEY ("order_no", "line_no")' in sql["order_lines"]
    assert types["sku"] == "TEXT"


# --------------------------------------------------------------------------- #
# Consent
# --------------------------------------------------------------------------- #

def test_duckdb_seeding_keeps_the_consent_rules(tmp_path):
    url = _duckdb(tmp_path, "CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER);"
                            "INSERT INTO t VALUES (1, 1);")
    schema = misata.from_ddl("CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER);", default_rows=5)
    with pytest.raises(ConfigurationError, match="already have rows"):
        seed_database(schema, url, use_llm=False)
    assert misata_rows(url, "t") == 1
    seed_database(schema, url, use_llm=False, append=True)
    assert misata_rows(url, "t") == 1
    report = seed_database(schema, url, use_llm=False, truncate=True)
    assert report.truncated_tables == ["t"] and misata_rows(url, "t") == 5


def test_a_failed_duckdb_seed_writes_nothing(tmp_path):
    url = _duckdb(tmp_path, "CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER CHECK (n < 0));")
    schema = misata.from_ddl("CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER);", default_rows=5)
    import duckdb

    with pytest.raises(duckdb.ConstraintException, match="CHECK constraint"):
        seed_database(schema, url, use_llm=False)
    assert misata_rows(url, "t") == 0


# --------------------------------------------------------------------------- #
# The guide's code runs as written
# --------------------------------------------------------------------------- #

def test_the_seeding_guides_python_runs(tmp_path, monkeypatch, capsys):
    import re
    from pathlib import Path

    page = (Path(__file__).resolve().parents[1] / "docs" / "guides"
            / "seed-a-live-database.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)```", page, re.S)
    assert blocks
    monkeypatch.chdir(tmp_path)
    namespace: dict = {}
    for block in blocks:
        exec(compile(block, "seed-a-live-database.md", "exec"), namespace)
    out = capsys.readouterr().out
    assert "Every constraint was translated." in out
    assert namespace["report"].table_rows["orders"] > 0
    with pytest.raises(ConfigurationError):
        namespace["seed_database"](namespace["schema"], "sqlite:///shop.db")


# --------------------------------------------------------------------------- #
# A schema-qualified target and tables generated elsewhere
# --------------------------------------------------------------------------- #

TEAMS = """
CREATE TABLE teams (team_id INTEGER PRIMARY KEY, tier TEXT NOT NULL CHECK (tier IN ('a', 'b')));
CREATE TABLE players (player_id INTEGER PRIMARY KEY,
                      team_id INTEGER NOT NULL REFERENCES teams(team_id));
"""


def _plain(rows: int = 12):
    """The TEAMS schema without its DDL, so create builds the tables itself."""
    schema = misata.from_ddl(TEAMS, default_rows=rows)
    schema.ddl = None
    schema.seed = 4
    return schema


def test_insert_tables_writes_given_rows_into_a_schema_with_renamed_relations(tmp_path):
    import duckdb

    from misata.db import insert_tables

    schema = _plain()
    tables = misata.generate_from_schema(schema)
    url = f"duckdb:///{tmp_path / 'w.duckdb'}"
    report = insert_tables(tables, url, schema, create=True, db_schema="raw",
                           table_names={"teams": "raw_teams"})
    assert report.table_rows == {"teams": 12, "players": 12}
    assert report.created_tables == ["teams", "players"]
    with pytest.raises(ConfigurationError, match="raw_teams"):
        insert_tables(tables, url, schema, db_schema="raw", table_names={"teams": "raw_teams"})
    again = insert_tables(tables, url, schema, truncate=True, db_schema="raw",
                          table_names={"teams": "raw_teams"})
    assert again.truncated_tables == ["players", "teams"]
    conn = duckdb.connect(str(tmp_path / "w.duckdb"))
    try:
        orphans = conn.execute("SELECT count(*) FROM raw.players p LEFT JOIN raw.raw_teams t "
                               "USING (team_id) WHERE t.team_id IS NULL").fetchone()[0]
        fks = conn.execute("SELECT count(*) FROM duckdb_constraints() WHERE schema_name = 'raw' "
                           "AND constraint_type = 'FOREIGN KEY'").fetchone()[0]
        stored = conn.execute("SELECT count(*) FROM raw.players").fetchone()[0]
    finally:
        conn.close()
    assert (orphans, fks, stored) == (0, 0, 12)   # DuckDB tables Misata creates carry no FKs


def test_insert_tables_creates_only_the_tables_given(tmp_path):
    import duckdb

    from misata.db import insert_tables

    schema = _plain()
    tables = misata.generate_from_schema(schema)
    url = f"duckdb:///{tmp_path / 'w.duckdb'}"
    insert_tables({"players": tables["players"]}, url, schema, create=True, db_schema="raw")
    conn = duckdb.connect(str(tmp_path / "w.duckdb"))
    try:
        names = conn.execute("SELECT table_name FROM duckdb_tables() WHERE schema_name = 'raw'"
                             ).fetchall()
    finally:
        conn.close()
    assert names == [("players",)]


def test_seed_database_into_a_schema(tmp_path):
    url = f"duckdb:///{tmp_path / 'w.duckdb'}"
    report = seed_database(_plain(), url, create=True, db_schema="staging", use_llm=False)
    assert report.table_rows == {"teams": 12, "players": 12}


def test_sqlite_has_no_schemas(tmp_path):
    with pytest.raises(ConfigurationError, match="SQLite has no schemas"):
        seed_database(_plain(), f"sqlite:///{tmp_path / 'x.db'}", create=True, db_schema="raw")


@requires_pg
def test_insert_tables_into_a_postgres_schema():
    import psycopg

    from misata.db import insert_tables

    schema = _plain()
    tables = misata.generate_from_schema(schema)
    with _postgres_database() as url:
        insert_tables(tables, url, schema, create=True, db_schema="raw",
                      table_names={"teams": "raw_teams"})
        insert_tables(tables, url, schema, truncate=True, db_schema="raw",
                      table_names={"teams": "raw_teams"})
        with psycopg.connect(url) as conn:
            counts = conn.execute("SELECT (SELECT count(*) FROM raw.raw_teams), "
                                  "(SELECT count(*) FROM raw.players)").fetchone()
    assert counts == (12, 12)


def test_duckdb_truncate_names_the_foreign_keys_it_cannot_empty(tmp_path):
    url = _duckdb(tmp_path, TEAMS)
    schema = misata.from_ddl(TEAMS, default_rows=5)
    schema.seed = 1
    seed_database(schema, url, use_llm=False)
    with pytest.raises(ConfigurationError, match="players -> teams"):
        seed_database(schema, url, use_llm=False, truncate=True)
    assert misata_rows(url, "players") == 5


def test_an_untranslated_generated_column_does_not_block_seeding(tmp_path):
    ddl = ("CREATE TABLE notes (note_id INTEGER PRIMARY KEY, body TEXT NOT NULL, "
           "body_len INTEGER GENERATED ALWAYS AS (length(body)) VIRTUAL, "
           "odd TEXT GENERATED ALWAYS AS (hex(body)) VIRTUAL);")
    url = _sqlite(tmp_path, ddl)
    schema = schema_from_db(url, default_rows=15)
    assert [i.kind for i in schema.report.untranslated] == ["GENERATED"]
    written = seed_database(schema, url, use_llm=False).table_rows["notes"]
    with sqlite3.connect(url[len("sqlite:///"):]) as conn:
        assert conn.execute("SELECT COUNT(*) FROM notes WHERE body_len = length(body) "
                            "AND odd = hex(body)").fetchone()[0] == written > 0
    tables = misata.generate_from_schema(schema)["notes"]
    assert (tables["body_len"] == tables["body"].str.len()).all()
    assert tables["odd"].isna().all()


def test_timestamp_text_matches_isoformat_to_the_microsecond():
    import numpy as np
    import pandas as pd

    from misata.db import _timestamp_text

    rng = np.random.default_rng(1)
    values = pd.Series(pd.to_datetime("2024-01-01")
                       + pd.to_timedelta(rng.integers(0, 10**12, 500), unit="us"))
    values[::7] = values[::7].dt.floor("s")
    values[3] = pd.NaT
    expected = [v.isoformat(sep=" ") if pd.notnull(v) else None for v in values]
    assert _timestamp_text(values, date_only=False).tolist() == expected
