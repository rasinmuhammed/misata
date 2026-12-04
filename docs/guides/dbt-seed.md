---
title: "dbt Test Data: Generate dbt Seeds, Sources and Unit Test Fixtures"
description: "Generate a dbt project's raw tables from its own contract with misata dbt-seed, written where its sources read them, plus unit-test fixtures and known-answer tests."
---

# dbt Seed Integration

`misata dbt-seed` generates the raw tables a dbt project reads, from the
contract the project already declares, and puts them where dbt looks for
them. `misata dbt-unit-test` writes fixtures for dbt's `unit_tests:` from the
same contract, and `misata dbt-known-answer` writes a test whose expected
numbers come from a Misata declaration.

The dbt commands on this page need a dbt project and, to build it, dbt
itself (`pip install dbt-duckdb` for a local DuckDB warehouse).

## Quick start: from your project's own contract

Run it inside a dbt project and Misata reads the contract you already have:

<!-- stranger: skip (needs a dbt project and dbt, which the documentation harness does not install) -->
```bash
cd my-dbt-project
misata dbt-seed --from-project
dbt seed             # load the generated seeds first: dbt does not know they feed your sources
dbt build            # run and test the models: your own tests, passing
```

What gets generated is the project's **raw tables**: the seeds it declares
under `seeds:` and the tables it declares under `sources:`. Models are never
generated; dbt builds them from the raw tables, which is what the tests are
for.

The contract is read from `target/manifest.json` when the project has one
(`dbt parse` writes it), with `target/catalog.json` beside it for the
warehouse's column types and undocumented columns, and from the properties
YAML (`models/**/*.yml`, `seeds/**/*.yml`) otherwise. A manifest older than a
properties file is still used, with a warning to run `dbt parse`. Pass
`--from-manifest path/to/manifest.json` to read a particular manifest.

### What the contract translates to

| Your dbt declaration | What Misata generates |
|:--|:--|
| `relationships` test, to a seed or a source | A foreign key with zero orphans |
| `accepted_values` test | A categorical column of exactly those values |
| `unique` test | A unique column |
| `not_null` test | A column with no nulls |
| `data_type`, or the catalog's type | The matching column type; `date` columns are written date-only |
| No type declared | Inference from the name (`email`, `*_date`, `first_name`, …) |
| `dbt_utils.accepted_range` | Numeric bounds, strict when `inclusive: false` |
| `dbt_utils.expression_is_true` | `">= 0"` becomes a bound, `"status in ('a', 'b')"` a list of values, `"sale_price <= list_price"` a row-level rule |
| `dbt_utils.unique_combination_of_columns` | A composite-uniqueness constraint |
| `dbt_utils.not_empty_string` | Holds by construction (Misata does not emit empty strings) |
| `dbt_utils.relationships_where` | A foreign key; its `to_condition` is reported as not enforced |
| Model contract `constraints:` | `primary_key`, `unique`, `not_null`, single-column `foreign_key` and `check` |

Both the dbt 1.9+ `arguments:` nesting and the older inline test arguments
are read. Expressions, from `check` constraints and `expression_is_true`, go
through the same CHECK translator `misata.from_ddl` uses, so a rule means the
same thing in DDL and in dbt.

Anything Misata cannot translate is listed in the command's output, with the
reason, and nothing is generated in its place: a custom generic test, an
expression with `OR` or a function call, a composite foreign key, a
relationship to a model. `--json` puts the same list in the envelope's
`data.untranslated`.

### Where source tables go

A source table is read from `<database>.<schema>.<identifier>`. By default
Misata writes it as a seed named after the identifier, and configures that
seed in `seeds/_misata_sources.yml` to load exactly there:

<!-- stranger: skip (a dbt properties file, not a Misata schema) -->
```yaml
# seeds/_misata_sources.yml, for source('ecom', 'orders') with schema: raw, identifier: raw_orders
version: 2
seeds:
  - name: raw_orders
    config:
      alias: raw_orders
      schema: raw
      meta: {misata_source: ecom.orders}
```

dbt's default `generate_schema_name` would put that seed in
`<target schema>_raw`, so Misata also writes `macros/misata_source_schema.sql`.
It keeps the schema exactly as configured for seeds whose `meta` carries
`misata_source` and calls dbt's own default for every other node, so no
model moves. If your project, or a package installed in `dbt_packages`,
already defines `generate_schema_name`, Misata leaves it alone and names the
file; that macro then decides where the seeds land.

dbt does not know that a seed feeds a source, so on an empty warehouse
`dbt build` can test a source before its seed has loaded. Run `dbt seed`
first, then `dbt build`.

To load the raw tables into the warehouse instead, as they would arrive in
production, name the schema and the database:

<!-- stranger: skip (needs a dbt project, which the documentation harness does not create) -->
```bash
misata dbt-seed --from-project --target-schema raw --db-url duckdb:///jaffle.duckdb
dbt build
```

Every source table is inserted into `raw.<identifier>` in one transaction;
seeds you declare are still written as CSV for `dbt seed`. A table that
already has rows is refused unless you pass `--truncate`, which empties the
populated tables and refills them in the same transaction; nothing is ever
emptied without it (`--force` only overwrites CSV files). The
`_misata_sources.yml` and schema macro a seeds-mode run wrote are removed,
since their seeds would load the same tables again; a file Misata did not
write is left alone. Missing tables are created with the
keys the contract declares. DuckDB and Postgres (`postgresql://...`, with
`misata[db]`) are supported.

### What is verified

`tests/test_dbt_build.py` builds a jaffle-shop-style project whose raw
tables are `sources:` and whose models read them through `source()`, on dbt
1.12 with dbt-duckdb: `dbt build` passes the project's own source and model
tests with the raw tables written as seeds (contract read from the YAML, and
from the manifest) and written into a schema. It also builds a project whose
raw tables are `seeds:`. CI runs these wherever dbt is installed.

## Quick start: from a story

No dbt contract yet? Describe the data instead:

<!-- stranger: skip (writes into a dbt seeds directory; the dbt commands are not run here) -->
```bash
# Generate SaaS seed data into dbt's seeds directory
misata dbt-seed --story "A SaaS company with 1k users" --seeds-dir seeds/

# Then load into your warehouse
dbt seed
```

Output:

```text
✓ users — 1,000 rows (67.3 KB) → seeds/users.csv
✓ subscriptions — 1,200 rows (54.2 KB) → seeds/subscriptions.csv

✓ _misata_seeds.yml — dbt tests generated → seeds/_misata_seeds.yml
✓ misata.yaml — schema saved for reproducibility → seeds/misata.yaml

✓ Done! 2 table(s), 2,200 rows total.
```

`_misata_seeds.yml` declares `unique`, `not_null` and `relationships` tests
for the generated seeds, and `misata.yaml` is the schema they came from.

## Options

| Flag | Default | Description |
|:--|:--|:--|
| `--from-project` | auto | Generate the project's seeds and sources from its own contract |
| `--from-manifest` |: | Read the contract from this `manifest.json` (implies `--from-project`) |
| `--target-schema` |: | Insert the source tables into this schema of `--db-url` instead of writing seeds |
| `--db-url` |: | DuckDB or Postgres URL for `--target-schema` |
| `--story`, `-s` |: | Plain-English dataset description |
| `--config`, `-c` |: | Path to a `misata.yaml` schema file |
| `--seeds-dir` | from `dbt_project.yml`, else `seeds/` | dbt seeds directory |
| `--rows`, `-n` | `1000` | Rows per table from a contract; rows for the primary table from a story |
| `--seed` | `42` | Random seed for reproducibility |
| `--force` | `False` | Overwrite seed CSV files that already exist |
| `--truncate` | `False` | With `--target-schema`: empty the source tables that already have rows before inserting. Never implied |

Run bare inside a dbt project, `misata dbt-seed` uses `misata.yaml` when the
directory has one and the project's contract otherwise.

## Use a YAML schema

For precise control over column types and distributions, point to a `misata.yaml`:

<!-- stranger: skip (the page ships no misata.yaml) -->
```bash
misata dbt-seed --config misata.yaml --seeds-dir dbt/seeds/ --rows 5000
```

## Unit test fixtures

`misata dbt-unit-test --select my_model` reads `target/manifest.json` and
writes a `unit_tests:` block with a CSV fixture for every input the model
depends on. The inputs are translated by the same contract reader, so the
fixtures pass the project's own `unique`, `not_null`, `accepted_values` and
`relationships` tests (relationships to seeds and sources included), and
their keys join across fixtures. The `expect` rows are left to you.

<!-- stranger: skip (needs a dbt project with target/manifest.json) -->
```bash
misata dbt-unit-test --coverage
misata dbt-unit-test --select customer_orders --write
```

## Known-answer tests

A known-answer test checks that a model computes the number the data was
declared to produce. Declare it in `misata.yaml` (an outcome curve, a rate
curve or a group share), generate the data, then let Misata write the
answer key:

<!-- stranger: skip (needs a dbt project) -->
```bash
misata dbt-known-answer -c misata.yaml --declaration orders.amount \
  --model fct_monthly_revenue --column revenue
```

That writes `seeds/known_fct_monthly_revenue_revenue.csv`, one row per month
with the declared total and its tolerance, and
`tests/assert_known_fct_monthly_revenue_revenue.sql`, a singular test that
returns every month where the model's `revenue` disagrees. The declaration is
named by the column it writes (`orders.amount` for the curve on `amount`,
`orders.channel` for the shares that set `channel`).

| Declaration | The seed holds, per period | Tolerance |
|:--|:--|:--|
| Outcome curve | the declared total | half a unit of the measure (half a cent) |
| Group shares | each group's declared part of the total | half a unit of the measure |
| Rate curve | the declared rate | one row: 1 / the period's planned row count |

`--grain quarter` (or `year`) sums whole declared periods; a grain the
declaration only partly covers, or one finer than its periods, is refused.
`--period-column` and `--group-column` name the model's columns when they
are not called after the grain and the group. A rate is checked to one row
only when an outcome curve on the same table fixes the row count; otherwise
pass `--tolerance`. Regenerating rewrites the files the command wrote before;
a file it did not write is kept unless you pass `--force`.

Change a curve point, rerun `misata generate` and `misata dbt-known-answer`,
and `dbt build` stays green. Break the model, and the test returns the
months it gets wrong. [Known-answer tests for dbt
models](../usecases/dbt-known-answer-tests.md) runs the whole loop.

## Recommended workflow

### 1. Generate seeds during development

<!-- stranger: skip (writes into a dbt project) -->
```bash
# In your dbt project root
misata dbt-seed \
  --story "An ecommerce store with customers, products, and orders" \
  --seeds-dir seeds/ \
  --rows 2000
```

### 2. Add seeds to `dbt_project.yml`

<!-- stranger: skip (a dbt project file, not a Misata schema) -->
```yaml
# dbt_project.yml
seeds:
  my_project:
    customers:
      +column_types:
        customer_id: bigint
        created_at: timestamp
    orders:
      +column_types:
        order_id: bigint
        amount: numeric(10,2)
```

### 3. Load into your warehouse

<!-- stranger: skip (runs dbt) -->
```bash
dbt seed
dbt run
dbt test
```

## Regenerating seeds

Seeds are reproducible: the same `--seed` value produces identical data.

<!-- stranger: skip (writes into a dbt seeds directory) -->
```bash
# Regenerate with the same data (idempotent)
misata dbt-seed --story "A SaaS company" --rows 1000 --seed 42 --force

# Generate a different dataset variant
misata dbt-seed --story "A SaaS company" --rows 1000 --seed 99 --force
```

## CI/CD integration

Generate the raw tables in CI before running `dbt build`:

<!-- stranger: skip (a GitHub Actions workflow, not a Misata schema) -->
```yaml
# .github/workflows/dbt.yml
- name: Generate the raw tables from the project's contract
  run: |
    pip install misata dbt-duckdb
    misata dbt-seed --from-project --force

- name: Run dbt
  run: |
    dbt seed
    dbt build
```

## Python API alternative

The same reader is available from Python:

```python
from misata import generate_from_schema
from misata.dbt.contract import apply_date_only_columns, read_project

schema, report = read_project(".", rows=500, seed=42)
print(report.summary())                     # what was read, translated and not
tables = generate_from_schema(schema)
apply_date_only_columns(tables, report)     # dates dbt declares as date, without a time
```

From a story instead of a contract, write the tables yourself:

```python
import misata
from pathlib import Path

tables = misata.generate("An ecommerce store with 2k customers", rows=2000, seed=42)

seeds_dir = Path("seeds/")
seeds_dir.mkdir(exist_ok=True)

for table_name, df in tables.items():
    df.to_csv(seeds_dir / f"{table_name}.csv", index=False)
    print(f"Written: {table_name}.csv ({len(df):,} rows)")
```

## Related

- [Database Seeding in Python](database-seeding-python.md), seed directly into a live database
- [SQL DDL to Schema](from-ddl.md), generate from your existing CREATE TABLE statements
- [Export](../export.md), Parquet, DuckDB, JSONL export options
- [Known-answer tests for dbt models](../usecases/dbt-known-answer-tests.md), seeds whose correct model output is declared first
- [Solve for a pipeline's output](solve.md), when the model transforms the rows before the number you check
