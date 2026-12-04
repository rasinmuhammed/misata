---
title: "Seed a Postgres, SQLite or DuckDB Database From Its Live Schema"
description: "misata seed reads keys, foreign keys and CHECK constraints from a live Postgres, SQLite or DuckDB database, inserts rows parents first in one transaction, and checks every foreign key against the database."
---

# Seed a live database

`misata seed` fills a real Postgres, SQLite or DuckDB database with
realistic, connected data. It reads your schema straight from the database,
generates data that satisfies every constraint it could translate, inserts
parents before children in one transaction, and then asks the database
whether every foreign key resolves. No schema file, no codegen step, no ORM.

```bash
pip install "misata[db]"
misata seed postgresql://localhost/myapp_dev
```

SQLite needs nothing extra; DuckDB needs `pip install "misata[duckdb]"` and
a URL such as `duckdb:///dev.duckdb`.

## What it does, in order

1. **Reads the schema** from the database's own catalog: columns and types,
   NOT NULL, primary keys (composite ones too), UNIQUE constraints and unique
   indexes, foreign keys (composite ones too), CHECK constraints,
   `NUMERIC(p,s)` precision, `varchar(n)` length, enum types, Postgres
   domains (their base type and CHECKs), identity and generated columns, and
   column comments. Views are not tables and are not read. A column of a type
   Misata cannot generate (an array, a range, an interval, a composite or
   network type) is reported, like an untranslated CHECK.
2. **Translates each constraint** with the parser `misata.from_ddl` uses, so
   a CHECK means the same thing whichever database declared it. A range, an
   `IN` list (or an `OR` of them on one column), a `length(col) <= n`,
   `IS NOT NULL`, `col = true` and `a >= b` between two columns become
   declarations the generator holds, and several rules on one column combine
   by intersection. A constraint it cannot read, a rule that names something
   other than a column (`d <= CURRENT_DATE`), rules no value satisfies, and a
   rule on a foreign-key column are reported, never guessed at (see below).
3. **Plans the run**: sorts tables so parents are inserted before children,
   and assigns proportional row counts (reference tables small, transaction
   and line-item tables larger). Column-name heuristics (an `email` column
   gets addresses, a `status` column a few states) fill only what the
   database leaves open: a declared choice list or bound always wins.
4. **Generates and inserts** deterministically from a fixed seed, so the same
   command produces the same data every time. Identity and generated columns
   are left to the database; a child referencing an identity key gets the
   key the database assigned.
5. **Verifies integrity against the database**: for every relationship it
   counts child rows whose foreign key has no matching parent, and reports
   zero orphans when the data holds up.

## Constraints Misata cannot translate

A CHECK such as `code LIKE 'AC%'`, an exclusion constraint or a partial
unique index has no declaration Misata can hold. The schema's `report`
names each one with the reason, `misata seed` prints them in its plan, and
seeding refuses the tables that carry one:

```text
1 constraint(s) not translated (the database enforces them; their tables are refused unless --allow-untranslated):
  ? codes: CHECK (code LIKE 'AC%'): cannot translate `code LIKE 'AC%'`
```

Declare the rule yourself (a `pattern`, a choice list) and pass
`--allow-untranslated`, or pass it to let the database judge the rows as
they arrive. Either way the database checks every row inside the seed's
transaction, so a violation writes nothing.

## Safe by default

Seeding a database you can see is destructive if you are careless, so the
defaults are conservative.

- If a target table **already has rows**, `misata seed` refuses rather than
  double-seeding or silently skipping. It tells you which tables and offers
  the two ways forward, `--truncate` or `--append`. Neither is ever implied.
- `--dry-run` prints the full plan (tables, insert order, existing row
  counts, what would be inserted and any untranslated constraint) and writes
  nothing.

```bash
misata seed postgresql://localhost/myapp_dev --dry-run
```

```
 #  table      existing  will insert
 1  customers         0          500
 2  products          0          500
 3  orders            0        1,250

3 table(s), 2 foreign key(s), inserted parents-first.
```

## Common flags

| Flag | What it does |
|---|---|
| `-c FILE` | Seed from a schema file (`misata.yaml`, JSON or SQL DDL) instead of the database's own. |
| `--create` | With `-c`: create missing tables first. A DDL file runs verbatim. |
| `--rows N` | Base row count; reference and transaction tables scale from it. |
| `--truncate` | Wipe target tables (children first) before seeding. |
| `--append` | Keep tables that already have rows; seed only the empty ones, drawing foreign keys from the existing rows. |
| `--allow-untranslated` | Seed tables with a constraint Misata could not translate; the database still checks every row. |
| `--skip a,b` | Leave named tables untouched (migrations, auth, lookup tables). |
| `--tables a,b` | Seed only these tables. |
| `--dry-run` | Print the plan and exit without writing. |
| `--seed N` | Random seed for reproducibility (default: the schema file's, else 42). |
| `--yes` | Skip the confirmation prompt (for scripts and CI). |
| `--json` | Print one JSON envelope: `table_rows`, `created_tables`, `integrity`, `untranslated`. |

### Seed from your DDL

When the schema lives in a `.sql` file, `-c` seeds from it and `--create`
runs that file against the database verbatim, so the tables get exactly
your keys, CHECKs, types, views and comments:

```bash
misata seed -c schema.sql duckdb:///dev.duckdb --create --rows 500 --yes
```

`--create` runs the DDL only when none of its tables exists yet, and refuses
when some exist and some do not. A `misata.yaml` written from DDL keeps it
under `ddl:` and behaves the same way; a schema with no DDL gets a CREATE
TABLE built from its declarations, with its keys, foreign keys typed like the
key they reference, and CHECKs from declared choices and uniform ranges.

### Skipping app-managed tables

`--skip` is for tables your application owns, like `schema_migrations` or an
auth table. If you skip a table that is the **parent** of a table you are
seeding, `misata seed` will also skip that child and tell you why: its foreign
keys would point at rows that do not exist, which would break the zero-orphan
guarantee. To seed children against rows a parent already holds, use
`--append` instead of `--skip`.

```bash
misata seed postgresql://localhost/myapp_dev --skip schema_migrations,ar_internal_metadata
```

A foreign key into a table in another Postgres schema, such as Supabase's
`auth.users`, is read rather than written: children draw from the rows that
table already has.

### Reset and reseed

The usual development loop is wipe-then-fill:

```bash
misata seed postgresql://localhost/myapp_dev --truncate --rows 500 --yes
```

## From Python

`schema_from_db` returns the schema and its report; `seed_database` seeds it
in one transaction.

```python
import sqlite3

from misata import schema_from_db, seed_database

with sqlite3.connect("shop.db") as conn:
    conn.executescript("""
        CREATE TABLE customers (
          customer_id INTEGER PRIMARY KEY,
          email VARCHAR(60) NOT NULL UNIQUE,
          tier TEXT NOT NULL CHECK (tier IN ('free', 'pro')),
          credit NUMERIC(8,2) NOT NULL CHECK (credit BETWEEN 0 AND 5000)
        );
        CREATE TABLE orders (
          order_id INTEGER PRIMARY KEY,
          customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
          quantity INTEGER NOT NULL CHECK (quantity > 0),
          total REAL GENERATED ALWAYS AS (quantity * 9.5) VIRTUAL
        );
    """)

schema = schema_from_db("sqlite:///shop.db", default_rows=200)
schema.seed = 42
print(schema.report.summary())          # Every constraint was translated.

report = seed_database(schema, "sqlite:///shop.db")
print(report.table_rows)
```

`orders.total` is a generated column, so it is not inserted: SQLite computes
it. A second `seed_database` on the same tables raises `ConfigurationError`
until you pass `truncate=True` or `append=True`.

## Why the verification step matters

Most seeding tools stop at "it inserted". The failure that actually costs you
an afternoon is the one where a child row points at a parent that was never
inserted, and you only find out when a JOIN in your app returns nothing.
`misata seed` closes that gap by asking the database, after the fact, whether
every foreign key resolves, and printing the answer:

```
🔎 Verifying foreign keys against the database…
  ✓ orders.customer_id → customers.id — 0 orphan(s)
  ✓ orders.product_id → products.id — 0 orphan(s)

✓ Seeded 2,250 rows in 0.5s. All 2 foreign key(s) resolve in the database.
```

## How this differs from anonymization tools

A common question: how does `misata seed` prevent production PII from landing
on a developer's machine? It reads the schema, not the rows. The one
exception is `--append`, which reads the key columns of the tables it keeps so
that new children can reference them.

There are two different jobs here, and it helps to keep them separate:

- **Anonymization / cloning** (Snaplet's snapshot feature, Tonic, Greenmask):
  take your real production data and transform it, masking or subsetting the
  PII, so you get a realistic copy locally. Production data is genuinely in
  the pipeline, and the whole job is scrubbing it safely on the way out.
- **Generation** (`misata seed`): invent data from scratch that fits your
  schema and constraints. The names, emails, and amounts are generated to
  satisfy the column types and constraints, not derived from anything real.

Because `misata seed` generates rather than copies, the PII exposure question
does not apply. The tradeoff is the honest flip side: generated data will not
reproduce your real distributions, cardinalities, or the edge cases that only
exist in production. If your test specifically needs production shape, an
anonymized copy is the right tool. If you need realistic, connected data with
guaranteed integrity, and for testing a known correct answer you declared,
generation is the better fit.

There is an opt-in middle ground, [`misata mimic`](mimic.md), which fits
the distribution shape of a sample file you explicitly hand it and emits new
synthetic rows rather than copying them. Its output is fitted to those real
rows and can reproduce their rare values, so it is not anonymous and should
not be treated as safe to share. Nothing reads production unless you point
it at production data yourself.

## Coming from a discontinued seeding tool

If your team relied on a seeding tool that is no longer maintained,
`misata seed` covers the core workflow (read the live schema, fill the
database with connected data, reset and repeat) as a free, open-source CLI
with no account and no codegen artifacts to keep in sync. Point it at your dev
database and it works from the schema that is already there.

## Related

- [Seed a dev database from its DDL](../usecases/seed-a-dev-database.md): the same job from `CREATE TABLE` statements, with an attestation
- [Database seeding in Python](database-seeding-python.md): `seed_database(schema, url)` from code
- [Security model](../security.md): what `misata seed` will and will not write
