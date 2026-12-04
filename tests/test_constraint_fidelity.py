"""Every constraint a database declares holds in the seeded rows, or seeding is refused by name.

Each case is one table definition, run four ways on SQLite, DuckDB and
Postgres: applied to the database, read back with ``schema_from_db`` and
seeded; and parsed with ``from_ddl`` and seeded with ``create=True``. The
database checks every row as it arrives, so a seed that returns has zero
violations; a case that cannot be honoured must be refused before anything
is written, naming the constraint.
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
from misata import _dbconn
from misata.db import seed_database, table_row_counts
from misata.exceptions import ConfigurationError
from misata.introspect import schema_from_db

warnings.filterwarnings("ignore")

PG_URL = os.environ.get("MISATA_TEST_PG_URL")
DIALECTS = ["sqlite", "duckdb",
            pytest.param("postgres", marks=pytest.mark.skipif(
                not PG_URL, reason="MISATA_TEST_PG_URL is not set; it names a Postgres server "
                                   "this suite may create and drop databases on"))]
PATHS = ["introspect", "from_ddl"]


@contextmanager
def database(dialect: str, tmp_path) -> Iterator[str]:
    """An empty database of ``dialect``, removed afterwards."""
    if dialect == "sqlite":
        yield f"sqlite:///{tmp_path / 'f.db'}"
    elif dialect == "duckdb":
        pytest.importorskip("duckdb")
        yield f"duckdb:///{tmp_path / 'f.duckdb'}"
    else:
        psycopg = pytest.importorskip("psycopg")
        from urllib.parse import urlsplit, urlunsplit

        name = f"misata_cf_{uuid.uuid4().hex[:10]}"
        with psycopg.connect(PG_URL, autocommit=True) as admin:
            admin.execute(f"CREATE DATABASE {name}")
        try:
            yield urlunsplit(urlsplit(PG_URL)._replace(path=f"/{name}"))
        finally:
            with psycopg.connect(PG_URL, autocommit=True) as admin:
                admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def apply(url: str, ddl: str) -> None:
    dialect, conn = _dbconn.connect(url)
    try:
        for statement in _dbconn.split_statements(ddl):
            _dbconn.execute(conn, dialect, statement)
        conn.commit()
    finally:
        conn.close()


def query(url: str, sql: str):
    dialect, conn = _dbconn.connect(url)
    try:
        return _dbconn.rows(conn, dialect, sql)
    finally:
        conn.close()


def _run(path, dialect, tmp_path, ddl, check_sql=None, **kwargs):
    with database(dialect, tmp_path) as url:
        if path == "introspect":
            try:
                apply(url, ddl)
            except Exception as exc:  # noqa: BLE001 - the dialect cannot declare this case
                pytest.skip(f"{dialect} rejects this DDL: {exc}")
            schema = schema_from_db(url, default_rows=kwargs.get("rows", 60))
            create = False
        else:
            _accepts(dialect, tmp_path, ddl)
            schema = misata.from_ddl(ddl, default_rows=kwargs.get("rows", 60))
            create = True
        schema.seed = 5
        if kwargs.get("adjust"):
            kwargs["adjust"](schema)
        report = seed_database(schema, url, create=create, use_llm=False)
        if check_sql:
            assert query(url, check_sql)[0][0] == 0, check_sql
        return schema, report


def _accepts(dialect: str, tmp_path, ddl: str) -> None:
    """Skip unless ``dialect`` accepts ``ddl``: a dialect that cannot declare a case has none."""
    probe = tmp_path / "probe"
    probe.mkdir(exist_ok=True)
    with database(dialect, probe) as url:
        try:
            apply(url, ddl)
        except Exception as exc:  # noqa: BLE001 - the dialect cannot declare this case
            pytest.skip(f"{dialect} rejects this DDL: {exc}")


def honoured(path, dialect, tmp_path, ddl, check_sql=None, **kwargs):
    schema, report = _run(path, dialect, tmp_path, ddl, check_sql, **kwargs)
    assert schema.report.untranslated == [], schema.report.summary()
    assert all(n > 0 for n in report.table_rows.values()), report.table_rows
    return schema, report


def refused(path, dialect, tmp_path, ddl, match, **kwargs):
    with pytest.raises(ConfigurationError, match=match):
        _run(path, dialect, tmp_path, ddl, **kwargs)


both = pytest.mark.parametrize("path", PATHS)
every = pytest.mark.parametrize("dialect", DIALECTS)


# --------------------------------------------------------------------------- #
# 1. Rules on one column combine by intersection
# --------------------------------------------------------------------------- #

@both
@every
def test_two_checks_on_one_column_both_hold(path, dialect, tmp_path):
    honoured(path, dialect, tmp_path,
             "CREATE TABLE t (id INTEGER PRIMARY KEY, "
             "price NUMERIC(10,2) NOT NULL CHECK (price BETWEEN 50 AND 60), "
             "a INTEGER NOT NULL, b INTEGER NOT NULL, "
             "CHECK (price >= 0), CHECK (a > 5 AND a > 0), CHECK (b = 1 AND b IN (1, 2)));",
             "SELECT COUNT(*) FROM t WHERE price < 50 OR price > 60 OR a <= 5 OR b <> 1")


@both
@every
def test_rules_no_value_satisfies_are_refused(path, dialect, tmp_path):
    refused(path, dialect, tmp_path,
            "CREATE TABLE t (id INTEGER PRIMARY KEY, a INTEGER NOT NULL CHECK (a > 5), "
            "CHECK (a < 3));", "admit no value")


# --------------------------------------------------------------------------- #
# 2. A comparison with something that is not a column is reported
# --------------------------------------------------------------------------- #

@both
@every
def test_a_comparison_with_current_date_is_refused_by_name(path, dialect, tmp_path):
    refused(path, dialect, tmp_path,
            "CREATE TABLE t (id INTEGER PRIMARY KEY, d DATE NOT NULL, "
            "CHECK (d <= CURRENT_DATE));", "(?i)current_date")


# --------------------------------------------------------------------------- #
# 3. IN lists, and an OR of them on one column
# --------------------------------------------------------------------------- #

@both
@every
def test_an_or_of_in_lists_on_one_column_is_one_choice_list(path, dialect, tmp_path):
    honoured(path, dialect, tmp_path,
             "CREATE TABLE t (id INTEGER PRIMARY KEY, a INTEGER NOT NULL, b INTEGER NOT NULL, "
             "CHECK ((a IN (1) OR a IN (2)) AND b > 0));",
             "SELECT COUNT(*) FROM t WHERE a NOT IN (1, 2) OR b <= 0")


@both
@every
def test_an_or_across_columns_is_refused(path, dialect, tmp_path):
    refused(path, dialect, tmp_path,
            "CREATE TABLE t (id INTEGER PRIMARY KEY, a INTEGER NOT NULL, b INTEGER NOT NULL, "
            "CHECK (a > 0 OR b > 0));", "cannot translate")


# --------------------------------------------------------------------------- #
# 4. Rules on a foreign key, and names in another case
# --------------------------------------------------------------------------- #

@both
@every
def test_a_check_on_a_foreign_key_is_refused_by_name(path, dialect, tmp_path):
    refused(path, dialect, tmp_path,
            "CREATE TABLE p (code VARCHAR(10) PRIMARY KEY);"
            "CREATE TABLE c (id INTEGER PRIMARY KEY, "
            "pc VARCHAR(10) NOT NULL REFERENCES p(code) CHECK (pc IN ('A', 'B')));",
            "foreign key pc")


@both
@every
def test_an_unquoted_name_matches_its_column_in_any_case(path, dialect, tmp_path):
    honoured(path, dialect, tmp_path,
             "CREATE TABLE t (id INTEGER PRIMARY KEY, price INTEGER NOT NULL, "
             "CHECK (PRICE BETWEEN 1 AND 5));",
             "SELECT COUNT(*) FROM t WHERE price < 1 OR price > 5")


# --------------------------------------------------------------------------- #
# 5. An ordering between two columns respects both columns' bounds
# --------------------------------------------------------------------------- #

@both
@every
def test_an_ordering_keeps_each_column_inside_its_own_bounds(path, dialect, tmp_path):
    honoured(path, dialect, tmp_path,
             "CREATE TABLE t (id INTEGER PRIMARY KEY, "
             "lo INTEGER NOT NULL CHECK (lo BETWEEN 0 AND 100), "
             "hi INTEGER NOT NULL CHECK (hi BETWEEN 0 AND 10), CHECK (lo < hi));",
             "SELECT COUNT(*) FROM t WHERE lo < 0 OR lo >= hi OR hi > 10")


@both
@every
def test_an_ordering_the_bounds_forbid_is_refused(path, dialect, tmp_path):
    refused(path, dialect, tmp_path,
            "CREATE TABLE t (id INTEGER PRIMARY KEY, "
            "lo INTEGER NOT NULL CHECK (lo BETWEEN 20 AND 30), "
            "hi INTEGER NOT NULL CHECK (hi BETWEEN 0 AND 10), CHECK (lo < hi));",
            "leave no pair")


# --------------------------------------------------------------------------- #
# 6. Constraints declared outside CREATE TABLE
# --------------------------------------------------------------------------- #

@both
@every
def test_alter_table_constraints_and_unique_indexes_hold(path, dialect, tmp_path):
    honoured(path, dialect, tmp_path,
             "CREATE TABLE p (id INTEGER NOT NULL, code VARCHAR(20) NOT NULL, "
             "score INTEGER NOT NULL);"
             "ALTER TABLE p ADD CONSTRAINT p_pk PRIMARY KEY (id);"
             "ALTER TABLE p ADD CONSTRAINT p_score CHECK (score BETWEEN 1 AND 3);"
             "CREATE UNIQUE INDEX p_code ON p (code);"
             "CREATE TABLE c (id INTEGER PRIMARY KEY, p_id INTEGER NOT NULL);"
             "ALTER TABLE c ADD CONSTRAINT c_fk FOREIGN KEY (p_id) REFERENCES p (id);",
             "SELECT COUNT(*) FROM p WHERE score NOT BETWEEN 1 AND 3")


@both
@every
def test_a_partial_unique_index_is_refused_by_name(path, dialect, tmp_path):
    refused(path, dialect, tmp_path,
            "CREATE TABLE t (id INTEGER PRIMARY KEY, code VARCHAR(20) NOT NULL, "
            "live INTEGER NOT NULL);"
            "CREATE UNIQUE INDEX t_live_code ON t (code) WHERE live = 1;",
            "UNIQUE INDEX")


# --------------------------------------------------------------------------- #
# Names, negative bounds, fractional bounds, booleans
# --------------------------------------------------------------------------- #

@both
@every
def test_column_names_with_spaces_and_hyphens_survive(path, dialect, tmp_path):
    schema, _ = honoured(path, dialect, tmp_path,
                         'CREATE TABLE t (id INTEGER PRIMARY KEY, "first name" VARCHAR(30) '
                         'NOT NULL, "order-no" INTEGER NOT NULL CHECK ("order-no" > 0));',
                         'SELECT COUNT(*) FROM t WHERE "order-no" <= 0')
    assert [c.name for c in schema.columns["t"]] == ["id", "first name", "order-no"]


@both
@every
def test_negative_and_fractional_bounds_are_exact(path, dialect, tmp_path):
    honoured(path, dialect, tmp_path,
             "CREATE TABLE t (id INTEGER PRIMARY KEY, x INTEGER NOT NULL CHECK (x > -5 AND x < 5), "
             "q INTEGER NOT NULL CHECK (q >= 0.5 AND q <= 3.5), "
             "p REAL NOT NULL CHECK (p > 0 AND p < 0.01));",
             "SELECT COUNT(*) FROM t WHERE x <= -5 OR x >= 5 OR q < 1 OR q > 3 "
             "OR p <= 0 OR p >= 0.01")


@both
@every
def test_quoted_negative_literals_with_casts_are_exact(path, dialect, tmp_path):
    honoured(path, dialect, tmp_path,
             "CREATE TABLE t (id INTEGER PRIMARY KEY, "
             "x INTEGER NOT NULL CHECK (x >= '-5'::integer AND x <= '-2'::integer), "
             "y NUMERIC(6, 2) NOT NULL CHECK (y > '-1.5'::numeric AND y < 0));",
             "SELECT COUNT(*) FROM t WHERE x < -5 OR x > -2 OR y <= -1.5 OR y >= 0")


@both
@every
def test_a_boolean_equal_to_true_holds(path, dialect, tmp_path):
    honoured(path, dialect, tmp_path,
             "CREATE TABLE t (id INTEGER PRIMARY KEY, flag BOOLEAN NOT NULL CHECK (flag = true));",
             "SELECT COUNT(*) FROM t WHERE NOT flag")


# --------------------------------------------------------------------------- #
# A unique foreign key is one-to-one
# --------------------------------------------------------------------------- #

@both
@every
def test_a_unique_foreign_key_is_one_to_one(path, dialect, tmp_path):
    from misata.errors import InfeasibleSchema

    ddl = ("CREATE TABLE p (id INTEGER PRIMARY KEY);"
           "CREATE TABLE c (id INTEGER PRIMARY KEY, "
           "p_id INTEGER UNIQUE NOT NULL REFERENCES p(id));")

    def counts(parents, children):
        def adjust(schema):
            for table in schema.tables:
                table.row_count = parents if table.name == "p" else children
        return adjust

    honoured(path, dialect, tmp_path, ddl, adjust=counts(40, 40))
    more = tmp_path / "more"
    more.mkdir()
    with pytest.raises(InfeasibleSchema, match="unique on c.p_id"):
        _run(path, dialect, more, ddl, adjust=counts(40, 70))


# --------------------------------------------------------------------------- #
# Postgres domains and types Misata cannot generate
# --------------------------------------------------------------------------- #

@both
@pytest.mark.parametrize("dialect", [DIALECTS[2]])
def test_a_postgres_domain_resolves_to_its_base_type_and_check(path, dialect, tmp_path):
    honoured(path, dialect, tmp_path,
             "CREATE DOMAIN positive AS integer CHECK (VALUE > 0);"
             "CREATE TABLE t (id INTEGER PRIMARY KEY, q positive NOT NULL);",
             "SELECT COUNT(*) FROM t WHERE q <= 0")


@pytest.mark.parametrize("dialect", [DIALECTS[1], DIALECTS[2]])
def test_an_array_column_is_refused_by_name(dialect, tmp_path):
    refused("introspect", dialect, tmp_path,
            "CREATE TABLE t (id INTEGER PRIMARY KEY, tags INTEGER[]);", "type")


# --------------------------------------------------------------------------- #
# create=True never runs a statement that removes or changes data
# --------------------------------------------------------------------------- #

@every
def test_ddl_that_drops_a_table_is_refused_before_anything_runs(dialect, tmp_path):
    with database(dialect, tmp_path) as url:
        apply(url, "CREATE TABLE legacy (id INTEGER PRIMARY KEY);"
                   "INSERT INTO legacy VALUES (1);")
        schema = misata.from_ddl("DROP TABLE IF EXISTS legacy;"
                                 "CREATE TABLE t (id INTEGER PRIMARY KEY);", default_rows=5)
        with pytest.raises(ConfigurationError, match="DROP TABLE IF EXISTS legacy"):
            seed_database(schema, url, create=True, use_llm=False)
        assert table_row_counts(url, ["legacy"])["legacy"] == 1


@pytest.mark.parametrize("dialect", [DIALECTS[1], DIALECTS[2]])
def test_a_schema_qualified_create_is_seeded_where_it_lands(dialect, tmp_path):
    with database(dialect, tmp_path) as url:
        schema = misata.from_ddl("CREATE SCHEMA app;"
                                 "CREATE TABLE app.t (id INTEGER PRIMARY KEY, n INTEGER);",
                                 default_rows=7)
        report = seed_database(schema, url, create=True, use_llm=False)
        assert report.table_rows == {"t": 7}
        assert query(url, "SELECT COUNT(*) FROM app.t")[0][0] == 7
        again = misata.from_ddl("CREATE SCHEMA app;"
                                "CREATE TABLE app.t (id INTEGER PRIMARY KEY, n INTEGER);",
                                default_rows=7)
        with pytest.raises(ConfigurationError, match="already have rows"):
            seed_database(again, url, create=True, use_llm=False)


def test_sqlite_file_is_left_alone_by_a_refused_seed(tmp_path):
    path = tmp_path / "x.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, a INTEGER CHECK (a > 5 AND a < 3))")
    with pytest.raises(ConfigurationError):
        seed_database(schema_from_db(f"sqlite:///{path}"), f"sqlite:///{path}", use_llm=False)


# --------------------------------------------------------------------------- #
# Generated columns carry the database's own value in files
# --------------------------------------------------------------------------- #

GENERATED = {
    "sqlite": "CREATE TABLE t (id INTEGER PRIMARY KEY, "
              "a INTEGER NOT NULL CHECK (a BETWEEN -20 AND 20), "
              "b INTEGER NOT NULL CHECK (b BETWEEN 1 AND 7), p NUMERIC(8,3) NOT NULL, "
              "m INTEGER GENERATED ALWAYS AS (a % b) STORED, "
              "r REAL GENERATED ALWAYS AS (ROUND(p, 1)) STORED, "
              "c INTEGER GENERATED ALWAYS AS (CAST(p AS INTEGER)) STORED);",
    "duckdb": "CREATE TABLE t (id INTEGER PRIMARY KEY, "
              "a INTEGER NOT NULL CHECK (a BETWEEN -20 AND 20), "
              "b INTEGER NOT NULL CHECK (b BETWEEN 1 AND 7), p DECIMAL(8,3) NOT NULL, "
              "m INTEGER GENERATED ALWAYS AS (a % b) VIRTUAL, "
              "r DOUBLE GENERATED ALWAYS AS (ROUND(p, 1)) VIRTUAL, "
              "c INTEGER GENERATED ALWAYS AS (CAST(p AS INTEGER)) VIRTUAL);",
    "postgres": "CREATE TABLE t (id INTEGER PRIMARY KEY, "
                "a INTEGER NOT NULL CHECK (a BETWEEN -20 AND 20), "
                "b INTEGER NOT NULL CHECK (b BETWEEN 1 AND 7), p NUMERIC(8,3) NOT NULL, "
                "m INTEGER GENERATED ALWAYS AS (a % b) STORED, "
                "r NUMERIC GENERATED ALWAYS AS (ROUND(p, 1)) STORED, "
                "c INTEGER GENERATED ALWAYS AS (CAST(p AS INTEGER)) STORED);",
}


@every
def test_generated_columns_in_files_equal_the_database_values(dialect, tmp_path):
    with database(dialect, tmp_path) as url:
        apply(url, GENERATED[dialect])
        schema = schema_from_db(url, default_rows=300)
        schema.seed = 9
        for col in schema.columns["t"]:
            if col.name == "p":
                col.distribution_params.update(distribution="uniform", min=-50, max=50)
        assert schema.report.untranslated == [], schema.report.summary()
        seed_database(schema, url, use_llm=False)
        stored = {r[0]: r[1:] for r in query(url, "SELECT id, m, r, c FROM t")}
    files = misata.generate_from_schema(schema)["t"]
    assert len(files) == len(stored)
    for row in files.itertuples():
        m, r, c = stored[row.id]
        assert (row.m, row.c) == (m, c), (row, stored[row.id])
        assert float(row.r) == pytest.approx(float(r), abs=1e-9), (row, stored[row.id])


def test_a_cast_whose_result_depends_on_the_database_needs_its_dialect():
    schema = misata.from_ddl("CREATE TABLE t (id INTEGER PRIMARY KEY, p REAL NOT NULL, "
                             "c INTEGER GENERATED ALWAYS AS (CAST(p AS INTEGER)) STORED);")
    assert [i.kind for i in schema.report.untranslated] == ["GENERATED"]
    assert "dialect" in schema.report.untranslated[0].reason
    known = misata.from_ddl("CREATE TABLE t (id INTEGER PRIMARY KEY, p REAL NOT NULL, "
                            "c INTEGER GENERATED ALWAYS AS (CAST(p AS INTEGER)) STORED);",
                            dialect="sqlite")
    assert known.report.untranslated == []
