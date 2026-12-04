---
title: "Misata CLI Reference: generate, explain, attest, solve, evalpack, publish"
description: "Every Misata command-line command: generate synthetic data from DDL, YAML or a sentence, seed databases, explain a schema, attest files, solve for pipeline targets, build evalpacks and publish, with JSON output and exit codes."
---

# CLI Reference

```bash
pip install "misata[duckdb]"   # DuckDB and Parquet: attest, evalpack, --format parquet and duckdb
misata --help
```

## JSON output and exit codes

Every command except the servers (`serve`, `studio`, `mcp run`) takes
`--json`, or reads `MISATA_JSON=1` from the environment, and then prints
exactly one JSON document on stdout:

```json
{
  "envelope": 1,
  "ok": false,
  "command": "misata generate",
  "exit_code": 3,
  "code": "infeasible",
  "message": "1 declaration cannot be satisfied together: ...",
  "conflicts": [{"kind": "unique_range_too_narrow", "where": "a.code",
                 "declarations": ["unique + min/max on code", "row_count on a"],
                 "arithmetic": "10 unique values needed but the range [1, 5] holds only 5",
                 "remedy": "raise max to at least 10, lower row_count to 5, or drop unique"}],
  "hint": "Nothing was generated. Change the declarations each conflict names; its remedy says how.",
  "data": null,
  "warnings": [],
  "text": "what the command would have printed",
  "misata_version": "0.9.8.1"
}
```

`data` holds the command's result (`generate` lists each table's rows and
files, `attest` the summary and the Statement, `check` every rule's outcome,
`explain` the plan, `lint` the findings). `warnings` collects every warning raised during the run. The JSON
Schema is `spec/cli-envelope.schema.json`, and an installed package carries it as
`misata/_schemas/cli-envelope.schema.json`.

The exit code means the same thing with or without `--json`:

| Exit | `code` | Meaning |
|---|---|---|
| 0 | `ok` | the command did what was asked |
| 1 | `failed` | it ran and a check failed, or it could not finish |
| 2 | `usage` | bad arguments, or input it could not read |
| 3 | `infeasible` | the declarations cannot all hold; nothing was written |

`generate --strict` exits 3 when the sentence states something that cannot hold in the data: the exit code is for declarations that cannot all be satisfied, and a claim the generator cannot apply or the rows contradict is such a declaration. The refusal is not a failed run (1) or bad input (2), because the sentence was read and nothing was generated. `--strict` checks a sentence read by the rule parser, so it is refused with exit 2 (`usage`) when there is no `--story`, or the source is `--config`, `--sqlalchemy`, a database (`--db-url` without `--story`) or `--use-llm`. Each unhonoured claim is one conflict of kind `interpretation`, with the sentence and a caret under the phrase in `where`, the phrase in `declarations`, the reason in `arithmetic` and the change to make in `remedy`; the envelope's `message` opens with the number of phrases not honoured ("1 phrase in the sentence was not honoured").

---

## `misata explain`

What a schema will generate, without generating it: each table's planned
row count and approximate memory, the declarations and the columns each one
writes, curve plans and their warnings, and how many invariants an
attestation will check. Exits 3, naming every conflict, when generation
would refuse.

```bash
misata explain misata.yaml
misata explain misata.yaml --json     # data.explanation
```

The same plan is `misata.explain(schema)` in Python and the MCP tool
`explain_schema`.

---

## `misata solve`

Move outcome curves until a pipeline's metrics hit their targets. The
pipeline is DuckDB SQL over the generated tables or a dbt project; see
[Solve for a pipeline's output](guides/solve.md).

```bash
misata solve -c solve.yaml
misata solve -c solve.yaml -o solved --format parquet   # data, solved spec, certificate
misata solve -c solve.yaml --max-iterations 40 --json   # data.solve has every iteration
```

Exits 0 when every period is within tolerance, 1 when the run stops short
(`max_iterations`, `diverging`, `unresponsive`, `pipeline_error`), 2 for a
config it cannot use, and 3 when the schema cannot generate.

---

## `misata init`

Scaffold a `misata.yaml` schema file.

```bash
misata init                                          # blank template
misata init --story "A marketplace with sellers"     # story → YAML
misata init --db postgresql://localhost/myapp        # DB introspection → YAML
misata init --output custom.yaml                     # custom output path
misata init --force                                  # overwrite existing file
```

---

## `misata generate`

Generate data and write to files or a database.

```bash
misata generate                                      # reads misata.yaml
misata generate --story "A SaaS company with 5k users" --rows 5000
misata generate --output-dir data/
misata generate --locale de_DE                       # force locale
misata generate --seed 42
misata generate --db-url postgresql://localhost/dev --db-create
misata generate --format parquet --partition-by status   # pip install "misata[parquet]"
misata generate --format duckdb                          # pip install "misata[duckdb]"
misata generate -c schema.sql -o out --attest           # SQL DDL: keys, CHECKs, NOT NULL
```

| Flag | Default | Description |
|:--|:--|:--|
| `--story` | none | Plain-English story |
| `--rows` | 10 000 | Row count for primary table |
| `--locale` | auto-detected | BCP-47 locale code (e.g. `de_DE`) |
| `--seed` | random | Integer seed for reproducibility |
| `--output-dir` | `.` | Directory to write output files |
| `--format` | `csv` | `csv`, `jsonl` and `parquet` write one file per table; `jsonl` keeps nested columns as objects and lists; `duckdb` (DuckDB 1.3 or later) writes every table into `data.duckdb`. Rows are written as they are generated, so output size is bounded by disk, not memory |
| `--partition-by` | none | With `--format parquet`, tables that have this column are written Hive-style: `orders/status=paid/part-00000.parquet`, one file per partition with a row group per batch. A column with more than 10,000 values is refused |
| `--db-url` | none | Database URL for direct seeding: `sqlite:///`, `postgresql://` or `duckdb:///` |
| `--db-create` | false | Create tables first: a schema read from DDL runs that DDL verbatim; any other gets a CREATE TABLE per missing table |
| `--attest` | false | Attest the written files against the schema; exits 1 if a declaration does not hold |
| `--strict` | false | Only with `--story` read by the rule parser (exit 2 with `--config`, `--sqlalchemy`, `--use-llm` or no `--story`). Refuse with exit 3 and write nothing when any part of the sentence is not honoured: judged from the parse before generating, and again from the generated rows, which are held in memory until measured. With `--db-url` the rows are measured before any is inserted, and a refusal rolls back the seed's transaction. Without it, unhonoured claims are printed (and listed under `data.interpretation` with `--json`) and the exit code is unchanged |

---

## `misata seed`

Fill a live Postgres, SQLite or DuckDB database: the schema is read from the
database's own catalog (keys, composite keys, foreign keys, UNIQUE and CHECK
constraints, identity and generated columns), or from a schema file with
`-c`. Rows are inserted parents first in one transaction, and every foreign
key is checked against the database afterwards. See
[Seed a live database](guides/seed-a-live-database.md).

```bash
misata seed postgresql://localhost/myapp_dev --dry-run      # the plan, nothing written
misata seed postgresql://localhost/myapp_dev --rows 500
misata seed sqlite:///dev.db --skip schema_migrations
misata seed duckdb:///dev.duckdb --rows 200
misata seed postgresql://localhost/myapp_dev --append       # keep populated tables
misata seed postgresql://localhost/myapp_dev --truncate --yes
misata seed -c schema.sql sqlite:///dev.db --create --yes   # run the DDL, then seed
```

A table that already has rows is refused unless you pass `--truncate`
(wipe it first) or `--append` (leave it and fill only the empty tables).
A table with a constraint Misata could not translate is refused unless you
pass `--allow-untranslated`; the database still checks every row.

| Option | Default | Description |
|:--|:--|:--|
| `-c`, `--config` | none | Seed from this schema (`misata.yaml`, JSON or SQL DDL) instead of the database's own |
| `--create` | false | With `-c`: create missing tables. A schema read from DDL runs that DDL verbatim, and only when none of its tables exists yet |
| `--rows`, `-n` | 1000 | Base row count; reference and transaction tables scale from it |
| `--tables` | all | Comma-separated tables to seed |
| `--skip` | none | Comma-separated tables to leave untouched; their dependants are skipped too |
| `--truncate` | false | Empty the tables, children first, before seeding |
| `--append` | false | Keep populated tables; seed only the empty ones, drawing foreign keys from existing rows |
| `--allow-untranslated` | false | Seed tables whose report lists an untranslated constraint |
| `--seed` | the schema's, else 42 | Random seed |
| `--dry-run` | false | Print the plan and exit; with `--sql-out`, write the seed script instead |
| `--sql-out` | none | Also write the rows as a topologically ordered `seed.sql` |
| `--yes`, `-y` | false | Skip the confirmation prompt |

With `--json` the envelope's `data` holds `table_rows`, `total_rows`,
`created_tables`, `truncated_tables`, `duration_seconds`, `integrity`
(`verified`, `complete`, `orphans`, `skipped`) and, when there are any,
`untranslated` (`table`, `kind`, `expression`, `reason`). A refusal exits 1
with the reason as the envelope's `message`.

---

## `misata attest`

Check written files against the schema that generated them and record the
result as an in-toto Statement. See [Attest a dataset](guides/attest.md).

```bash
misata generate -c misata.yaml -o out
misata attest out --schema misata.yaml
misata attest out --schema misata.yaml --export odcs --export openlineage
misata attest out --schema misata.yaml --json        # envelope; data.statement is the Statement
```

Writes `attestation.intoto.json`, `attestation.dsse.json` and `verify.py`
into the folder. Exits 0 when every invariant holds, 1 when one does not,
and 2 when the folder cannot be attested or a rule binding is invalid.
Bound domain rules that apply to no row are listed as warnings and leave
the result alone; `--require-exercised` fails them (exit 1) and records
`requireExercised` in the certificate. Every rule the schema binds, and
every rule its declarations imply, is certified by name in the
certificate's `rules` section; see [Domain rules](guides/domain-rules.md).

---

## `misata check`

Run domain rules over any data folder, whoever wrote it: CSV, JSON Lines
or Parquet files (directly or under `tables/`, a `<table>/` folder of
Parquet parts) or a `data.duckdb` file, read with DuckDB.

<!-- stranger: skip (needs a folder of exported data) -->
```bash
misata check ./exports --rules rules.yaml
misata check ./exports -r misata.yaml --require-exercised
misata check ./exports -r rules.yaml --attest --json   # envelope; data.check, data.statement
```

`--rules` is a bindings file or a `misata.yaml` that binds rules. A
bindings file lists each binding under `rules` and names every join as
explicit column pairs, since a data folder carries no relationships:

```yaml
rules:
  - rule: insurance.filed_within_policy
    roles:
      claims: claims
      filed: filed_at
      policies: policies
      start: start_date
      end: end_date
      policy: {keys: [[policy_id, id]]}
```

A column a rule binds with a declared type is read as that type. A
non-empty value that does not convert to it (`"n/a"` in a numeric column)
counts as a violation of the rule, so it is reported rather than read as
null.

Each rule prints one line, then up to `--examples` (default 5) violating
rows in a fixed order:

```text
FAIL  A claim is never paid above the amount claimed  [insurance.paid_le_claimed@1 on claims]  violations 1 of 3
      claim_id=2, policy_id=1, filed_at="2024-02-01", amount_paid=300.0, amount_claimed=200.0
WARN  A claim is filed within its policy's coverage window  [insurance.filed_within_policy@1 on claims]  not exercised: applies to no rows
2 rule(s) on exports: 0 passed, 1 failed, 1 not exercised
```

A binding that names a table or column the folder lacks is refused with
exit 2 before any rule runs; the message names the binding, the missing
name and the tables or columns the folder holds. A rule is `WARN` (not
exercised) when nothing in the folder falls under it; `--require-exercised`
makes it `FAIL`, and a check in which no rule applies to any row fails
whatever the flag, since it checked nothing. Nothing is written into the folder unless `--attest` is given,
which writes the certificate `misata attest` writes, with `verify.py`; its
`spec` is the bindings file's digest and its `seed` is null.

| Exit | Meaning |
|---|---|
| 0 | every rule holds and at least one applies to some row (unexercised rules only warn, without `--require-exercised`) |
| 1 | a rule fails, no rule applies to any row, an unexercised rule is required, or the certificate fails |
| 2 | the folder or bindings file is missing or unreadable, a binding names an unknown rule, leaves a join without `keys`, does not fit its rule or names a table or column the folder lacks, or a rule cannot run on the columns found |

With `--json`, `data.check` holds `passed`, `require_exercised`, `counts`
and `rules` (one outcome per binding: `id`, the certificate id with `#<n>`
on a repeated binding, then `key`, `rule`, `version`, `title`,
`status`, `violations`, `exercised`, `reason`, `examples`, `sql`, ...), and
`data.check.attestation` the certificate's result and files; `--attest`
also puts the Statement in `data.statement`. The same report is
`misata.check(folder, rules)` in Python.

---

## `misata rules list`

List the shipped rules with what a binding gives each: its roles (a table,
a typed column of a table role, or a join between two table roles) and its
params with their defaults. Write bindings for `misata check` or a schema's
`rules` from it.

```bash
misata rules list
misata rules list --pack insurance --json
```

```text
insurance.paid_le_claimed@1  A claim is never paid above the amount claimed
    roles: claims (table), paid (column numeric on claims), claimed (column numeric on claims)
```

Exits 0, and 2 when `--pack` names no shipped pack. With `--json`,
`data.rules` holds one entry per rule: `id`, `version`, `pack`, `title`,
`roles` (each with `kind`; a column adds `type` and its `table` role, a
join its `from` and `to`) and `params` (each with `kind` and `default`).
The MCP tool is `list_rules`.

---

## `misata rules validate`

Prove each rule pack: every rule is checked against the rule-pack model,
its queries are dry-run on empty tables typed from its roles, its positive
fixture must apply to at least one row and break the rule on none, and its
negative fixture must break it exactly the declared number of times. See
[Domain rules](guides/domain-rules.md#writing-a-pack).

```bash
misata rules validate                        # every shipped pack
misata rules validate my_rules.yaml physical # a pack file, and a shipped pack by name
```

```text
✓ accounting: 5 rule(s) valid
✓ banking: 7 rule(s) valid
```

Exits 0 when every pack is valid, 1 when any has a problem (each listed
under its pack), and 2 when an argument is neither a readable pack file nor
a shipped pack's name. With `--json`, `data.packs` holds one entry per
pack: `pack`, `rules` and `problems`.

---

## `misata rules suggest`

Propose rule bindings for a schema file or a data folder from column names
and types, as YAML to paste under `rules:` in `misata.yaml` or to save as a
bindings file for `misata check`.

```bash
misata rules suggest misata.yaml
misata rules suggest ./exports > rules.yaml
```

A shipped rule is suggested when every one of its roles matches exactly one
table or column; a rule with an ambiguous role is left out. Joins are named
as explicit `keys`, and each binding pins the rule's current `version`.
Nothing is written, and a suggestion certifies nothing until it is bound. Exits 0, with or without suggestions, and 2 when the
path does not exist or cannot be read. With `--json`, `data.suggestions`
holds the bindings.

---

## `misata publish`

Upload an attested dataset or an evalpack to the Hugging Face Hub with its
spec, attestation, `verify.py` and a generated dataset card. Every digest
and invariant is re-checked first. See
[Publish to Hugging Face](guides/publish.md).

```bash
misata publish out --hf acme/shop --schema misata.yaml --dry-run   # writes DATASET_CARD.md
misata publish out --hf acme/shop --schema misata.yaml --private
misata publish pack --hf acme/retail-answer-key --license cc-by-4.0
```

Needs `pip install "misata[hf]"` and `hf auth login` or `HF_TOKEN`. Exits 0
when published, 1 when the data does not verify or the Hub refuses, and 2
when the attestation or spec is missing or the folder holds `misata mimic`
output without `--allow-fitted`.

---

## `misata evalpack`

Build a text-to-SQL evaluation pack whose answers come from the schema's
declarations and are verified against the written files with DuckDB. See
[Build an evalpack](guides/evalpack.md).

```bash
misata evalpack -c misata.yaml -o pack --seed 42
misata evalpack -c misata.yaml -o pack --seed 42 --rotations 3
python pack/verify.py --candidates answers.jsonl
```

`--rotations N` writes N databases that share every answer, and a query
counts as correct only when it matches on all of them. Exits 1 when no
question verifies.

---

## `misata audit` and `misata realism`

Two checks for any folder of CSVs, whoever generated it.

```bash
misata audit out                         # reader-visible contradictions
misata audit out --schema misata.yaml --strict
misata realism out                       # statistical tells of generated data
misata realism out --json                # the report is data.realism
```

`audit` finds what a reader would notice: an order shipped before it was
placed, a churn date on an active subscription, and with a schema, orphaned
foreign keys and parent totals that disagree with their children. `realism`
finds shapes real data almost never has: flat weekdays, uniform amounts,
every customer with the same number of orders. See the
[realism report](realism.md).

---

## `misata lint`

Check a schema file for declarations that cannot hold, before generating
anything.

```bash
misata lint misata.yaml
misata lint misata.yaml --strict
```

---

## `misata sandbox`

Create a SQLite database for an agent or a person to query. It refuses to
overwrite a database it did not create, and queries run read-only. With
`-c`, it holds the same rows as `misata generate` and an evalpack's first
rotation for that schema, so an agent's SQL returns the same number in the
sandbox and in the grader.

```bash
misata sandbox -c misata.yaml --db sandbox.db
misata sandbox -c misata.yaml --db sandbox.db --sql "SELECT COUNT(*) FROM orders"
misata sandbox --domain saas --rows 250
```

See [A sandbox an AI agent can act in](usecases/agent-sandbox.md).

---

## `misata mimic`

Generate a twin of a CSV file. The twin is fitted to the real rows, reuses
their category values and quantiles, and is not anonymous. It writes
`fitted.json` beside the output, and `misata publish` refuses that folder
without `--allow-fitted`. See [Mimic](guides/mimic.md).

```bash
misata mimic customers.csv --rows 100000 --output ./synthetic --seed 42
```

---

## `misata provenance`

Print what a dataset was made from, for a security or data-sharing review.
Without a folder it prints the statement: generation from a schema reads no
rows and needs no network, and the same version, schema and seed give the
same bytes. With a folder it adds the inputs the attestation records
(Misata version, schema hash, seed, result), whether `misata mimic` fitted
it to real rows, and a sha256 and row count for every data file.

```bash
misata provenance
misata provenance out
misata provenance out --json
```

Regenerating the folder and comparing the hashes shows the schema and seed
were the whole input. See [Data provenance](data-provenance.md) for the full
statement and [PII-free staging and test environments](usecases/pii-free-environments.md)
for the review it supports.

---

## `misata validate`

Profile a CSV and optionally check it against a schema.

```bash
misata validate customers.csv
misata validate orders.csv --schema misata.yaml
misata validate orders.csv --story "An ecommerce store with customers and orders"
misata validate orders.csv --table orders            # specify table name in schema
```

---

## `misata template`

Generate from a built-in industry template.

```bash
misata template saas --scale 0.1 --output-dir data/
misata template fintech --scale 2.0                  # 2x the template's row counts
```

---

## `misata templates-list`

List all available industry templates.

```bash
misata templates-list
```

---

## `misata schema`

Introspect a database and print or save the schema.

```bash
misata schema --db-url postgresql://localhost/myapp
misata schema --db-url postgresql://localhost/myapp --output schema.yaml
```

---

## `misata studio`

Launch the visual schema designer (requires `pip install "misata[studio]"`).

```bash
misata studio
misata studio --port 8080 --no-browser
```

---

## `misata parse`

Read a sentence with the rule parser and write the schema it builds, without
generating, so you can review and edit it first. `--rows` (default 10,000)
sizes tables the sentence gives no count for; `--output` defaults to
`config.yaml`. With `--use-llm` the sentence is read by an LLM, falling back
to the rule parser when `misata[llm]` or the Groq API key is missing.

```bash
misata parse "A SaaS company with 50K users and 12% churn" --output saas.yaml
misata generate --config saas.yaml
```

---

## `misata recipe init` and `misata recipe run`

A recipe is a YAML file that pins one reproducible run: a sentence or an
embedded schema, the seed, the output folder, an optional database to seed
and which reports to write. `recipe init` writes a starter recipe
(`recipe.yaml`); `--schema-config` embeds a schema file, read as
`generate --config` reads it (`misata.yaml`, a `SchemaConfig` dump, the dict
schema form or DDL), and exits 2 when the file is not a schema. `recipe run` generates from it and writes
`run_manifest.json` beside the data, with `validation_report.json`,
`quality_report.json`, `oracle_report.json` and, with `--audit`,
`audit_report.json` as the recipe asks.

```bash
misata recipe init --name nightly --story "An ecommerce store with 2000 customers and 10000 orders" --seed 42
misata recipe init --schema-config saas.yaml --db-url sqlite:///dev.db --output seed.recipe.yaml
misata recipe run --config recipe.yaml
```

---

## `misata validate-data` and `misata quality`

Check a folder of CSVs (`--data-dir`) or a live database (`--db-url`, with
`--limit` rows per table) and print a report. `validate-data` runs the
validation checks of `misata.validation`; `quality` checks distribution plausibility,
temporal consistency and time-series shape, and gives a score. With `--config`, both
also check the relationships the schema declares; the file is read as
`generate --config` reads it (`misata.yaml`, a `SchemaConfig` dump, the dict
schema form or DDL).

```bash
misata validate-data --data-dir ./generated_data --config misata.yaml
misata validate-data --db-url sqlite:///./misata.db --config misata.yaml
misata quality --data-dir ./generated_data
```

Both print their findings and exit 1 when a finding is an error, 0 when
none is (warnings alone exit 0), and 2 when there is no `--data-dir` or
`--db-url`, the folder holds no CSV file, or the schema file cannot be read.
To certify the declarations themselves, use [`misata attest`](#misata-attest)
or [`misata check`](#misata-check).

---

## `misata graph`

Generate data from a description of a chart ("monthly revenue from $100K to
$1M over 2 years, with Q2 dips"). An LLM turns the description into a
schema, so it needs `pip install "misata[llm]"` and `GROQ_API_KEY`; the CSVs
go to `--output-dir` (default `./generated_data`). To hold a curve exactly
without an LLM, declare it as an
[outcome curve](guides/outcome_curves.md).

<!-- stranger: skip (needs a Groq API key) -->
```bash
misata graph "Monthly revenue from $100K to $1M over 2 years, with Q2 dips" -o revenue/
```

---

## `misata examples`

Print example sentences and commands, with tips on phrasing a sentence the
parser reads.

```bash
misata examples
```

---

## `misata synth-import`

Translate a [synth](https://github.com/shuttle-hq/synth) namespace into a
`misata.yaml`. Without `--namespace` it looks for `./synth`, then upward from
the current folder. Anything it cannot translate is listed as not imported
rather than guessed at. `--scale` multiplies every collection's length,
`--seed` (default 42) is written into the schema, and an existing output file
is kept unless you pass `--force`.

<!-- stranger: skip (needs a synth namespace) -->
```bash
cd my-project && misata synth-import
misata synth-import --namespace ./synth --out schema.yaml --scale 100
```

---

## `misata capsule`

A capsule is one JSON file of domain vocabularies (product names, species,
equipment) that `misata generate --capsule` uses in place of the built-in
pools. Building one may read CSVs, an LLM or Wikidata once; generating from
it afterwards is offline and deterministic.

- `misata capsule create --domain NAME` builds one from any of
  `--from-csv` (a CSV file or folder, mined without an LLM), `--vocab NAME`
  (repeatable; generated by an LLM or taken from curated pools) and
  `--from-wikidata TOPIC` or `--wikidata-class QID` with `--column` (real
  entity names for that column; `--conditional-by PID` with
  `--parent-column` groups them by a parent, such as model by
  manufacturer). It writes `<domain>.capsule.json` unless `--output` says
  otherwise, and exits 2 when no source produced a vocabulary.
- `misata capsule show PATH` summarises a capsule: each vocabulary with its
  size, source and first values, and each conditional vocabulary with its
  parent.
- `misata capsule registry` lists the capsules shipped with Misata. A schema
  that matches one attaches it at generation time without any flag.
- `misata capsule install NAME` copies a shipped capsule to
  `~/.misata/capsules` for editing, and exits 2 for an unknown name.

<!-- stranger: skip (needs a folder of sample CSVs) -->
```bash
misata capsule create --domain coffee --from-csv ./samples/
misata capsule show coffee.capsule.json
misata generate --story "An ecommerce store with customers, products, and orders" --capsule coffee.capsule.json
misata capsule registry
misata capsule install aircraft
```

---

## `misata mcp`

The MCP server that lets AI coding agents call Misata (requires
`pip install "misata[mcp]"`). See [MCP server](guides/mcp.md).

- `misata mcp run` serves it over stdio; an editor's MCP configuration
  starts it. Like the other servers it takes no `--json`.
- `misata mcp status` checks that the server loads and lists the tools it
  registers.
- `misata mcp install` writes the MCP configuration for Cursor, Claude
  Desktop and Windsurf (`--client`, default all; `--scope project` or
  `global`) and, unless `--no-rules`, agent rules for Cursor, Windsurf and
  Claude Code.

<!-- stranger: skip (needs the mcp extra and a local agent) -->
```bash
misata mcp install --client cursor --scope project
misata mcp status
```

---

## Other commands

| Command | What it does | Read |
|---|---|---|
| `misata dbt-seed` | generate a dbt project's seeds and sources from its own contract, or a story into `seeds/` | [dbt seed integration](guides/dbt-seed.md) |
| `misata dbt-unit-test` | fixtures for dbt `unit_tests:` from your project's `target/manifest.json` that pass its own tests | [dbt seed integration](guides/dbt-seed.md#unit-test-fixtures) |
| `misata dbt-known-answer` | an answer-key seed and singular test from a declared curve, rate or share | [Known-answer tests for dbt](usecases/dbt-known-answer-tests.md) |
| `misata dbt-fixture` | dbt 1.8+ unit test fixture CSVs from a story or schema | [dbt seed integration](guides/dbt-seed.md) |
| `misata dbt-mutate` | measure whether your data tells correct SQL from plausible wrong SQL | |
| `misata prisma-seed` | seed data from a Prisma schema | |
| `misata serve` | the REST API, on 127.0.0.1 unless you pass `--host` | [REST API](guides/rest-api.md) |

`misata COMMAND --help` lists every option.
