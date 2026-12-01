# Misata CLI surface (0.9.8.1, origin/main 9bc35f8)

Source: click tree walked from `misata.cli:main` (the `misata` console script), cross-checked against `docs/cli.md` and the rest of docs/, README, QUICKSTART, AGENTS.
Console scripts in pyproject: `misata = misata.cli:main`, `misata-studio = misata.studio:launch`, `misata-mcp = misata.mcp.server:main`; pytest plugin entry point `misata = misata_pytest`.

Global contract documented in docs/cli.md (freeze these too): every command except `serve`, `studio`, `mcp run` takes `--json` (or `MISATA_JSON=1`) and prints one envelope (`envelope: 1`, keys ok/command/exit_code/code/message/conflicts/hint/data/warnings/text/misata_version; JSON Schema at `misata/_schemas/cli-envelope.schema.json`); exit codes 0 ok, 1 failed, 2 usage, 3 infeasible. Global options: `--version`, `--plugin TEXT` (repeatable; also `MISATA_PLUGINS`).

Legend for flags: **D** = named in this command's docs/cli.md section; d = named somewhere in docs/README/AGENTS; blank = only in `--help`.

## Summary

| command | documented | options | --json |
|---|---|---|---|
| `misata attest` | docs/cli.md section | 4 | yes |
| `misata audit` | docs/cli.md section | 3 | yes |
| `misata capsule` | elsewhere in docs | 0 | group |
| `misata capsule create` | undocumented | 10 | yes |
| `misata capsule install` | undocumented | 1 | yes |
| `misata capsule registry` | undocumented | 1 | yes |
| `misata capsule show` | undocumented | 1 | yes |
| `misata check` | docs/cli.md section | 5 | yes |
| `misata dbt-fixture` | docs/cli.md 'Other commands' | 8 | yes |
| `misata dbt-mutate` | docs/cli.md 'Other commands' | 9 | yes |
| `misata dbt-seed` | docs/cli.md 'Other commands' | 12 | yes |
| `misata dbt-unit-test` | docs/cli.md 'Other commands' | 8 | yes |
| `misata evalpack` | docs/cli.md section | 5 | yes |
| `misata examples` | undocumented | 1 | yes |
| `misata explain` | docs/cli.md section | 2 | yes |
| `misata generate` | docs/cli.md section | 26 | yes |
| `misata graph` | undocumented | 2 | yes |
| `misata init` | docs/cli.md section | 7 | yes |
| `misata lint` | docs/cli.md section | 3 | yes |
| `misata mcp` | docs/cli.md 'Other commands' | 0 | group |
| `misata mcp install` | elsewhere in docs | 4 | yes |
| `misata mcp run` | undocumented | 0 | **no** |
| `misata mcp status` | undocumented | 1 | yes |
| `misata mimic` | docs/cli.md section | 4 | yes |
| `misata parse` | elsewhere in docs | 4 | yes |
| `misata prisma-seed` | docs/cli.md 'Other commands' | 6 | yes |
| `misata provenance` | docs/cli.md section | 1 | yes |
| `misata publish` | docs/cli.md section | 7 | yes |
| `misata quality` | undocumented | 5 | yes |
| `misata realism` | docs/cli.md section | 4 | yes |
| `misata recipe` | elsewhere in docs | 0 | group |
| `misata recipe init` | elsewhere in docs | 11 | yes |
| `misata recipe run` | elsewhere in docs | 8 | yes |
| `misata rules` | elsewhere in docs | 0 | group |
| `misata rules list` | docs/cli.md section | 2 | yes |
| `misata rules suggest` | docs/cli.md section | 1 | yes |
| `misata rules validate` | docs/cli.md section | 1 | yes |
| `misata sandbox` | docs/cli.md section | 9 | yes |
| `misata schema` | docs/cli.md section | 5 | yes |
| `misata seed` | docs/cli.md section | 10 | yes |
| `misata serve` | docs/cli.md 'Other commands' | 2 | **no** |
| `misata solve` | docs/cli.md section | 5 | yes |
| `misata studio` | docs/cli.md section | 3 | **no** |
| `misata synth-import` | undocumented | 6 | yes |
| `misata template` | docs/cli.md section | 4 | yes |
| `misata templates-list` | docs/cli.md section | 1 | yes |
| `misata validate` | docs/cli.md section | 4 | yes |
| `misata validate-data` | undocumented | 5 | yes |

Leaf commands without `--json` (other than the servers docs/cli.md exempts): none.

## `misata attest`
Attest that a written dataset holds what its schema declared.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `DATA_DIR`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--schema / -s` | file, required |  | D | The schema that generated the data (misata.yaml or SchemaConfig JSON/YAML). |
| `--export` | choice {odcs, openlineage}, repeatable |  | D | Also write the invariants as an ODCS data contract (datacontract.odcs.yaml, for `datacontract test`) or an OpenLineage RunEvent (openlineage.json). Repeatable. |
| `--require-exercised` | flag |  | D | Fail a bound rule that applies to no row of the data, instead of only warning about it. |
| `--json` | flag |  | D | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata audit`
Audit a folder of CSVs for the contradictions that make data look fake.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `DATA_DIR`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--schema / -s` | path |  | D | Optional schema (misata.yaml or SchemaConfig JSON/YAML). With it, relationship-level checks run too: FK orphans, cross-table causality, roll-up agreement. |
| `--strict` | flag |  | D | Exit nonzero on ANY finding (default: only high severity). Use in CI to gate seed data. |
| `--json` | flag |  | D | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata capsule` (group)
Create, inspect, and use domain vocabulary capsules.  
Documented: elsewhere in docs.

## `misata capsule create`
Create a capsule from CSVs, named vocabularies, and/or Wikidata.  
Documented: undocumented. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--domain` | text, required |  | d | Domain name for the capsule (e.g. veterinary). |
| `--from-csv` | path |  |  | CSV file or directory of CSVs to mine vocabularies from (no LLM). |
| `--vocab` | text, repeatable |  |  | Vocabulary names to generate via LLM/curated pools (repeatable). |
| `--from-wikidata` | text |  |  | Fetch real entity names from Wikidata for --column (topic search, e.g. 'watch'). Network runs ONCE here; generation stays offline. |
| `--wikidata-class` | text |  |  | Explicit Wikidata class QID (skips topic search), e.g. Q178794. |
| `--column` | text |  |  | Schema column the Wikidata values feed (e.g. model). |
| `--conditional-by` | text |  |  | Wikidata property PID to group by (P176 = manufacturer) → parent→child map. |
| `--parent-column` | text |  |  | Schema column the conditional parent feeds (e.g. brand). |
| `--output / -o` | path |  | d | Output path (default: <domain>.capsule.json). |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata capsule install`
Copy a bundled registry capsule to ~/.misata/capsules for editing.  
Documented: undocumented. `--json`: yes.
Arguments: `NAME`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata capsule registry`
List the curated capsules bundled with Misata.  
Documented: undocumented. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata capsule show`
Summarise a capsule file: vocabularies, sizes, provenance.  
Documented: undocumented. `--json`: yes.
Arguments: `CAPSULE_PATH`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata check`
Check domain rules against any data folder, whoever wrote it.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `DATA_DIR`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--rules / -r` | file, required |  | D | The rule bindings: a file with 'rules' (each join named by explicit keys) or a misata.yaml that binds rules. |
| `--require-exercised` | flag |  | D | Fail a rule the data gives no row to check, instead of warning. |
| `--attest` | flag |  | D | Also write the certificate `misata attest` writes, with verify.py, into DATA_DIR. |
| `--examples` | integer range | `5` | D | Violating rows to show for each failing rule. |
| `--json` | flag |  | D | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata dbt-fixture`
Generate dbt 1.8+ unit test fixture CSVs from a story or schema.  
Documented: docs/cli.md 'Other commands'. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--story / -s` | text |  | d | Plain-English story to generate data from. |
| `--config / -c` | path |  | d | misata.yaml schema file. |
| `--output-dir / -o` | path |  | d | Output directory for fixtures (auto-detected from dbt project, or tests/fixtures/). |
| `--rows / -n` | integer | `50` | d | Max rows per fixture (default: 50 — unit tests should be small). |
| `--seed` | integer | `42` | d | Random seed for reproducibility (default: 42). |
| `--tables / -t` | text |  | d | Comma-separated list of tables to generate fixtures for (default: all). |
| `--locale` | text |  | d | Locale for names, addresses, phone formats (e.g. de_DE, pt_BR). |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata dbt-mutate`
Measure whether your data can tell correct SQL from plausible wrong SQL.  
Documented: docs/cli.md 'Other commands'. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--select` | text |  | d | Comma-separated models to mutate. Default: every model. |
| `--project-dir` | path |  |  | dbt project directory (default: search upward from here). |
| `--profiles-dir` | path |  | d | Passed through to dbt. |
| `--target` | text |  |  | dbt target to use. |
| `--rule` | text |  |  | Comma-separated rule keys to run. Default: all five. |
| `--report-json` | path |  |  | Write the full report as JSON to this file. |
| `--fail-under` | float |  |  | Exit non-zero when the score is below this percentage (for CI). |
| `--dbt-bin` | text |  |  | Path to the dbt executable (default: the one beside this interpreter). |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata dbt-seed`
Generate synthetic data into a dbt seeds/ directory with full integration.  
Documented: docs/cli.md 'Other commands'. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--story / -s` | text |  | d | Plain-English story to generate data from. |
| `--config / -c` | path |  | d | misata.yaml schema file. |
| `--seeds-dir` | path |  | d | dbt seeds directory (auto-detected from dbt_project.yml, or 'seeds/'). |
| `--rows / -n` | integer | `1000` | d | Row count for the primary table (default: 1000). |
| `--seed` | integer | `42` | d | Random seed for reproducibility (default: 42). |
| `--force` | flag |  | d | Overwrite existing seed CSV files. |
| `--schema-yml / --no-schema-yml` | flag | `True` |  | Generate a dbt schema.yml with tests (default: on). |
| `--save-misata-yaml / --no-save-misata-yaml` | flag | `True` |  | Save misata.yaml alongside seeds for reproducibility (default: on). |
| `--locale` | text |  | d | Locale for names, addresses, phone formats (e.g. de_DE, pt_BR, ja_JP). |
| `--capsule` | path |  |  | Capsule JSON whose vocabularies override built-in pools. |
| `--from-project` | flag |  | d | Build the schema from the dbt project's own schema.yml (relationships/accepted_values/unique/not_null tests) so the generated seeds pass the project's dbt test  |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata dbt-unit-test`
Generate dbt unit test fixtures from your project's own manifest.  
Documented: docs/cli.md 'Other commands'. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--select` | text |  | d | Model to generate a unit test for. Omit with --coverage. |
| `--coverage` | flag |  |  | List models and whether they already have a unit test. |
| `--project-dir` | path |  |  | dbt project directory (default: search upward from here). |
| `--rows / -n` | integer | `5` | d | Rows per mocked input. Small is correct for unit tests (default: 5). |
| `--seed` | integer | `42` | d | Random seed; the same seed reproduces the same fixtures. |
| `--write / --dry-run` | flag |  | d | Write the files. Default is a dry run that prints them. |
| `--force` | flag |  | d | Overwrite existing fixture files. |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata evalpack`
Build a verified evaluation pack: database + question/answer pairs.  
Documented: docs/cli.md section. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--config / -c` | path, required |  | d | Schema file (misata.yaml format or serialised SchemaConfig JSON/YAML). Must declare outcome curves, rate curves, or relationships. |
| `--output-dir / -o` | path | `./evalpack` | d | Directory to write the pack to (default: ./evalpack) |
| `--seed` | integer |  | D | Generation seed (recorded in the manifest for reproducibility) |
| `--rotations` | integer range | `1` | D | Databases in the pack, from seeds SEED to SEED+N-1. They share every declared answer and differ in every row; a query is scored correct only when it matches on  |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata examples`
Show example stories and usage patterns.  
Documented: undocumented. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata explain`
Show what a schema will generate, without generating it.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `SCHEMA_FILE`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--seed` | integer |  | d | Override the schema's seed. |
| `--json` | flag |  | D | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata generate`
Generate synthetic data from a story or configuration file.  
Documented: docs/cli.md section. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--story / -s` | text |  | D | Natural language description of the data to generate |
| `--config / -c` | path |  | D | Path to YAML configuration file |
| `--sqlalchemy` | text |  | D | SQLAlchemy target for schema (module:Base or module:metadata) |
| `--output-dir / -o` | path | `./generated_data` | D | Output directory for CSV files (default: ./generated_data) |
| `--rows / -n` | integer | `10000` | D | Default number of rows (if not specified in story/config) |
| `--seed` | integer |  | D | Random seed for reproducibility |
| `--use-llm` | flag |  | D | Use LLM for intelligent schema generation |
| `--provider / -p` | choice {groq, openai, ollama} |  |  | LLM provider (groq, openai, ollama). Default: MISATA_PROVIDER env or groq |
| `--model / -m` | text |  |  | LLM model name (e.g., llama3, gpt-4o-mini) |
| `--export-script` | path |  |  | Export a standalone Python script instead of generating data |
| `--scenario` | path |  |  | Path to scenario YAML/JSON file to apply |
| `--db-url` | text |  | D | Database URL to seed directly (e.g., sqlite:///tmp.db, postgresql://...) |
| `--db-create / --no-db-create` | flag |  | D | Create tables in the database if missing |
| `--db-truncate / --no-db-truncate` | flag |  | d | Truncate tables before inserting new data |
| `--db-batch-size` | integer |  |  | Batch size for DB seeding (defaults to generator batch size) |
| `--smart / --no-smart` | flag |  | d | Enable smart, domain-aware value generation |
| `--smart-no-llm` | flag |  | d | Disable LLM for smart value generation (use curated pools only) |
| `--locale` | text |  | D | Locale for names, addresses, phone formats, and salary distributions (e.g. de_DE, pt_BR, ja_JP, hi_IN). Auto-detected from story when not set. |
| `--oracle / --no-oracle` | flag | `True` |  | Write a proof-oriented oracle_report.json with validation, quality, locale, privacy, and fidelity checks. |
| `--format` | choice {csv, jsonl, parquet, duckdb} | `csv` | D | csv, jsonl and parquet write one file per table; duckdb writes every table into OUTPUT_DIR/data.duckdb. Rows are written as they are generated. |
| `--partition-by` | text |  | D | With --format parquet, write each table that has this column Hive-style: TABLE/COLUMN=VALUE/part-00000.parquet. |
| `--attest` | flag |  | D | Attest the written files against the schema: writes attestation.intoto.json, attestation.dsse.json and verify.py, and exits 1 if a declaration does not hold. |
| `--strict` | flag |  | D | With --story, refuse (exit 3, nothing written) when any part of the sentence is not honoured, judged from the parse and again from the generated rows, which are |
| `--capsule` | path |  |  | Capsule JSON whose vocabularies override built-in pools (see `misata capsule`). |
| `--preset` | choice {demo, test, load, ml, eval} |  | d | Use-case defaults: demo (current dates, clean), test (small, fixed seed), load (x10 rows), ml (declared dirt), eval (current dates, modest dirt). |
| `--json` | flag |  | D | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata graph`
REVERSE ENGINEERING: Generate data from a chart description.  
Documented: undocumented. `--json`: yes.
Arguments: `DESCRIPTION`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--output-dir / -o` | path | `./generated_data` | d | Output directory for CSV files |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata init`
Scaffold a misata.yaml schema file in the current directory.  
Documented: docs/cli.md section. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--db` | text |  | D | Database URL to introspect (e.g., postgresql://localhost/myapp) |
| `--story / -s` | text |  | D | Natural language description (e.g., "A SaaS company with users") |
| `--output / -o` | path | `misata.yaml` | D | Output file path (default: misata.yaml) |
| `--rows / -n` | integer | `1000` | d | Default row count per table (default: 1000) |
| `--seed` | integer | `42` | d | Random seed (default: 42) |
| `--force` | flag |  | D | Overwrite existing file without prompting |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata lint`
Check a schema for infeasible declarations BEFORE generating anything.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `SCHEMA_FILE`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--strict` | flag |  | D | Exit nonzero on ANY finding, not just errors. |
| `--rows` | integer | `1000` | d | Default row count for schemas that omit it (default: 1000). |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata mcp` (group)
Model Context Protocol (MCP) server for AI coding agents.  
Documented: docs/cli.md 'Other commands'.

## `misata mcp install`
Auto-configure Misata MCP in Cursor, Claude Desktop, and Windsurf.  
Documented: elsewhere in docs. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--client` | choice {all, cursor, claude, windsurf} | `all` | d | Target AI client to configure. |
| `--scope` | choice {project, global} | `project` |  | Configuration scope (project .cursor/mcp.json or global). |
| `--rules / --no-rules` | flag | `True` | d | Generate agent rules for Cursor, Windsurf, and Claude Code (default: True). |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata mcp run`
Run the Misata MCP server over stdio.  
Documented: undocumented. `--json`: NO.

## `misata mcp status`
Check MCP server status and list registered tools.  
Documented: undocumented. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata mimic`
Generate a synthetic twin of a CSV file (not a privacy guarantee).  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `SOURCE`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--rows / -n` | integer |  | D | Rows to generate (default: same as source file) |
| `--output / -o` | path | `./synthetic` | D | Output directory for CSV files (default: ./synthetic) |
| `--seed` | integer |  | D | Random seed |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata parse`
Parse a story and output the generated configuration.  
Documented: elsewhere in docs. `--json`: yes.
Arguments: `STORY`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--rows / -n` | integer | `10000` | d | Default number of rows |
| `--output / -o` | path | `config.yaml` | d | Output YAML configuration file |
| `--use-llm` | flag |  | d | Use LLM for intelligent parsing |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata prisma-seed`
Generate seed data from a Prisma schema.  
Documented: docs/cli.md 'Other commands'. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--schema` | path |  | d | Path to schema.prisma (auto-detected: prisma/schema.prisma, ./schema.prisma). |
| `--out` | path | `seed-data` |  | Directory to write CSV seed files (default: seed-data/). |
| `--rows / -n` | integer | `200` | d | Row count per model (default: 200). |
| `--seed` | integer | `42` | d | Random seed for reproducibility (default: 42). |
| `--force` | flag |  | d | Overwrite existing CSV files. |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata provenance`
Print the data-provenance statement, plus what a folder was made from.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `DATA_DIR` (optional)

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--json` | flag |  | D | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata publish`
Publish a verified dataset or evalpack to the Hugging Face Hub.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `DATA_DIR`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--hf` | text, required |  | D | The Hugging Face dataset to create or update. |
| `--schema / -s` | file |  | D | The spec the attestation pins, when it is not in DATA_DIR. |
| `--license` | text | `cc-by-4.0` | D | Hub licence identifier for the dataset card. |
| `--private` | flag |  | D | Create the dataset as private. |
| `--allow-fitted` | flag |  | D | Publish `misata mimic` output; the card says it is not anonymous. |
| `--dry-run` | flag |  | D | Verify and write DATASET_CARD.md locally; upload nothing. |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata quality`
Run data quality checks on CSV files or a database.  
Documented: undocumented. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--data-dir / -d` | path |  |  | Directory containing CSV files to analyze |
| `--db-url` | text |  | d | Database URL to analyze directly |
| `--config / -c` | path |  | d | Optional schema config for relationship checks |
| `--limit` | integer |  |  | Optional per-table row limit when analyzing a database |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata realism`
Scan a folder of CSVs for the statistical tells of generated data.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `DATA_DIR`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--schema / -s` | path |  | D | Optional schema; its relationships drive the fan-out check. |
| `--skip` | text, repeatable |  | d | Check to leave out (repeatable), e.g. --skip too_clean. |
| `--strict` | flag |  | D | Exit nonzero on any warning too (default: only on failures). |
| `--json` | flag |  | D | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata recipe` (group)
Create and run reusable Misata recipes.  
Documented: elsewhere in docs.

## `misata recipe init`
Create a starter YAML recipe.  
Documented: elsewhere in docs. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--name` | text | `my_recipe` | d | Recipe name |
| `--story` | text |  | d | Natural language description for the dataset |
| `--schema-config` | path |  |  | Existing schema configuration file to embed |
| `--seed` | integer |  | d | Random seed for reproducibility |
| `--output-dir` | path | `./generated_data` | d | Output directory for generated data and reports |
| `--db-url` | text |  | d | Optional database URL to seed on recipe runs |
| `--validation / --no-validation` | flag | `True` |  | Run validation checks after generation |
| `--quality / --no-quality` | flag | `True` |  | Run quality checks after generation |
| `--audit / --no-audit` | flag |  |  | Capture audit trail for recipe runs |
| `--output` | path | `recipe.yaml` | d | Recipe file to create |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata recipe run`
Run a recipe and write report artifacts.  
Documented: elsewhere in docs. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--config` | path, required |  | d | Path to the YAML recipe file |
| `--rows` | integer | `10000` | d | Default rows when the recipe uses story-based parsing |
| `--db-create / --no-db-create` | flag |  | d | Create tables in the database if missing |
| `--db-truncate / --no-db-truncate` | flag |  | d | Truncate tables before inserting new data |
| `--db-batch-size` | integer | `10000` |  | Batch size for generation and DB seeding |
| `--smart / --no-smart` | flag |  | d | Enable smart, domain-aware value generation |
| `--smart-no-llm` | flag |  | d | Disable LLM for smart value generation (use curated pools only) |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata rules` (group)
Work with domain rule packs.  
Documented: elsewhere in docs.

## `misata rules list`
List every shipped rule, with the roles a binding fills and its params.  
Documented: docs/cli.md section. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--pack` | text |  | D | List only the rules of this shipped pack. |
| `--json` | flag |  | D | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata rules suggest`
Propose rule bindings for a schema file or a data folder, as YAML.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `PATH`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--json` | flag |  | D | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata rules validate`
Prove every rule in each PACK on its fixtures and dry-run its SQL.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `PACKS` (optional)

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--json` | flag |  | D | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata sandbox`
Create an instant, isolated sandbox database for testing.  
Documented: docs/cli.md section. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--domain` | text |  | D | Pre-built domain template (saas, ecommerce, fintech, healthcare). |
| `--story` | text |  | d | Plain-English story description. |
| `--config / -c` | file |  | d | Schema file (misata.yaml, JSON or SQL DDL); its row counts and seed are used as declared. |
| `--rows` | integer | `100` | D | Base row count for a domain or story (default: 100). |
| `--seed` | integer |  | d | Random seed (default: the schema's, else 42). |
| `--db` | path | `.misata/sandbox.db` | D | Target SQLite file path. |
| `--sql` | text |  | D | Execute a query directly against the created sandbox. |
| `--open` | flag |  |  | Open sqlite3 shell directly. |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata schema`
Generate a Misata schema from a database or SQLAlchemy models.  
Documented: docs/cli.md section. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--db-url` | text |  | D | Database URL to introspect |
| `--sqlalchemy` | text |  | d | SQLAlchemy target module:object |
| `--output / -o` | path, required |  | D | Output YAML file |
| `--rows / -n` | integer | `1000` | d | Default row count per table |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata seed`
Fill a live database with realistic, referentially-intact data.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `DB_URL` (optional)

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--rows / -n` | integer | `1000` | D | Base row count; reference/transaction tables scale from it. |
| `--tables` | text |  | d | Comma-separated tables to seed (default: every table). |
| `--skip` | text |  | D | Comma-separated tables to leave untouched (e.g. schema_migrations). |
| `--truncate` | flag |  | D | Wipe target tables (children first) before seeding. |
| `--append` | flag |  | D | Leave populated tables as-is; seed only empty tables, drawing foreign keys from the existing rows. |
| `--seed` | integer | `42` | d | Random seed for reproducibility (default: 42). |
| `--dry-run` | flag |  | D | Print the plan (tables, insert order, row counts) and exit. |
| `--sql-out` | path |  |  | Export topologically ordered seed.sql script to this path. |
| `--yes / -y` | flag |  | D | Skip the confirmation prompt. |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata serve`
Start the Misata API server for the web UI.  
Documented: docs/cli.md 'Other commands'. `--json`: NO.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--port / -p` | integer | `8000` | d | Port to run the API server |
| `--host / -h` | text | `127.0.0.1` | d | Interface to bind to; pass 0.0.0.0 to accept remote connections |

## `misata solve`
Move outcome curves until a pipeline's metrics hit their targets.  
Documented: docs/cli.md section. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--config / -c` | file, required |  | d | The solve.yaml: schema, pipeline and targets. |
| `--output-dir / -o` | directory |  | d | Write the closest dataset, the solved spec, the trajectory and a certificate here. |
| `--format` | choice {csv, jsonl, parquet, duckdb} | `csv` | D | File format for the written tables. |
| `--max-iterations` | integer range |  | D | Override the config's iteration budget. |
| `--json` | flag |  | D | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata studio`
Launch Misata Studio - the visual schema designer.  
Documented: docs/cli.md section. `--json`: NO.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--port / -p` | integer | `8501` | D | Port to run Studio on |
| `--host / -h` | text | `localhost` | d | Host to bind to |
| `--no-browser` | flag |  | D | Don't open browser automatically |

## `misata synth-import`
Translate a synth namespace into a Misata schema.  
Documented: undocumented. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--namespace` | path |  |  | Path to a synth namespace directory (auto-detected: ./synth, then upward). |
| `--out` | path | `misata.yaml` |  | Where to write the translated schema (default: misata.yaml). |
| `--scale` | float | `1.0` | d | Multiply every collection's length by this (default: 1.0). |
| `--seed` | integer | `42` | d | Random seed written into the schema (default: 42). |
| `--force` | flag |  | d | Overwrite the output file if it exists. |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata template`
Generate data from an industry template.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `TEMPLATE_NAME`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--output-dir / -o` | path | `./generated_data` | D | Output directory for CSV files |
| `--scale / -s` | float | `1.0` | D | Row count multiplier (e.g., 0.1 for 10%, 2.0 for 2x) |
| `--validate / --no-validate` | flag | `True` |  | Run post-generation validation |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata templates-list`
List available industry templates.  
Documented: docs/cli.md section. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata validate`
Profile a CSV file and optionally check it against a schema.  
Documented: docs/cli.md section. `--json`: yes.
Arguments: `CSV_FILE`

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--schema / -s` | path |  | D | misata.yaml (or JSON) schema to check conformance against. |
| `--story` | text |  | D | Plain-English story — parsed to a schema for conformance checking. |
| `--table` | text |  | D | Table name to look up in the schema (defaults to filename stem). |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |

## `misata validate-data`
Validate a folder of CSVs or a live database against a schema.  
Documented: undocumented. `--json`: yes.

| flag | type | default | doc | help |
|---|---|---|---|---|
| `--data-dir / -d` | path |  |  | Directory containing CSV files to validate |
| `--db-url` | text |  | d | Database URL to validate directly |
| `--config / -c` | path |  | d | Optional schema config for relationship validation |
| `--limit` | integer |  |  | Optional per-table row limit when validating a database |
| `--json` | flag |  | d | Print one JSON envelope instead of text (also: MISATA_JSON=1). |
