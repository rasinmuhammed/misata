# Integrations: databases, dbt and pytest

## Intent

Most users meet Misata through something they already run: a database they need to seed,
a dbt project they need to test, or a pytest suite that needs tables. Each of these paths
must keep the same promise as the core: the data fits every constraint the source
declares, or Misata says what it could not honour. Today each path breaks that promise
somewhere, and the documentation claims more than the code does.

## Findings (verified on main 6b293b5)

Each was reproduced on SQLite, DuckDB 2.0, Postgres 16 and dbt-core 1.12 with dbt-duckdb.

- **Seeding order.** `generate_all` yields tables that need a whole-table pass after the
  tables it streams. A parent can be yielded after its children, and `seed_database`, which
  inserts in yield order with foreign keys on, fails. One table-level CHECK on a parent is
  enough to trigger it.
- **Introspection loses constraints.**
  - SQLite reads only `CHECK (col IN (...))`. Postgres reads no CHECK at all. Name
    heuristics fill the gap with invented ranges and choices that violate the database's
    own CHECKs.
  - Composite primary keys become per-column uniques.
  - A composite foreign key on Postgres becomes a cross product of single-column
    relationships.
  - Postgres views are listed as tables.
  - Identity and generated columns are inserted into.
  - `NUMERIC(p,s)`, `varchar(n)`, defaults and comments are not read.
- **`from_ddl` keeps generated columns**, so seeding fails with a schema mismatch.
- **`create=True` writes Misata's own CREATE TABLE**, not the user's DDL. The result has no
  CHECK, no composite key, and an INTEGER foreign key even when the parent key is TEXT.
- **Dialects.** Only SQLite and Postgres are supported; `duckdb://` is refused.
  `misata seed` cannot seed from a schema file.
- **dbt.**
  - `dbt-seed --from-project` ignores `sources:` and generates the model instead, so
    `dbt build` fails on any project that reads its raw tables through `source()`.
  - `dbt-unit-test` ignores the project's own tests, so its fixtures violate
    `accepted_values`.
  - Two translators from dbt to a schema disagree with each other.
  - Known-answer targets are copied into SQL by hand.
- **pytest.**
  - The plugin ignores `rows=` for schema markers.
  - It mutates a `SchemaConfig` the user passed in.
  - It has no tests.
  - It cannot seed the user's own database, and offers no fingerprint snapshot.
  - A second, older fixture API in `misata.testing` duplicates it.

## Goals

1. **A seeded database satisfies every constraint the database declares**, or seeding is
   refused with a report naming what could not be translated. This covers:
   - CHECK ranges, IN lists and column-to-column rules;
   - NOT NULL and UNIQUE;
   - composite primary and foreign keys;
   - self-references;
   - identity, generated and default columns;
   - precision and length.
2. **The same guarantee on SQLite, Postgres and DuckDB**, for both introspection and
   seeding.
3. **A dbt project builds green on generated data**, whether its raw tables are `seeds:`
   or `sources:`. Unit-test fixtures satisfy the project's tests. Known answers come from
   the schema's declarations, not from hand-copied numbers.
4. **pytest gives seeded, deterministic data in one line:**
   - in memory, or in the user's own database with each test rolled back;
   - with a fingerprint snapshot the suite can commit and update.

## Non-goals

- MySQL.
- A GitHub Action.
- Exporters to Pandera or Great Expectations, and Hypothesis strategies. These go on the
  board for later.

## Decisions

- **Introspection reads DDL through the parser that `from_ddl` uses.**
  - SQLite hands `sqlite_master.sql` to it.
  - Postgres reads constraints from the catalog (`pg_constraint` with
    `pg_get_constraintdef`, `attidentity`, `attgenerated`, `relkind`, numeric precision and
    length), groups multi-column keys by constraint name, and feeds each CHECK expression
    through the same CHECK translator.
  - DuckDB reads `duckdb_constraints()` and `duckdb_columns()` the same way.
  - One translator means one meaning for a CHECK, whatever the source.
- **Anything not translated is reported, never invented.** `schema_from_db` returns a
  schema whose `report` lists each skipped CHECK and the reason. `seed_database` refuses a
  table with an untranslated CHECK unless the caller passes `allow_untranslated=True`.
  When that is passed, rows are still checked by the database inside the transaction.
- **`create=True` runs the user's DDL verbatim when the schema came from DDL.** Misata's
  own CREATE TABLE remains only for schemas with no DDL, and it then writes primary keys,
  composite keys, foreign-key types matching the parent, and CHECKs from declared ranges
  and choices.
- **Generated and identity columns are computed by the database.** `from_ddl` and
  introspection mark them `computed`, and they are not inserted.
- **Yield order is topological** for every buffer kind. A held-back table holds back its
  descendants.
- **One dbt reader** (`misata.dbt.contract`) builds a schema from `manifest.json` when
  present, else from the project YAML. Both `dbt-seed` and `dbt-unit-test` use it, and it
  reads `sources:`, model contracts and relationships to seeds and sources.
  - Raw tables declared as sources are written where the source points: seeds by default,
    or a target schema with `--target-schema`.
  - Models are never generated.
- **Known answers.** `misata dbt-known-answer -c misata.yaml --declaration <name> --model
  <model> --column <col>` writes the answer-key seed and a singular test from a declared
  outcome curve, rate or group share. Changing the declaration and regenerating keeps the
  test true.
- **pytest.**
  - **Marker:** `rows` is honoured, and a new `overrides=` argument takes a mapping merged
    into the schema.
  - **Snapshots:** `misata_snapshot` compares `fingerprint()["__all__"]` against
    `__snapshots__/<module>/<test>.misata`, and `--misata-update` writes it.
  - **Your own database:** `misata_db` seeds once per session into `--misata-db-url` (or
    the `MISATA_DB_URL` environment variable). Each test runs inside a SAVEPOINT that is
    rolled back.
  - **DuckDB:** `misata_duckdb` gives an in-process DuckDB with the tables loaded.
  - **Old API:** `misata.testing.misata_fixture` becomes a thin wrapper over the plugin and
    warns once, following the deprecation policy.
- **CLI.** `misata seed -c schema.(yaml|sql) URL` seeds from a declared schema.
  `duckdb://` is accepted wherever a database URL is.
- **Consent rules stay.** A table that already has rows is refused unless `append=True`;
  `truncate=True` only on explicit request.

## Proof

- **Round-trip suite.** It covers SQLite, DuckDB and Postgres, with Postgres as a CI
  service container. One DDL file per dialect holds:
  - range, IN and column-to-column CHECKs;
  - composite PK and FK;
  - a self-reference;
  - identity and generated columns;
  - `NUMERIC(p,s)` and `varchar(n)`;
  - a default;
  - a view.

  Introspecting and then seeding gives zero constraint violations, checked by the
  database. Creating from the DDL gives the same `pg_constraint` set as applying it
  directly.
- **Yield order:** a property test for every buffer kind.
- **dbt:** a jaffle-shop project with raw tables as `sources:` builds green.
  `dbt-unit-test` fixtures satisfy `accepted_values`. A known-answer test stays green
  after a declaration changes and turns red when the model's month boundary breaks.
- **pytest:** a `pytester` suite covering:
  - marker resolution and `rows`;
  - cache sharing;
  - snapshot mismatch and update;
  - rollback isolation (a row inserted in one test is absent in the next);
  - `-n 2` under xdist.
- **Docs:** every guide's claims hold, and its code runs in `tools/stranger.py` or the
  domain-pages test.
- **No output change** for any shipped spec: `tools/output_diff.py` reports 0 changed.

## Order

1. Seeding order, `from_ddl` computed columns, and introspection through the shared
   translator (SQLite, Postgres, DuckDB) with its report.
2. `create` from DDL, the DuckDB seeder, and `misata seed -c`.
3. The dbt contract reader, sources, unit-test fixtures and known answers.
4. pytest v2.

One branch, `claude/ws5-integrations`, and one PR.
