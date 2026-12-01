---
title: "Python API Reference: generate, load_schema, from_ddl, attest and More"
description: "The Python API of the Misata synthetic data library by tier and job: the stable core in misata.__all__ (build a schema, generate, seed a database, check, attest, extend), then misata.experimental (mimic, solve, Django, evalpacks, publish and export)."
---

# Python API reference

Misata's API comes in tiers. The **core** is `misata.__all__`, read as
`misata.<name>` after `import misata`; its signatures are held stable under
the [stability policy](../stability.md). **Experimental** names live in
`misata.experimental`: they work and are tested, but a minor release may
change their signatures, with a note in the changelog. Everything else is
internal and imported from the module that defines it; [API tiers](api-tiers.md)
lists every name with its tier and import.

Signatures are those of Misata 0.9.8. Each section links to the guide that
explains the behaviour in full.

## Core

### Build a schema

| Call | Returns | What it does |
|---|---|---|
| `misata.load_schema(source, *, seed=None, rows=None)` | `SchemaConfig` | The one loader for every schema form, and the one the CLI uses: a path to `misata.yaml`, a JSON or YAML dict schema, a `SchemaConfig` dump such as `schema.solved.json` or SQL DDL in a `.sql` file; a mapping in any of those forms; or a `SchemaConfig`. `seed` overrides the schema's own. [YAML](../generation/yaml.md), [dict](../generation/dict.md) |
| `misata.from_ddl(ddl, *, infer_fks=True, default_rows=1000)` | `SchemaConfig` | Parses `CREATE TABLE` statements: keys, NOT NULL, UNIQUE, composite keys, CHECK ranges, enums and column-to-column rules, self-references. [Guide](../guides/from-ddl.md) |
| `misata.schema_from_db(db_url, *, default_rows=1000, include_tables=None)` | `SchemaConfig` | Introspects a live database, foreign keys included. [Guide](../generation/database.md) |
| `misata.parse(story, rows=10000, today=None)` | `SchemaConfig` | Turns a sentence into a schema without generating. `today` is the reference date relative windows end on (2024-12-31 when omitted). [Guide](../generation/story.md) |
| `misata.SchemaConfig` | | The schema model every loader returns and every generator takes. |

A `SchemaConfig` carries its seed as `schema.seed`; set it before generating
when the source did not declare one, or pass `seed=` to `load_schema`.

### Plan before generating

| Call | Returns | What it does |
|---|---|---|
| `misata.explain(schema)` | `Explanation` | Planned rows (exact, curve plans included), approximate memory, which declaration writes which column, the invariants an attestation will check, and every conflict with its remedy. `summary()` prints it; `to_dict()` is the JSON form. The CLI is `misata explain`. |

### Generate

| Call | Returns | What it does |
|---|---|---|
| `misata.generate(story, rows=10000, seed=None, ..., strict=False, today=None)` | `SentenceResult` | One sentence to a set of related tables. The result is a `dict` of table name to DataFrame; `result.report` says how each phrase was read, and `strict=True` raises when a phrase is not honoured. `today` (a date or ISO string, 2024-12-31 when omitted) is the day relative windows such as "over the last 18 months" end on, so rows never depend on the clock. |
| `misata.generate_from_schema(schema, ..., strict=True, preset=None, seed=None)` | `dict[str, DataFrame]` | Generates from a `SchemaConfig`. Contradictory declarations raise `InfeasibleSchema` before any row is generated; `strict=False` keeps the old behaviour. |
| `misata.generate_stream(story, rows=10000, seed=None)` | iterator of `(table, DataFrame)` | Bounded-memory generation from a story, a dict schema, a `SchemaConfig`, a schema file or DDL. One-hop roll-ups reconcile while streaming. [Guide](../guides/streaming.md) |

### Write to a database

| Call | Returns | What it does |
|---|---|---|
| `misata.seed_database(config, db_url, *, create=False, truncate=False, batch_size=10000, append=False, ...)` | `SeedReport` | Generates from a `SchemaConfig` and inserts parents first, in one transaction. `truncate` wipes target tables first; never pass it without the owner's consent. `append` keeps populated tables and fills only the empty ones. [Guide](../guides/database-seeding-python.md) |

`SeedReport` has `total_rows`, `table_rows`, `created_tables`,
`truncated_tables` and `duration_seconds`.

### Check the result

| Call | Returns | What it does |
|---|---|---|
| `misata.realism_report(tables, schema=None, *, skip=())` | `RealismReport` | Looks for the statistical tells of generated data, with no real data needed. `score`, `passed`, `summary()`, `to_dict()`. [Guide](../realism.md) |
| `misata.coherence_audit(tables, *, repair=False, seed=42, schema=None)` | `CoherenceReport` | Reader-visible contradictions: a churn date on an active subscription, a payment before its customer existed. |
| `misata.fingerprint(tables)` | `dict[str, str]` | A canonical hash per table and for the whole dataset (`"__all__"`), independent of file format and dtype. Put it in fixtures you commit. |
| `misata.check(data_dir, rules, *, require_exercised=False, attest=False, examples=5)` | `CheckReport` | Runs bound domain rules over a folder of data someone else produced and reports each one. [Guide](../guides/domain-rules.md) |

### Attest

| Call | Returns | What it does |
|---|---|---|
| `misata.attest(data_dir, schema, *, spec_path=None, write=True, script_name="verify.py", ...)` | `Attestation` | Re-checks every invariant the schema implies against the files on disk with DuckDB, pins each file by SHA-256, and writes `attestation.intoto.json`, `attestation.dsse.json` and `verify.py`. `passed`, `invariants`, `failures`, `statement`, `summary()`. [Guide](../guides/attest.md) |

The predicate is specified in [Certificate predicate v1](../attestation/certificate-v1.md).

### Extend

| Call | Returns | What it does |
|---|---|---|
| `misata.generator(name, fn=None)` | the function | Registers a column generator under `name`, as a decorator or a call. The function receives a `GenContext` (`table`, `column`, `size`, `rows`, `rng`, `params`, `tables`, and `parent(which)` for the parent rows) and returns one value per row. [Guide](../guides/custom-generators.md) |

### Warnings and errors

- `misata.MisataError` is the base of every exception Misata raises, and
  `misata.MisataWarning` the category of every warning it emits.
- `misata.ConformanceWarning` marks the warnings where a declaration will not
  hold exactly as written. Both subclass `UserWarning`, so
  `warnings.simplefilter("error", misata.ConformanceWarning)` makes them
  fatal in CI.
- `misata.InfeasibleSchema` is raised before generation when declarations
  cannot all hold; the CLI exits 3 with the same conflicts.
  `misata.SchemaValidationError` is raised when a schema cannot be generated
  as written, and `misata.AttestationError` when a folder cannot be attested.
- `misata.errors` holds the whole hierarchy, including
  `MisataDeprecationWarning`, which a former top-level name emits on its
  first read. `warnings.simplefilter("error", misata.errors.MisataDeprecationWarning)`
  finds every such read in a test suite.

[When Misata refuses](../failure-modes.md) explains each warning and refusal.

## Experimental

```python
import misata.experimental as mx
```

Each name below is also reachable as `misata.experimental.<name>`.

### Build a schema

| Call | Returns | What it does |
|---|---|---|
| `mx.from_django(models=None, *, app_labels=None, default_rows=1000, include_contrib=False)` | `SchemaConfig` | Reads Django models after `django.setup()`. [Guide](../guides/django.md) |
| `mx.schema_from_sqlalchemy(sqlalchemy_obj, *, default_rows=1000)` | `SchemaConfig` | Reads SQLAlchemy models or metadata. [Guide](../guides/database-seeding-python.md) |
| `mx.preview(story, rows=10000)` | `DetectionReport` | What a sentence was understood as: domain, scale, events, tables. [Guide](../validate.md) |
| `mx.apply_preset(schema, name, *, scale=None, today=None)` | `SchemaConfig` | A copy with the `demo`, `test`, `load`, `ml` or `eval` defaults filled in. [Guide](../guides/presets.md) |
| `mx.save_yaml_schema(schema, path)` | `Path` | Writes every declaration back to YAML; `misata.load_schema` reads it back to an equal model. |
| `mx.Table`, `mx.Column`, `mx.Relationship`, `mx.OutcomeCurve`, `mx.RateCurve`, ... | | The schema model classes, for building a `SchemaConfig` in code. [Guide](../guides/multi-table-synthetic-data.md) |

### Generate

| Call | Returns | What it does |
|---|---|---|
| `mx.mimic(source, rows=None, seed=None, table_name="table")` | `dict[str, DataFrame]` | A twin fitted to a CSV or DataFrame, or a list of them. Fitted to real rows, so not anonymous. [Guide](../guides/mimic.md) |
| `mx.generate_more(tables, schema, n, seed=None)` | `dict[str, DataFrame]` | Appends `n` rows to an existing dataset, keeping its foreign keys intact. [Guide](../generation/incremental.md) |

### Check the result

| Call | Returns | What it does |
|---|---|---|
| `mx.validate_csv(path_or_df, schema=None, story=None, table_name=None)` | `CsvValidationReport` | Profiles a CSV, optionally against a schema. [Guide](../validate.md) |
| `mx.fidelity_report(synthetic, real, target_column=None, ml_efficacy=True)` | `FidelityReport` | How closely a synthetic table matches a real one, when you have the real one. |

### Solve for a pipeline's output

| Call | Returns | What it does |
|---|---|---|
| `mx.solve(schema, runner, targets, *, tolerance="1%", max_iterations=25, max_seconds=None, damping=0.85)` | `SolveResult` | Moves the outcome curves each target names as its lever until the pipeline's metrics hit their per-period targets. [Guide](../guides/solve.md) |
| `mx.Target(metric, lever, values, direction="direct")` | | A metric, the `table.column` curve that moves it, and its value per period. `direction="inverse"` for levers that lower their metric. |
| `mx.SQLRunner(queries, *, timeout=60.0, memory_limit=None)` | | DuckDB SQL over the generated tables, one query per metric, in a sandbox. |
| `mx.DbtDuckDBRunner(project_dir, metrics, *, select=None, source_schema="main", seeds=False, ...)` | | A dbt project built on a temporary DuckDB warehouse. |
| `mx.PythonRunner(fn, name=None)` | | Any function of the tables that returns `{metric: values by period}`. A plain function passed as `runner` is wrapped in one. |

`SolveResult` has `converged`, `reason`, `iterations`, `best`, `summary()`,
`write(dir)` (the closest dataset, `schema.solved.json`, the solved YAML and
`solve.json`) and `attest(dir)`, which adds each solved period of a SQL
pipeline as an invariant.

### Evalpacks

| Call | Returns | What it does |
|---|---|---|
| `mx.build_evalpack(schema, output_dir, *, tables=None, rotations=1)` | `EvalPackResult` | Questions with answers fixed by the declarations, a database per rotation, gold SQL verified on every one. `all_verified`, `questions`, `dropped`, `summary()`. [Guide](../guides/evalpack.md) |
| `misata.evalpack.verify_questions(con, questions)` | `(shipped, dropped, certificate)` | Keeps the questions whose gold SQL returns the expected answer on a connection, for packs built from an answer key rather than from declarations. Dropped questions carry their `drop_reason`. |

### Publish

| Call | Returns | What it does |
|---|---|---|
| `mx.prepare_hub_release(directory, repo_id, *, license_id="cc-by-4.0", schema_path=None, allow_fitted=False)` | `HubRelease` | Re-verifies every digest and invariant and assembles the upload. Raises `misata.errors.PublishRefused` when anything does not hold. `write_card()` writes `DATASET_CARD.md`. |
| `mx.publish_to_hub(release, *, private=False, commit_message=None)` | `str` | Uploads the release to the Hugging Face Hub in one commit and returns its URL. [Guide](../guides/publish.md) |

### Export

| Call | What it writes |
|---|---|
| `mx.to_parquet(tables, output_dir, compression="snappy")` | one Parquet file per table |
| `mx.to_duckdb(tables, db_path=None, *, replace=True)` | a DuckDB database; returns the connection |
| `mx.to_jsonl(tables, output_dir, schema=None)` | one JSON Lines file per table, nested columns as objects |
| `mx.to_sql(tables, output_dir, dialect="ansi")` | one `.sql` file per table with `CREATE TABLE` and `INSERT` |
| `mx.to_seed_sql(tables, output_path, *, dialect="postgresql", config=None, truncate=False)` | one seed file, tables in dependency order |
| `mx.to_arrow(tables, output_dir)` | one Arrow IPC file per table |
| `mx.to_polars(tables, schema=None)` | Polars DataFrames, in memory |

For CSV, write each DataFrame with pandas (`df.to_csv(path, index=False)`),
or use `misata generate --format csv`. More in [Export](../export.md).

The rest of `misata.experimental` (process simulation, time series,
documents, integrity and privacy reports, Spark) is listed in
[API tiers](api-tiers.md).
