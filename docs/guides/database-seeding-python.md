---
title: "Seed a Database in Python: Postgres, SQLite and DuckDB"
description: "Generate related rows and insert them into PostgreSQL, SQLite or DuckDB from Python with seed_database, parents first, in one transaction, including from pytest."
---

# Database Seeding in Python

Misata generates synthetic relational data and loads it directly into a database.
No migration scripts. No manual INSERT loops. No orphan rows.

## Quick start

```python
import misata
from misata import seed_database

# Parse the story into a schema, then generate straight into the database
schema = misata.parse("A SaaS company with 1000 users.", rows=1000)
schema.seed = 42
report = seed_database(schema, "sqlite:///./dev.db", create=True)

print(report.total_rows)   # 2200
print(report.table_rows)   # {'users': 1000, 'subscriptions': 1200}
```

## Supported databases

Misata connects to three databases with their own drivers: SQLite (the
standard library), PostgreSQL (`pip install "misata[db]"`, psycopg 3) and
DuckDB (`pip install "misata[duckdb]"`). MySQL is not supported.

```python
# SQLite (local dev)
seed_database(schema, "sqlite:///./local.db", create=True)

# PostgreSQL
seed_database(schema, "postgresql://user:pass@localhost/mydb", create=True)

# DuckDB
seed_database(schema, "duckdb:///./local.duckdb", create=True)
```

`create=True` runs the schema's DDL verbatim when the schema was read from
DDL (`misata.from_ddl`, a `.sql` file, or a `misata.yaml` with `ddl:`);
any other schema gets a `CREATE TABLE IF NOT EXISTS` per missing table, with
its keys, foreign keys and CHECKs from declared choices and ranges.

## Truncate before seeding (CI / staging)

```python
report = seed_database(
    schema,
    "postgresql://user:pass@staging-db/app",
    create=True,    # create missing tables
    truncate=True,  # empty the tables before inserting
)
```

Use `truncate=True` in CI pipelines to reset the database to a known state before
each test run.

## Seed from a story (CLI)

```bash
misata generate \
  --story "A SaaS company with 1000 users" \
  --rows 1000 \
  --db-url sqlite:///./dev.db \
  --db-create \
  --db-truncate
```

## Seed into existing SQLAlchemy models

If your project already uses SQLAlchemy ORM models, Misata can introspect them and
seed against the existing schema:

```python
from misata.experimental import seed_from_sqlalchemy_models
from myapp.models import Base, engine

report = seed_from_sqlalchemy_models(engine, Base, default_rows=500, truncate=True)
print(report.total_rows)
```

The models are read through the same translator as DDL, so composite keys,
CHECK constraints, `Identity` and `Computed` columns carry over.

## Introspect an existing database

Misata can read a live database and generate a matching SchemaConfig, then generate
data that fits your existing table structure:

```python
from misata import schema_from_db, generate_from_schema

schema = schema_from_db("postgresql://user:pass@localhost/mydb")
print(schema.summary())         # shows your real table structure
print(schema.report.summary())  # any constraint that could not be translated

# Generate data that matches your actual schema
tables = generate_from_schema(schema)
```

## Why Misata works well for seeding

Database seeding breaks in predictable ways:

| Problem | What usually happens | Misata |
|---|---|---|
| FK violations | Child rows reference missing parents | Tables generated in dependency order; FK values sampled from valid parent pool |
| Flat distributions | All rows look the same | Domain priors: log-normal amounts, Zipf categories, real demographic frequencies |
| Scale mismatch | Child table has wrong number of rows | Row counts planned proportionally per relationship |
| Repeatability | Tests produce different data each run | `seed=42` makes generation fully deterministic |

## Batch size control

Set the rows per INSERT with `batch_size`; the rows generated are the same at any batch size:

```python
report = seed_database(
    schema,
    "postgresql://user:pass@localhost/prod_clone",
    batch_size=10_000,  # INSERTs in batches of 10k rows
    create=True,
    truncate=True,
)
```

## Example: seed a test database in pytest

```python
# conftest.py
import pytest
import misata
from misata import seed_database

TEST_DB = "sqlite:///./test.db"

@pytest.fixture(scope="session", autouse=True)
def seed_test_db():
    schema = misata.parse("A SaaS company with 100 users.", rows=100)
    schema.seed = 42
    seed_database(schema, TEST_DB, create=True, truncate=True)
```

Every test run starts from a fresh, realistic seed. `seed=42` means the data is
identical across runs, so test assertions stay stable.

## Related

- [Multi-table synthetic data](multi-table-synthetic-data.md)
- [Python synthetic data generator](../python-synthetic-data-generator.md)
- [Faker vs SDV vs Misata](faker-vs-sdv-vs-misata.md)
