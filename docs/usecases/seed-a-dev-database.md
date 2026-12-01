---
title: Seed a Dev Database From Its DDL
description: Fill a development or CI database straight from its CREATE TABLE statements, with every foreign key, CHECK rule, UNIQUE and NOT NULL holding, and a certificate that proves it.
---

# Seed a dev database from its DDL

You have the schema. You do not have data you are allowed to use, and a
Faker script breaks the first CHECK constraint it meets. Misata reads the
DDL itself, so the rules in it are the rules the data follows.

**Who:** application developers and coding agents setting up a local, CI or
preview database.
**Time:** about a second for 6,000 rows.

## The schema

`schema.sql` is plain DDL. Nothing about it is written for Misata:

```sql
CREATE TABLE accounts (
  id SERIAL PRIMARY KEY,
  name VARCHAR(80) NOT NULL,
  plan VARCHAR(10) NOT NULL CHECK (plan IN ('free', 'team', 'enterprise')),
  created_at TIMESTAMP NOT NULL
);
CREATE TABLE users (
  id SERIAL PRIMARY KEY,
  account_id INT NOT NULL REFERENCES accounts(id),
  email VARCHAR(200) NOT NULL UNIQUE,
  role VARCHAR(10) NOT NULL CHECK (role IN ('owner', 'admin', 'member'))
);
CREATE TABLE invoices (
  id SERIAL PRIMARY KEY,
  account_id INT NOT NULL REFERENCES accounts(id),
  amount NUMERIC(10, 2) NOT NULL CHECK (amount >= 0),
  issued_on DATE NOT NULL,
  due_on DATE NOT NULL,
  CHECK (due_on > issued_on)
);
```

## Run it

See what will be generated, then generate it:

```bash
pip install "misata[duckdb]"
misata explain schema.sql --seed 7
misata generate -c schema.sql -o out -n 2000 --seed 7 --format duckdb --attest
```

`out/data.duckdb` holds all three tables. To seed a real database instead,
hand the DDL to `misata seed`. With `--create` it runs `schema.sql` against
the database verbatim, so the tables carry exactly your keys and CHECKs,
then loads every table, parents first, in one transaction:

```bash
misata seed -c schema.sql postgresql://localhost/dev --create --rows 2000 --seed 7 --yes
misata seed -c schema.sql sqlite:///dev.db --create --rows 2000 --seed 7 --yes
```

Because the DDL runs as written, it has to be DDL the target accepts:
`SERIAL` is Postgres's, which SQLite takes as a plain integer type and
DuckDB rejects.

`id SERIAL` is an ordinary key the generator fills, so it is inserted and
Postgres's sequence is moved past it. A column declared
`GENERATED ... AS IDENTITY` or `GENERATED ALWAYS AS (...)` is left to the
database. If the tables already hold rows, the seed refuses until you say
`--truncate` or `--append`; it never picks one for you.

## The check

`--attest` already checked the files. Run it again, or hand the folder to
someone without Misata and let them run the verifier:

```bash
misata attest out -s schema.sql
python out/verify.py
```

```text
ok    1 file(s) match their attested sha256
ok    22 of 22 invariant(s) hold
```

The 22 invariants come from the DDL alone:

| Rule in the DDL | Invariants |
|---|---|
| `REFERENCES accounts(id)` | 2: no user or invoice points at a missing account |
| `PRIMARY KEY`, `UNIQUE` | 4: no id or email appears twice |
| `CHECK (... IN (...))` | 2: every plan and role is a declared value |
| `CHECK (due_on > issued_on)` | 1: no invoice is due before it is issued |
| `NOT NULL` | 13: no null in any declared column |

Each one is a DuckDB query in `out/attestation.intoto.json` whose answer
must be 0. Same schema, same seed and same Misata version give the same
rows, so a CI job can seed, attest and compare `misata.fingerprint`.

## From Python

```python
import misata

schema = misata.from_ddl(open("schema.sql").read(), default_rows=2000)
schema.seed = 7
tables = misata.generate_from_schema(schema)

# Or straight into a database, creating the tables from the DDL itself:
report = misata.seed_database(schema, "sqlite:///dev.db", create=True)
print(report.created_tables, schema.report.summary())
```

## Related

- [SQL DDL to schema](../guides/from-ddl.md): every DDL rule Misata reads and how it maps
- [Seed a live database](../guides/seed-a-live-database.md): `misata seed` against Postgres, SQLite or DuckDB
- [Attest a dataset](../guides/attest.md): what the 22 invariants are and how to sign them
- [pytest fixtures](../guides/testing.md): the same data inside a test suite
- [Validity benchmark](../validity-benchmark.md): violations per schema against a Faker script and SDV

## Files

The recipe folder runs as it is. Its files on GitHub:

- [`schema.sql`](https://github.com/rasinmuhammed/misata/blob/main/examples/usecases/seed-a-dev-database/schema.sql)
