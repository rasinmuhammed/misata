---
title: "pytest Fixtures With Realistic Relational Test Data"
description: "Use Misata in pytest: one marker gives related tables, a seeded SQLite, DuckDB or your own database rolled back per test, and a fingerprint snapshot to commit."
---

# Pytest fixtures with Misata

Installing misata registers a pytest plugin. Mark a test (or a module) with
the data it needs and ask for a fixture: no `conftest.py`, no fixture files,
no database setup.

```bash
pip install misata pytest
```

The examples below use this schema, saved as `misata.yaml` beside the tests:

```yaml
# misata.yaml
seed: 7
tables:
  customers:
    rows: 50
    columns:
      customer_id: {type: int, primary_key: true}
      tier: {type: categorical, choices: [free, pro, enterprise]}
  orders:
    rows: 200
    columns:
      order_id: {type: int, primary_key: true}
      customer_id: {type: foreign_key}
      amount: {type: float, distribution: uniform, min: 5, max: 500}
relationships:
  - customers.customer_id -> orders.customer_id
```

## The marker

```python
# test_marker.py
import pytest

pytestmark = pytest.mark.misata(schema="misata.yaml")


def test_orders_reference_customers(misata_tables):
    orders, customers = misata_tables["orders"], misata_tables["customers"]
    assert orders["customer_id"].isin(customers["customer_id"]).all()


@pytest.mark.misata(schema="misata.yaml", rows=10, seed=3)
def test_small(misata_tables):
    assert len(misata_tables["orders"]) == 10


@pytest.mark.misata(schema="misata.yaml", overrides={
    "customers": {"rows": 5, "columns": {"tier": {"choices": ["enterprise"]}}}})
def test_only_enterprise(misata_tables):
    assert set(misata_tables["customers"]["tier"]) == {"enterprise"}
```

`@pytest.mark.misata(...)` takes:

| Argument | Meaning |
|:--|:--|
| `schema=` (or the first positional argument) | A path to `misata.yaml`, JSON or `.sql` DDL (looked up beside the test file, then at the pytest root), a dict schema, or a `SchemaConfig`, which is copied and never changed |
| `story=` | A sentence, read as `misata.generate` reads it |
| `seed=` | The random seed: the schema's own when omitted, else 42 |
| `rows=` | Every table's row count for a schema; the primary table's for a story |
| `overrides=` | `{table: {"rows": n, "columns": {column: {field: value}}}}` merged into the schema. A field the column model has (`type`, `nullable`, `unique`) is set on it; anything else (`choices`, `min`, `null_rate`, ...) is a generation parameter. A table or column the schema lacks is an error |

Tests with the same marker arguments share one generation per process, and
each test gets its own copies of the frames, so mutating one never leaks
into the next.

## Fixtures

```python
# test_fixtures.py
import sqlite3

import pytest

pytestmark = pytest.mark.misata(schema="misata.yaml")


def test_tables(misata_tables):            # dict of DataFrames
    assert len(misata_tables["customers"]) == 50


def test_sqlite(misata_sqlite):            # sqlite:/// URL to a fresh copy
    with sqlite3.connect(misata_sqlite.removeprefix("sqlite:///")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 200


def test_duckdb(misata_duckdb):            # in-process DuckDB, tables loaded
    assert misata_duckdb.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 200
```

- `misata_tables`: the tables as a dict of DataFrames.
- `misata_sqlite`: a `sqlite:///` URL. The database is built once per marker
  from the shared tables, and every test gets its own copy of the file.
- `misata_duckdb`: an in-memory DuckDB connection with every table loaded
  (needs `pip install duckdb`).
- `misata_db`: your own database, below.
- `misata_snapshot`: a committed fingerprint, below.
- `misata_generate`, `misata_parse` and `misata_preview`: the library
  functions, for tests that build several datasets.

`misata_generate` builds datasets inside one test:

```python
# test_generate.py
def test_two_datasets(misata_generate):
    shop = misata_generate("An ecommerce store", rows=100, seed=1)
    fintech = misata_generate("A fintech company", rows=100, seed=2)
    assert "orders" in shop and "transactions" in fintech
```

The plugin imports misata only when a fixture is used; disable it with
`-p no:misata`.

## Your own database, rolled back per test

`misata_db` seeds the database named by `--misata-db-url` (or the
`MISATA_DB_URL` environment variable) once per session, from the first
marker that asks for it, and hands each test a connection inside a
transaction (with a SAVEPOINT on SQLite and Postgres) that is rolled back
when the test ends. A row one test inserts is gone before the next test runs.

```python
# test_repository.py
import pytest

pytestmark = pytest.mark.misata(schema="misata.yaml")


def test_insert_is_rolled_back(misata_db):
    misata_db.execute("INSERT INTO orders (order_id, customer_id, amount) VALUES (9999, 1, 10)")
    assert misata_db.query("SELECT COUNT(*) FROM orders")[0][0] == 201


def test_the_next_test_sees_the_seed(misata_db):
    assert misata_db.query("SELECT COUNT(*) FROM orders")[0][0] == 200
```

<!-- stranger: skip (runs the test files above, which tests/test_pytest_plugin.py writes and runs) -->
```bash
pytest --misata-db-url sqlite:///test.db
pytest --misata-db-url duckdb:///test.duckdb
pytest --misata-db-url postgresql://localhost/app_test
```

The session leaves the database as it found it:

- **Postgres**: the seed runs inside one transaction held for the whole
  session and rolled back at its end, so nothing is committed and the next
  run starts from the same database. Sequences are not transactional: a key a
  sequence hands out advances between tests and between runs.
- **SQLite and DuckDB files**: the session works on a copy of the file (an
  empty one when the file does not exist), seeds the copy and deletes it at
  the end; the file the URL names is never written. `misata_db.url` names the
  copy, so code that opens its own connection sees the seeded rows.
- **`sqlite:///:memory:` and `duckdb:///:memory:`**: the database lives on the
  session's one connection.

And:

- The handle has `url`, `dialect`, `conn` (the DB-API connection the
  transaction is open on), `tables`, `query(sql, params)` and
  `execute(sql, params)`. Run the code under test on `misata_db.conn`, and do
  not commit it: committed work is not rolled back after the test.
- Missing tables are created; a schema read from DDL runs that DDL.
- A database that already has rows in the marker's tables is refused, and it
  is never emptied. `--misata-db-append` keeps those rows and generates the
  rest to reference them.
- One schema per session: a test whose marker names a different schema is
  an error; give it its own run, or use `misata_sqlite` or `misata_duckdb`.
- Without a URL, tests that use `misata_db` are skipped.
- Under pytest-xdist (`pytest -n 4`) each worker works on its own copy of a
  file database, and on Postgres in its own schema (`misata_gw0_` and a
  run-unique suffix), created inside the session's transaction and set as the
  connection's `search_path`, so it is rolled back with everything else.

## A fingerprint snapshot to commit

`misata_snapshot` checks `misata.fingerprint(tables)["__all__"]` against
`__snapshots__/<module>/<test>.misata` beside the test file, with the test's
class as a folder between when it has one. A test id that is not a valid
file name (a parametrize id such as `a/b`) is cleaned and given a short hash,
so two ids never share a file. Called with no argument it checks the test's
marker tables.

```python
# test_snapshot.py
import pytest


@pytest.mark.misata(schema="misata.yaml")
def test_data_is_pinned(misata_tables, misata_snapshot):
    misata_snapshot(misata_tables)
```

<!-- stranger: skip (runs the test files above, which tests/test_pytest_plugin.py writes and runs) -->
```bash
pytest --misata-update     # record, or refresh after an intended change
pytest                     # compare; commit the __snapshots__ folder
```

A missing snapshot, or one that no longer matches, fails the test with the
recorded and current fingerprints and the command that accepts the change.
The same schema, seed and Misata version give the same fingerprint on Linux,
macOS and Windows; a new Misata version may change it (see STABILITY.md), and
`--misata-update` records the new one.

## The older factories

`misata.testing.misata_fixture(story, rows=..., seed=...)` and
`misata_schema_fixture(story)` still work, built on the same code, and emit
a `MisataDeprecationWarning` once per process. Replace them with
`@pytest.mark.misata(story=..., rows=..., seed=...)` and `misata_tables`,
and with the `misata_parse` fixture.

## Related

- [Seed a dev database from its DDL](../usecases/seed-a-dev-database.md): a CI database seeded and attested from its own DDL
- [Known-answer tests for dbt models](../usecases/dbt-known-answer-tests.md): tests that assert the right number, not only unique keys
- [Python API reference](../reference/python-api.md#check-the-result): `fingerprint` and the other checks
