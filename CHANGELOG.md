# Changelog

All notable changes to Misata will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and versions follow [STABILITY.md](STABILITY.md): batched releases with Output changes and Breaking notes now, [Semantic Versioning](https://semver.org/spec/v2.0.0.html) from 1.0.

## Unreleased

### Added

- `from_ddl` reads `ALTER TABLE ... ADD [CONSTRAINT] PRIMARY KEY | UNIQUE |
  FOREIGN KEY | CHECK` and `CREATE UNIQUE INDEX` on plain columns, as pg_dump
  writes them, and `CREATE DOMAIN` (its base type and CHECKs on `VALUE`).
  Postgres introspection resolves a domain the same way. A partial or
  expression unique index, a trigger, rule or policy, any other constraining
  ALTER TABLE action, and a column of a type Misata cannot generate (arrays,
  ranges, intervals, composite and network types) are reported, and seeding
  refuses their tables unless `allow_untranslated=True`.
- `seed_database` and `insert_tables` take `connection=(dialect, conn)` to
  write inside a transaction the caller holds, without committing it.
- `from_ddl(..., dialect=)`: a generated column whose value depends on the
  database is evaluated only when the dialect is known; introspection passes it.
- `misata dbt-seed --truncate` empties populated source tables under
  `--target-schema`; `--force` only overwrites CSV files.
- `misata.experimental` lists `insert_tables`, `SchemaReport`, `read_project`
  and `ContractReport`.
- The pytest plugin (`misata_pytest`) honours `rows=` for schema markers
  (every table's row count) and takes `overrides=`, a mapping of table rows
  and column fields merged into the schema. A `SchemaConfig` passed to the
  marker is copied, never changed. New fixtures:
  - `misata_snapshot(tables)` compares `misata.fingerprint(tables)["__all__"]`
    with `__snapshots__/<module>/<test>.misata` beside the test;
    `pytest --misata-update` records or refreshes it, and a missing or
    different snapshot fails with both fingerprints and that command.
  - `misata_db` seeds the database named by `--misata-db-url` (or
    `MISATA_DB_URL`; SQLite, DuckDB or Postgres) once per session and runs
    each test in a transaction, with a SAVEPOINT on SQLite and Postgres,
    that is rolled back. A populated database is refused and never emptied;
    `--misata-db-append` keeps its rows. Under pytest-xdist each worker gets
    its own database file, or its own Postgres schema.
  - `misata_duckdb`, an in-process DuckDB with the tables loaded.
  `misata_sqlite` now copies one database built per marker from the shared
  tables instead of generating again for every test.
- `seed_database` and the new `misata.db.insert_tables` take `db_schema` (a
  Postgres or DuckDB schema, created with the tables) and `table_names` (the
  relation each table is written as). `insert_tables` writes tables already
  generated, under the same single transaction and consent rules, touching
  only the tables it is given. `misata dbt-seed --target-schema` writes
  through it.
- `seed_database`, `schema_from_db` and every CLI `--db-url` accept DuckDB
  (`duckdb:///path/to.duckdb`), with the same single transaction and the same
  consent rules: a populated table is refused unless `append=True`, and
  `truncate=True` is never implied.
- `misata seed -c schema.(yaml|sql) URL` seeds from a declared schema instead
  of the database's own; `--create` creates missing tables first, and
  `--json` prints the envelope with `table_rows`, `created_tables`,
  `integrity` and `untranslated`.
- `schema_from_db` reads every constraint through the CHECK translator
  `misata.from_ddl` uses (`misata.sqlcheck`): SQLite hands its stored
  `CREATE TABLE` text to the parser, Postgres reads `pg_constraint` with
  `pg_get_constraintdef`, `attidentity`, `attgenerated`, precision, length,
  defaults and comments, and DuckDB reads `duckdb_constraints()` and
  `duckdb_columns()`. Composite primary and foreign keys, UNIQUE and range,
  IN and column-to-column CHECKs come through on all three; views are not
  read as tables.
- A schema read from DDL or a database carries a `report`
  (`misata.sqlcheck.SchemaReport`) listing each constraint that could not be
  translated and why. `seed_database` refuses a table with one unless
  `allow_untranslated=True` (`--allow-untranslated` on `misata seed`); the
  database still checks every row, so a violation writes nothing.
- `from_ddl` marks `GENERATED ... AS IDENTITY` and generated-expression
  columns `computed: identity|generated`, reads `CREATE TYPE ... AS ENUM`
  and inline `ENUM(...)` columns as choices, draws a multi-column foreign key
  as one parent row, and keeps the DDL it read as `SchemaConfig.ddl` (the
  `ddl:` key of `misata.yaml`), which round-trips through `save_yaml_schema`.
- `seed_database(create=True)` on a schema read from DDL runs that DDL
  verbatim, so the database gets the author's keys, CHECKs, types, views and
  comments. A schema without DDL gets a CREATE TABLE with its primary key,
  composite keys, foreign keys typed like the key they reference, and CHECKs
  from declared choices and uniform ranges on columns no other declaration
  (an event, a curve, a lifecycle, a dirt declaration) rewrites.
- `seed_database_sqlalchemy` takes `append`, `review` and
  `allow_untranslated`, and `schema_from_sqlalchemy` reads composite keys,
  CHECK constraints, `Identity` and `Computed` columns through the same
  translator.
- `misata.dbt.contract` reads a dbt project's declared contract into a schema,
  from `target/manifest.json` when the project has one (with
  `target/catalog.json` for warehouse types and undocumented columns) and from
  the properties YAML otherwise. It reads `sources:`, `relationships` to
  models, seeds and sources, `accepted_values`, `unique`, `not_null`, the
  dbt_utils `accepted_range` (including `inclusive: false`),
  `expression_is_true`, `unique_combination_of_columns`, `not_empty_string`
  and `relationships_where`, in both the dbt 1.9+ `arguments:` form and the
  inline form, and model contracts (`data_type` and `constraints:`:
  `primary_key`, `unique`, `not_null`, single-column `foreign_key`, `check`).
  Expressions go through the CHECK translator `from_ddl` uses. Anything it
  cannot translate is listed in `ContractReport.untranslated` with the reason;
  a rule never turns a foreign key into a list of values. Seeds shipped by
  installed packages are left to dbt.
- `misata dbt-seed --from-project` generates the tables a project declares
  under `sources:` and writes each where its source reads it: as a seed named
  after the source's identifier, configured in `seeds/_misata_sources.yml`
  with the source's schema and alias, plus `macros/misata_source_schema.sql`
  so dbt loads it into exactly that schema (a project's own
  `generate_schema_name` is left in place and named in the output). With
  `--target-schema SCHEMA --db-url URL` it inserts them into a DuckDB or
  Postgres schema in one transaction instead, refusing tables that already
  have rows unless `--force` is passed. `--from-manifest PATH` reads a
  particular manifest. `tests/test_dbt_build.py` runs `dbt build` on a
  jaffle-shop-style project whose models read their raw tables through
  `source()`, green in each mode.
- `misata dbt-known-answer -c misata.yaml --declaration <table.column> --model
  <model> --column <col>` writes an answer-key seed and a singular test from a
  declared outcome curve (period totals), group share (each group's part of
  them) or rate curve (rates, held to one row). `--grain` sums whole periods
  into a coarser grain and refuses one the declaration only partly covers.
  `examples/dbt` and the dbt known-answer recipe now generate their answer
  keys with it, and `dbt build` stays green when a curve point changes and
  fails when the model's month boundary breaks.
- `misata dbt-unit-test` fixtures satisfy the project's own `accepted_values`,
  `unique`, `not_null`, `relationships` (to seeds and sources too) and
  dbt_utils tests: the inputs are translated by the same contract reader.
- The certificate checks every `after_column` gap
  (`<table>.<column>.after_column`, kind `after_column_gap`): a `date`
  follower lies `min_delta_days` to `max_delta_days` calendar days after its
  base's day, a `datetime` follower that many days of elapsed time after its
  base. A declared `latest` may shorten a gap to zero, so there only the
  order and the maximum are certified. A gap a later pass could change (a
  follower a dirt declaration or another pass rewrites, a base moved by a
  pass that does not carry its followers, a `max_date` clamp) is not
  certified and is listed under `skipped` with the reason (#20).
- A time grid on an `after_column` follower keeps the follower inside its
  gap: a value the next slot would carry past `max_delta_days` takes the
  latest slot inside the gap instead (981 of 3,000 gaps of up to a day ran
  over at seed 42 on a nine-to-five hourly grid), and the gap is certified. A gap shorter than the longest wait
  between two slots is refused as `time_grid_outside_gap` (exit 3).
- `text_type: emirates_id` generates UAE identity numbers,
  `784-YYYY-NNNNNNN-C`: the UAE's numeric country code, a birth year from 1945
  to 2006, a seven-digit serial and the Luhn check digit, so each fifteen-digit
  number passes a Luhn check. A text column named `emirates_id` gets it by
  default. `examples/bank_in_a_box.py` declares it and checks the check digit
  as well as the format (#17).
- `misata.generate()` returns a `SentenceResult`: still a `dict` of table name
  to DataFrame, with `SentenceResult.report` holding how the sentence was
  read. `print(result)` shows the report. Every count, rate and attribute
  claim in it is measured from the generated rows (`actual`); a claim the rows
  contradict is `not_honored`, with the measurement as its reason. The new
  types are imported from `misata.interpretation` and `misata.exceptions`,
  not from the top-level `misata`. `misata.interpretation.measure()` measures
  any report against a set of tables.
- The report (`misata.interpretation.Interpretation`) has three parts. Its
  `claims` are each phrase the sentence made, with its character span, a
  `kind` (`count`, `rate`, `target`, `attribute`, `qualitative`, `period`,
  `relationship`, `window`, `unrecognized`) and a status: `honored` (measured against the rows),
  `interpreted` (a qualitative phrase, with the direction checked) or
  `not_honored` (with the reason). Any figure in the sentence that no
  extractor consumed is an `unrecognized` claim that was not honoured. Its
  `defaults` list what the template chose because the sentence did not say:
  each table's row count unless a stated count was honoured, each categorical,
  boolean and numeric distribution (as `monthly 35% / annual 65%`,
  `true 15%`, `lognormal mu=4.6 sigma=0.9, min 0`), each date window
  (`2022-01-01 to 2024-12-31`), a numeric column's domain prior, and a column
  rewritten by its derivation (`derived: quantity * products.price`).
  Identifier, key and structural text columns are not listed. `summary()`
  renders the report with the words underlined, and `to_dict()` is its JSON
  form. `StoryParser.interpretation()` returns the same report as parsed.
- Curve phrases are reported with what they declare: stated month values and
  multipliers as `target` claims measured against each month's total, and
  qualitative words ("Q4 spike") as `qualitative` claims with their factor,
  refused when a later phrase replaced that factor. A trend phrase ("summer
  slump", "churn spikes", "high churn") is reported as not honoured when no
  outcome curve was built, and when no reading covers it ("winter slump",
  "autumn dip"), with the reason. A named event and the trend word completing
  it are one claim ("Black Friday GMV spike"), a multiplier's claim covers the
  period it names ("doubled by December"), and a word that names a thing
  ("surge pricing", "peak hours") is not a trend; "peak season" is.
- A choice label of a categorical column anywhere in a sentence is an
  `attribute` claim. Labels outside the words directly before a table's noun
  are reported as unbound, and a label naming several columns as ambiguous.
- `misata.generate(..., strict=True)` raises `MisataInterpretationError` when
  the sentence is not honoured exactly: before generating when the parse
  already shows an unhonoured claim, after generating when the rows contradict
  one. The error carries the report as `interpretation`, and `str(error)`
  points at each unhonoured phrase and gives its reason. `strict` defaults to
  `False`, and becomes `True` at 1.0 ([STABILITY.md](STABILITY.md)).
- Each `Claim` carries `params`, an immutable mapping of the declaration it
  produced in structured form (`exact_rate`; `rate_points` and `true_value`;
  `labels`; curve `months` with `value` or `factor`; `end_month`,
  `start_month` and `ratio`). `measure()` reads it, so a label containing a
  comma is measured correctly, and `to_dict()` includes it as JSON. A claim
  with no position in the sentence is shown without carets by `located()`.
- `MisataInterpretationWarning`, emitted once per claim that was not honoured,
  naming its words and the reason, and suggesting a misata.yaml schema for it.
- `misata generate --story` prints the interpretation before the write
  summary and carries it as `data.interpretation` in the `--json` envelope,
  measured against the rows it wrote. `--strict` refuses instead, exiting 3
  (`infeasible`) with one `interpretation` conflict per claim and writing
  nothing, and exits 2 (`usage`) when the source is not a sentence read by the
  rule parser (`--config`, `--sqlalchemy`, `--db-url` without `--story`,
  `--use-llm`). Strict mode holds the rows in memory until they are measured,
  with `--db-url` too: the rows are measured before any is inserted, and a
  refusal rolls back the seed. The refusal's message counts phrases of the
  sentence ("1 phrase in the sentence was not honoured"), not declarations.
- `seed_database(..., review=...)` receives the generated batches before any
  is inserted; an exception it raises rolls the seed back.
- `InfeasibleSchema(conflicts, headline=...)` replaces the message's opening
  line.
- The MCP `preview_story` tool returns the sentence's `interpretation` as
  parsed, and `generate_dataset` returns it measured against the generated
  rows.
- Domain rules: named, versioned properties of a domain, shipped in six rule
  packs under `misata/rules/packs` (23 rules). `accounting`: journal entries
  balance, the trial balance nets to zero, each period opens at the prior
  closing, statement totals equal their period's postings, and a first
  statement opens at the account's opening balance. `banking`: direction and
  sign agree with category and account side, no overdraft fee on a one-time
  card or ATM transaction without opt-in (Regulation E, 12 CFR 1005.17),
  every overdraft fee follows a debit that took the replayed balance below
  the floor, end-of-day balances and statements include fees, no activity
  after an account closed, and the balance equals the opening balance plus
  everything posted. `event_labels`: a window label agrees with the event
  times. `healthcare`: a claim for an inpatient stay is submitted at or after
  discharge, a payer decision is dated no earlier than submission, and a
  patient still admitted has no discharge date. `insurance`: paid at most
  claimed, resolved no earlier than filed, filed within the policy's
  coverage. `physical`: non-negative quantities, kelvin above zero, a
  running machine draws current and turns, and no negative zero. Each rule
  has an id `<pack>.<name>` that is never reused, a `version` bumped when its
  meaning changes, roles a binding fills, params, the SQL counting its
  violations, the declarations that enforce it, and a positive and a
  negative fixture. Bound names are quoted and params written as literals,
  so a binding cannot change what a query does; every bound table is read
  as `main."<table>"`, so a table named like a common table expression of
  the rule (`flows`, `posted`, `unchecked`, ...) is checked rather than
  shadowed by it; a column a role types is read through `TRY_CAST`, and a
  stored value that does not convert counts as a violation. The rule-pack
  JSON Schema ships as `schema/rule-pack.schema.json`, and every rule is
  documented under `docs/rules/`, generated from the packs by
  `tools/rule_docs.py`.
- `rules` in a schema (`__rules__` in a dict schema) binds rules to tables
  and columns, with optional `params` and a pinned `version`; a join role
  left out is completed from the one relationship between its tables.
  Before generation each binding compiles into the declarations that make
  its rule hold, or the schema is refused with the rule named:
  `rule_unknown`, `rule_version_mismatch`, `rule_role_unbound`,
  `rule_param_invalid`, `rule_unenforceable`,
  `rule_enforcement_conflict` and `rule_source_implied` (a binding marked
  `implied` placed in `rules` past validation). Declarations imply rules
  without a binding: a stock flow implies
  `accounting.opening_equals_prior_closing` when its period labels sort in
  declared order, a sensor floor of zero or above
  implies `physical.non_negative`, and a window label whose events are
  selected by one column implies `event_labels.window_label_agrees`.
  Implied rules certify and never refuse. `misata explain` lists each bound
  rule with the declarations it added or found already declared, and each
  implied rule it omitted with the reason. A schema without `rules` keeps
  its spec digest.
- Enforce entries compile against what the schema already declares. A
  stock flow entry naming no ledger is held by the one sourced ledger
  posting the tables it names, and refused when there is none or more than
  one; a relationship entry's `parent_required` refuses a binding whose
  parent column a declaration can leave empty unless `filters` exclude those
  parents (`healthcare.claim_after_discharge`); and a `parent_end` entry is
  held by a lifecycle that stamps an earlier end on every route
  (`banking.no_activity_after_close` on an account that went quiet before it
  closed). Rule SQL can name `{unconverted:<table role>}`, so a rule over
  sums counts an unconvertible amount once and leaves its group unchecked.
- `misata attest` certifies every bound and implied rule by name, and
  `misata.attest(..., rules=[...])` certifies bindings beside the schema.
  Each exercised rule adds a `domain_rule` invariant, and the predicate's
  optional `rules` list records each rule's id
  (`rule.<rule id>@<version>[<table>]`), title, statement, citation,
  source (`declared`, `template` or `implied`), status (`passed`, `failed`
  or `not_exercised`) and a companion query counting the rows it applied to
  (`domain_rule_exercised`, with the new `gt` comparator). A rule that
  applies to no row is listed and left out of the verdict;
  `--require-exercised` (`require_exercised=True`) fails it, records
  `requireExercised` and adds a failing `domain_rule_required` invariant,
  so a reader that ignores the `rules` section fails the certificate too.
  `verify.py` re-runs each exercised rule's companion query, reports an
  unexercised required rule as `FAIL` and counts rule failures in its
  closing verdict. The MCP `attest_dataset` tool reports `rules` and
  `rules_not_exercised` and takes `require_exercised`. All of it is
  additive within certificate predicate v1: a certificate that binds no rule
  and is not asked to require exercised rules has none of these keys.
- `misata check <folder> --rules <bindings>` and `misata.check(folder,
  rules)` run bound rules over CSV, JSON Lines or Parquet files, or a
  `data.duckdb` file, whoever wrote them, and print each rule's violations
  out of the rows it applies to, with example rows; `--attest` writes the
  certificate `misata attest` writes. The bindings come from a bindings file
  that names every join as explicit `keys`, or a `misata.yaml`. The MCP tool
  is `check_rules`.
- `misata check` refuses a binding that names a table or column the folder
  lacks (exit 2), naming the binding, the missing name and what the folder
  holds, and does not pass when no rule applies to any row.
- `misata check` gives each rule its certificate id (`id`, with `#<n>` on a
  repeated binding) exactly as the certificate records it, and with
  `--attest` reads every outcome from the certificate, evaluating each rule
  once. The MCP `check_rules` tool lists unexercised rules as
  `rules_not_exercised`, by that id, as `attest_dataset` does.
- `misata rules validate [PACK ...]` proves each pack on its fixtures and
  dry-runs its SQL on empty typed tables; `misata rules suggest <schema or
  folder>` proposes bindings from column names and types as YAML. A
  suggestion certifies nothing until it is bound.
- `misata rules list [--pack PACK] [--json]` and the read-only MCP tool
  `list_rules` list every shipped rule's id, version, title, roles (kind,
  and a column's type and table role or a join's tables) and params with
  their defaults. With `check_rules` and `list_rules` the MCP server has
  seventeen tools.
- `misata rules suggest` pins each suggested binding to the rule's current
  `version`; `misata.check` takes bindings in memory as a document with a
  `rules` list too; a rule's `window` param refuses a negative number.
- A degradation's run-to-failure structure is certified: each unit's
  cycles run 1 to n (`cycle_sequence`), the failure label and failure mode
  mark the last cycle only (`failure_label`, `failure_mode`), remaining life
  is 0 at failure and falls by one per cycle (`rul_terminal`,
  `rul_monotonic`), and a monotonic response never reverses
  (`sensor_monotonic`). A claim on a column another declaration rewrites
  after generation is left out and named with its reason in the
  certificate's new optional `skipped` list, `Attestation.skipped` and
  `misata explain`.
- A degradation's sensor response takes `floor` and `ceiling`, applied after
  the noise and before rounding. A reading the noise carried past a bound is
  reflected back inside it, so readings near the bound keep the density of
  their neighbours; a monotonic response is clipped instead, keeping its
  order. A bound that excludes the response's `baseline` or `at_failure` is
  refused (`sensor_bound_excludes_baseline`). Certified as `sensor_floor` and
  `sensor_ceiling`. Binding `physical.non_negative` or
  `physical.kelvin_positive` to a response sets its floor when none is
  declared. A degradation schema without bounds keeps its spec digest.
- `window_labels`: a label that is 1 exactly when an event of the row's
  entity falls in `[t, t + window]`, the event row included, with `window` a
  number or a duration (`30m`, `24h`, `7d`). Written after every other pass
  from the final times. Refused: unknown columns, windows in the wrong units
  or not positive, entity keys of different types, a label column another
  declaration writes, and declarations that read the label during
  generation (`window_label_*`, `window_unit_mismatch`,
  `window_not_positive`, `window_entity_type_mismatch`). Certified as
  `window_label`, audited as `window_label_mismatch`.
- A relationship's `min_children_when` narrows `min_children` to the parents
  whose columns hold the given values (a list means any of them), so every
  inpatient encounter has a claim while other encounters may have none.
  Values are read as the column's declared type in generation, feasibility
  and the certificate alike. Refused as `min_children_when_invalid` (with
  `min_children` 0, a self-referencing or unique key, a column the parent
  lacks or a later pass rewrites, a value the column cannot hold), and as
  `min_children_exceeds_capacity` when the child table cannot cover the
  matching parents. The `min_children` invariant counts only matching
  parents.
- A relationship's `first_child` names the values each parent's first child
  holds (`{kind: opening_deposit}`): with `parent_time` and `child_time` on
  the child, that child is placed at the parent's own time and the columns
  drawn after the key read its values. Refused as `first_child_invalid` (a
  time that is not a declared column, a date child time under a datetime
  parent time, a unique or self-referencing key, a set column that is
  missing, a formula, unique, rewritten later or unable to hold the value,
  and a parent or child table whose whole rows a later declaration rewrites:
  `duplicates` without a `subset`, or `retention`); `misata lint` and
  `misata explain` warn when the column's own draw also gives the value
  weight. A roll-up inferred from column names onto a pinned column is
  dropped with a `ConformanceWarning`. Certified as `first_child`.
- A `stock_flows` ledger can be posted from source tables: `sources` (table,
  entity `key`, `time_column`, `amount_column`, `direction` `in`, `out` or
  `signed`, optional `where`) with `period_unit` `day` or `month` of each
  posting's UTC time. The ledger has one row per entity and period (`rows`:
  `span` from first posting to last, or `active`), its first opening from
  the `entity` table's `opening_column`, and writes the final balance to
  `entity.balance_column`; `allow_negative` admits overdrawn balances and
  `decimals` sets the posting unit. An optional `fee` posts where an eligible
  debit (`where`, `entity_where`) takes the running balance below `floor` or
  `floor_column`, replayed per entity in time order with same-timestamp
  debits in `order` (`low_to_high` or `high_to_low`), `charge: each` to
  charge every debit below the floor, and `max_per_day` to cap fees per UTC
  day; the fee table is a source, so balances include same-day fees. A
  posting time a relationship contains in its parent's span is contained
  just before the ledger posts (`posted_containment`). Refused before
  generation: `stock_flow_source_unknown`, `stock_flow_extra_columns`,
  `stock_flow_balance_overwrites`, `stock_flow_posted_parent`,
  `stock_flow_fee_trigger_not_unique`, `stock_flow_posted_column_range`,
  `stock_flow_fee_amount_out_of_range` and `stock_flow_source_rewritten`: a
  later pass that rewrites a column the ledger reads or writes (`missingness`,
  `outliers` or `typos` on the entity balance among them), or that rewrites
  whole rows (`duplicates` without a `subset`, `retention`) of a source, the
  entity, the ledger, the fee table or a parent whose span contains a posted
  moment. A roll-up inferred from column names onto a column the ledger
  reads or writes is dropped with a `ConformanceWarning`; `coherence_audit`
  and the sentence report leave those columns to the ledger. Certified as
  `stock_flow_sources`, `stock_flow_entity_opening`,
  `stock_flow_entity_balance` and `stock_flow_fee`, besides the row
  arithmetic and the chain; `misata explain` reports the ledger and fee
  tables as posted, with no fixed row count.
- `Lifecycle.end`, the latest instant a state is entered, and
  `Lifecycle.overrun`: `compress` (the default) fits a route that would run
  past `end` before it, keeping its order; `stop` leaves the entity in the
  last state it entered by `end`, its later timestamps empty, and is
  certified as `lifecycle_end` in place of the weights' mix.
  `LifecycleState.duration` declares how long an entity stays in a state, as
  a numeric column's parameters (with `profiles` on the row's columns) plus a
  `unit`. Refused when the schema loads: `stop` without an `end`, a duration
  on a state no transition leaves, and durations with an `end` under
  `compress`.
- A `datetime` column declared `relative_to` a parent's time, or
  `after_column`, follows it by the declared gap in days with a time of day
  of its own. Both take `delta_shape: skewed` (most gaps short) and
  `latest`: a time the gap would carry past it lands at a
  uniform point before it, so the data stops at its end without a pile of
  rows there. A row whose base is within `min_delta_days` of `latest` lands
  between its base and `latest`, short of the minimum gap, and a row whose
  base time is already past `latest` keeps its time after it; a
  `ConformanceWarning` counts the rows of each. A `date` compares its base's
  day with `latest`'s. `latest` also bounds a time a later pass moves with its
  `after_column` base. It is refused unless it is a date or timestamp on a
  column declaring `relative_to` or `after_column`.
- `examples/accounting_statements.yaml`: deposit accounts that open with an
  opening deposit, postings only while open, a two-line general-ledger entry
  per posting and monthly statements posted from the postings, certified by
  five accounting rules.
- The sentence report describes a column drawn by `profiles`, a column
  copied from its parent, a lifecycle's state column and timestamps, a
  posted ledger, its fee table and entity balance, a contained time, a
  `when_then` on the rows it selects, a formula's `null_if`, and a time's
  hour and weekday weights. A choice with weight zero is not listed.
- `misata.composition` records the columns joint distributions, graph
  motifs, cascades, processes, stock flows, relationship conditions and
  window labels read and write, so `explain`'s writers and overlaps list
  them. `misata.conditions` holds the condition helpers relationships,
  postings and the certificate share (`coerce_condition`, `coerce_column`,
  `rows_matching`).
- `misata.errors` holds every exception and warning Misata raises, including
  `MisataDeprecationWarning` for names that moved. Each class keeps its old
  import path (`misata.exceptions`, `misata.validation`, `misata.feasibility`,
  `misata.attestation`, `misata.publish`) as the same object.
- `misata.experimental` is the experimental tier: documented entry points
  whose signatures may change in a MINOR release, with a changelog entry.
  [API tiers](docs/reference/api-tiers.md) lists every name of the three
  tiers.
- `misata.load_schema(source, *, seed=None, rows=None)` reads a schema file,
  a mapping or a `SchemaConfig` into a `SchemaConfig`, the same way the CLI
  does.
- `Relationship.max_children` bounds how many children each parent holds,
  and with `min_children` bounds them to a range ("each customer has 3 to 5
  orders"). Rows past the bound move to parents below it, drawn with the
  relationship's popularity weights, across every batch of a streamed child
  table. Under temporal eligibility the rows are settled in time order, so
  the bound and the minimum hold whenever the rows' moments allow any
  assignment; a row whose moment precedes every parent with room (or every
  parent still owed a child) goes to the earliest such parent and its time
  moves into that parent's span. A child table larger than
  `max_children` × parents is refused as `max_children_exceeds_capacity`, a
  bound below `min_children` fails validation, a bound combined with
  `filters`, `partition_by`, `min_children_when`, a self-reference or
  temporal eligibility read on another table (`child_time_table`) is
  refused as `max_children_scope`, and one whose parents can start after
  the child time's window ends is refused as `max_children_out_of_reach`.
  `misata attest` re-checks it as the `max_children` invariant. A schema
  that does not declare it generates the same rows and digests to the same
  spec hash.
- Sentences state children per parent: "each customer has 3-5 orders",
  "every player has 5 achievements", "300 companies, each with 2 to 6
  contacts", "an average of 4 orders per customer" and "roughly 2 accounts
  per customer". Each is a `relationship` claim. A range or an exact figure
  declares `min_children` and `max_children` on the relationship and is
  measured on every parent's children; a mean sizes the child table and is
  measured as child rows over parent rows, interpreted when hedged or when
  no whole number of rows gives it exactly. A statement is refused with its
  reason when no direct relationship joins the two tables ("every doctor
  sees about 20 patients", where doctors reach patients only through
  appointments) and when a child total the sentence states contradicts it.
- Sentences state a time window: "in 2022", "during Q3 2024", "in March
  2024", "from Jan 2023 to June 2024", "between March and September 2023",
  "since 2023", "over the last 18 months", "in the past two years", "last
  year" and "this year". The window bounds every event date of every table
  (birth, expiry, maturity and due dates and a term's end keep their
  ranges) and is a `window` claim, measured on the rows. A relative window
  ends on the reference date, 2024-12-31, and is interpreted, saying so;
  `misata.generate(..., today=...)` and `misata.parse(..., today=...)` set
  the reference date as a `date` or an ISO string, and the window is then
  honoured. Two windows in one sentence are both refused, as is a window
  that would leave a curve's or a dated rate's months outside it. A month
  or quarter a curve or a rate reads ("$120k in December 2024", "20% churn
  in Q3 2023") is not a window. The claim's declaration names the dates it
  holds (`payroll.period_start in 2022-01-01..2022-12-31`), and a window that
  holds none is not honoured. A date that follows a date which is not an
  event (an HR `hire_date`, an age at hire after `date_of_birth`) is held
  only by a window on its own event: `bound_dates(..., event="hired")`
  draws it in the window and derives the birth date back from it by the
  same ages, while "payroll in 2022" leaves staff hired before 2022 as they
  are. A window whose event's own date it leaves to its base is
  interpreted, naming that date. `Window.event` is the verb that dates the
  window's rows ("hired", "signed up").
- Sentences state a rate as its own clause: "Churn is 8%.", "Our churn rate
  is 6%.", "Fraud was 1.5%." and "Churn stands at 5%." read like "8% churn":
  a flat rate on a boolean column is exact on the rows. "Growth is 20%" is not
  a rate and is reported as not honoured.
- A count before a hyphenated label sizes its table: "3000 follow-up
  appointments" sets `appointments` to 3000 rows and binds the label.
- A float column declared `date_diff_to` takes an optional `as_of` ISO date
  to measure to; without it, it measures to the generation date, as before.
- `spec_version` declares which version of the misata.yaml format a document
  is written in. It is optional and defaults to `1`; a dict schema takes it as
  `spec_version` or `__spec_version__`. A version this release does not
  support is refused with `SchemaValidationError`, naming the supported
  versions. Version 1 adds nothing to the spec digest, and
  `save_yaml_schema` writes the key only for another version.
- `name` is optional in the JSON Schema, as it always was for the loader: a
  file without it takes its file name without the extension. Editors no longer
  flag the README's and the guides' examples that leave it out.
- `spec/` holds the canonical JSON Schemas (`misata.schema.json`,
  `rule-pack.schema.json`, `cli-envelope.schema.json`) and `spec/README.md`, a
  standalone specification of the format: structure, every declaration's
  guarantee, seeds, versioning and conformance. `schema/` is generated from
  it by `tools/sync_spec.py`, so the published URL and its `$id` are
  unchanged, and version 1 is also published at `spec/v1/misata.schema.json`.
  Wheels carry the schemas as package data; `misata._schemas.load(name)`
  reads them.
- `tools/validate_specs.py` validates every misata.yaml file in the
  repository and every documentation YAML block with `tables` against the
  JSON Schema, printing the file, block and JSON pointer of each problem.
  The test suite runs it with `--check`.
- A table block in misata.yaml honours every key the JSON Schema publishes
  for it: `correlations`, `inline_data` (the table's rows as written) and
  `is_reference`, and any declaration whose entries name a table, which then
  takes the enclosing table by default; `correlations` may be a full
  matrix. A dict schema reads its tables the same way, in either shape,
  including their `description`, `constraints` and `scd2`, and reads
  relationship mappings in the misata.yaml spellings
  (`parent: customers.customer_id`). A flat dict schema reads top-level
  `noise`, `realism` and `vocabularies` as document keys rather than tables,
  an envelope may hold tables written in the flat form, `lam` is read as
  `lambda`, and `generate_from_schema` takes a `SchemaConfig` dump.
- Keys starting with `x-` are extensions: every level of a misata.yaml or
  dict schema, and the JSON Schema, accepts them and ignores them, so a file
  can carry its author's own metadata.
- `misata.generator(name, fn, reads=[...])` declares the ancestor columns a
  custom generator reads, as `(table, column)` pairs or `"table.column"`
  strings. Every ancestor of a table with a custom generator kept all of its
  columns in memory, since the generator might read any of them; with
  `reads` declared by every generator below it, an ancestor keeps only the
  declared columns and what generation needs anyway. The rows are the same.
  `misata.plugins.generator_reads(name)` returns what a generator declared
  (#26).
- Formulas take `isnull(x)` and `notnull(x)`, true where a value is, or is
  not, missing, and `minutes(x)`, `hours(x)` and `days(x)`, which turn a
  number into a duration to add to a time: `placed_at +
  minutes(delivery_minutes)` is the moment a delivery arrived, missing where
  the minutes are.
- A self-reference whose `parent_time` and `child_time` name the same column
  (a reply and the comment it answers, both `commented_at`) orders the
  hierarchy by that moment: a row's parent is an earlier row of its partition
  by that column, and the earliest row of each partition starts a tree.
  Without the declaration a row's parent is an earlier row in the table's own
  order, as before.

### Changed

- Several rules on one column combine by intersection everywhere rules are
  read (`from_ddl`, introspection, the dbt contract reader): the larger
  minimum, the smaller maximum, the stricter of two equal bounds, the
  intersection of choice lists. Rules no value satisfies are reported, not
  applied. An integer column takes the first whole number inside a
  fractional bound; a float steps one unit of its last decimal inside a
  strict bound, or to the next representable number.
- A CHECK's names resolve to the table's columns, an unquoted name ignoring
  case; a rule or comparison naming anything else (`CURRENT_DATE`) is
  reported. A rule on a foreign-key column is reported rather than dropped.
- An ordering between two numeric columns narrows their bounds so each
  stays inside its own range; bounds that leave no ordered pair are reported.
- `create=True` refuses DDL that holds DROP, TRUNCATE, DELETE, UPDATE,
  INSERT, CREATE OR REPLACE TABLE or an ALTER that drops or renames, naming
  each statement, before anything runs; existence is checked in the schema a
  CREATE names, and the tables are seeded there.
- A constraint a schema says it cannot honour is refused before any table
  is created.
- `misata_db` keeps nothing: on Postgres the seed runs in one transaction
  rolled back at the end of the session; a SQLite or DuckDB file is copied
  and the copy seeded and deleted. Under xdist each Postgres worker uses a
  schema unique to the worker and the run. `misata_snapshot` puts a test's
  class in its path, and a cleaned test id carries a hash of the original.
- Generated expressions follow SQL: `%` takes the dividend's sign, `ROUND`
  rounds half away from zero (half to even on a Postgres float), a cast to
  an integer truncates on SQLite and rounds elsewhere, a cast to
  `numeric(p, s)` rounds to `s` places except on SQLite. Where the result
  depends on the database and the dialect is unknown, the column is reported.
- Timestamps are written with their microseconds in one vectorised pass; a
  database and the frames it was seeded from agree to the microsecond.
- A CREATE TABLE Misata builds for a schema without DDL puts no range CHECK
  on a key column: a key's range is how generation numbers the rows, and the
  application inserts keys past it.
- Tables Misata creates in DuckDB carry no foreign keys: DuckDB cannot empty
  a referenced table in the transaction that empties its children, so they
  could never be reseeded with `truncate`. `truncate` on DuckDB tables that
  reference each other is refused, naming the keys, before anything is
  deleted. `truncate` skips tables that do not exist yet.
- `misata dbt-seed --target-schema --force` empties the populated tables
  (a truncate) and refills them in one transaction; without `--force` they
  are refused. New tables get the keys and types the contract declares.
- A computed column (an identity key, a generated expression) is never
  inserted: the database computes it. A child referencing an identity key
  gets the key the database assigned to its parent row.
- Name heuristics in `schema_from_db` only fill what the database leaves open:
  a declared choice list, pattern or bound wins, a heuristic range is cut to
  the declared bounds, and a pool wider than the column's length is not used.
- `from_ddl` bounds a `NUMERIC(p, s)` column to what it stores; a column with
  no bound of its own and a storable range under 1,000 is drawn uniformly from
  zero to that magnitude.
- An untranslated CHECK in `from_ddl` warns with a pointer to the schema's
  `report`; a CHECK that is only partly understood keeps what was read and
  reports the rest.
- `misata dbt-seed --from-project` never generates models. A project that
  declares only models is refused with the reason, and
  `build_schema_from_dbt(target="models")` is refused. It reads
  `target/manifest.json` when the project has one, and warns when the
  manifest is older than a properties file.
- `misata.dbt` is a package. `misata.dbt_import` keeps its names as
  re-exports of `misata.dbt.contract`, and `misata.dbt_unit` takes its
  manifest readers and type mapping from it.
- The sentence templates and the composer declare every `*_at` column as
  the `datetime` they generate; 49 were declared `date` and retyped by the
  parser. Rows and interpretation reports are unchanged at every template's
  seeds; the parsed schema no longer carries the default date window on an
  `after_column` timestamp, which never bounded it (#27).
- **The `demo` and `eval` presets end dates on the reference day.** They
  shifted every declared date range so the latest ended on the day of the
  run, so a seed gave different rows each day. The latest range now ends on
  2024-12-31, the day the sentence parser already measures relative windows
  to; `misata.experimental.apply_preset(schema, "demo", today=...)` ends
  them on another day, the clock's included when asked for (#19).
- **A parent total is inferred from its line items only when it is one.**
  The inference that writes an order's `subtotal`, `total`, `*_total` or
  `*_amount` as the sum of its line items no longer fires on a bill
  component or a payment: a name carrying `tip`, `tax`, `fee`, `discount`,
  `shipping`, `delivery`, `refund`, `deposit`, `balance`, `credit`, `unit`
  and similar words keeps its declared distribution. Nor does it fire on a
  column with its own `formula` or `rollup`, or sum a per-unit price on a
  line that carries a quantity. Declare a `rollup` for any total the names
  do not cover (#19).
- **The food-delivery template prices its bills from their lines.** Each
  order line has `line_total = round(quantity * unit_price, 2)`, an order's
  `subtotal` is the declared roll-up of its lines, every order has at least
  one line (`min_children: 1`), and the tip is a share of the subtotal:
  `tip_rate` (beta over 0-25%, most tips near 12%) and
  `tip_amount = round(subtotal * tip_rate, 2)`. The tip equalled the
  subtotal on every order, and the subtotal summed unit prices without their
  quantities; orders without lines had a subtotal of 0 below its declared
  minimum of 5. Lines cluster on orders as the ecommerce template's do
  (`popularity_sigma: 0.4`), and a stated line-item count sizes the table
  (#19).
- **A sentence that resizes a table grows the children it owes rows.** When
  "N <things>" or "an average of N <children> per <parent>" grows a table
  whose relationship to a child declares `min_children`, and the child would
  be too small to give every row its children, the child grows with it at
  its rows per parent, unless the sentence states the child's count. Such
  sentences were refused as infeasible ("A food delivery app with 200
  restaurants and an average of 30 orders per restaurant"). The
  interpretation's defaults give each grown child's row count as the reason
  it grew ("15000 rows, grown with orders to 6000 rows: at least 1 per
  order, kept at 2.5 per order") in place of a bare `rows = N`.
- **A `relative_to` gap includes `max_delta_days`**, as `after_column`'s
  always has: one rule for both, from `min_delta_days` to `max_delta_days`
  with both bounds included, stated in `spec/README.md`, the language
  reference and the JSON Schema. `min_delta_days == max_delta_days` gives
  exactly that gap; it was an empty range that fell back to the column's own
  window, placing children before their parent with only a warning. A
  minimum above the maximum is refused (`delta_days_inverted`), and so are a
  `relative_to` that names no column of a parent reached through a
  relationship (`relative_to_unreachable`) and an `after_column` the table
  does not declare (`after_column_unknown`); generation no longer falls back
  to the column's range for any of them. A time declared before the key or
  base it follows is drawn after it. The healthcare template and
  `examples/healthcare_hospital.py` declare their claim window as 1 to 30
  days, which is the window they generated before (#15).
- **`noise_config.duplicate_rate` makes near-duplicate records under fresh
  keys**, on the `duplicates` declaration's terms: copies overwrite other
  rows, so the declared row count holds, and the primary key, unique
  columns, `unique_combination` columns, `protected_columns` and every key a
  child references keep their generated values. Appended whole-row copies
  repeated primary keys (1,050 rows with 50 duplicate keys for 1,000
  declared) and failed the certificate's unique invariants; the `ml` preset
  emitted duplicate keys the same way. With `exact_duplicates: false` a
  copy's float columns move by about one percent, inside the column's
  declared range and decimals, except a float a row rule ties to another
  column (a formula column, a formula's inputs, a constraint's columns),
  which is copied exactly so the rule holds on the copy. The number of
  copies is the rate of the table's rows, rounded half up once and spread
  over the 10,000-row chunks, where each chunk rounded its own share (a rate
  of 0.005% made one copy per chunk); a rate asking for more copies than
  half the rows unique on the copied columns makes that many and warns
  (`ConformanceWarning`) instead of cutting the count silently (#18).
- **Breaking: a `when_then` on a formula column is refused.** A `when_then`
  that sets, nulls or fills a column with a `formula` was overwritten without
  a word, because formulas run again after constraints. It is now the
  conflict `when_then_on_formula`, shown by `explain` and raised as
  `InfeasibleSchema` (exit 3) at generation, with the remedy of writing the
  condition into the formula with `where(...)` or declaring `null_if` on it.
  A `when_then` on a formula's input and an `inequality` on a formula column
  stay legal. The inequality checks the formula's values and never rewrites
  them: a repair used to overwrite the formula (every
  `amount_allowed = amount_billed * 1.2` under `amount_allowed <=
  amount_billed` came out equal to `amount_billed`), and now a formula that
  breaks the inequality on any row is refused at generation as
  `inequality_on_formula` (exit 3). The composition report ranks formulas
  after constraints, which is when their last run writes (#14).
- **Breaking: an unknown key is refused.** `misata.yaml`, `load_schema`,
  `from_dict_schema` and `generate_from_schema` given a dict raise
  `SchemaValidationError` for a key the format does not define, at every
  depth the published JSON Schema describes: the document, a table, a
  column and its structured parameters (`rollup`, `null_if`, `missing_if`,
  `time_series`, `exact_incidence`), a relationship, a declaration entry and
  the mappings inside it (lifecycle states, waterfall points, stock flow
  `entity`, `sources` and `fee`, curve points), a constraint, `noise`,
  `realism`, `scd2` and correlations. A `SchemaConfig` dump
  (`schema.solved.json`) is checked against its models the same way. A
  misspelt key such as `nullabel: true` or `uniqe: true` was dropped without
  a word; now the error names the file, where the key is
  (`tables.orders.columns.amount`), the key and the closest key that exists
  ("did you mean 'nullable'?"), and lists every unknown key at once. Put your
  own metadata under keys starting with `x-`, which every closed mapping
  accepts and ignores; a table or column whose name starts with `x-` is
  still a table or column. A table-level `noise` is refused with a pointer to
  the top-level `noise:`, and the CLI, `misata dbt-*` included, reports each
  refusal as a usage error (exit 2). Generated output for valid files is
  unchanged.
- The JSON Schema's field descriptions say what each field does, in one or
  two sentences. The published schema lists every column parameter and
  `text_type` the generator reads, every column type spelling the loaders
  accept (a column without `type` is text), every field of `degradations`
  and its failure modes, the correlation matrix form, and every distribution
  name. Like the loaders it refuses any other key in a closed object, and
  every closed object in `misata.schema.json`, `rule-pack.schema.json` and
  `cli-envelope.schema.json` accepts `x-` keys; rule packs accept them too.
- `save_yaml_schema` leaves out parameters the engine chose itself (a text
  type guessed from the column name, bounds inferred from its meaning) with
  their markers, writes no internal parameter, and refuses, before writing
  anything, a column parameter misata.yaml does not define, naming
  `table.column` and the parameter, so every file it writes loads back.
  `schema.solved.json` omits `spec_version` at version 1.
- `misata.generate` reports every word no reader understood as not honoured;
  `strict=True` refuses on it. Each run of such words is an `unrecognized`
  claim with its span ("purple elephants" in "A SaaS company with 500 users
  and purple elephants"). Function words, words that only frame the request,
  the phrase naming the business a sentence opens with, and words naming a
  table, a column, a label, a measure or a period are accounted for. A domain
  or locale keyword counts only for the template and locale the detectors
  chose, a rate noun only when a column can carry it, a cadence ("weekly",
  "annual") only when a column's choices carry it, and a region no locale
  covers ("Australian", "global") is reported wherever it stands. The domain
  pages' regional examples now name a locale Misata detects, and their
  comments say only what that locale changes.
- `MisataInterpretationWarning` subclasses `MisataWarning`, as
  `ConformanceWarning` does, and is its sibling: a filter on
  `ConformanceWarning` does not catch it.
- Unrecognised sentence claims warn with `MisataInterpretationWarning` instead
  of `ConformanceWarning`, one warning per claim naming its words and the
  reason. This covers figures no extractor used, counts and entities with no
  table, and declaration types a sentence cannot express. A structured spec's
  untranslated rules, and a stated row count that was not met, each warn the
  same way instead of the single `ConformanceWarning` summary from
  `SpecReport.emit()`; `emit()` still warns as before for other callers, and
  `emit(warn_untranslated=False)` only logs.
- A degradation schema with no other declaration attests its run-to-failure
  structure instead of being refused as declaring nothing to check.
- Certificates of a schema with a `stock_flows` ledger whose period labels
  sort in declared order carry the implied
  `accounting.opening_equals_prior_closing` rule by name, beside the
  ledger's own invariants. Rows are unchanged.
- The fintech, healthcare and insurance sentence templates bind the
  `banking`, `healthcare` and `insurance` packs (source `template`), so their
  certificates name those rules; see Output changes for the rows.
- A relationship's `filters` and `min_children_when` compare values as the
  parent column's declared type: `{region: "1"}` on an integer column keeps
  the parents in region 1, and `"2025-01-02"` on a date column means that
  day.
- Two degradations on one table are refused as `degradation_table_shared`;
  generation kept only the last one.
- Attesting CSV or TSV reads a text column, or a categorical column whose
  choices are text, as text where the reader would parse it (`yes`/`no` no
  longer become booleans, `10` no longer a number), recorded as
  `annotations.columnTypes` `VARCHAR` and read the same way by `verify.py`.
  A reader that ignores the key reads the file as detected, and may report
  that column's invariants as failed where the certificate passed.
- Under containment (`parent_end` with temporal eligibility) `min_children`
  is owed only by the parents whose span meets the child time's declared
  window: an account closed before the transactions begin owes none.
  Generation, the certificate's `min_children` invariant (an additive
  condition in its SQL) and `explain` (`min_children`, `owed_by`) agree.
  Coverage the child table cannot give is refused as
  `min_children_exceeds_capacity`, by feasibility when the declared spans put
  every parent in force and otherwise by generation, strict or not.
- `misata.composition.PASS_ORDER` places outcome curves where the generator
  fits them, as their table is generated and before every identity pass, so
  a table carrying an outcome curve can be a ledger's source.
- The parent-causality pass measures how far a row predates its parent from
  the relationship's `child_time` when it declares one, and leaves a row
  drawn by temporal eligibility at its drawn time apart from a one-second
  floor after the parent's start.
- `realism_report` treats a table whose every row reconciles (opening plus
  inflows minus outflows equals closing) as a ledger and leaves those columns
  out of `too_clean`, and does not read a balanced journal's lines per entry
  as a fan-out tell.
- `coherence_audit(tables, schema=...)` sums a roll-up with a `where` filter
  over the rows it selects, does not report a ledger's flat fee amount as
  `near_constant`, and judges `empty_rollup` under `parent_end` only on
  parents in force at some moment of their children's time.
- A custom generator reads every ancestor's columns through `ctx.tables`,
  not only its parents'.
- The sentence report gives the gap of a time declared `relative_to` its
  parent as the gap drawn, one day short of `max_delta_days`, a gap
  declared `after_column` without bounds as the 1 to 30 days drawn, and a
  date derived by its gap alone by that gap (`7 to 180 days after
  filed_at`), without the window it also carried, which does not bound it.
- `misata.__all__` holds the 30 core names, so `from misata import *`
  imports only those (it imported 192). Every other former top-level name
  still resolves as `misata.<name>`, with a warning (see **Deprecated**).
- `misata.simulator` and `misata.cli` are packages of smaller modules. Import
  paths are unchanged: `from misata.simulator import DataSimulator`, the
  `misata` console script and `python -m misata.cli` work as before.
- **`misata validate-data` and `misata quality` exit by their findings.**
  They exit 1 when the report holds an error and 2 when no `--data-dir` or
  `--db-url` is given, the folder holds no CSV file or the schema file
  cannot be read; they exited 0 in every case. Warnings alone still exit 0
  (#29).
- **The rows no longer depend on the batch size.** Generation runs in fixed
  chunks of 10,000 rows (`DataSimulator.CHUNK_ROWS`) and hands the rows out
  in batches of the requested `batch_size`, so `DataSimulator(batch_size=)`,
  `seed_database(batch_size=)`, `misata.spark.write_delta_stream(batch_size=)`
  and `--db-batch-size` change how rows arrive, never which rows they are:
  the same schema, seed and version write the same CSV and Parquet bytes at
  any batch size, in memory or streamed (`generate_stream`,
  `generate_all(bounded_memory=True)`, `misata generate -o`). A one-hop
  roll-up sums its child 10,000 rows at a time and adds the partials in row
  order, both while the child streams and when it is held whole, so a float
  total no longer differs in its last bit between the two. Memory per chunk
  is fixed rather than following a smaller `batch_size` (#16).
- `misata generate --db-batch-size` and `misata recipe run --db-batch-size`
  set only the rows per database insert. Files are written in the
  simulator's own batches, so the option no longer changes a CSV file's
  rows or formatting.

### Deprecated

- `misata.testing.misata_fixture` and `misata.testing.misata_schema_fixture`.
  They still work, built on the pytest plugin's own code, and emit one
  `MisataDeprecationWarning` per process naming the replacement:
  `@pytest.mark.misata(story=..., rows=..., seed=...)` with `misata_tables`,
  and the `misata_parse` fixture.
- Reading an experimental or internal name from the top-level `misata`
  package. Each still resolves there, and the first read in a process emits a
  `MisataDeprecationWarning` naming its new home. They are removed no earlier
  than the first MAJOR release after two MINOR releases with the warning.
  `misata.spark` stays an attribute of the package.
<!-- Moved names: generated by tools/api_tiers.py from misata/_tiers.py. -->
- **Experimental**, now `misata.experimental.<name>`: `preview`, `generate_more`,
  `enrich_text`, `generate_diff`, `mimic`, `from_django`, `solve`, `SolveResult`,
  `Target`, `SQLRunner`, `PythonRunner`, `DbtDuckDBRunner`, `Column`, `Constraint`,
  `GroupShares`, `OutcomeCurve`, `Process`, `RateCurve`, `Relationship`, `Table`,
  `WaterfallIdentity`, `OutcomeCurveBuilder`, `RateCurveBuilder`, `conformance_preview`,
  `DetectionReport`, `LLMSchemaGenerator`, `apply_preset`, `save_yaml_schema`,
  `json_schema`, `validate_schema`, `validate_csv`, `CsvValidationReport`,
  `validate_domain`, `ValidationReport`, `verify_integrity`, `IntegrityReport`,
  `story_audit`, `CoherenceFinding`, `fidelity_report`, `FidelityReport`,
  `privacy_report`, `PrivacyReport`, `simulate_process`, `process_audit`, `to_xes`,
  `generate_timeseries`, `DocumentTemplate`, `generate_documents`,
  `list_document_templates`, `build_evalpack`, `to_parquet`, `to_duckdb`, `to_jsonl`,
  `to_polars`, `to_sql`, `to_seed_sql`, `to_arrow`, `decode_json_columns`,
  `seed_database_sqlalchemy`, `seed_from_sqlalchemy_models`, `schema_from_sqlalchemy`,
  `HubRelease`, `prepare_hub_release`, `publish_to_hub`.
- **Internal**, now imported from the module that defines them:
  - `misata.compat`: `from_dict_schema`.
  - `misata.yaml_schema`: `load_yaml_schema`, `MISATA_YAML_TEMPLATE`, `JSON_SCHEMA_URL`.
  - `misata.plugins`: `register_generator`.
  - `misata.schema`: `NoiseConfig`, `RealismConfig`, `ScenarioEvent`.
  - `misata.simulator`: `DataSimulator`, `GenerationResult`.
  - `misata.engines`: `FactEngine`.
  - `misata.story_parser`: `StoryParser`.
  - `misata.profiler`: `DataProfiler`.
  - `misata.presets`: `PRESETS`.
  - `misata.context`: `GenerationContext`.
  - `misata.errors`: `ColumnGenerationError`, `ConfigurationError`, `ExportError`,
    `LLMError`.
  - `misata.validation`: `validate_data`.
  - `misata.conformance`: `ConformancePreview`, `CurvePreview`, `PeriodPreview`.
  - `misata.evalpack`: `EvalPackResult`, `EvalQuestion`.
  - `misata.timeseries`: `TimeSeriesConfig`, `TimeSeriesGenerator`, `Trend`,
    `Seasonality`, `Anomaly`.
  - `misata.generators`: `TextGenerator`.
  - `misata.generators.base`: `BaseGenerator`, `IntegerGenerator`, `FloatGenerator`,
    `BooleanGenerator`, `CategoricalGenerator`, `DateGenerator`, `ForeignKeyGenerator`,
    `GeneratorFactory`, `ConditionalCategoricalGenerator`, `CONDITIONAL_LOOKUPS`,
    `create_conditional_generator`.
  - `misata.constraints`: `BaseConstraint`, `SumConstraint`, `RangeConstraint`,
    `UniqueConstraint`, `NotNullConstraint`, `RatioConstraint`, `ConstraintEngine`,
    `InequalityConstraint`, `ColumnRangeConstraint`.
  - `misata.smart_values`: `SmartValueGenerator`.
  - `misata.noise`: `NoiseInjector`, `add_noise`.
  - `misata.customization`: `Customizer`, `ColumnOverride`.
  - `misata.quality`: `DataQualityChecker`, `check_quality`.
  - `misata.profiles`: `DistributionProfile`, `get_profile`, `list_profiles`,
    `generate_with_profile`.
  - `misata.recipes`: `RecipeSpec`, `RunManifest`, `load_recipe`.
  - `misata.reporting`: `build_oracle_report`, `DataCard`, `FidelityChecker`,
    `GenerationReportBundle`, `PrivacyAnalyzer`, `analyze_generation`.
  - `misata.workflows`: `WORKFLOW_PRESETS`, `WorkflowEngine`.
  - `misata.assets`: `AssetStore`, `KaggleAssetIngestor`, `KaggleDatasetDescriptor`,
    `LicensePolicy`.
  - `misata.domain_capsule`: `AssetProvenance`, `DomainCapsule`, `VocabularyAsset`.
  - `misata.vocabulary`: `SemanticVocabularyGenerator`.
  - `misata.vocab_validator`: `validate_vocabulary`, `ValidationResult`.
  - `misata.capsule_registry`: `install_capsule`, `load_registry_capsule`,
    `registry_names`.
  - `misata.templates.library`: `load_template`, `list_templates`.
  - `misata.kaggle_integration`: `enrich_from_kaggle`, `kaggle_find`, `kaggle_status`,
    `detect_column_assets`, `EnrichmentResult`, `ingest_csv_vocab` (as `ingest_csv`).
  - `misata.db`: `load_tables_from_db`.
  - `misata.locales`: `detect_locale`, `detect_locale_from_story`, `get_locale_pack`,
    `LocaleRegistry`, `LOCALE_PACKS`.
  - `misata.locales.packs`: `LocalePack`.
<!-- End of moved names. -->

### Fixed

- A rule on one column no longer lets a later, looser rule replace an
  earlier one; `CHECK ((a IN (1) OR a IN (2)) AND b > 0)` reads `a`'s list
  whole; `CURRENT_DATE` is no longer read as a column; a quoted column name
  with spaces or hyphens survives introspection; a negative bound Postgres
  renders as `'-5'::integer` or DuckDB as `CAST('-5' AS INTEGER)` is read; a
  numeric bound on a column that is not a number is reported, not dropped.
- A unique foreign key is one-to-one: more children than parents is refused
  with a remedy.
- A failed DuckDB insert raises its own constraint error, not a
  "transaction is aborted" error from cleaning up after it.
- A generated column (`GENERATED ALWAYS AS (expr)`) no longer carries drawn
  values in generated files. Its expression becomes a `formula` (arithmetic,
  `||`, comparisons, `AND`/`OR`/`NOT`, `IS NULL`, `CASE`, `COALESCE`, `ABS`,
  `ROUND`, `UPPER`, `LOWER`, `LENGTH`, a non-integer `CAST`; a division only
  where an operand is a float), evaluated after nulls are placed; any other
  expression leaves the column NULL and is listed in `schema.report` with
  kind `GENERATED`. The formula engine gains `concat`, `coalesce`, `upper`,
  `lower` and `length`.
- Introspection no longer invents values that break the database's own
  CHECKs, turns a composite primary key into per-column uniques, crosses a
  composite foreign key into single-column relationships, lists Postgres
  views as tables, or inserts into identity and generated columns.
- `from_ddl` no longer reads `FOREIGN KEY (a, b) REFERENCES ...` as a column
  named `FOREIGN`, and reads a bare `DOUBLE` as a float.
- The seeding guides (`seed-a-live-database`, `database-seeding-python`)
  name the databases Misata connects to (SQLite, Postgres, DuckDB); MySQL and
  "any SQLAlchemy database" were never supported.
- `seed_database_sqlalchemy` opens the engine's URL with its password and
  without the driver suffix; it used `str(engine.url)`, which masks the
  password.
- Every table is yielded after the tables it references. A table held back
  for a whole-table pass (a CHECK between two columns, a composite key, a
  roll-up, an identity, a lifecycle, a dynamics declaration) now holds back
  its descendants too, so `seed_database` no longer inserts a child before
  its parent and fails its foreign key. Only the order changes; the rows are
  the same. `generate_all(bounded_memory=True)`, which writes files, still
  streams each table as it is generated.
- `misata dbt-seed --from-project` ignored `sources:` and generated the
  project's models as seeds, so `dbt build` failed on any project that reads
  its raw tables through `source()`.
- `misata dbt-unit-test` fixtures ignored the project's tests: values outside
  `accepted_values`, and keys that did not resolve to a seed the model joins.
- The two dbt translators disagreed: the unit-test one typed `interval` as an
  integer and read relationships only to models. A conjunct of an
  `expression_is_true` the translator could not read dropped silently; it is
  now reported on its own while the rest of the expression holds.
- A time declared `after_column` keeps its gap when a `time_grids` slot or a
  `no_overlap` timeline moves its base. The grid carried only the row's
  times that sat between the old and new slot, so a `date` follower one day
  after a datetime the grid moved past midnight came out on the same day
  (506 of 3,000 gaps off by one), and `no_overlap` moved a later start
  without its followers. Both now move the base's declared followers, a
  `date` follower by the calendar days its base's day moved, through the
  helper containment already used; the base's own base stays put (#20).
- Generation reads no clock: the same schema and seed give the same rows on
  any day. A `date_diff_to` without `as_of` measures to the end of the
  measured column's declared window (2024-12-31 when it declares none); a
  `max_date: today` clamp holds a time to the end of its table's declared
  window; an outcome curve whose time column declares no start begins on
  the first day of the reference year; the `demo` and `eval` presets end
  every date range on the reference day, 2024-12-31, unless
  `apply_preset(..., today=)` names another; the Studio's generators
  date their defaults from the reference day; and a date or datetime
  column's `start`, `end`, `min_date` or `max_date`, or a `date_diff_to`'s
  `as_of`, declared as `today` or `now` is the end of its table's declared
  window (2024-12-31 when it declares none), resolved once when the schema
  is built, where pandas read the day of the run. `misata.clock` holds the
  reference date the sentence parser already used (#19).
- A declared `pattern`, `semantic`, `template` or `formula` on a text column
  named like a key (`emirates_id`, `ticket_id`) generates it. The name alone
  made the column a uuid, and the declaration was ignored on every row. A
  uuid is still the default for an `*_id` column that declares nothing (#17).
- Person names agree with a declared `nationality` (or `citizenship`) on
  every row whose nationality maps to a culture: a name is kept only when
  its first and last names are both in that culture's pool. A name no pool
  knew, such as a locale draw, was kept whatever the nationality
  ("Gavin Nash, India") (#17).
- A formula reading a roll-up holds on the rolled-up value. Roll-ups run
  once every table is generated, after the per-batch formula passes, so
  `tip: round(subtotal * 0.12, 2)` over a rolled-up `subtotal` was computed
  from the subtotal drawn before the roll-up replaced it. A formula reading a
  roll-up's target, directly, through another formula or through an
  `@table.column` lookup at any depth, is now computed again from the final
  totals, and a roll-up summing or filtering on such a formula is applied
  again from the result; rows the null pass blanked for a declared
  `null_rate`, `null_when` or `missing_if` stay blank. This holds in memory
  and streamed alike: `generate_stream`, `generate_all(bounded_memory=True)`
  and `misata generate -o` hold every table with such a formula until the
  roll-ups are final, where they streamed it with the drawn totals. The
  composition report ranks these formulas after roll-ups.
- Duplicated records keep every exact aggregate declaration holding. A
  `duplicates` declaration without a `subset` and `noise_config.duplicate_rate`
  copied every non-key column, so a copy moved an outcome curve's period
  totals, a rate curve's anchor, a group share, a roll-up's parent total and
  the rows a parent was owed, after each was fitted. The copy now keeps as
  generated, like a key, every column an exact aggregate totals: a curve's or
  rate curve's value and time column, an `exact_incidence` column and its
  group, a group share's measure and group, a roll-up's target, summed, filter
  and join columns, a waterfall's and a ledger's columns, and the key of a
  relationship with `min_children` or `max_children`; and with them every
  column a row rule ties to one of those (a constraint's other columns, a
  time's `after_column` base or follower, a formula's inputs, a held foreign
  key's child time, partition and `relative_to` columns), so no copy splits a
  row rule. A `duplicates` `subset` naming an aggregate column is refused as
  `duplicates_on_aggregate` (exit 3), with the remedy of dropping the column
  from the subset.
- A `sum_limit` constraint holds to the last bit: scaling a group by
  `value / total` could leave its sum a rounding error above the limit
  (`8.000000000000002` hours against a daily cap of 8), and a group still
  over is now scaled again by the next float below its ratio.
- `misata.load_schema` accepts `__seed__` on a mapping with `tables`, as
  `generate_from_schema` does and AGENTS.md documents, and refuses `seed`
  and `__seed__` that disagree. A `seed` passed to `load_schema` now
  overrides a `misata.yaml` mapping's own, as its signature states; the
  mapping's seed won before.
- A domain rule whose `when_then` writes a column a formula computes (the
  fintech template's and `bank_in_a_box.py`'s `transactions.direction`)
  compiles to the formula: the constraint is not added, `explain` lists it
  as written by the formula, and the rule's own check certifies it.
- Every sentence template attests PASSED at seeds 42 and 7. The SaaS
  template failed its own certificate because the churn cascade writes
  `cancelled` into `subscriptions.status`, a value outside the column's
  choices, and the domain check did not know the cascade wrote it. The
  certificate now reads a `propagate_to` value as part of the column's domain
  and certifies each cascade by name: every child of a parent the event's
  condition selects carries the value (`<child>.<column>.cascade.<event>`)
  and, when the value lies outside the column's declared `choices` or its
  `min` to `max` and no other cascade writes the column, no other child does
  (`...cascade_only.<event>`); a value the column may draw itself certifies
  only the first. A cascade whose condition has no SQL reading or whose
  columns noise disturbs is listed among the skipped claims with the reason.
  The declared choices are unchanged. An event whose condition reads a
  roll-up's target, or a formula over one, is refused as
  `event_reads_rollup` (exit 3): the event and its cascade select rows by
  the total drawn before the roll-up replaced it (#13).
- Generation no longer triggers pandas or NumPy deprecation warnings, so a
  run under `-W error::DeprecationWarning` returns rows on pandas 3.1: the
  datetime accessors read `day_of_week` and `day_of_year`, and empty
  timestamps are `NaT` in nanoseconds rather than NumPy's deprecated generic
  unit. Output is unchanged (#31).
- A formula reading a column a composite key numbers within its group (a
  journal line's side from its `line_no`) follows the numbers given over the
  whole table, also when a group's rows fall in different batches.
- Lifecycles read start columns of any datetime unit and time zone: a start
  column held in microseconds was read as nanoseconds, and a zoned one
  stopped the lifecycle with a warning. A zoned start is read in UTC.
- `min_children` with temporal eligibility covers every parent a row can
  reach: a parent in force at no row's moment of a batch no longer holds the
  head of the coverage queue and leaves every parent behind it uncovered.
- A column declared `nullable: false` that another declaration leaves NULL on
  some rows is refused as `not_null_column_emptied`, naming that
  declaration: `null_if` (on a formula or a drawn column), `null_rate`, a
  null among its choices, a lifecycle timestamp of a state some route skips
  (any but the initial state's under `overrun: stop`), a `when_then` setting
  NULL, a `missingness` with a nonzero rate (a DDL `NOT NULL` counts as
  declared), or a time declared `relative_to` or `after_column` such a
  column.
  Generation went ahead, and the certificate, which holds a declared NOT
  NULL, failed.
- `misata parse --output` and `--export-script` write only the fields a
  schema declares, as plain YAML and JSON, so the written schema generates
  and attests as the parsed one does. Writing every field gave each column an
  explicit `nullable: false` the certificate then held (an insurance schema
  written by `parse` failed its attestation on `policies.end_date`,
  `claims.amount_paid` and `claims.resolved_at`), and wrote tuples as
  Python-tagged YAML that `generate --config` could not read.
- There is one `SchemaValidationError`. `misata.exceptions.SchemaValidationError`
  was a different class from `misata.SchemaValidationError`, so
  `except misata.SchemaValidationError` missed schema errors raised as the
  former. Every import path now names the class in `misata.errors`.
- `misata validate-data`, `misata quality` and `misata recipe init
  --schema-config` read a schema file as `generate --config` does, so the
  `misata.yaml` `misata init` writes is accepted; they read only the
  layout `misata parse` writes and failed on a `misata.yaml` with a pydantic
  error. A recipe's embedded schema is read the same way when it runs (#29).
- Every command `misata examples` prints runs: the template example uses
  `--scale` instead of an option `misata template` does not have, and each
  command is printed on one line, ready to copy, with what it needs beyond
  Misata (an LLM key) noted beside it (#30).
- The eighteen template pages under `docs/domains/` list the columns their
  templates build, table by table, and describe the distributions the
  templates declare. Fifteen named columns no template builds (crypto's
  `balance_usd`, `tx_hash` and `contract_address`, fintech's `iban` and
  `kyc_status`, among others), and several stated a mix the template does
  not draw: crypto's transaction types are transfer 35%, swap 28%, stake 12%,
  not transfer 60%. Every Python block on every domain page now runs as
  written, and a test runs them and checks each listed column against the
  generated tables (#34).
- `min_children` coverage gives every parent still owed after its first
  pass a row it may take. The first pass offers each row only to the parent
  at the head of the queue, so a parent few rows could reach (in force only
  briefly, or in a small partition) let the rows visited before its own go
  by unoffered to the parents behind it, and left one uncovered although a
  row was free for it (14 of 200 seeds of a three-parent case). Each parent
  still owed now takes the first row, in the same seeded order, that is in
  force for it, in its partition, and held by a parent above its own
  minimum. Output is unchanged wherever the first pass already covered
  every parent (#23).
- A formula calling `random()` or `randint()` (or `np.random()`) draws from
  the schema's seeded stream, one value per row, so the same seed gives the
  same rows. A row's value depends on the column and the row's place in its
  table, so the formula computed again after constraints or after roll-ups
  draws the same values it drew the first time. Both called NumPy's global generator: the values changed from
  run to run, depended on and advanced the caller's `np.random` state, and
  `random()` gave every row of a batch the same value. `randint(low, high)`
  keeps NumPy's exclusive `high`. A `FormulaEngine` built without `rng=`
  refuses either function rather than reading the global state. A
  locale's company-name suffix no longer reads the global state either, nor
  do the helpers outside the generation path: `SmartValueGenerator`'s
  composed pools, `smart_generate`, the `misata.generators.base` generators
  and their patterns, `RatioConstraint` and the `misata.customization`
  value generators each draw from their own stream and take a `seed`, and
  an evalpack built from a schema without a seed picks one from the
  operating system rather than from Python's global `random`.
- A duplicated parent record keeps the columns its children were generated
  against. A `duplicates` declaration without a `subset`, or
  `noise_config.duplicate_rate`, copied a parent's start and end times over
  another parent after the children were placed, so a child's time
  `relative_to` the parent, or inside the span temporal eligibility held it
  in, could fall outside its parent's new times. Duplication now keeps, like
  a key, every column another table's rows read off the row: temporal
  eligibility's `parent_time` and `parent_end`, a relationship's
  `child_time` and `partition_by` columns, the attributes a child carries
  across the key, a `relative_to` target and a formula's `@table.column`,
  with the columns a row rule ties to them.
- Travel reviews read as varied text at any scale. At 2,000 rows the review
  bodies compressed 4.1 to 4.2 times with 35% distinct trigrams and the titles
  4.6 times, past the `text_diversity` limits of 4 and 40%; the lodging
  grammar now draws from ten settings, more ways to describe each aspect of a
  stay, more anecdotes, openings, closings and titles, and rewords a review
  the way guests word a stay. Bodies compress about 3.6 times with 42%
  distinct trigrams, titles about 3.8 times, at 2,000 and 10,000 rows and
  seeds 1, 2, 3, 7 and 42, and a review's tone still follows its rating (#33).
- A `text_diversity` finding states its figures on the side of the limit they
  crossed: a gzip ratio of 4.15 reads "4.2x", not "4x", and a trigram share, a
  length spread or a Zipf slope gets the decimals it needs.
- HR payroll starts at the hire. Payroll declares `parent_time: hire_date` and
  `min_children: 1` on its employee, so no record's `period_start` is before
  its employee's `hire_date` (1,319 were at 2,000 rows and seed 42) and every
  employee is paid (107 were not); both are certified. `tax_withheld` is the
  amount withheld, `gross_pay * tax_rate` to the cent, where it held the rate;
  the new `tax_rate` holds the rate, and `net_pay` is `gross_pay -
  tax_withheld`. A derived parent time that a relationship's `parent_time`
  reads ends by the day before its children's last day, so a parent hired on
  the data's last day still has a child (#35).
- A column declared `int` whose formula computes whole numbers holds integers;
  `floor(seats_total * load_factor)` came out as floats.
- Travel flights sell at most their seats: `seats_booked` is
  `floor(seats_total * load_factor)`, with the certified rule `seats_booked <=
  seats_total` (19% of flights were overbooked at 2,000 rows and seed 42). A
  flight's `destination` is never its `origin` (8% were), a booking has a
  `cancellation_reason` exactly when it is cancelled (refunded bookings
  carried one, and 10% of cancelled ones had none), and only confirmed and
  completed hotel and package bookings are reviewed (15% of reviews were of
  cancelled bookings).
- Social replies thread under earlier comments on their own post:
  `parent_comment_id` is a self-reference partitioned by `post_id` and dated
  by `commented_at`, null on a post's first comment, and `is_reply` is true
  exactly when it is set (every comment named a parent, any comment at all,
  and 65% of them were not replies). A comment comes within a month of its
  post. `followee_id`, and `user_id` on reactions and comments, are keys of
  `users`; about 0.1% named no user.
- A delivered food order arrives `delivery_minutes` after it was placed:
  `delivered_at` is `placed_at + minutes(delivery_minutes)`, certified after
  `placed_at` (28% equalled `placed_at`, the rest were a whole day later).
  Orders preparing, in transit, cancelled or refunded have no `delivered_at`,
  `delivery_minutes` or `customer_rating`.
- Edtech progress and certificates follow the enrollment: a completed
  enrollment has `progress_pct` 100 and a certificate 85% of the time, any
  other is short of 100% (a dropped one usually well short) and has no
  certificate. Both were drawn regardless of `status`.
- A logistics vehicle's `capacity_kg` follows its `vehicle_type`, from a
  motorcycle's tens of kilograms to a semi's twenty-odd tonnes; a cargo bike
  carried more than a semi before, at the median.
- A crypto token's `name` and `category` are the ones its `symbol` stands for;
  names and categories were shuffled across symbols (at seed 42 ETH was named
  BNB).
- A CRM deal is with its contact's company: `deals.company_id` is
  `@contacts.company_id`, and stays a key of `companies` (98% of deals named
  a contact at another company). A relationship's child column that declares
  a `formula` keeps it; the schema turned it into a plain foreign key and
  dropped the formula without a word. Since the formula computes the key on
  every row, a relationship on that key declaring `min_children`,
  `max_children`, `min_children_when`, `partition_by`, `parent_time`,
  `child_time`, `parent_end`, `filters` or `first_child` is refused as
  `relationship_on_formula_key` (exit 3), with the remedy of declaring it on
  the relationship the formula reads its key through.
- An order that would be delivered after the data ends is still in
  transit: the food-delivery template pends it with a `when_then` rule on
  `delivered_at`, which a window phrase ("between January and June 2024")
  moves to the window's end, so no delivery falls past it.

### Output changes

- **A `TIMESTAMP` column holds a time of day.** `from_ddl`, and every schema
  read from a database, typed `TIMESTAMP`, `TIMESTAMPTZ` and `DATETIME` as
  `date`, so their values all fell at midnight; they are now `datetime`. A
  CHECK ordering two timestamps keeps its gap in elapsed time. The rows of a
  DDL schema with a timestamp column change: of the shipped specs, only the
  golden case `ddl_saas_seed7` (`accounts.created_at`, and `invoices`, which
  draws after it) moves, from `14cfe57fab0f` to `9d33c49db1d4`. The validity
  benchmark still finds zero violations on all five schemas.
- **A date range includes its end day.** A `date` column declared from
  `start` to `end` (or `min_date` to `max_date`) draws whole days from the
  first to the last, both included; it never produced its declared end day
  before. A `datetime` column whose `end` is a midnight draws through the end
  of that day, as the activity rhythms and the causality pass already read
  it; one whose `end` carries a time draws up to that instant. A child dated
  by days alone may now share its parent's day when the parent was born at
  midnight, so a parent born on the last day keeps its child inside the
  window instead of pushing it a day past `end`. The draws change, so the
  rows of every schema with a declared date or datetime range move: every
  template's fingerprints at seeds 42 and 7, every golden case, the
  Gauntlet, the Warren and the Ledger, ten of the twelve YAML examples and
  twelve of the fifteen Python examples that build tables. The Borough,
  `examples/dbt/misata.yaml`, the take-home course,
  `contact_center_queueing.py`, `manufacturing_spc.py` and
  `predictive_maintenance_full.py` are unchanged. All four conformance
  suites hold every assertion, and every template still attests PASSED.

- `examples/usecases/demo-tenant/misata.yaml` (`preset: demo`) ends its dates
  on 2024-12-31 instead of on the day it runs, so its output no longer
  changes from day to day. A schema with a `date_diff_to` and no `as_of`, a
  `max_date: today`, an outcome curve over a time column without a start, or
  the `demo` or `eval` preset gives the rows of its reference day; no
  template, golden case or conformance suite reads the clock.
- `examples/bank_in_a_box.py` and `examples/build_demo_bundle.py`, which
  builds it: customers' Emirates IDs come from the `emirates_id` generator,
  and every customer's name is drawn from the culture of their nationality;
  names, and the values derived from them, change. A schema with a text
  column named like a key that declares a `pattern` or `template` now holds
  those values instead of uuids; a table with a `nationality` column redraws
  names no culture pool knew.
- The food-delivery template's fingerprints at seeds 42 and 7 change: orders
  gain `tip_rate`, order lines gain `line_total`, the subtotal is the sum of
  the lines' totals, tips are a share of it, and every order has a line, so
  the lines' order keys are drawn again.
- The pharma template (`timesheets.date`, `relative_to` its project's start
  with `max_delta_days: 540`) can now land on day 540, since a `relative_to`
  gap includes its maximum; its fingerprints at seeds 42 and 7 change, and
  with the dates the hours a per-employee daily cap trims, the billed
  amounts and the project totals rolled up from them.
  Every other template, golden case, conformance suite and example is
  unchanged.
- A schema whose `duplicates` (without a `subset`) or
  `noise_config.duplicate_rate` falls on a table with an exact aggregate
  declaration copies fewer columns: the aggregate's columns keep their
  generated values, and a `duplicates` count is measured on the remaining
  columns. No template, golden case, conformance suite or example changes.
- A schema with `noise_config.duplicate_rate` keeps its declared row count
  and unique keys: duplicated records overwrite rows instead of being
  appended. No template, golden case or example declares the rate.
- A misata.yaml table block that carries `correlations`, `inline_data`,
  `is_reference` or a nested declaration now generates with it; these keys
  were accepted by the JSON Schema and left out of the generated data. A dict
  schema whose tables are in the misata.yaml shape gains the same keys, and
  its relationship mappings written as `parent:`/`child:` now hold where they
  were skipped with a warning. A flat dict schema now honours the top-level
  `domain`, `preset`, `noise`, `realism`, `vocabularies`, `constraints` and
  declaration lists written under their plain names, and the table keys
  `description`, `correlations`, `constraints` and table-scoped declarations,
  all of which it skipped before. Files without them generate the same rows.
- A sentence stating a rate as its own clause ("A SaaS company with 1000
  users. Churn is 8%.") declares the rate exactly; the column kept its
  template distribution before. Sentences without such a clause generate the
  same rows.
- Sentence-built tables no longer read the clock: every event date ends by
  the reference date, 2024-12-31 (or `today=`), so a seed gives the same rows
  on any day. HR `hire_date` ran up to the day of generation and `tenure_years`
  was measured to it; both now stop at the reference date. CRM and
  real-estate `close_date` and travel `departure_at` ran into 2025 and later
  and now end by it, as do insurance `resolved_at`, logistics `delivered_at`
  and pharma timesheets, which followed their base date past the end. A CRM
  contact's `last_activity_at` now follows its `created_at`, and a deal's
  `close_date` falls one week to six months after the deal was created;
  before, both were drawn on their own and the row's causal shift carried
  them as far as 2029. A parent's dates end a day before its children's, and
  a base date ends early enough for the date that follows it to keep its
  minimum gap, so no row is pushed past the end; this moves the last day of
  many template ranges by a day or a week and so changes the rows of every
  sentence-built schema. "in 2022", "during Q3 2024", "over the last 18
  months" and the other window phrases now bound every event date, where
  before the template's ranges stood and the year was refused. "from 2021 to
  2023" is a window; before, a sentence with a revenue curve read it as a
  curve from 2,021 to 2,023.
- A `date` column shifted to follow its parent no longer rounds forward past
  its declared end; it keeps its day instead, unless following the parent
  already carries it past that end. Before, a row shifted onto the last day
  of its range landed on the day after.

- A sentence stating children per parent sizes the child table from its
  parents and, for a range or an exact figure, bounds every parent's
  children. "each customer has 3-5 orders" with 1,000 customers builds
  4,000 orders, 3 to 5 per customer, where before the figure was read as a
  total of 5 orders; "an average of 4 orders per customer" with 200
  customers builds 800 orders, where before it built 4; "each driver has a
  single vehicle" builds one vehicle per driver, where before the vehicles
  table kept its default. A figure inside such a statement no longer sizes
  any table.
- Sentences read figures in every common written form. A count written with
  a decimal and a suffix ("2.5k customers", "1.2k students") builds 2,500
  and 1,200 rows; before, the digits after the point were read alone, as
  5,000 and 2,000. A count written in words ("two thousand users", "one
  hundred and fifty rooms", "a dozen drivers") or with a scale word
  ("1.5 million users", "12 thousand users") builds that many rows, where
  before the table kept its default. A vague quantity ("a few hundred
  users", "thousands of customers") builds its conventional reading (300,
  3,000) and is reported as interpreted. A fraction ("one in ten users
  churned", "a third of orders are returned") declares the same rate as
  its percentage, where before it was ignored.
- A sentence stating absence declares it. "without churn", "zero fraud",
  "nobody churns" and "none of them churned" declare the flag at an exact
  rate of 0, where before the template's rate stood. "no refunds" on a
  marketplace, "no orders are cancelled", "no failed transactions" and "no
  life policies" remove the label from its column, where before "no failed
  transactions" restricted the column to `failed` alone and the other
  phrasings had no effect. A negation nothing in the schema carries, a
  label a lifecycle or a parent's flag sets, and a negated table are
  refused with the whole phrase.
- Locale and domain keywords match whole words. "two thousand" no longer
  selects en_US through "usa", "turbines" and "Arbitrum" no longer select
  hi_IN through "rbi", "Indiana" no longer selects hi_IN, and "Latin
  American" selects no locale; "UK" alone now selects en_GB. A generic word
  alone ("sessions", "stores", "shop", "fleet", "drivers") no longer chooses
  a template: "A yoga studio with 200 members and 1500 sessions" and "A
  parking garage with 500 spots and 20000 parking sessions" built the gaming
  template and now compose members and sessions, spots and parking
  sessions; "A coffee shop chain with 12 stores and 50000 sales" built the
  ecommerce template and now composes stores and sales; "A drone fleet with
  30 drones making deliveries" and "A ride-hailing app with 300 drivers and
  20000 rides" built the logistics template and now compose drones and
  deliveries, drivers and rides. A template that builds what the sentence
  names is kept however few keywords it matched: "A food delivery app with
  120 restaurants, 40 couriers and 15,000 orders" and "A hospital with 300
  patients, 40 physicians and 2000 visits" composed three bare tables and
  now build the food delivery and healthcare templates, with physicians
  read as doctors and visits as appointments; "A university with 5000
  students, 300 professors and 800 courses" builds the edtech template,
  with professors read as instructors. "webshop", "online shop" and
  "online store" choose ecommerce ("A webshop with 1000 clients" built one
  generic table), "parcel", "last-mile" and "freight" choose logistics, and
  "staff", "accounts" and "physicians" size the employees, users and doctors
  tables. Composed schemas link the entities the sentence relates: "pets
  and their owners" gives each pet an `owner_id`, "members assigned to 20
  trainers" each member a `trainer_id`, and the cases of "50 lawyers, 400
  clients and 900 cases", now composed as events, reference the lawyers and
  clients. Lawyers, professors, pupils, congregants and other people words
  compose person tables with names and emails rather than reference codes.
- Refund rates ("a 4% refund rate" on a marketplace, "2% refunds" on
  insurance payments), "11% cancellations", and single-label shares written
  as "40% on the pro plan", "35% paid with PayPal", "20% pay via bank
  transfer" or "40% of matches are ranked" each declare one flat rate, where
  before they were ignored. Shares of several labels listed together ("60%
  monthly and 40% annual subscriptions") are all refused; before, the last
  share was declared and the others ignored.
- Sentence-built text follows its table. Edtech `courses.title` holds
  course titles that teach the row's category at its level ("Swift in
  Practice: Build a CLI Tool", "Your First Steps in Music Theory") and
  streaming `content.title` holds film and series titles that follow the
  row's genre and type ("Winter in Darwin", "The Bakery: A Year in the
  Life"); both held product names ("Rechargeable Wireless Charger"). Travel
  `hotels.name` holds hotel names, in the row's city where it has one
  ("Canal Inn & Suites", "Excelsior San Jose"), where it held company names;
  travel `reviews.title` and `reviews.body` review a stay (room, staff,
  location, breakfast and more) with a tone that follows the rating and a
  body that opens on the title's subject, where they reviewed a product.
  A review names no hotel, city or price, since no row links it to one (it
  judges value in words: "great value", "overpriced for what you get"), and
  reviews belong to hotel and package bookings only; before, about two in
  five reviewed a flight booking.
  Social `comments.body` has a comment grammar of its own: 6,400 comments
  hold 5,623 distinct texts, where they held 147. Crypto `wallets.address`
  is an EVM address, `0x` and 40 lowercase hex digits, where it held a
  username. Composed vehicles (cars, vans, trucks) carry a `make` and a
  `model` of that make ("Honda", "Accord") where they carried "Car B-300";
  other composed assets take models from two product lines ("Quanta 200")
  rather than their own noun ("Sensor X2"); and a composed reading with no
  named quantity is in `celsius`, `percent` or `kpa`, each value within
  its unit's range, where its unit was the word "unit". The text types are
  new (`course_title`, `show_title`, `lodging_name`, `lodging_review`,
  `lodging_review_title`, `social_comment`, `wallet_address`), so a dict or
  YAML schema generates the same rows unless it declares one.
- A relationship `filters` or `min_children_when` value whose type differs
  from the parent column's now matches the parents holding it: `"1"` on an
  integer column, and `1` on a categorical column with `choices: [0, 1]`,
  which Misata stores as text. Before, such a filter matched no parent and
  every child key it drew was null. Filters whose values already had the
  column's type draw the same rows.
- A foreign key on a relationship with `parent_time` and `child_time` is
  drawn only from parents in force at the child's time: started by then and,
  with `parent_end`, not yet ended (a `date` end covers its whole day, a
  missing end is open), and the key is generated after the time it reads.
  The draw is weighted by the parent's popularity, as an unconstrained key
  is (`sampling: uniform` keeps an even draw), and the row keeps its drawn
  time. Before, the end was ignored, a key declared ahead of its time was
  drawn from every parent, and the draw was even. Gauntlet order lines per
  product had a Gini of 0.10 and now 0.62, and the Borough's
  `orders.ordered_at` and keys change; every assertion of both suites
  holds. Two keys reaching one
  `child_time_table` are refused (`eligibility_via_ambiguous`).
- Containment keeps a time inside its declared window, and a time in a gap
  chain inside the window of the chain's head; a row whose parent span does
  not meet that window keeps its time, a `ConformanceWarning` counts such
  rows and the certificate's containment check fails on them. A window that
  starts after every parent span ends is refused
  (`containment_window_impossible`). A contained time moves with the times
  it follows and that follow it, keeping their gaps (insurance `resolved_at`
  gaps at seed 42 ran from -1,750 to 2,434 days against a declared 7 to
  180, and now hold 7 to 180). A `date` `parent_end`
  contains a child moment anywhere in its end day.
- A time declared `after_column` keeps its gap when the parent-causality
  pass moves its base (`golden/ddl_saas_seed7`: `invoices.due_on`, declared
  7 to 60 days after `issued_on`, had gaps from 2 days and now holds 7 to
  60), and a `datetime` declared `after_column` follows its base instead of
  being drawn from its window. Sentence templates affected, at seed 42: food
  delivery (`orders.placed_at` outside its 2022 to 2024 window on 3,658 of
  10,000 rows, `delivered_at` up to 1,816 days after it against a declared
  0 to 1), logistics (`shipments.shipped_at` outside its window on 2,815 of
  10,000, `delivered_at` up to 1,814 days after it against 1 to 21), edtech
  (`enrollments.completed_at` before enrollment on 7,762 of 10,454), travel
  (`bookings.travel_date` before booking on 2,927 of 25,000), streaming
  (`subscribers.last_active_at` before signup on 340 of 1,000, `churned_at`
  outside 30 to 1,825 days on 76 of 160) and insurance
  (`claims.resolved_at`); none remains. A parent's earliest time is
  then its own start rather than a follower drawn before it, so the child
  rows shifted after that time move too: edtech
  `quiz_attempts.attempted_at` (18,201 of 75,000 before their enrollment),
  travel `reviews.posted_at` (958 of 11,250 before their booking) and
  streaming `ratings.rated_at` and `watch_history.started_at` (8,525 of
  40,000 and 31,562 of 150,000 before the subscriber signed up) now follow
  their parent. Those templates' open-ended gaps are bounded by `latest` at
  the end of 2024, so no date runs past the template's last year: at seed 42
  2,579 edtech `enrollments.completed_at`, 5,371 travel
  `bookings.travel_date` and 1,415 streaming `subscribers.last_active_at`
  and 647 `churned_at` values fell in 2025 or later and now land before the
  end of 2024. Each base time ends its follower's minimum gap before
  `latest`, so no gap is cut short: edtech `enrollments.enrolled_at`, and
  the `courses.published_at` and `students.signup_date` it follows, end on
  2024-12-24 (completions are at least 7 days later), travel
  `bookings.booked_at` on 2024-12-30 and streaming `subscribers.signup_at`
  on 2024-12-01 (churn is at least 30 days later). Every time in those
  tables, and in `quiz_attempts`, `reviews`, `watch_history` and `ratings`
  that follow them, moves within its narrower window.
- A `date` declared `after_column` or `relative_to` a time with a time of day
  is its base's calendar day plus the declared gap in days:
  `min_delta_days: 1, max_delta_days: 1` is the next calendar day, and every
  whole-day gap in the range occurs. A date carried along when a pass moves
  its base (parent causality, containment) moves by the calendar days its
  base's day moved, so the gap in days survives the move. Travel
  `bookings.travel_date`, declared 1 to 365 days after `booked_at`, holds 1
  to 365 calendar days after the booking's day at seed 42, 231 of 25,000
  bookings travelling the next day.
- A `formula` column with `null_if` is blank on the rows `null_if` names,
  also after formulas are recomputed following constraints.
- Float columns are written without negative zero: a `-0.0` from rounding or
  a formula becomes `0.0` in every batch, so CSV and text exports no longer
  print `-0.0`. Fingerprints do not change (the values compare equal).
  `examples/predictive_maintenance_full.py` wrote 9 such cells in
  `ae_energy_mv2s`.
- Sensor floors and ceilings change readings only in schemas that set them.
  `examples/predictive_maintenance_full.py` floors `ae_energy_mv2s` at zero:
  its 237 negative readings (of 81,323) are reflected above zero, and every
  other reading is unchanged.
- Fintech sentences generate books that reconcile. Accounts gain
  `account_side`, `opening_balance`, `overdraft_opt_in` (20% of checking
  accounts) and a lifecycle (`active` 85%, `dormant` 8% with
  `inactive_since`, `closed` 7% with `closed_at`, ending by 2024-12-31);
  `status` loses `frozen`. Transactions gain `account_type`, `account_side`,
  `direction`, `channel`, `is_recurring`, `signed_amount` and
  `overdraft_eligible`, with amounts and types by account type, each drawn
  from the accounts open at its date. New tables `fees` (a $35 overdraft fee
  when an eligible debit takes a checking account below zero, at most three
  a day), `daily_balances` and `statements` are posted from the
  transactions, and `accounts.balance` is the opening balance plus
  everything posted. Customers join from 2015 to mid-2024 and accounts open
  from 2016 to mid-2024, each on a customer who had joined. "a fintech with
  500 customers and 5000 transactions" at seed 42 had 1,012 transactions
  on closed or frozen accounts; it now attests `PASSED` with the seven
  `banking` rules and `accounting.opening_equals_prior_closing` on both
  ledgers, and its realism score goes from 0.95 to 0.97.
- Healthcare sentences generate encounters, claims and payer outcomes.
  `encounters` (two per patient) are outpatient, emergency or inpatient, on
  a patient already registered, arrive at the hours their care is given,
  and follow the lifecycle `encounter_status`: a stay lasts a median of 1.5
  hours, 4.5 hours or 3.5 days by type, and an encounter still under way at
  the end of 2024 is `admitted` with no `discharged_at`. `claims` (1.2 per
  encounter) bill every discharged encounter at least once, one to thirty
  days after discharge and never after the data ends, are paid or denied
  three to sixty days later (denials 10% outpatient, 14% emergency, 17%
  inpatient) or `pending` with no `decided_at` when the decision would fall
  after 2024, and are charged by type (medians about $300, $3,200 and
  $42,000) with `amount_allowed` a share of the charges. "a hospital with
  2000 patients" at seed 42 attests `PASSED` with the three `healthcare`
  rules; its realism score goes from 0.94 to 0.98. Appointments are
  unchanged.
- Insurance sentences keep claims inside their policy and their amounts.
  `claims.amount_paid` is `round(amount_claimed * settlement_ratio, 2)`, with
  the new `settlement_ratio` drawn from beta(8, 2), and `filed_at` is drawn
  from 2017 to 2024 on a policy in force that day, inside its `start_date`
  to `end_date`. Customers join between 2011 and 2024 (`date_of_birth` spans
  1950 to 1992, so each is an adult when they join), and each policy starts
  once its holder is a customer; before, about 45% of customers joined
  after 2024, some as late as 2075. "an insurance company with 2k claims"
  had 633, 779 and 240 violations of the three `insurance` rules at seed 42;
  it now has none and attests `PASSED`.
- `examples/healthcare_hospital.py` takes each admission's `status` and
  `discharge_date` from a lifecycle (lognormal stays by the new
  `admission_type`, ending `discharged` or `transferred`), so a stay still
  under way has no discharge date (95 of 95 admitted patients carried one
  at seed 7), and `length_of_stay_days` is counted
  from the dates. A new `claims` table bills every finished stay after
  discharge, the example binds the three `healthcare` rules and prints their
  attestation, and `build()` returns the schema and the tables.
- `examples/bank_in_a_box.py` builds a bank whose books reconcile and attests
  it: accounts gain `account_side`, `opening_balance_aed`,
  `overdraft_opt_in`, `balance_aed` from the ledger and a lifecycle;
  transactions gain `account_type`, `account_side`, `transaction_type`,
  `direction`, `is_recurring`, `signed_amount_aed`, `overdraft_eligible` and
  `status`, with channels `payroll`, `cdm`, `internal` and `own_account`;
  each customer is paid their `monthly_salary_aed` by `payroll` at most once
  a month; and each transaction falls on an account open at its time (12,689
  of 90,000 at seed 42 fell on closed or dormant accounts). New tables
  `fees` (AED 100 when an eligible debit takes a current or salary account
  below zero, at most three a day), `daily_balances` and `statements`. At
  seed 42 it attests `PASSED` with the seven `banking` rules and
  `accounting.opening_equals_prior_closing` on both ledgers.
  `plant_rings` posts the planted fraud rings through the books and keeps
  the monthly fraud rate exact; ring rows fall inside their accounts'
  windows and take merchants, categories, text and time of day from the
  bank's own capsule and hour profile. `examples/fraud_typologies.py` fills
  every column the organic transactions carry, and
  `recompute_account_rollups` is removed in favour of `plant_rings`.
  `examples/gcc_banking.capsule.json` adds the `Salary`, `Interest` and
  `Own Account` categories. The shipped tables of `bank_evalpack.py` and
  `build_demo_bundle.py` come from it and attest `PASSED`;
  `build_demo_bundle.py` writes `fraud-lab.json` in the current directory
  unless given a path.
- `python tools/output_diff.py --base origin/main`: 21 specs checked, 3
  changed (`golden/ddl_saas_seed7`, `suite/gauntlet` and `suite/borough`,
  each described above), 17 unchanged, and the new
  `examples/accounting_statements.yaml`, which the base cannot read. The
  tool does not cover sentences or Python examples; generated against
  `origin/main` at seed 42, one sentence per template changes for food
  delivery, logistics, edtech, travel, streaming, fintech, healthcare and
  insurance, as described above, and the other ten templates and the four
  `misata.templates` schemas fingerprint the same. Of the Python examples,
  `fintech_fraud_detection.py` and `healthcare_multi_table.py` change
  through their fintech and healthcare sentences, the six scripts named
  above change as described, and every other script fingerprints the same
  (`provider_bakeoff.py`, which calls a language model, was not run).
- Flat rates are exact over the whole table. A rate curve whose only anchor is
  `period: all`, and an `exact_incidence` column with `mode: exact`, now yield
  exactly `round_half_up(rows * rate)` true rows (per group for `rates`),
  whatever the batch size; ties round up, so 0.5 becomes 1. The total is split
  over batches, and over months within a batch, by largest remainder, so each
  part is within one of `rate * part_rows`. Before, each month or batch was
  rounded on its own and the error accumulated. Affected: any schema declaring
  either; the true-row count (and which rows are true) can change by a few rows.
  None of the shipped specs changes: the golden cases, the Gauntlet, Warren,
  Ledger and Borough suites and every YAML spec under `examples/` fingerprint
  the same as before (`python tools/output_diff.py --base <ref>` lists them).
  The Python scripts under `examples/` are programs rather than specs and are
  not fingerprinted, so a change in their output is not listed here.
- A flat rate in a sentence on a boolean column ("12% churn", "a 2% fraud
  rate") is an exact count: it declares `exact_incidence` (`mode: exact`) on
  the column, so the table holds `round_half_up(rows * rate)` true rows (ties
  round up), and no flat rate curve. "SaaS startup with 500 users, monthly
  subscriptions, and 12% churn" now has exactly 60 churned users. A flat rate
  on a categorical column (`status = "cancelled"`) stays a flat rate curve.
  A rate stated per period ("20% monthly churn", "churn of 5% a week") and
  two different values for one rate ("12% churn, and churn of 15%") are
  refused with a `MisataInterpretationWarning`, and the column keeps its
  template distribution; before, the first was read as overall churn and the
  first value of the second won. Affected: sentences that state a rate.
- A decimal SaaS growth or churn rate in a sentence is read whole: "2.5%
  growth" declares 2.5% growth (`MRR_Growth` multiplies by 1.025) and "2.5%
  churn" declares a churn rate of 0.025, where both were read as 5%.
  Affected: sentences with a decimal percentage before "growth" or "churn" on
  the SaaS template; whole-number percentages are unchanged.
- A SaaS sentence's subscriptions are `cancelled` exactly when their user
  churned: `subscriptions.status` no longer draws "cancelled" on its own (the
  rest is active 83% / paused 10% / trialing 7%), and the churn cascade runs
  whether or not a churn rate was stated. A SaaS "cancellation rate" is now
  the churn rate: "15% cancellation rate" declares `users.churned` exact at 15%
  (cancelled subscriptions follow their user) instead of a rate curve on
  `subscriptions.status`, which cancelled other users' subscriptions as well;
  stated together with a different churn rate it is reported as not honoured.
  Affected: SaaS-template sentences (status values, the cancelled share and
  the churn count under a cancellation rate change); the golden case
  `story_saas_seed3` changed and its fingerprints are updated in the same commit.
- Choice labels written before a table's noun bind: "monthly subscriptions"
  makes every `subscriptions.billing_cycle` monthly, and "auto and home
  policies" restricts `policy_type` to those two, keeping their template
  weights renormalised. The window is up to four words directly before the
  noun: labels, other modifiers ("monthly paid subscriptions") and "and",
  "or" or commas joining labels; a preposition, determiner, verb, figure or
  another table noun ends it. A label after its own count ("300 monthly and
  200 annual subscriptions") is refused rather than bound. Before, the label
  was ignored and the template split applied (382 of 600 subscriptions were
  annual for "SaaS startup with 500 users, monthly subscriptions, and 12%
  churn"). A column a stated rate declares is not restricted. Affected:
  sentences that put a choice label before a table noun; the golden story
  cases are unchanged.
- A list before a table's noun that mixes choice labels with words that are
  not values of their column ("motor and home policies", "US, UK, India and
  Germany users") binds nothing: the column keeps its template distribution,
  where before the recognised labels alone restricted it (every policy was
  "home"). Each member of the list is reported as not honoured. A word
  another claim read ("12% churn, monthly and annual subscriptions"), a word
  right after a figure ("500 accounts and monthly subscriptions") and a
  qualifier ("mostly") are not list members. A list with an ambiguous member
  ("drama, comedy and documentary content") binds none of them, and a word
  listed with an unbound label ("the US and Germany") is reported as not a
  value of the label's column. Connectors and commas no longer count toward
  the four-word window, so a list of four labels binds. A function-word label
  ("US" and "IN" in some country and state columns) is read when the sentence
  capitalises it. Affected: sentences with such lists or capitalised codes.
- A count before one choice label and a table noun ("500 US users",
  "300 monthly subscriptions") sizes the table and binds the label; before,
  it was refused as a count per label. A split by category is still refused
  when two or more labels carry their own counts ("300 monthly and 200
  annual subscriptions", "500 US and 300 UK users"). A count before a list
  opening with a label ("500 free and premium users") sizes the table too,
  and the list's words are read by the list rules. Affected: sentences with
  a count before a single label or a label list.
- A four-digit number from 1900 to 2100 before a table's noun is a count:
  "2000 students", "2000 companies", "2000 restaurants" and "2000 wallets"
  size their tables, where before they were read as years (dating curves to
  that year) and the count was dropped. Affected: sentences stating a count
  in that range; the golden story cases are unchanged.
- A trend phrase about a rate noun is kept off the outcome curve: "churn
  spikes in Q3" on a SaaS MRR curve, or "delays spike in December" on a
  logistics cost curve, no longer multiplies those months of the curve; the
  phrase is reported as not honoured, naming the noun and the curve's
  column. Affected: curve sentences that put a churn, fraud, delay, default,
  cancellation or return word directly before a trend phrase.
- A month written before a curve word ("January dip") shapes that month as
  "dip in January" does; before, it had no effect. "May" is not read this
  way, since "sales may peak" uses the verb. Affected: curve sentences with
  such phrases.
- Month and quarter names match as whole words: "markets", "decline", "mayor"
  and "junior" no longer anchor a month inside a rate or curve phrase. Affected:
  curve and rate sentences containing such words, whose curve months and rates
  change.
- A rate's period qualifier binds only to its own rate. "12% churn in a year"
  and "12% churn over a year" are an overall rate, and "80% active and 20%
  inactive" no longer reads as two conflicting values for one rate. A
  percentage read from part of a larger figure ("1,500%") is refused rather
  than taken as 500%. Affected: sentences that state more than one rate, or a
  year or other period near a rate.
- A real-estate sentence's `transactions.close_date` window starts in January
  2022 instead of February, so a revenue curve's month 1 is January and "$5M in
  January" or "strong Q4" land in the calendar month they name. Affected:
  real-estate-template sentences (close dates, and with a curve every month's
  rows, move by one month); no shipped spec changes
  (`python tools/output_diff.py --base origin/main`).
- A percentage directly before a choice label and a table's noun is a share
  of that label: "30% premium players" declares a flat rate curve counting
  "premium" in `players.account_type`, so exactly `round_half_up(rows * 0.3)`
  players are premium, as "8% cancelled orders" already did; before, every
  player was premium. "40% annual subscriptions" is such a share, not a
  per-period rate. A share is refused, and the column left alone, when its
  table has no date or datetime column or the sentence gives shares of two
  labels of one column. Affected: sentences with a percentage before a label.
- A rate curve's time column falls back to the table's first date or datetime
  column; before, only a date column, so a curve on a table timed by a
  datetime (`players.registered_at`) was skipped with a warning.
- A rate stated for a quarter ("20% churn in Q3 2023") is declared in each of
  the quarter's three months, each exact, where before only its middle month
  carried the rate. Affected: sentences with a rate in a quarter.
- A rate curve anchored on single months is exact per calendar month across
  batches: a month whose rows arrive in several batches holds
  `round_half_up(rows * rate)` true rows in total, where before each batch's
  share was rounded on its own and a month could carry a few rows too many or
  too few. Affected: schemas and sentences with dated or monthly rate anchors
  on tables larger than one batch; of the shipped specs,
  `examples/usecases/agent-sandbox/misata.yaml` changes (its 12,000 tickets
  span two batches) and the golden cases and suites do not
  (`python tools/output_diff.py --base origin/main`).
- "0% churn" (any rate of 0%) declares exactly zero true rows instead of
  being unrecognised, and "12 percent churn", "12 per cent" and "12 pct" read
  as "12%". Affected: sentences with those phrasings.
- Every form of a multiplier word is applied like "doubled": "revenue doubles
  by December", "triples over the year", "halves", "quadruples", "grows
  twice". A multiplier comparing two things ("Q4 revenue is double Q3",
  "twice as fast") is reported as not honoured instead of read as overall
  growth, and so is one before a frequency: "log in twice a week" is how
  often something happens, and "doubling every quarter" compounds per period.
  One naming a thing ("double rooms") is not a trend. A growth
  percentage over 100% is a multiplier after any growth verb ("rose 300%",
  "surges by 150%"), and one of 100% or less ("MRR grows 50%") is reported
  with why it is not applied. Affected: curve sentences with those words.
- A count whose noun names no table built from the sentence ("400 patients"
  on a template that builds `employees`) is `interpreted`, with "read as the
  employees table", instead of `honored`. A label describing the business ("a
  mobile game", "a crypto exchange", "an enterprise SaaS platform") is an
  `interpreted` attribute claim, "describes the business, not a column",
  instead of an unbound one, so strict mode accepts it. The report changes;
  the rows do not.
- A schema whose `min_children` coverage left a parent uncovered while a
  row was free for it (temporal eligibility or `partition_by` narrowing the
  rows some parents may take) now covers it, so those rows' keys change. No
  template, golden case, conformance suite or example changes.
- A run with a `batch_size` other than 10,000 (`DataSimulator`,
  `seed_database`, `generate --db-batch-size`, `recipe run --db-batch-size`,
  and `misata.spark.write_delta_stream`, whose default is 100,000) gives the
  rows the default batch size gives; it gave other rows before. At the
  default batch size every template, golden case, conformance suite and
  example is unchanged.
- A schema whose formula calls `random()` or `randint()` gives other values
  in that column: drawn per row from the seed, where they came from NumPy's
  global state. No template, golden case, conformance suite or example
  declares one.
- A schema whose `duplicates` (without a `subset`) or
  `noise_config.duplicate_rate` falls on a parent table that children read
  times, partitions, carried attributes or formula values from copies fewer
  columns, and a `duplicates` count is measured on the rest. No template,
  golden case, conformance suite or example changes.
- The travel, HR, social, food-delivery, edtech, logistics, crypto and CRM
  templates' fingerprints at seeds 42 and 7 change, as the Fixed entries above
  describe. Travel: review titles and bodies are worded anew, flights gain
  `load_factor`, `seats_booked` and `destination` are drawn again,
  cancellation reasons and the reviewed bookings change. HR: payroll gains
  `tax_rate`, `tax_withheld` is an amount, `period_start` runs to the end of
  2024, payroll keys are drawn again to start at hire and cover every
  employee, and hire dates end a day earlier. Social: `follows.followee_id`
  and the `user_id` of reactions and comments are drawn as keys, comments are
  dated after their post, `commented_at` moves before `body`, and
  `parent_comment_id` and `is_reply` change. Food delivery: `delivery_minutes`
  moves before `delivered_at`, both and `customer_rating` are empty on
  undelivered orders, and `delivered_at` is the placement time plus the
  minutes. Edtech: `progress_pct` and `certificate_issued`. Logistics:
  `capacity_kg`. Crypto: token `name` and `category`. CRM: `deals.company_id`
  is read off the deal's contact. Food delivery orders that would arrive after
  the data ends are in transit. Every other template, golden case, conformance
  suite and example is unchanged.

## [0.9.8.1] - 2026-11-01

### Intervals

- `no_overlap` declares that an entity's half-open intervals `[start, end)`
  never overlap: a resident is in one place at a time. An overlapping
  interval moves forward to where the previous one ends and keeps its
  duration.
- `capacity` declares that a resource never holds more concurrent intervals
  than a constant `capacity` or its `capacity_column`. An overflowing row
  moves to another resource the relationship allows (same `partition_by`
  values, passing its `filters`, already existing at the interval's start);
  times never change.
- A relationship's `parent_end` keeps a child inside its parent's span,
  `parent_time <= child_time <= parent_end`: an order placed during its
  restaurant visit. A child outside the span moves to a moment drawn from
  it, on the child's minute grid when it has one.
- Each is refused early when it names a missing or non-timestamp column, a
  resource no relationship resolves, or a capacity of zero; reported by the
  audit as `no_overlap`, `capacity_exceeded` and `temporal_containment`; and
  re-checked by the certificate.

### Bounds that keep declared totals

- `sum_lte_parent` and `lte_parent` keep an exact outcome curve and group
  shares on the column they clamp. The amount a clamp removes moves to rows
  of the same period and group whose bound has room, so "no account spends
  more than it holds" and "the café took 41,250 on Monday" hold together.
  Before, the proportional rescale left a 3,180,000 day at 3,148,130 and
  every merchant share off. When no row has room, the declared total wins
  and a warning counts the bounds that yielded.
- Both clamps work in integer units of the column's declared decimals, so a
  capped sum equals its cap exactly instead of overshooting by float noise.

### Stock flows

- `stock_flows.opening` declares each SKU's level before the first period.
  Those SKUs are the ledger's, in order, and each opens exactly there, so a
  run can continue from the previous run's closing levels. A row count that
  is not one row per SKU per period is refused.

### Attestations

- The certificate re-checks `lte_parent` and `sum_lte_parent`, stock-flow
  arithmetic, chaining, non-negative levels and declared openings, time
  grids, temporal eligibility and containment, `no_overlap` and `capacity`.
- A stock flow's SKU and period columns are attested with its ledger, not
  against the `choices` they were generated from.

### Conformance

- The Borough, a fourth suite of 51 DuckDB assertions shaped like a town's
  day: intervals, spans, bounded money under exact totals, and a pantry
  ledger with declared openings. Its control removes the declarations and
  checks the suite fails. Four suites now hold 345 assertions.

### Fixes

- A time grid no longer collapses a row's later timestamp onto the moved
  one. Gridding an arrival of 09:09 to 09:15 beside a departure already at
  09:15 left a zero-length stay and broke a declared `left_at > arrived_at`;
  a timestamp the move lands exactly on is now carried with its gap, like
  one it passes.
- Temporal eligibility holds after a time grid on the parent. The grid moves
  a parent's start forward after its children are placed, which left a
  child that sat between the raw and the gridded start before its parent.
  Every temporal relationship is re-established on the final clocks.
- `group_shares` honours the measure's declared decimals; an integer measure
  gets integer rows instead of cents.
- The audit's count-column check reads whole words of a column name and
  skips timestamps. `triaged_at`, `mileage` and `account_balance` are no
  longer counts, and an empty timestamp no longer reads as a large negative
  number.

### Output changes

- Schemas declaring `lte_parent` or `sum_lte_parent` generate different
  values on clamped rows, and on the rows that take a moved amount when the
  column carries a curve or shares.
- Schemas with a temporal relationship whose parent time is gridded move the
  children that preceded their gridded parent.
- `group_shares` on a measure declared with `decimals` other than 2 rounds to
  those decimals.
- A time grid carries a row's timestamp that sat exactly on the moved value's
  new slot; such rows keep their gap where they used to collapse. The golden
  fingerprints are unchanged.

## [0.9.8] - 2026-10-26

### Attestations

- `misata.attest(dir, schema)`, `misata attest DIR --schema misata.yaml` and
  `misata generate --attest` check written files against the schema and
  record the result as an in-toto Statement v1 with the predicate
  `https://misata.studio/attestation/certificate/v1`. Every file is pinned
  by SHA-256, and every invariant the schema implies (curve totals and row
  plan, rate anchors to the nearest row, group shares, ledger identities,
  waterfalls, foreign keys, unique columns) is stored as DuckDB SQL with its
  declared and observed values. The folder also gets an unsigned DSSE
  envelope and a `verify.py` that reruns everything with only `duckdb`.
- The Statement is what `cosign attest-blob` and GitHub's `actions/attest`
  sign; `docs/guides/attest.md` shows both, and the predicate is specified in
  `docs/attestation/certificate-v1.md`.
- `--export odcs` writes an ODCS v3.2.0 data contract whose `type: sql`
  rules restate every invariant, so `datacontract test` runs the same
  checks. `--export openlineage` writes a RunEvent with the standard
  `dataQualityAssertions` facet and a `misata_certificate` facet.
- Row-level rules are attested: declared inequalities and column ranges
  (a DDL `CHECK (due_on > issued_on)`), declared string domains (`choices`,
  `CHECK (plan IN (...))`) and declared NOT NULL, each as a count of
  violating rows that must be 0. Columns a dirt declaration targets are left
  out. A DDL schema of three tables now carries 22 invariants instead of 6.
- Declared graph structure is attested. A `dag_edges` table must have no
  cycle outside the cases a `graph_motifs` declaration planted, checked by
  Kahn's algorithm as one DuckDB recursive query that finishes after the
  longest path whether or not a cycle exists (0.4 seconds over 300,000
  edges). Each motif kind's edge count and the flagged total are exact and
  checked. The DuckDB floor is 1.3, for `USING KEY`.
- A relationship's `min_children` is attested: no parent has fewer
  children than declared.
- A relationship's `partition_by` is attested: no child row shares a key
  with a parent from another partition.
- Lifecycles are attested. Every row's timestamps must be one of its
  state's routes from `initial`, in order and not before `start_column`, with every other
  timestamp null, and each state's count must be within one row of its
  weighted share. The state column's domain is the lifecycle's states,
  so a status column whose choices were inferred before the lifecycle
  rewrote it no longer fails `domain`.
- Observed decimals never read `-0.00`. A trial balance whose float sum
  cancels to -1e-10 is zero and matches `0.00`.
- Every command that reads a schema file reads SQL DDL from a `.sql` file:
  `misata generate -c schema.sql`, `misata explain schema.sql`,
  `misata attest out -s schema.sql`, and `schema:` in `solve.yaml`.
- Every evalpack carries an attestation, checked by `verify_attestation.py`.
- The MCP server has an `attest_dataset` tool.

### Evalpacks

- `misata evalpack --rotations N` and `build_evalpack(..., rotations=N)`
  write N databases that share every declared answer and differ in every
  row. A question ships only when its answer holds on all of them, and a
  question whose declared answer differs between seeds is dropped as
  `answer_depends_on_seed`.
- `verify.py --candidates FILE` scores your SQL against the pack. A query
  counts as correct only when it matches on every database, so one that
  depends on particular rows fails even when it fits one of them.
- `manifest.json` records a near-miss study: each gold SQL with one
  plausible mistake (a window closed at the wrong end, an inner join, money
  rounded to whole units) and how often it still matches on one database
  and on all of them.
- `misata.evalpack.verify_questions(con, questions)` keeps the questions whose
  gold SQL matches on a connection, for packs built from an answer key
  rather than from declarations. It replaces the private `_verify_questions`.
- A curve's row-count clamp warns once per generated database. Planning
  alone (conformance preview, validation, evalpack questions) no longer
  repeats it.
- New guide, `docs/guides/evalpack.md`.
- `verify.py --candidates` prints a returned value as written (`237782.06`,
  not `Decimal('237782.06')`).
- Building a pack parses each CSV once instead of once per question: three
  rotations of 43,040 rows build in about 3 seconds, down from 35. The
  generated `verify.py` and attestation verifier do the same for CSV and
  JSONL; Parquet stays a view.
- Declare money targets with cents. With round targets, money rounded to
  whole units matches the gold answer; in the eval-database recipe that
  mistake passes 88.6% of the time with round targets and never with cents.

### Agent surface

- Every command takes `--json` (or `MISATA_JSON=1`) and prints one envelope:
  `ok`, `code`, `exit_code`, `message`, `conflicts` with arithmetic and
  remedy, `data`, the warnings raised during the run, and the text it would
  have printed. The JSON Schema ships as
  `misata/_schemas/cli-envelope.schema.json`. The servers (`serve`,
  `studio`, `mcp run`) keep their stdout.
- Exit codes mean one thing everywhere: 0 ok, 1 a check failed, 2 bad
  arguments or unreadable input, 3 the declarations cannot all hold.
- `misata explain SCHEMA`, `misata.explain(schema)` and the MCP tool
  `explain_schema` show what a schema will generate without generating:
  planned rows (exact, curve plans included), approximate memory, which
  declaration writes which column, curve plans, the invariants an
  attestation will check, and every conflict.

### Solve

- `misata solve -c solve.yaml`, `misata.solve(schema, runner, targets)` and
  the MCP tool `solve_outcome` move outcome curves until a pipeline's
  metrics hit per-period targets. The pipeline is DuckDB SQL over the
  generated tables (`SQLRunner`), a dbt project built on a temporary DuckDB
  (`DbtDuckDBRunner`), or a Python function (`PythonRunner`). Only the
  curves a target names as its lever change, and every iteration is a
  complete schema that passed the feasibility gate.
- Each lever steps by a coupled least-squares fit when periods leak into
  each other, a secant step when the pipeline adds or subtracts the lever,
  or a damped ratio otherwise, with `direction: inverse` for levers that
  lower their metric. Steps never cross zero or grow more than twentyfold.
- A run stops as `converged`, `max_iterations`, `max_seconds`, `diverging`
  (the gap widened three times past where it began), `unresponsive` (the
  lever moved and the metric did not), `pipeline_error` or `infeasible`,
  always with its trajectory and its closest dataset.
- `SolveResult.write()` writes the closest dataset, `schema.solved.json`,
  the source YAML with only the lever curves replaced, and `solve.json`.
  `SolveResult.attest()` adds each solved period of a SQL pipeline as a
  `within_tolerance` invariant that `verify.py` reruns against the files.
- `misata.yaml_schema.load_schema_file()` reads every schema file form
  (`misata.yaml`, a `SchemaConfig` dump, the dict form), as the CLI does.
- `DbtDuckDBRunner(..., seeds=...)` and `seeds:` in `solve.yaml` run
  `dbt seed` before `dbt run`, for projects and packages that ship lookup
  tables.
- Proven against two engines Misata did not write: PSLmodels
  Tax-Calculator (300 households, a declared $2,450,000 of 2024 federal
  tax, 5 iterations within 0.5%) and snowplow_web on dbt-duckdb (monthly
  page views, 4 iterations within 1%). The first runs in the test suite
  when `taxcalc` is installed.
- New guide, `docs/guides/solve.md`.

### Publish

- `misata publish DIR --hf owner/name`, `misata.prepare_hub_release()` and
  `misata.publish_to_hub()` upload an attested dataset or an evalpack to the
  Hugging Face Hub in one commit: the tables (one viewer config per table,
  one split per rotation for a rotated pack), the spec, the attestation,
  `verify.py` and a dataset card generated from them. Every digest and
  invariant is re-checked first, and nothing is uploaded unless all hold.
- `--dry-run` writes `DATASET_CARD.md` and lists the files instead. The card
  carries the licence (`--license`, default `cc-by-4.0`), the tags `misata`,
  `synthetic` and `verified-synthetic`, the invariant table with expected
  and observed values, and how to re-verify and regenerate.
- `misata mimic` writes `fitted.json` beside its output, and a folder that
  holds it publishes only with `--allow-fitted`; the card then says the data
  was fitted to real rows and is not anonymous.
- The token comes from `HF_TOKEN` or `hf auth login`, never an option. New
  extra: `misata[hf]`. New guide, `docs/guides/publish.md`.

### Scale

- `misata generate --format csv|jsonl|parquet|duckdb` writes rows as they
  are generated, through the same bounded-memory path as `generate_stream`,
  so output is bounded by disk. `--format parquet --partition-by COLUMN`
  writes Hive-style `table/column=value/part-00000.parquet`, with the column
  in the path and not the files; a column with more than 10,000 values is
  refused. Each partition streams into one file, a row group per batch,
  with at most 64 files open at once. `--format duckdb` writes every table
  into `data.duckdb`. Column types are fixed from each table's first batch,
  so parts never disagree.
- `misata attest` and `--attest` read every layout `generate` writes:
  partitioned folders are attested part by part, each subject annotated
  with the tables it holds, and `data.duckdb` is attached read-only.
- `verify.py` reports unreadable or damaged files as a failed check instead
  of a traceback, and names DuckDB when it is not installed.
- New extras: `misata[parquet]` and `misata[duckdb]`.
- Streaming cost per batch no longer grows with the number of parents seen.
  `min_children` coverage and one-hop roll-ups kept per-parent state that
  every batch merged in full, and a formula reading `@parent.column` rebuilt
  a lookup over the whole parent table for every batch. All three now cost
  time in the batch's size, with identical output. Ten million rows across
  fourteen tables stream to Parquet in 34 seconds on an M1 laptop, down from
  242, at about 1 GB peak; one million take 2.1 seconds.
- Streamed roll-ups match the in-memory result. A `mean` over a column with
  nulls divides by the non-null values (it divided by every row), `min` and
  `max` over a datetime column work (they raised), and sums over an integer
  column stay integers.
- `benchmarks/bench_r3_volume.py --stream DIR` generates to Parquet and
  checks every key, line and total with DuckDB over the files.

### Security

- Sandboxes are read-only for queries. `query_sandbox` opens the file with
  `mode=ro`, sets `PRAGMA query_only` and installs an authorizer that allows
  reads and a short list of schema pragmas, so `ATTACH`, `VACUUM`,
  `load_extension` and writes hidden in a CTE are refused.
- `create_sandbox` only replaces a file it created. Sandboxes carry a SQLite
  application id, and any other existing database is refused with
  `NotASandboxError` instead of being overwritten.
- The MCP server reads and writes only inside allowed roots: the working
  directory and the system temp directory, or exactly the paths in
  `MISATA_MCP_ROOTS`. Paths that resolve outside them, including through a
  symlink, are refused with the roots named.
- Every SQL identifier Misata writes goes through one quoting function
  (`misata.sqlutil.quote_ident`) for SQLite, Postgres, DuckDB, MySQL and
  Spark, so a table or column name cannot end a quoted identifier early.
- `misata serve` and the API's `__main__` bind to 127.0.0.1. Pass
  `--host 0.0.0.0` to accept remote connections.
- `misata sandbox --open` starts `sqlite3` without a shell.
- Network fetches refuse any URL that is not https, and HTML documents are
  rendered with autoescaping.
- SECURITY.md now states the threat model: what touches the network, what
  writes to a database, and what `mimic` does not promise.

### Warnings

- `misata.MisataWarning` is the category of every warning Misata emits, and
  `misata.ConformanceWarning` marks the ones where a declaration will not
  hold exactly as written. Both subclass `UserWarning`.
  `warnings.simplefilter("error", misata.ConformanceWarning)` makes them
  fatal in CI.
- A period whose total needs more rows than `max_transactions_per_period`
  allows (or fewer than the minimum) now says so. The total still holds; the
  warning names the periods and the per-row mean they ended up with.
- Warnings point at the line in your code that called Misata, not at an
  engine module.

### Declared values hold

- A relationship whose child column is declared a plain `int` or `text`
  makes it a foreign key. It was generated from the column's own type, so
  `users.user_id -> tasks.assignee_id` over `assignee_id: {type: int}` left
  most tasks pointing at no user, without a warning.
- A misspelt type inside a `json` or `array` column is refused when the
  schema loads, naming the field (`profile.full_name`), instead of failing
  partway through generation after earlier tables were written.
- `balanced_ledger` balances whole journal entries over the whole table.
  It ran per batch, so an entry whose lines straddled a batch boundary had a
  line moved to another entry, which could leave entries with fewer lines
  than `min_children` declared, or none.
- A lifecycle on a table that must postdate its parent keeps the start
  column inside its declared window. The causality pass took each row's
  earliest date from every date column, including lifecycle timestamps that
  hold placeholder values until the lifecycle writes them, and shifted
  `started_at` years past its declared end. Lifecycle timestamps are now
  empty until the lifecycle runs and never set how far a row moves.
- Lifecycle timestamps are whole seconds, and whole days in a `date` column,
  with each state still at or after the one before it.
- `misata audit` no longer reports a lifecycle's own timestamps as outside a
  window they never declared, nor dates moved by the `demo` and `eval`
  presets as outside the windows those presets moved.
- `verify.py` names DuckDB when it is missing instead of reporting the files
  unreadable.
- A state column with declared values (`choices`, `enum`, or a DDL
  `CHECK (... IN (...))`) keeps them through geography coherence. The
  undeclared columns follow it instead: each row's city moves into its
  state, the country becomes the state's country, and the ZIP and phone
  follow the city. The same rule protects declared city, postal and phone
  columns, and `coherence_audit(repair=True)` reports a declared city
  instead of rewriting it.
- A unique foreign key is one-to-one across every batch, not only within
  one, and the dict schema form now keeps `unique` and `nullable` on a
  foreign key. A child table with more rows than its parent is refused
  before generation as `unique_fk_exceeds_parents`.
- Every entry point refuses contradictory declarations. The check ran in
  `generate_from_schema` only, so `misata generate`, `seed`, `dbt-seed`,
  `prisma-seed`, `dbt-fixture`, `db.seed_database`, `generate_stream`, the
  REST API and Spark generated them anyway and broke one (a unique column
  declared `max: 5` came out holding 1 to 10). It now runs in
  `DataSimulator.generate_all`, which every path goes through;
  `DataSimulator(..., strict=False)` keeps the old behaviour.
- Composition analysis sees what curves and group shares write. It looked
  for an attribute curves do not have, so `misata lint` never reported a
  curve sharing its column with outliers or duplicates.
- An outcome curve whose time column is declared `date` generates whole
  days, as any other `date` column does. It used to carry times to the
  nanosecond.
- A time grid on a curve's `datetime` time column is refused before
  generation as `time_grid_moves_period`: the grid rolls late rows into the
  next day, which can move them into the next period and break both
  declared totals. On a `date` column the two compose.
- Geography columns hold plain Python strings. A column mixing `str` and
  `numpy.str_` made DuckDB refuse the frame ("Unsupported string type") in
  wide schemas with several place columns.
- The Gauntlet gains two tables and ten assertions. `loyalty_accounts` has
  a unique foreign key and a declared state. `ad_spend` has a monthly curve
  split by channel shares, checked per month and over the whole year. Misata
  holds 136/136 and the Faker script 78/136. The original eleven tables
  generate the same bytes as before.

### Other

- `CITATION.cff` and the README cite the software itself.
- `mimic` keeps an `ssn`, `tax_id` or other national ID column a national
  ID. It was profiled as a phone number because its dashes matched the
  phone shape; a phone now also needs a phone's ten to fifteen digits.
  Generated US SSNs avoid the area, group and serial numbers that are
  never issued.
- Generating from a schema never changes it. Semantic inference, curve
  repairs, presets and quality retries work on a copy, so a schema
  reused after `generate_from_schema` or `generate_stream` (to attest,
  explain or generate again) is the one that was written.
- `POST /api/enhance-schema` enriches the schema instead of failing on a
  method that did not exist; `/api/industry-suggestions`, which never
  worked, is removed.
- Works with DuckDB 2.0. The `verify.py` files Misata writes read every
  result to the end, which DuckDB 2 requires before the next query on a
  connection, and the benchmark suites no longer call `fetchone()` on a
  relation, which DuckDB 2 removed.
- `misata.generate_from_schema(schema, seed=42)` generates with that seed
  and leaves the schema's own unchanged, as `misata.generate` does.
- `misata.seed_database` refuses a table that already has rows unless
  `truncate=True` or `append=True` says what to do with it, as `misata
  seed` does, and writes nothing. It used to stop partway with the
  driver's unique-key error.
- The Groq provider defaults to `openai/gpt-oss-120b`. Groq retired
  `llama-3.3-70b-versatile`, so every story sent through the default
  failed with a 404.
- `misata lint --strict` passes a schema without outcome curves, such as
  the one `misata init` writes. Having no curve is not a finding.
- `misata mimic --help` says the output is fitted to real rows and is
  not anonymous, as SECURITY.md does.
- The pytest plugin finds a relative `schema=` beside the test file before
  looking at the rootdir, and reads `.sql` and JSON schemas as well as YAML.
- A DDL rule written `CHECK (seen_at IS NULL OR seen_at >= booked_at)` is
  honoured and attested as the rule it guards. It was skipped with a
  warning, so seeding a database that enforces it could fail.
- `misata provenance` states what real data went in precisely: none when
  generating from a schema, and `misata mimic` named as the exception whose
  output is not anonymous. With a folder it reports `fitted.json`, the
  inputs the attestation records (version, schema hash, seed, result) and
  every data file's sha256, including partitioned and DuckDB output, and
  `--json` returns all of it.
- `misata audit` no longer reports a phone number such as
  `+1 (613) 948-7315` as an unexpanded regex pattern.
- A relationship written as an object accepts `parent: entries.entry_id`
  and `child: lines.entry_id`, as the arrow shorthand does.
- A schema file that fails validation exits 2 with the reason instead of a
  traceback.
- `save_yaml_schema` writes every declaration, per-table constraints, the
  full form of relationships that carry more than their keys, every column
  parameter, the preset and the description, and `load_yaml_schema` reads
  them all back. The Gauntlet and Warren schemas round-trip with equal
  models and equal fingerprints; a test holds them there.
- The published JSON Schema accepts what Misata writes: per-table
  `constraints`, every constraint type (`balanced_ledger`, `when_then`,
  `lte_parent`, `sum_lte_parent`), the relationship fields `min_children`,
  `filters`, `partition_by` and the time pairs, curve points named by
  `month`, `date` or `period` with `target_value` or `relative_value`,
  `value_mode: count`, and `sampling: auto` and `pareto`. A test fails when
  a model gains a field the schema lacks.
- `misata sandbox` no longer needs the `mcp` extra.
- `misata sandbox -c misata.yaml` (and `create_sandbox(schema=...)` with a
  `SchemaConfig`) seeds the sandbox from a declared schema with its row
  counts and seed. The sandbox holds the same rows as `misata generate` and
  an evalpack's first rotation, so an agent's SQL returns the same number
  in the sandbox and in the grader.
- `tools/quality.py` measures lint, complexity, security findings, mypy
  errors, import cost and dependency count against a baseline that may only
  go down, and CI runs it.

### Output changes

- Conformance warnings name a row-count clamp in plain words, `upper row-count
  clamp` and `lower row-count clamp`, instead of `Prop. 3 upper clamp` and
  `Prop. 3 lower clamp`.
- A lifecycle state reachable several ways splits its rows across every
  route in exact counts, weighted by how often a walk taking each
  transition out of a state equally often follows the route. With
  `trialing -> churned` beside `trialing -> active -> churned`, some churned
  rows now carry an activation date, where every one used to churn straight
  from trial. Event logs follow each row's own route, a `when_then` rule
  that holds on only some routes is refused, and the audit reports a row
  whose timestamps match no route as `lifecycle_no_route`. A state with one
  route generates the same rows as before.
- A weekend row that a timestamp's rhythm moves goes to a weekday of the
  same week chosen evenly, instead of the nearest weekday, which piled a
  weekend's volume onto Friday and Monday. A date derived from another
  column (`seen_at` after `booked_at`) gets the same weekly rhythm within
  its declared gap, where it used to be flat across all seven days. Every
  golden fingerprint changes for this reason alone.
- `misata generate --format jsonl` writes `json` and `array` columns as
  nested objects and lists, as `misata.to_jsonl` already did, instead of
  escaped strings. Neither writes `\/` for a forward slash any more.
- Email addresses and usernames transliterate accented names: Schröder is
  `schroeder`, José is `jose`, where every non-ASCII letter used to be
  dropped (`schrder`). The four golden fingerprints with such a name change
  for that reason alone, on 8 rows.
- A date column named for a birth date (`date_of_birth`, `dob`,
  `birth_date`, `birthday`, `born_on`) with no declared range spans
  1940-01-01 to 2007-12-31 instead of the generic 2020 to 2024.
- From DDL, a short `*_code` text column holds codes with a prefix from its
  name (`drug_code VARCHAR(12)` gives `DRG952339`) instead of text
  fragments.
- Seeding a database writes a declared `date` column as `YYYY-MM-DD` and
  any other timestamp as `YYYY-MM-DD HH:MM:SS`, the forms the CSV export
  uses, instead of ISO text with a `T`. In SQLite, where dates compare as
  text, `day <= '2025-04-30'` now includes the last day. Postgres columns
  keep their `DATE` and `TIMESTAMP` types and values.
- Tables with a lifecycle whose timestamp columns had placeholder values
  during generation produce different rows: the start column stays in its
  window, and state timestamps are whole seconds or whole days.
- The audit summary reads `Coherence: clean, no reader-visible
  contradictions.` and `Coherence score N/100: ...`.
- Attestations and evalpack certificates carry more invariants (row rules),
  so their invariant counts and `attestation.intoto.json` files change.
- `save_yaml_schema` writes `nullable: false` only for a column that
  declared it. A column left at the model's default is written without the
  key and reloads as nullable, which changes no generated value.
- `misata serve` listens on 127.0.0.1 by default instead of 0.0.0.0.
- A structured spec story that parses completely logs its summary at INFO
  instead of emitting a warning. Rules it could not translate still warn.
- Warning filters that match on `module=` see the caller's module instead of
  a Misata module.
- Prefixed postal columns (`billing_zip`, `ship_postcode`) are generated as
  postal codes for the row's city, and a US city's code starts with its own
  ZIP3 on every path.
- A unique foreign key with too few parents raises `InfeasibleSchema` before
  generation instead of a `ValueError` partway through it.
- A curve's time column declared `date` holds midnight values. Schemas that
  declare it `datetime` generate the same bytes as before.
- A time grid on a curve's `datetime` time column raises `InfeasibleSchema`.
- `misata generate` and every other generating command exit 3 with the
  conflicts on stderr when declarations cannot all hold, instead of
  generating data that breaks one.
- Exit codes changed where a command used 1 for bad input: a missing CSV
  folder, an unknown capsule, rule or model, an existing output without
  `--force`, and an unparseable story or manifest now exit 2. Error messages
  go to stderr.
- `misata attest --json` and `misata realism --json` print the envelope; the
  Statement is `data.statement` and the report `data.realism`.
  `misata dbt-mutate --json FILE` is now `--report-json FILE`.
- A unique integer column with no declared range is sized to its table
  without a `ConformanceWarning`; only a declared `max` that is too small
  warns, and only with `strict=False`.
- An evalpack's `verify.py` prints one line per question and a final count
  of how many match on every database.
- With `generate_stream`, `misata generate` and other bounded-memory paths,
  a roll-up `mean` over a child column with nulls changes to the mean of
  its non-null values, and a `sum`, `min` or `max` over an integer child
  column is written as an integer, as the in-memory path already did.

## [0.9.7.2] - 2026-10-15

- `TimeSeriesConfig(noise_ar=...)`: Gaussian noise can be a stationary AR(1)
  process, so a deviation lingers for several periods instead of resetting
  each one. `noise_std` stays the marginal std at any coefficient, and the
  first period is already stationary. Valid range is [0, 1); poisson noise
  refuses it. Stories that say "persistent", "sticky" or "autocorrelated"
  noise get `noise_ar=0.9`. `generate_timeseries` takes it as a keyword.

## [0.9.7.1] - 2026-10-10

- E-commerce stories that name line items ("order items", "line items",
  "basket items") get an `order_items` table: each order holds one or more
  products, `unit_price` comes from the product, and the order amount is the
  sum of its lines (unless a revenue curve was asked for). Lines per order
  use a mild skew (`popularity_sigma` 0.4), so orders stay basket-sized.
- `min_children` across batches: each batch covers its share of the parents
  plus any an earlier batch missed, instead of all uncovered parents at once.
- A child of a parent whose key is not named `id` (`orders.order_id`) now
  draws from every parent row, not only the first 50,000 kept in context.
- `benchmarks/bench_r3_volume.py`: one million rows across fourteen tables,
  timed, with foreign keys checked.

### Output changes

- The e-commerce story's default countries list Ireland in place of India.
- Large tables whose parent key is not `id` spread their foreign keys over
  all parent rows, so their values differ from 0.9.7 for the same seed.

## [0.9.7] - 2026-10-03

The realism and trust release. Misata now measures its own realism (a
reference-free tells report, and a benchmark against held-out real data),
fixes what those measurements found in its defaults, refuses typos instead of
generating noise, seeds real databases atomically and within their
constraints, and gains the two things that most often sent people back to
hand-written scripts: a process layer for event logs, and first-class custom
generators. Highlights:

- `misata.realism_report` / `misata realism` / MCP `check_realism`: fourteen
  statistical tells of generated data, checked without real data, including
  free-text checks calibrated on real reviews, news and forum text.
- Text that agrees with its row: a product's name, description, brand and
  price follow its category; a ticket's subject, description and resolution
  describe one issue and follow its category, priority and status; reviews
  name the product they review; bios and addresses use the row's own job,
  city and country.
- Realistic defaults: popularity-weighted foreign keys, daily and weekly
  rhythm on timestamps, amounts equal to price times quantity, varied product
  catalogs, seasonal peaks where declared.
- `processes:` event logs with loops and per-step durations, audited, with
  XES export. No SimPy.
- `@misata.generator` + `generator:` in any schema + `misata --plugin`.
- Auto-registered pytest plugin (`misata_tables`, `misata_sqlite`).
- Strict distribution parameters with did-you-mean errors; `gamma` added.
- Atomic `seed_database`, Postgres `--truncate` with foreign keys, relative
  SQLite paths, `from_ddl` honouring CHECK, UNIQUE and column widths.
- `type: json` / `type: array` columns with declared fields and items;
  nested JSONL, Polars structs, Postgres JSONB.
- Use-case presets: `preset: demo | test | load | ml | eval`.
- `misata.from_django()` and `misata.to_polars()`.
- `import misata` in about 0.7 s (was 1.7 s, and 3.5 s with SDV installed).
- A realism benchmark (`benchmarks/realism_bench.py`) and an adopted
  stability policy (`STABILITY.md`).

### Output changes

Generated rows differ from 0.9.6.x for the same seed: foreign-key fan-out,
timestamp shaping, the causality shift, product names, email providers,
order amounts and seasonal phase all changed. So does most default text:
product names and descriptions, brands, ticket subjects, descriptions and
resolution notes (now empty while a ticket is open), review titles, bios,
addresses, company names, job titles, and the cities and countries drawn when
none are declared (now weighted by population). Prose columns are generated
after the columns they describe, which changes their values but not the
output column order. Declared outcomes, identities
and integrity hold as before. Pin `misata==0.9.6.60` to keep old bytes.

### Breaking

- `CopulaGenerator` is Misata's own NumPy Gaussian copula and the
  `[advanced]` extra no longer installs SDV, which is under the Business
  Source License. The API (`fit`, `sample`, `get_quality_report`) is the
  same; `sample` takes an optional `seed`, and the quality report uses
  KS/total-variation column shapes and rank-correlation pair trends.
- Dict-schema types `object`, `json`, `jsonb`, `array` and `list` are now
  nested columns and need `fields` (objects) or take `items` (arrays); they
  used to be generated as text.

- A schema with an unknown distribution name, a misspelled distribution
  parameter or an impossible value (negative spread, `min > max`) now raises
  instead of generating `uniform(0, 1000)`.
- `misata validate --data-dir/--db-url` moved to `misata validate-data` (it
  was unreachable under the old name).
- `poisson` and `binomial` on a float column raise (they were uniform).

### Gulf names, and shares that respect declared bounds

- **Gulf locales now return Gulf names.** `ar_QA`, `ar_AE`, `ar_KW`, `ar_BH` and
  `ar_OM` returned English names ("Gerald Holden") beside correctly localised
  cities. Faker only ships Arabic person names for `ar_SA`; its `ar_AE` and
  `ar_BH` providers fall back to English, which the 0.9.6.59 note calling
  `ar_AE` "the closest Gulf Arabic name pool" got wrong. Each locale now draws
  Arabic-script first names and family names specific to its country, and
  leaves out ruling-family surnames.
- **`__group_shares__` no longer pushes rows outside the column's declared
  `min`/`max`.** The shares were exact, but each group was rescaled with one
  multiplier, so next to an exact outcome curve 12-15% of rows fell below a
  declared minimum with no warning, and on shares alone a `max: 900` column
  reached 902.44. Values are now fitted to the group total inside the bounds,
  still to the cent. When a share genuinely cannot hold inside the bounds the
  exact share still wins, and it now warns.

### Validity benchmark: generated data obeys its own DDL

`benchmarks/validity_bench.py` generates five SQL schemas straight from DDL
(CHECK enums, ranges and column-to-column rules, composite keys, a
self-referencing hierarchy, a six-level FK chain) and counts violations with
a pandas checker that shares no code with Misata. Misata 0.9.7 has zero on
all five; the Faker script people write instead has 15,000 to 50,000 per
schema, and SDV's multi-table model trained on valid data has 3,000 to 5,600
on the three schemas it accepts. See `docs/validity-benchmark.md`. Writing it found and fixed:

- `from_ddl` dropped self-referencing foreign keys (`manager_id REFERENCES
  employees(id)`), so the column was random integers full of cycles. It now
  keeps them and the hierarchy is generated as a forest.
- Table-level `CHECK (a > b)` between two columns becomes an inequality
  constraint; composite `PRIMARY KEY (a, b)` and `UNIQUE (a, b)` become
  unique-combination constraints. Both now hold over the whole table, not per
  batch, and survive foreign-key fan-out.
- A sequence column inside a composite key (`line_no`) is numbered within its
  group instead of dropping rows; a junction table of two foreign keys drops
  repeated pairs.
- Inequality repair moves a violating value by a gap drawn from the rows that
  already satisfy the rule, inside the column's own range, instead of setting
  it equal to the other column (which broke strict `>` and stacked rows at a
  zero gap).
- UNIQUE text columns skipped semantic generation: a UNIQUE `sku` was filled
  with sentences, `regions.name` with people's names and `rooms.room_number`
  with truncated prose. They now get codes, region names and room numbers,
  and lookup tables (tags, teams, warehouses, offices, cities, skills,
  languages) get names of their own kind.

### Same data on every platform, and a fingerprint to prove it

`misata.fingerprint(tables)` hashes generated tables in one canonical text
form (independent of file format, dtype and pandas version) per table and
for the whole dataset. `benchmarks/golden.py` records fingerprints for story,
dict and DDL schemas, and a new CI job requires the same fingerprints on
Linux, macOS and Windows, alongside the validity benchmark.

### Streaming from a schema, with roll-ups in bounded memory

`misata.generate_stream` now takes a dict schema, a `SchemaConfig`, a schema
file or SQL DDL as well as a story. Roll-ups over one foreign-key hop are
built from per-batch partials (count, sum, min, max, mean) while the child
table streams, so the child is never held: 3M orders stream with a 66 MB
peak and `customers.order_count` and `total_spent` still equal the sums over
the streamed rows exactly.

### Claims Misata no longer makes

- `mimic` twins are no longer called "privacy-safe". A twin is fitted to real
  rows, reuses their categories and quantiles, and is not anonymous; the
  mimic guide now says so and points to differential privacy for data that
  must not leak.
- Domain pages no longer say "GDPR-safe" or "HIPAA-safe by design". They
  state the fact instead: data generated from a schema or story involves no
  real records.
- `domain_priors.py` no longer claims its sources are all CC0. The priors
  are hand-set parameters; Olist (CC BY-NC-SA) was used to check one shape
  and is an evaluation set only. DATA-PROVENANCE.md lists this.

### Text realism: one story per row

Text columns used to be filled one at a time from small flat pools, so a row's
columns described different things: a linen dress "lightweight and portable
with a modern aesthetic", a ticket about a double charge whose resolution
reset a password. A product table's description column held eight distinct
sentences; ticket subjects were full sentences drawn from 120; brands were
business-note prose. Measured on a 6,500-row customers, products, reviews and
tickets schema:

| Column | 0.9.6.x | 0.9.7 |
|---|---|---|
| products.description | 8 distinct of 500, shares a word with the name in 1% | 499 distinct, 99% |
| products.category (declared, six values) | Toys rewritten down to 3% | kept as declared |
| products.brand | note sentences | 48 brands, concentrated |
| support_tickets.subject | 120 full sentences, 89 chars | short lines, 23 chars |
| ticket subject matches its description | 7% (chance) | same issue by construction |
| resolution_notes on open tickets | 100% filled | empty |
| customers.company_name | 28 names, 3.8% "Acme Retail" | 941 distinct |
| customers.job_title | 22 titles, even shares | 200, skewed |
| reviews that name their product | 0% | about 45% |

- **Scenarios** (`misata/scenarios.py`). One latent product or support issue
  is drawn per row and every column renders it. Products come from nineteen
  families (electronics through baby and tools), each with nouns, attributes,
  materials, features, uses and care or spec lines tagged to the nouns they
  fit, so a vacuum never gets "a soft-touch weave". Tickets come from
  twenty-nine issues across billing, shipping, returns, technical, account
  and product questions, each with subjects, symptoms, details and paired
  causes and fixes. The declared category picks the family, the declared
  priority leans the draw toward severe issues, and the status decides
  whether there is a resolution. None of those columns are changed.
- **Every other free-text kind is a grammar conditioned on one profile per
  row** (`misata/textkit.py`): business notes, survey feedback, churn,
  cancellation, return, delivery and audit reasons, memos, chief complaints,
  clinical notes, discharge advice, social captions, post titles and bodies,
  email subjects and bios. A clinical note draws one of 36 cases, so its
  complaint, findings, diagnosis, medicines and advice agree; a blog post
  draws one of 55 topics and stays in its vocabulary; feedback and churn
  draw one of 23 product kinds with their own features, integrations and
  users; cancellations one booking, deliveries one property, and return
  reasons use the faults buyers of that kind of product report. Bios are
  composed from facets (job, place, interests, history) in any order.
- **A paraphrase layer** (`misata/paraphrase.py`) varies the rendered text
  per register (casual, business, product, clinical, patient-facing):
  meaning-preserving phrase swaps, contractions expanded only, intensifiers,
  terse and formal styles, shorthand and light typing noise. Ambiguous words
  ("came", "just", "light") are never matched, hashtags and the row's own
  product noun or job title are never rewritten, and a/an is repaired after
  every swap.
- **Declared vocabulary wins, built-in defaults lose.** Capsule vocabulary
  tagged `misata-defaults` is now a last resort everywhere, not data: it had
  let eight generic sentences outrank the category-aware grammar.
- **Prose after the columns it describes.** Review text, ticket text,
  descriptions, bios, notes and addresses are generated after ratings,
  categories, statuses and geography, whatever order the schema lists them
  in. Output column order is unchanged.
- **Parent attributes through foreign keys.** A review of `product_id` 42
  names product 42's type; a ticket can name the customer's product.
- **Prices follow category** when they were drawn independently of it:
  existing prices are reassigned between rows, so a declared range or shape
  holds exactly. Capsule price bands and declared correlations are left alone.
- **Labels are skewed.** City, country, job title, employer and brand draws
  follow Zipf curves or real population, not even shares. City weights use
  GeoNames populations (CC BY 4.0, `misata/data_packs/`, see
  DATA-PROVENANCE.md). Company names come from the composing lexicon, and
  the pop-culture placeholders (Acme, Globex, Initech) are gone.
- **Routing fixes.** `brand`/`manufacturer` get brands; `review_title` gets
  review titles and a listing's, post's or course's `title` is no longer a
  job title; a ticket's `subject`/`title` is a subject line and its
  `description`/`body` a ticket body.
- **Speed.** Grammar expansion draws one uniform per node instead of calling
  `rng.choice`, and review text is no longer generated twice. A 130,000-row
  products, reviews and tickets schema generates in 6.9 s (15.9 s before).

New free-text tells in `realism_report`:

- `text_templates` now also catches repeated sentence skeletons (the same
  sentence with the nouns swapped) and near-copies (MinHash, Jaccard ≥ 0.8),
  and uses the top-10 opener share.
- `text_diversity`: compressibility (gzip ratio), distinct word trigrams,
  length spread and the word-frequency curve (flat means word salad).
- `text_context`: review tone against the rating (Spearman), and whether a
  description shares more words with its own title than with a random row's.

Thresholds come from a local calibration on seven real English corpora at
2,000 rows each, and sit well outside every one of them. They are strict on
purpose. Misata's own text passes the repetition and context checks for every
kind, and `text_diversity` for every kind but chief complaints (about 4.2x),
short triage fragments with no real reference to calibrate against; see
LIMITATIONS.md.

### Realism report: the statistical tells of generated data

`misata.realism_report(tables)` and `misata realism DIR` scan any tables,
whoever generated them, for fourteen shapes real data almost never has:
uniform money, Benford violations in transaction totals, even FK fan-out
(every customer with about five orders), perfectly balanced categories, flat
weekday and hour profiles, timestamps piled up at midnight, placeholder
values, evenly shared email providers, emails unrelated to names, tiny name
pools, templated free text, prose with a tiny vocabulary, text that ignores
its own row, and tables with no nulls at all. No real data is needed. Each finding carries its evidence and a pass/warn/fail status; the
CLI exits nonzero on failures (or on warnings with `--strict`), so it can
gate seed data in CI.

Run on Misata's own default ecommerce story (seed 7) it first scored 0.66,
with three failures. A typical Faker script scores about 0.3. All three are
fixed below; the same story now scores 0.93, with "no nulls" as the only
remaining warning (nulls stay opt-in, because NOT NULL seeding must work).

### Realistic defaults, fixed where the realism report pointed

- **Foreign keys are popularity-weighted by default.** Every parent used to
  get about the same number of children (Gini 0.11 to 0.25). Each parent now
  carries a lognormal popularity weight derived from a hash of its ID, so the
  same customers stay heavy buyers in every batch and the main RNG stream is
  untouched; children-per-parent Gini is about 0.55. `popularity_sigma` tunes
  it, `sampling: "uniform"` restores the old behaviour. `sampling: "pareto"`
  used to redraw its weights every 10k-row batch, so a popular parent in one
  batch was ordinary in the next; it now uses the same stable weights.
- **datetime columns get a daily and weekly rhythm again.** The temporal
  profiles (business hours for appointments, waking hours for human actions,
  sub-second precision for machine events) were unhooked in 0.9.6.36 when the
  `date` branch stopped calling them, and the `datetime` branch never did, so
  every datetime was uniform nanosecond noise: 3am as busy as noon, Sunday as
  busy as Tuesday. They are wired into `datetime` generation now, with a
  domain-dependent weekend dip that also applies to activity `date` columns.
  Rows the dip would push outside the declared range keep their day, and
  curve time columns are left alone. `time_profile: "uniform"` opts out.
- **The causality shift no longer piles rows into the small hours.** A child
  row that predated its parent was moved to the parent's birth plus a few
  hours. Parents are often born at midnight, so about a fifth of all orders
  landed between 1am and 5am, and on `date` columns half the values carried a
  time of day. The shift is now whole days, so each row keeps its own time of
  day and a `date` stays a calendar day.
- **Seasonal peaks land where `peak_offset` says.** `sin(x - offset)` peaks a
  quarter period after the offset, so a declared Friday peak landed on Monday
  and a December peak in March. It is `cos` now, and day-of-year is 0-based as
  documented. Story phrases set the phase too: "weekend" peaks on Saturday,
  "winter", "holiday", "Christmas" and "December" in late December, "summer"
  in July.
- **The roll-up audit sees a childless parent.** A parent with no children
  was dropped from the sum/count comparison, so a nonzero total on it was
  never flagged. Uniform fan-out hid this, because every parent had children.

All of the above change output bytes for the same seed. Declared outcomes,
identities and integrity are unchanged.

### Typos are errors, not uniform noise

An unknown distribution name or a misspelled parameter used to fall through to
`uniform(0, 1000)`: `distribution: "gumbel"`, `lamda: 3` and `mena: 40` all
produced plausible numbers that matched nothing the schema said. They now
raise when the column is built, naming the closest valid spelling ("unknown
parameter 'lamda' for poisson; did you mean 'lambda'?"). So do values the
sampler cannot honour: negative `std`/`sigma`, `min > max`, a binomial `p`
outside 0..1, non-positive beta or Pareto shapes. Case and common aliases
(`Gaussian`, `log-normal`, `power-law`) are accepted. Unrecognised keys that
are not near-misses are left alone, because parameters carry many
cross-cutting options. LLM-written schemas are repaired with a warning
instead of failing the parse. int columns gain the `exponential` and `beta`
samplers they were silently missing; `poisson` and `binomial` on a float
column now say they are int-only.

### Seeding a real database

- **One transaction.** `seed_database` committed every batch, so a constraint
  failure in the fifth table left the first four filled. Create, truncate and
  every insert now commit together; a failure rolls all of it back (SQLite and
  Postgres both roll back DDL). Probes that may fail run in savepoints, so
  they no longer poison a Postgres transaction.
- **`--truncate` works on Postgres with foreign keys.** Tables were truncated
  one statement at a time, which Postgres refuses for any referenced table.
  It is one `TRUNCATE` naming every schema table now; `CASCADE` is
  deliberately not used, since it would also empty tables outside the schema.
- **`sqlite:///dev.db` is `./dev.db`.** The URL path was used as-is, so the
  CLI's own example opened `/dev.db` at the filesystem root. Three slashes
  are relative and four absolute, as in SQLAlchemy.
- **`from_ddl` reads the constraints the database will enforce**: single-column
  primary keys and `UNIQUE` become unique, `VARCHAR(n)` becomes a held
  `max_length`, `CHAR(2)` country/state/language and `CHAR(3)` currency
  columns get ISO codes, `NUMERIC(p, s)` keeps its scale, and `CHECK` with
  `IN`, `BETWEEN`, comparisons or `length()` becomes choices, bounds or a
  width. Text primary keys are codes, not sentences. Untranslatable checks are
  counted in a warning. A constraint-heavy schema that failed on its first
  insert in five different ways now seeds into Postgres and reseeds with
  `--truncate`.
- **Unique values stay inside their width.** A collided unique value got
  `" 2"` appended, which overflowed `VARCHAR(12)`; pattern columns now redraw
  a fresh code, and suffixes trim the base to fit.
- **`to_sql(dialect="postgres")` writes valid DDL.** Only the spelling
  `postgresql` was recognised; `postgres` fell to the ANSI branch, which wrote
  `DOUBLE`, valid in neither. ANSI now writes `DOUBLE PRECISION` too.
- Emails are derived from a `full_name` column as well as `name` and
  `first_name`/`last_name`.

### Nested JSON and array columns

`type: json` with `fields` and `type: array` with `items` (`min_items`,
`max_items`, `unique_items`, `sorted`) generate real nested values. Every
field and item is generated through the same column machinery, so an `email`
field holds a real email and a `pattern` a code of that shape; nesting
recurses, and `optional` fields are left out of a share of rows. Values are
canonical JSON text, so CSV, SQL and database writers all handle them;
Postgres columns are created as `JSONB`. `misata.to_jsonl` writes them as
nested objects, `misata.decode_json_columns` parses them in pandas, and
`misata.to_polars` returns structs and lists. The dict spellings `object`,
`list` and `jsonb` map to these types; they used to become prose text, and a
`json` column used to hold the same constant string on every row.

### Use-case presets

`preset: demo | test | load | ml | eval` (YAML), `"__preset__"` (dict),
`preset=` (Python) or `--preset` (CLI) fills in what a job needs: `demo`
shifts declared dates to end today, `test` caps tables at 200 rows with a
fixed seed, `load` multiplies rows by 10, `ml` declares nulls, outliers,
typos and duplicates with keys protected and infers correlations, `eval`
combines current dates with modest dirt. A preset never overrides a
declaration.

### Django and Polars

`misata.from_django(app_labels=[...])` reads Django models (types,
`max_length`, `choices`, `unique`, `null`, validators, decimal places,
foreign keys, one-to-one, many-to-many through tables, `unique_together` and
`UniqueConstraint`) into a schema whose rows fit the migrated tables.
`misata.to_polars(tables)` converts output to Polars. New extras:
`misata[polars]`, `misata[django]`.

### Faster import

`import misata` takes about 0.7 s, down from 1.7 s, and from 3.5 s when the
`[advanced]` extra was installed: the copula generator imported SDV (and with
it PyTorch) at import time, and curve fitting imported scipy.optimize. Both
load when used.

### Benchmark misses addressed

- Ride and nightlife domains (`transport`, `taxi`, `mobility`, `rideshare`,
  `nightlife`) get a night-heavy hour curve and no weekend dip. NYC taxi hour
  profile error: 0.24 to 0.08.
- In `marketplace`, `travel` and `realestate` domains, person-like parents
  (customers, buyers, guests) get mild popularity weighting while products
  stay concentrated. Olist customer fan-out error: 0.39 to 0.26.
- **`min_children` held only within a 10,000-row batch.** Each batch tried to
  cover every parent from scratch, starting with the same parents, so a large
  child table left most parents uncovered and warned once per batch.
  Coverage now accumulates across batches; on Olist, `min_children: 1` closes
  the customer fan-out gap entirely.
- `marketplace` gains the retail amount and price priors `ecommerce` had.

The benchmark page records which results followed these fixes.

### Custom generators, from any door

The escape hatch for logic the language cannot express was a Python-only
argument (`custom_generators=`) whose function saw parent IDs but not parent
rows, got no seeded random source, and on a table's first column silently
returned zeros. Now:

- `@misata.generator("name")` registers a function, and any schema (Python,
  YAML, dict) names it with `generator: name`. The CLI loads the module with
  `misata --plugin module ...` or `MISATA_PLUGINS`. A schema never imports
  code, so a schema from someone else or from an agent cannot run anything
  unregistered.
- A one-parameter function receives a `GenContext`: the batch's rows so far,
  `ctx.parent("customers")` with every parent column aligned to the batch,
  and `ctx.rng` seeded from the schema seed, table, column and batch.
  Parents of such tables keep all their rows and columns in context, so
  `ctx.parent()` finds every parent, not the first 50,000.
- Wrong-length results, reading a foreign key that is not generated yet, and
  an unregistered name all raise with the fix in the message; the per-row
  form on a first column runs instead of returning zeros.
- A YAML foreign key with `references: table.column` now creates its
  relationship; it was kept on the column and ignored, so validation failed
  on a relationship the file had just declared.

### Processes: event logs with loops and real durations

`processes:` declares how each case moves through states: transition
probabilities (with rework loops such as reopened tickets, bounded by
`max_steps`) and dwell-time distributions per state or per transition. It
writes an event table (`event_id`, case key, `step`, `activity`,
`timestamp`) and can set the case's final state, from Python, YAML, dict
schemas and the CLI. It is a vectorised semi-Markov chain, not a
discrete-event simulator (200,000 cases in about a second, no SimPy).
Structural guarantees are exact and `misata.process_audit` re-checks them
from the rows; path shares and durations are drawn. `misata.to_xes` exports
any event log as IEEE 1849 XES for ProM, PM4Py, Disco or Celonis.

The lifecycle timestamps it complements used one uniform gap of up to 30
days for every step; a process gives each step its own distribution.

### A pytest plugin, no conftest needed

Installing misata now registers a pytest plugin (`pytest11` entry point).
`@pytest.mark.misata(schema="misata.yaml", seed=7)` on a test or module gives
it `misata_tables` (generated once per session per marker, copied per test)
and `misata_sqlite` (a seeded SQLite URL in the test's tmp dir), alongside
`misata_generate`, `misata_parse` and `misata_preview`. The fixtures used to
need importing into `conftest.py` by hand. The plugin lives in a separate
`misata_pytest` module that imports misata only when a fixture runs, so it
adds about 0.1 s to pytest startup; `-p no:misata` disables it.

### In-memory generation is no longer quadratic

`generate_from_schema` (and the dbt and seed CLI paths) concatenated each
table onto itself once per 10k-row batch. Batches are now collected and
joined once: 3M rows build in 3.6 s instead of 6.2 s, and the gap grows with
size (the audit measured 154 s in memory against 15 s streamed at 10M).

### A realism benchmark against held-out real data

`benchmarks/realism_bench.py` scores blind generators (a one-line story, a
names-and-types schema, a typical Faker script) and fitted ones (`mimic`,
SDV's Gaussian copula) against the held-out half of two public datasets:
Olist's real marketplace orders and the NYC taxi sample. Metrics are
scale-free (amount shape, hour and weekday profiles, fan-out concentration,
category balance, a real-vs-synthetic classifier, the tells score), and the
real train half sets the noise floor. Results and an honest reading are in
`docs/realism-benchmark.md`: blind Misata beats the script and SDV fitted
to the data on e-commerce (detection AUC 0.63 vs 0.78 and 0.71, mean of five
seeds); on taxis it beats the script but not SDV (0.75 vs 0.79 and 0.68),
because its fares are too wide; customer fan-out on a buy-once marketplace
is a real miss. Nothing was tuned to the test set.

The detection feature normalised discrete amounts by each sample's own
median, which let the classifier tell the two real halves apart on some
seeds (AUC up to 0.89 for real vs real). It is now rounded, real vs real
scores 0.50 on every seed, and the published AUCs are from the fixed metric
(earlier drafts said 0.74 for Olist and 0.91 for taxis).

The benchmark found four bugs, fixed here:

- **`mimic` dropped the time of day.** Timestamps were profiled as calendar
  dates, so every mimicked event landed at midnight (detection AUC 1.0). A
  column with times of day now profiles as a `datetime` and learns its hour
  and weekday shares (`hour_weights`, `weekday_weights`, also declarable).
  Olist AUC: 1.0 to 0.54.
- **Story columns named `*_at` were dates.** `ordered_at`, `joined_at` and the
  rest are moments, so they are timestamps now; `order_date` stays a date.
- **The fan-out tell called real data fake.** With about one child per parent
  the counts are necessarily even; the check now needs two per parent.
- **Product names were not reproducible.** A coherence pass chose names with
  Python's `hash()`, which is salted per process, so the same seed gave
  different products in different runs. It uses CRC32 now.

### More realistic defaults

- **Product catalogs vary.** About twenty base names per category gave a
  3,200-listing catalog 120 distinct titles. Base names now combine with
  fictional brands and category-specific variants (size, colour, capacity,
  edition): 2,067 distinct titles for the same catalog.
- **An order's amount is price times quantity.** When a row has a quantity
  and references a parent with a price, the amount is derived, so the first
  JOIN to products agrees. Declared curves, roll-ups and formulas keep their
  values.
- **A story that names a missing entity says so.** "...12000 orders and
  order items" returned orders and nothing else, silently; it now warns that
  no table was built for order items.

### The stability policy

`STABILITY.md` sets out what Misata intends to guarantee from 1.0: semantic
versioning, batched releases with an **Output changes** changelog section,
declared outcomes and integrity holding across every minor release, rows
byte-identical within a minor series, and a two-minor deprecation window. It
is adopted with this release.

### Story counts that name a table are honoured

"An ecommerce shop with 3000 customers, 500 products and 12000 orders" came
back with 600 products and a warning that "500 products" had no effect,
although the parser had built a products table. An explicit count now sets
the row count of the table it names, through plurals, two-word names ("order
items") and a few synonyms (receipts and purchases for orders, clients and
buyers for customers). Unique key ranges widen to fit. A count for a table
the parser did not build ("40 stores") still gets the warning.

## [0.9.6.60] - 2026-09-28

### The "Never Use Faker Again" Release: Text Realism & Vertical Supremacy

Faker was built for 2012 mock unit tests: blind, independent, row-by-row iteration with no concept of relational integrity, zero physical or temporal consistency, and Latin placeholder gibberish ("Lorem Ipsum"). In 2026, building AI agents, modern database pipelines, or real-world analytics with Faker yields broken foreign keys, nonsensical geography, temporal paradoxes (`created_at > deleted_at`), and unconvincing demos.

Misata 0.9.6.60 makes Faker completely obsolete with:

- **Cross-Vertical Text Realism Engines**: Replaced repetitive canned strings and static templates with domain-specific combinatorial microtext generators and deep vocabulary pools across 15+ real-world industry domains.
  - **B2B SaaS & Tech Support**: Dynamic multi-line customer support ticket subjects, issue descriptions, resolution notes, and agent closing summaries.
  - **E-Commerce & Retail**: Dynamic category-conditioned product descriptions (electronics, apparel, home, beauty, industrial, software) reflecting real specs, materials, and features; authentic return reasons.
  - **FinTech & Banking**: Bank statement descriptors, transaction memos, wire remittance identifiers, and AML audit reasons.
  - **Healthcare & Clinical**: Chief complaints, clinical progress (SOAP) notes, discharge instructions, dosage schedules (`TID`, `QID`, `PRN`), and HIPAA-safe patient profiles.
  - **Logistics & Delivery**: Authentic delivery instructions, gate codes, loading bay notes, and structured secondary unit addresses (Apt, Suite, Bldg, Fl).
  - **Operations & Systems**: Real system exception logs, deadlocks, HTTP 504 timeouts, churn reasons, and audit log justifications.
  - **Customer UGC**: Sentiment-aligned reviews provably locked to 1-to-5 star ratings.
- **Public `misata.enrich_text()` API**: A drop-in function to enrich pandas DataFrames, Series, or sequences with domain-authentic text in a single call with automatic semantic column inference.
- **100x-500x Vectorized Performance vs Faker**: Replaces Faker's slow Python `for` loops (5,000–15,000 rows/s) with vectorized NumPy-accelerated engines delivering 500,000 to 16,000,000 rows/second with deterministic seed reproducibility.
- **Zero Orphan Foreign Keys & Full Relational Topology**: Strict topological DAG ordering, time-series outcome curves, and cross-column mathematical coherence (`subtotal + tax = total`, `start_date < end_date`).

## [0.9.6.59] - 2026-09-16

### GCC locale support, and the Dubai bug it exposed

Five new Gulf locale packs: `ar_QA`, `ar_AE`, `ar_KW`, `ar_BH`, `ar_OM`, each
with sourced salary, currency, national-ID, bank, and city data, and the
right Faker fallback (`ar_AE`, the closest Gulf Arabic name pool, for the
three states with no native Faker provider). Fixing the detector to add them
surfaced a real bug already in production: `ar_SA`'s keyword block included
`"uae"`, `"dubai"`, `"abu dhabi"`, so a story mentioning Dubai detected as
Saudi Arabia and got Iqama-format IDs and SAR currency. Split out and
regression-tested. 20 locales now, up from 15.

### Islamic finance: five primitives, one AAOIFI standard each

A new domain, each script a runnable, independently-verified example rather
than a docstring claim: **Murabahah** (Standard 8) checks
`selling_price = cost_price + profit_margin` exactly and a repayment schedule
with no interest signature anywhere. **Ijarah / Ijarah Muntahia Bittamleek**
(Standard 9) checks the lessor retains asset ownership through every rental
period, with a nominal, non-interest-shaped ownership-transfer price for
lease-to-own contracts. **Mudarabah** (Standard 13) and its Standard 40
pooled-account rule check the actual hard part: a non-negligent loss leaves
the managing partner's realized P&L at exactly zero, the opposite of the
symmetric split most synthetic generators default to. **Sukuk** (Standard
17) pays a Periodic Distribution Amount traced to a real underlying Ijarah
pool's rental income, never called "interest" or "coupon". **Takaful** keeps
the participants' fund and the operator's fund on separate ledgers that a
claim can never cross.

### Four story-parser bugs, found by checking the generated numbers

Existing unit tests passed on all four; none of them checked what the
simulator did with what the extractor returned, which is how they shipped.
A bare year sitting next to a quarter ("Q1 2026") was read as a target value,
so an outcome curve between two such mentions interpolated to ~2,026 dollars
across every month in between. A rate curve with no year named in the story
("churn rate rises from 2% in Q1 to 15% by Q4") only applied to the first
calendar year of a multi-year date column and flattened for every year after
it; fixed by resolving a no-year anchor as a recurring annual pattern
computed once over a 12-month reference curve, rather than replicating it
across a multi-year running-index axis where it bled between December and
the following January. `RATE_NOUN_MAP` matched a rate concept's one tested
word form ("cancelled") and missed its realistic siblings ("cancellation");
restructured to a `forms` list per concept, and along the way found that its
categorical `status`-column fallback was hardcoded to `true_value=True`,
silently overwriting a subscription's real status categories
(active/paused/trialing) with plain booleans.

### A status-column fallback now checks its own declared choices

Follow-on from the fix above: a rate concept resolving to a shared `status`
column used to match on column NAME alone, so a fintech story asking about
"cancellation" matched `accounts.status` (real choices: active/frozen/closed)
purely because it was the first column named `status` the schema built, and
injected a `cancelled` category that column never declared. It now checks
the override value is actually one of that column's own choices before
matching.

### Every envelope directive can now nest inside its own table

`__correlations__` has always been written nested inside the table it
describes. Every other directive — `__group_shares__`, `__waterfalls__`,
`__lifecycles__`, and the rest — was silently top-level-only: nesting one
inside its table (the natural thing to try, by analogy) neither raised nor
warned, and generated a completely different, wrong result. Caught by
checking `docs/reference/declarations.md`'s own group-shares example
(0.5/0.3/0.2) against measured output and getting 0.41/0.26/0.34 back with
no error. Fixed generally: a directive nested in its table is hoisted to the
schema's directive list with `"table"` inferred from context, for every
directive, and the published JSON Schema (`misata lint`) now accepts the
same placement it used to reject.

### Silent failures for five more declaration types, made loud

`docs/reference/declarations.md` documents 29 declaration types. Plain
English has no extractor at all for eight of them — correlations,
constraints, lifecycle/state-machine, waterfalls, anomaly injection,
conditional columns, joint distributions, graph motifs — and unlike a
dropped row count, most of their trigger phrases ("age correlates with
salary") carry no digit, so the existing unhandled-claims warning never saw
them either: not just unhandled, undetectable as unhandled. Five of the
eight now warn by name when their jargon appears with no matching
declaration (correlations, waterfalls, joint distributions, graph motifs,
anomaly injection); the other three were judged too generic in ordinary
phrasing ("cannot", "flows from X to Y", "depends on") to gate a warning on
without flooding unrelated stories with false positives.

2,319 tests green.

## [0.9.6.53] - 2026-09-10

### The MCP server proves the data, not just the joins

`generate_from_schema` and `generate_dataset` already returned a foreign-key
integrity report. They now also fold a coherence score (0-100) and its findings
into the response: backwards timestamps, totals that do not reconcile with their
inputs, geographic fields that disagree, near-constant columns. A low score
means the schema is missing realism structure, not that rows need patching, and
the tool description says so, so an agent reads it and revises the schema
instead of accepting the data. When a `__domain__` is declared, domain
validation (physiologically or financially impossible values) runs in the same
call and comes back as `domain_validation`.

Two new tools expose what was previously CLI-only. `audit_dataset` runs the
coherence audit on any folder of CSVs, so an agent can check data it generated
in an earlier step, data a user built by hand, or another tool's output.
`validate_domain` does the same for domain value ranges, and unlike the library
call it refuses an unknown domain outright rather than returning a hollow
"passed".

### The schema tool teaches the full declaration vocabulary

`generate_from_schema`'s description covered `__outcome_curves__` and
`__rate_curves__` but not `__group_shares__`, `__waterfalls__`,
`__stock_flows__`, `__lifecycles__`, schema-level `__missingness__`, or the
`__duplicates__` / `__typos__` / `__outliers__` trio. An agent could not reach
for a capability it was never told about. All are documented now, with a pointer
to the full reference for the rest.

The module docstring and the desktop-bundle manifest said "six tools". It is
nine.

## [0.9.6.52] - 2026-09-06

### A model override can no longer cross providers

Found in production. A deployment carrying `MISATA_MODEL=llama-3.3-70b-versatile`
from a Groq setup switched its provider to Mercury, and that Groq model id went
straight to Inception, which answered 400 and listed the five models it serves.
Schema design was down, and the settings page read
`Platform - mercury - llama-3.3-70b-versatile`: the mismatch printed plainly and
still not noticed, because nothing in the path treated it as wrong.

The override is global and models are not. A provider row may now declare the
models it serves, and a model outside that list falls back to the provider's
default with a warning naming both. Only providers that publish a catalogue are
policed: Groq ships new ids constantly and an allowlist there would age into a
blocker.

Mercury's list comes from Inception's own 400 rather than from documentation:
`mercury`, `mercury-2`, `mercury-coder`, `mercury-coder-small`, `mercury-small`.

2,186 tests green.

## [0.9.6.51] - 2026-09-06

### Every declaration now refuses early and is re-checked after, and three silent defects are gone

The rule the docs have always stated, that a capability earns a place only if
it can be declared and verified, was true of 7 of 24 declarations. Seventeen had
no pre-generation refusal, five had no post-generation audit, and
`joint_distributions` had neither despite shipping in 0.9.6.48. All 24 keep it
now, and `misata/registry.py` plus a contract test hold the floor so it cannot
quietly stop being true.

The failure was structural. Feasibility lives in one module and the audit in
another, each a growing pile of hand-written functions, with nothing relating
either to the list of declarations they cover, so a declaration could be added,
wired, documented and released with neither half. The registry is the join: a
refusal naming a function that does not exist fails, an audit naming a kind the
audit never reports fails, and a declaration the engine accepts but the registry
omits fails.

**Behaviour change.** A declaration the parser cannot build is now refused
rather than skipped with a warning. This reverses a decision from 0.8.1.11,
which chose to skip because a frontend can easily get one curve wrong and losing
all output is the wrong failure. The output was not the thing being lost: a
skipped directive means generation runs, data is emitted, and the property the
caller declared is absent. `strict=False` still generates every row, and each
half has a test.

### Three defects found by combining guarantees rather than trusting them

- **Declared duplicates orphaned the rows that pointed at them.** `duplicates`
  on a parent table overwrote whole rows including the primary key, so 3,000
  customers held 2,970 distinct ids and 211 orders were orphaned, against a
  guarantee stated without qualification. The default now protects the primary
  key, any unique column, and anything another table references. It is also the
  better fixture: a real duplicate record is the same entity under a different
  surrogate key, which is what a deduplication step is asked to find.
- **Region-correct naming was broken in every locale but `en_US`.** A column
  declared `semantic: person_name` came back "Business" under `ja_JP` and
  `de_DE` while cities localised correctly, because a guard written to catch an
  LLM mislabelling a lookup table was overruling an explicit declaration. The
  flat dict form dropped `locale` entirely. `ja_JP` now gives 石井 翔太 in Sapporo.
- **The DAG audit accused `graph_motifs` of the cycles it was asked to create.**

### Faster

Lexicon composition now draws once per pattern instead of once per value.
`person_name` goes from 7,418 values a second to 565,154. A 1.1M-row two-table
schema with an exact revenue curve and exact group shares goes from roughly
69,000 rows a second to 914,000.

### Also

`misata lint` reports every feasibility conflict, so it answers the question it
claims to; lint and generate disagreed before. Mercury 2 joins the LLM provider
table for schema design. Every refusal's stated remedy is executed in a test, so
a refusal is a door rather than a wall.

2,178 tests green. 44 of 44 documented examples run.

## [0.9.6.50] - 2026-09-05

### Vocabulary that grows with the table, and joint margins that hold at once

Four releases folded into one. Graph motifs shipped separately in 0.9.6.46;
everything below has been sitting on main unreleased.

**Generative lexicons.** A text column used to draw from a fixed pool, so a
30,000-row vessel column repeated "Plus" for most of it. `semantic:` now names
what a column means, and a lexicon answers for that meaning: a small head of
real high-frequency values drawn with Zipfian weight over rank, plus
composition over morpheme slots for everything past the head. The spec is a
few dozen lines and ships with the data, so a reader who knows the domain can
correct it (tankers take MT, not MV). One spec per semantic type is what makes
a cross-type collision impossible rather than unlikely.

`effective_capacity()` is the number that matters, not the raw product. A
pattern drawn 4% of the time contributes 4% of the draws however many values
it can form, so a corpus duplicates at the rate of the pattern that saturates
first. Raw capacity overstates by up to 300x. Feasibility refuses a column
whose declared row count exceeds what its lexicon can actually carry, before
generating anything, and it uses a per-type `rows_per_distinct` to do it:
clinical coding genuinely concentrates on a handful of procedures, so 30,000
rows over a few thousand distinct values is what real data looks like, while
30,000 customers sharing 2,000 names is not.

Region-aware naming is untouched. Locale-sensitive types are marked as such
and the locale pack keeps them, so `ja_JP` still returns 鈴木 くみ子.

**Surnames compose in the tail.** A provider's thousand-name list puts a
hundred people per surname in a hundred-thousand-row table, which is a tell
that no amount of value-level variety hides. Composed forms now fill the tail,
inside one naming tradition, because crossing traditions turns composition
into nonsense rather than into a rare name. Surname stock goes from 1,000 to
1,287. Morphemes join the way English orthography joins them: Hart plus ton is
Harton, Anders plus sson is Andersson with two s and never three. Twelve of
two hundred and sixty pairings were wrong before that rule, which is why every
pairing is enumerated in a test rather than sampled. The elision applies only
where two morphemes actually meet, because the same rule over a whole string
turns Bell into Bel.

**Joint satisfaction (IPF).** Two declared margins used to be satisfiable one
at a time and silently inconsistent together. `joint_distributions` now solves
for the unique maximum-entropy table consistent with every declared margin,
via iterative proportional fitting, and refuses up front when the margins
cannot all hold. Two-way tables integerise with both margins exact, which is
always solvable; three-way and above preserve the grand total exactly and say
so rather than implying more.

**Review prose.** Aspect sentences were twenty-two hand-written strings, which
is why half of any twenty thousand reviews were byte-identical to another one
against a docstring claiming tens of thousands. Aspects now compose within a
topic, subject and predicate drawn from the same pool so they always agree,
and the row's own entity is woven into the prose. Duplicate rate over 8,000
rows goes from 49.9% to 0.21%; word stock over the same table goes from 285 to
1,070 and rises with the entity column rather than being capped by the grammar.

Three defect classes fixed on the way, all found by enumerating every
reachable pairing rather than reading samples:

- Clause capitalisation. Whether a clause starts a sentence depends on the
  template that placed it, so every mixed review read "That said, The quality
  feels flimsy." Clauses are stored lowercase and one pass capitalises whatever
  actually ended up first, after the whole string exists, which is the only
  place the answer is known.
- Self-contradicting contrasts. Two independent draws that both named the
  subject produced "X feels nothing like the photos. To be fair, X feels
  genuinely premium." One side of a contrast names the subject now.
- Articles. "the" is correct before a product and wrong before a company, and
  the grammar cannot tell which the column holds, so it uses neither.

**What is not claimed.** Prose vocabulary does not reach the Heaps exponent of
natural English (0.45 to 0.60) and cannot. That exponent comes from an open
world of proper nouns, numerals and misspellings; a column drawn from a finite
universe saturates, measuring 0.157 over 100,000 rows. Reaching the band would
mean minting non-words, which is a worse column than the one it replaced. The
property actually claimed, and tested, is that prose word stock is a function
of the table rather than a constant of the grammar.

2,017 tests green.

## [0.9.6.18] - 2026-08-19

### The library now points at Studio, once

Thousands of installs a month had no idea a browser version existed, and the
browser version could not be found by the people most likely to need it for a
colleague. The two lived in separate universes.

After a successful `misata generate`, the CLI now prints one line:

    Need this without writing Python, or a set to hand a colleague?
    https://misata.studio

Once per machine, ever. Suppressible with `MISATA_NO_HINTS=1`, and it says so.
Wrapped so an unwritable home directory can never fail a generation, because a
hint that breaks a run is worse than a hint nobody sees.

Suggested by a stranger who read the site and pointed out that an MIT library
which will never convert directly should at least point somewhere.

1,784 tests green. Gauntlet 126/126, Warren 110/110, Ledger 48/48.

## [0.9.6.17] - 2026-08-19

### The MCP server told agents "verified" when it had checked nothing

A fifth hand-rolled copy of the integrity rule lived in `misata/mcp/server.py`,
carrying the same defect as the four already found:

    "verified": all(v["intact"] for v in verification) if verification else True

A single-table schema, or one whose relationships did not resolve, came back
`verified: true` having checked nothing. That is worse here than on any other
surface, because an agent relays it to a person as fact and the person never
sees the response.

It now calls `misata.compat.verify_integrity`, the library's own verifier, and
reports a `status` alongside the boolean: `verified`, `failed`, `incomplete`, or
`nothing_to_verify`. An agent can tell "checked and clean" apart from "there was
nothing to check".

### It also reported the wrong version of itself

The handshake said `misata 1.29.0`, which is the version of the `mcp` library.
No release of Misata has ever had that number. FastMCP takes no `version`
argument, so the low-level server fell back to the library's, and anyone reading
it had no way to tell which engine they were talking to or report a bug against
the right one. It now reports Misata's own version.

Found by installing `misata[mcp]` from PyPI into an empty virtualenv and driving
the server over stdio the way a client does, rather than by reading the code.

1,779 tests green. Gauntlet 126/126, Warren 110/110, Ledger 48/48.

## [0.9.6.16] - 2026-08-19

### A curve longer than a year crashed

Building a star schema for the dataset gallery, a two-year revenue curve:

    curve_points:
      - {month: 1,  target_value: 820000}
      - {month: 24, target_value: 1480000}

raised `ValueError: month must be in 1..12, not 24` and took the whole
generation down.

`month` in a curve point counts from the curve's start, and it was being passed
straight into `pd.Timestamp(month=...)`. Anything past month 12 was
unrepresentable. A two-year revenue curve is an ordinary thing to declare.

It now offsets from `start_date`, so month 13 of a curve starting in January is
the following January, and month 1 of a curve starting in July is July.

Fourth time in a row that using the language on a shape it had not been used on
found a defect the suite could not. The star schema also exercised four
dimensions joining one fact table, and the feasibility check correctly refused
to generate until all four relationships were declared rather than inferring
two of them and leaving two keys unresolvable.

1,775 tests green. Gauntlet 126/126, Warren 110/110, Ledger 48/48.

## [0.9.6.15] - 2026-08-19

### "through" was detected as an HR system

Testing prompts for a demo video, this one:

    An e-commerce store: customers, products, orders and order items,
    GMV rising through 2025 with a Black Friday spike

produced **departments, employees and payroll**.

The HR domain has the keyword `"hr"`, and domain detection matched keywords by
raw substring. The word **through** contains "hr". So did "three",
"throughout", "shrinking" and "chrome", which means "a store with three tables
of customers and orders" generated a payroll system.

Column-name inference was made token-aware after exactly this class of bug. The
domain detector was still scanning substrings, and a two-letter keyword makes
that catastrophic rather than merely sloppy.

Matching is now anchored to a word start. The right edge stays loose for
keywords over three characters, so `pharma` still finds "pharmaceutical" and
`employee` still finds "employees", while `cro` no longer claims
"crowdfunding". Anchoring both edges was my first attempt and it broke the
one-sentence pharma CRO case, which is why the rule is asymmetric.

1,770 tests green. Gauntlet 126/126, Warren 110/110, Ledger 48/48. Documented
examples 42/42. API probes 13/13.

## [0.9.6.14] - 2026-08-19

### A declared primary key was not unique

Writing a demo schema and checking it in DuckDB rather than trusting the run:

    customers: 2000 rows, 142 distinct customer_id

One id appeared forty times, in a column declared `primary_key: true`.

`primary_key` was not in the YAML loader's set of structural keys, so it fell
through into `distribution_params`, the column kept its default **normal**
distribution, and the key collided with itself. The dict path had always
honoured it, so the same declaration meant different things depending on which
loader read it.

The part worth sitting with: **integrity still reported clean.** An orphan check
asks whether a child's value exists in the parent. It never asks whether the
parent's key is unique. So a dataset with a duplicated primary key passed
verification and printed a green badge.

Anyone who wrote a YAML schema with a primary key has data with duplicate keys.
Regenerate.

### A declared template produced generic filler

The mirror image, on the other loader. `template` and `variables` were missing
from the dict path's enumerated passthrough, so:

    {"type": "text", "template": "{colour}-{animal}", "variables": {...}}

returned `"The team submitted the remaining documents; awaiting response."`
instead of `"red-fox"`. That path is the one the Studio API uses.

### Both loaders stopped enumerating

The cause, both times, was an allowlist of keys to pass to the engine that
somebody forgot to extend. The YAML loader had already been bitten three times
and fixed by inverting: name the keys you consume, pass the rest through. The
dict path now does the same, so a new generator feature reaches the engine on
the day it lands rather than the day somebody remembers the list.

`tests/test_entry_point_parity.py` checks all twenty column declarations
through both doors on every push, and asserts neither loader has gone back to
an allowlist. Both of these bugs were found by hand, days apart. The next one
gets found by CI.

1,760 tests green. Gauntlet 126/126, Warren 110/110, Ledger 48/48. Documented
examples 42/42. API probes 13/13.

## [0.9.6.13] - 2026-08-18

### A declaration is honoured, or it is refused. It is never substituted.

I pointed a new probe at the live Studio API and sent it what a caller would
actually write:

    {"country": {"type": "category", "categories": ["US", "UK", "DE"]}}

The column came back holding Australia, Brazil and Japan. The response said
`ok: true` and `integrity.verified: true`.

`category` is not a type Misata knows. `categorical` is. The unknown name fell
through to text, and semantic inference then filled the column from its own
name, which for a column called `country` produces country names. Plausible
enough that nobody would look twice, and wrong in the one way that matters: the
caller stated three values and got none of them.

Unknown types are now refused, with the near miss named:

    unknown column type 'category'. Did you mean 'categorical'?
    Known types: boolean, categorical, date, datetime, ...

An explicit declaration also now beats the semantics of the column name, so
`{"type": "categorical", "choices": [...]}` on a column called `email` yields
those choices and not email addresses. Guessing from a name is a fallback for
when nothing was said, not an override for when something was.

1,719 tests and three conformance suites missed this because they all speak the
engine's internal dialect. `tools/studio_stranger.py` speaks the API's, and
runs in CI on every push.

### `name` and `seed` in a dict schema did nothing

Both keys are in the published JSON Schema and both are honoured by the YAML
loader. The dict path read neither, so the same document produced a named
dataset one way and "Imported schema" the other, with different bytes. It also
warned `Skipping non-dict entry for table 'name'`, which reads as the caller's
mistake when they did exactly what the docs say.

The test is now the value and not the key, so a table may still be called
`name` or `seed`: `name: "sales"` is metadata, `name: {...columns...}` is a
table. A malformed table still warns, and now says what was wrong with it.

### Failure modes that change the data, and units that differ from each other

Shipping the machine-degradation dataset meant reading it as a hostile
reviewer, and two things in it would not have survived that.

`failure_mode` was a label. Every unit degraded identically and then got a
mode name stapled on, so a model predicting the mode from the sensors had
nothing to learn. `accentuates` gives each mode a signature: heat degradation
drives temperature, tool wear drives wear.

Sensors correlated 0.83 to 0.96 with each other, because every unit followed
the same curve. `unit_variation` gives each unit its own susceptibility per
measurement, which is what a fleet looks like. Now 0.65.

## [0.9.6.12] - 2026-08-14

### Units that wear out, with a remaining-life label that is exact

Every primitive until now drew each row independently. That is right for orders
and payments and wrong for equipment, because a machine has a history. In AI4I
2020, the most used public predictive-maintenance dataset, tool wear is as
likely to fall as to rise between consecutive readings of the same machine
(correlation with time: -0.024) and there is no remaining-life label at all. A
dataset for predicting failure in which nothing progresses toward failure is a
classification exercise in a prognostics costume.

`degradations` declares the **failure time**. Each unit draws a life, damage
accumulates toward it, and the measurements follow the damage, so remaining
useful life is exact by construction rather than annotated afterwards. One row
per unit per cycle; the row count is the sum of the drawn lives, because a unit
that lives 300 cycles has 300 readings.

    degradations:
      - table: readings
        units: 100
        life_mean: 220
        life_std: 45
        responses:
          - {column: tool_wear_min, baseline: 0, at_failure: 250, monotonic: true}
          - {column: vibration_mm_s, baseline: 0.8, at_failure: 5.2, shape: exponential}

`monotonic` exists because material does not come back. Measurement noise alone
made wear decrease on about a third of consecutive readings, which is precisely
the criticism aimed at AI4I, so a cumulative quantity has to say it is one.

`misata.degradation.defect_frequencies` computes a rolling-element bearing's
fault frequencies from its geometry and shaft speed. Nothing there is fitted:
for the SKF 6205-2RS at 1797 rpm it returns BPFO 107.36 Hz, the published value,
and a test pins it.

`verify()` re-derives the guarantees from the produced rows rather than trusting
the generator, in the same spirit as the conformance suites.

Measured on a 100-unit fleet: wear rises on 100% of steps and correlates +0.949
with cycle, vibration correlates +0.93 with damage, and a model trained on 80
units predicts remaining life on 20 unseen units with 12.0 cycles of error
against 58.3 for guessing the mean.

What this is not: a validated model of a specific bearing, spindle or pump. The
damage law is a simplified lumped model. The claim that holds is that the labels
are exact and the trajectory is declared, not that the physics is faithful.

## [0.9.6.11] - 2026-08-14

### Declared text became generic text, and hex patterns had no letters

**The column parser passed through sixteen parameter names. The engine reads
over fifty.** Everything not on that list was accepted by the file and thrown
away. `templates` and `variables` are the ones that hurt: a column declared to
produce `[SubsPlease] Show - 05 (1080p) [A1B2C3D4].mkv` silently produced
"VP of Marketing" instead, because the templates never survived the file they
were written in. `null_when`, `exact_incidence`, `quantiles`, `zipf_exponent`
and twenty-odd others went the same way.

Three separate defects this week were one enumerated list missing one key, so
the parser no longer enumerates: it consumes the ten structural keys it handles
itself and carries everything else into `distribution_params`. Inverting is also
the safer direction, since an unrecognised key is ignored by the engine while a
dropped one is a declaration that does nothing behind a file that still looks
authoritative. A test asserts the inversion holds.

**A character class with two ranges only honoured the first.** The class body
was matched by substring, "A-Z" then "a-z" then "0-9", first hit wins. So
`[0-9A-F]` contains "0-9" and produced digits only: an info hash, a colour, any
hex pattern never emitted a letter, and `[A-Za-z0-9]` was uppercase-only. Class
bodies are now expanded into their actual members, every range plus every
literal.

Both found while writing a spec for a real project rather than a fixture: the
first because release names came out as job titles, the second because a
40-character info hash came out as 40 digits.

## [0.9.6.10] - 2026-08-14

### Two declarations that loaded empty and did nothing

Both found by writing a spec against a real project's schema rather than a
fixture. In each case the YAML parsed, `misata lint` was clean, generation
succeeded, and the thing the user declared simply did not happen. That is worse
than an error, because the file looks authoritative afterwards.

**`unique` on a foreign key.** The `foreign_key` branch of the column parser
built its `Column` from the column name alone, discarding `unique`, `nullable`,
`description` and `references`. `unique: true` on a foreign key says the
relationship is one-to-one; dropping it means the key is drawn with replacement
and the database rejects the insert on its own index. Found on a schema where
`grabs.wanted_item_id` is UNIQUE, one grab per item.

**Every field of a `when_then`.** `_parse_constraint` enumerated the fields of
four constraint types and dropped the rest, so a `when_then` written in YAML
loaded with `when_column`, `when_op`, `when_value`, `then_column` and `then` all
None. The constraint was present, named, and inert: the engine produced 40 rows
whose status was `imported` next to a populated `last_error`, which is exactly
the contradiction the declaration exists to prevent. Ledger and parent-comparison
constraints were losing their columns the same way.

Enumerating fields is what caused this, so the parser no longer enumerates: it
takes every field the model defines, and **raises on any field it does not
recognise**. A typo in a constraint used to be a silent no-op and is now an
error naming the valid fields. `table:` stays allowed as routing.

## [0.9.6.9] - 2026-08-14

### A composite UNIQUE constraint never left the database

Seeding a real application's schema failed on

    UNIQUE constraint failed:
      quality_profile_groups.profile_id, quality_profile_groups.group_name

`UNIQUE (a, b)` constrains the pair. 0.9.6.7 taught introspection to read
single-column UNIQUE constraints and deliberately skipped the multi-column ones,
because marking each member individually unique would be a stricter schema than
the database declares. The right target already existed: the engine has had a
`unique_combination` constraint type since the Prisma importer, and introspection
had simply never emitted it.

Both dialects now do. Postgres reads them from `information_schema` in
constraint-column order; SQLite reads multi-column unique indexes via
`index_list`. Six were found in the one schema tested, on shapes any application
has: `(provider, provider_id)`, `(series_id, kind, number)`,
`(series_id, normalized_title)`.

Found by applying another project's 22 real migrations into SQLite and seeding
the result, rather than by writing a fixture. That database now seeds 455 rows
across seven tables with six foreign keys re-queried afterwards and zero orphans.

## [0.9.6.8] - 2026-08-10

### A declared locale did nothing on every surface except the CLI

`from_dict_schema` dropped the whole `realism` block, and `locale` with it. A
schema asking for Japanese names returned American ones, no error, no warning.
Since the API, Studio and every YAML path load schemas through this function,
the CLI was the only place a locale ever worked.

Our own `schema/misata.schema.json` publishes `locale` as a top-level key, and
that file ships to SchemaStore, so editors have been autocompleting people into
a setting the engine ignored. Both spellings now work: top-level `locale`, and
`realism.locale` where it lives internally. An explicit `realism.locale` wins.
A malformed realism block now raises instead of being discarded, for the same
reason `noise` does.

`rows` at the top level was ignored too, and is now the default for tables that
do not state their own. An explicit `row_count` argument still beats it.

### Localised data was not reproducible

Wiring locale up exposed a worse bug behind it. Faker keeps its own random
number generator and nothing ever seeded it, so two runs of the same schema
with the same seed returned different names. Reproducibility is the one promise
everything else here rests on, and for any schema with a locale it did not
hold. It went unnoticed because a declared locale never reached the generator
in the first place.

The faker instance is now seeded from the run's own seed, drawn at construction
so it does not depend on when a localised column is first reached. `seed_instance`
rather than the class-level seed, since the locale registry hands out shared
instances and seeding the class would reach across every other one in the process.

### `events` was accepted and dropped

A declared scenario event, the thing that puts a Q4 surge or a crash in the
data, was parsed off the schema and thrown away by the same loader. It is now
read and applied, and the known-gaps list in `misata.compat` is empty.

To stop this recurring, `misata.compat` names every top-level key it handles,
plus the ones it knowingly does not, and `tests/test_schema_contract.py` checks
that list against the published JSON Schema. A key added to the schema and not
wired up now fails a test instead of silently doing nothing. That check found
`events`, which is still accepted and dropped, and is recorded as a known gap
rather than left to be rediscovered.

### `from_ddl` could not read the most ordinary schema in SQL

Handing it a plural table with a singular primary key, which is most tables
ever written, produced a schema that refused to generate:

```sql
CREATE TABLE customers (customer_id INT PRIMARY KEY, name VARCHAR(80));
```

The rule that treats a `<thing>_id` column as a foreign key fired on the
table's own key. It guarded against `customers_id` and `id`, but the column is
`customer_id`, so `customers.customer_id` was read as a reference to a
`customer` table that nobody had written. The relationship was then dropped for
naming an unknown table while the column stayed typed `foreign_key`, and
validation failed with a fix the caller could not apply, because it named a
parent table that does not exist.

Three changes:

- A column that is part of the table's primary key is never inferred as a
  foreign key. Inline `PRIMARY KEY` and table-level `PRIMARY KEY (a, b)`,
  including the named `CONSTRAINT ... PRIMARY KEY` form, are all read.
- A guessed parent is matched against the plural tables that actually exist, so
  `category_id` finds `categories` and `company_id` finds `companies`, and the
  relationship points at the parent's real key rather than assuming `id`.
- Any column still typed `foreign_key` once invalid relationships have been
  dropped is demoted back to a plain column. An unresolvable reference now
  costs you the relationship, not the whole schema.

Explicit `REFERENCES` and `FOREIGN KEY` constraints are untouched. If one names
a table that is not in the DDL it is still dropped with a warning, since that
is the author's error and not ours to reinterpret.

`from_ddl` had a single test before this release, which is how it stayed broken.
It now has sixteen.

## [0.9.6.7] - 2026-08-04

### Seeding a Rails, Laravel or Django database failed on a unique column

`misata seed` against an ordinary Rails-shaped schema died on

    duplicate key value violates unique constraint "tags_name_key"

Three defects, one after the other, all on the most ordinary schema shape there
is: `email`, `slug` and `name` columns with a `UNIQUE` constraint.

**A UNIQUE constraint is not a PRIMARY KEY.** Introspection read only primary
keys, so `name varchar UNIQUE` came back as an ordinary column. Both dialects
were wrong in their own way: Postgres never queried `constraint_type = 'UNIQUE'`,
and SQLite's `PRAGMA table_info` does not report it at all, so unique indexes are
now read via `index_list`. Single-column constraints only, because a UNIQUE over
(a, b) constrains the pair rather than either column.

**The text generator checked `unique` last.** Four branches return before it
(reference pools, conditional vocabularies, capsule vocabularies, patterns) and
each ignored it, so a column drawing from a finite pool of company names
collided as soon as the row count approached the pool size. Uniqueness is now
enforced in `generate_column`, the one function every column passes through, so
a branch added later cannot route around it. Values are tracked across batches,
because a table generated in several passes must be unique over the table rather
than within each chunk.

**A realism pass then reintroduced the duplicates.** `_fix_email_from_name`
derives the address from the person's name, which is correct (a mismatched name
and email is the loudest tell that data is fake) and which collides whenever two
rows draw the same name. Uniqueness is re-applied after every pass has run.
Deduplication keeps the shape: an email stays an email.

Found by seeding a Rails-shaped Postgres schema (bigint ids, timestamps, a join
table) rather than the project's own fixtures. It now seeds 5,300 rows across
five tables with all five foreign keys verified and zero orphans.

## [0.9.6.6] - 2026-08-04

### The docs are now executed, not just written

Nine defects shipped in two days, every one on a path the documentation tells
people to take, none caught by 1,645 tests. The tests drive the internal Python
API; the docs describe a command line and a YAML file. They had drifted into
describing two different products, and the only people finding out were the ones
who left without filing an issue.

`tools/stranger.py` extracts every fenced example from README and `docs/` and
runs it. `--clean` builds the wheel and installs it into a fresh virtualenv,
which is the mode that matters: an editable install from inside the repo is
exactly what hid the MCP server's missing extra in 0.9.6.1. A CI job runs it on
every push.

First run found four more, all confirmed by hand:

- `misata preview` does not exist and never has. Documented in `quickstart.md`
  and `validate.md`; the command is `misata parse`, and it takes the story as a
  positional argument rather than `--story`.
- `misata generate --format parquet` is documented with four output formats.
  There is no `--format` option.
- `misata template <name> --rows N` does not exist. The flag is `--scale`.
- The example on the page teaching schema validation does not validate: `values`
  should be `choices`, there is no `email` column type (it is `text` with
  `text_type: email`), and tables are a mapping rather than a list.

42 of the 69 example blocks are executable and all 42 now pass. The other 27 want
a database, an API key or a file the docs do not ship, and are reported as
skipped with the reason rather than quietly passing.

Two notes on the harness itself. It only runs allowlisted commands, because a
markdown file is not a trusted script. And `pip install "misata[extra]"` lines
are checked against the real extras in `pyproject.toml` without running pip,
which is the specific check that would have caught 0.9.6.1.

## [0.9.6.5] - 2026-08-04

### The documented spelling of an outcome curve crashed

`curve_points[].period` is documented in the published JSON Schema as a string
label such as `'2024-01'`, and it is a required property. The fact engine's sort
key called `int()` on it. So the one spelling the schema demands was the one
that could not run:

    ValueError: invalid literal for int() with base 10: '2025-01'

raised from inside a sort comparator, on the feature Misata exists for. Integer
labels worked, which is why every suite stayed green: the tests and benchmarks
use `month`, `index` or bare integers. Nobody had run the documented form.

Period labels are now ordered whatever spelling they arrive in. ISO labels sort
chronologically as text, so they sort as text; numeric labels still sort
numerically; and the keys are uniform 4-tuples, because a key that is sometimes
`(int, int)` and sometimes `(int, str)` raises `TypeError` the moment two points
disagree. Regression tests cover ISO labels, out-of-order points, numeric
labels, and a mix of numeric and text in one curve.

Found by writing a schema from the JSON Schema rather than by copying an
existing example.

## [0.9.6.4] - 2026-08-03

### The scaffold did not generate

`misata init` writes a starter `misata.yaml` whose own comment says to run
`misata generate` next. That refused: the template's country probabilities summed
to 0.85, and generation requires 1.0. The first two commands a new user runs, in
the order the tool tells them to, ended in a stack trace.

`misata lint` called the same file clean, because it never ran the validation
generation runs. Lint's entire promise is "will this generate?", so it now asks
that question, reports anything blocking as an error, and exits non-zero. A test
asserts lint and generate agree, and another guards every probability list in
the scaffold.

### An agent skill

`skills/misata/SKILL.md` teaches an agent which entry point fits which request,
what is worth declaring, and when to refuse rather than guess. It also says not
to reach for `--truncate` unprompted, and to show a `--dry-run` plan before
writing to anyone's database.

`tests/test_skill.py` checks every command, flag and declaration key it mentions
against the running package. Written because the first draft claimed
`misata generate --from-project` (that flag is on `dbt-seed`) and a top-level
`rollups:` key (roll-ups are inferred, never declared). Both read perfectly
plausibly, and an agent acting on either would have reported Misata as broken.

## [0.9.6.3] - 2026-08-03

### `misata seed` never wrote a row to Postgres

Found by pointing it at a live database shaped like a Supabase project. The
whole test suite was green throughout, because it only ever seeded SQLite,
where none of the Postgres code runs.

**Nothing was inserted, and it said everything was.** The fast path called
`cur.copy(sql, buf)`. psycopg3's second positional argument is query
*parameters*, not data, and the return value is a context manager that has to
be entered before a byte moves. So the COPY wrote nothing and raised nothing,
the `executemany` fallback never fired, and the caller was handed the full row
count. `misata seed` reported "Seeded 4,025 rows" against empty tables.

**The verifier then agreed with it.** One unqueryable relationship raised, which
in Postgres aborts the transaction, so every remaining check failed too. The
failures were swallowed by a bare `except: continue`, leaving an empty report,
and `all([])` is `True`. The CLI printed "Every foreign key resolves in the
database" having checked none of them. A skipped check is now recorded as
skipped and never counted as a pass, the report distinguishes "what ran passed"
from "everything ran", and the success line states how many keys it actually
checked.

### Foreign keys that leave the schema

Every Supabase project has `public.profiles.id` referencing `auth.users.id`.
Introspection returned that as a relationship to a table called `users` that was
not in `public`, and the config was rejected outright, so `misata seed` failed
on essentially every real Supabase database.

Such a parent is now carried in the schema as read-only: its real keys are read
so children can reference rows that exist, and nothing is ever generated or
inserted into it. If it is empty the seed refuses and says why, because every
child row would violate its foreign key.

### A unique foreign key is one-to-one

`profiles.id` is both the foreign key and the primary key, so it has to be drawn
without replacement. It was drawn with replacement, and Postgres rejected the
insert on `profiles_pkey`. Uniqueness now outranks every weighting strategy, and
asking for more children than there are parents is refused with the arithmetic
rather than attempted.

Row counts inherit the same rule: a one-to-one child is capped at the parent's
row count, using the external table's real count where that is the parent.

## [0.9.6.2] - 2026-08-03

### The extension would not have started for a reviewer

`mcp` is an optional extra. `misata/mcp/server.py` had a try/except around its
imports written specifically to say so, and one import had escaped it, so a
plain install died on

    ModuleNotFoundError: No module named 'mcp'

naming a package the reader never asked for. Found by installing 0.9.6.1 from
PyPI into an empty virtualenv and following the bundle README literally, which
is what a directory reviewer does. Every `mcp` import now sits inside the guard,
and the error names the command that fixes it.

The bundle README and the submission dossier said `pip install misata`. They now
say `pip install "misata[mcp]"`, which is the one that yields a working server.

A structural test asserts no `mcp` import escapes the guard again; reading the
file was what missed it the first time.

### validate_yaml said yes to a schema generation refuses

`validate_yaml` exists to answer "will this generate?" and it was not asking the
question generation asks. Declare group shares of 0.6, 0.6 and 0.3 and it
returned valid: each share is a well-formed float in a well-formed mapping, so
the JSON Schema pass and the semantic pass both had nothing to object to. Only
the sum is impossible, and the feasibility check that knows this ran on the
generate path only. An agent got a green light and hit the wall one call later.

It now runs the same check, and passes the conflicts through whole, with the
sum that cannot hold and the suggested remedy, so the caller can repair the
schema instead of guessing what offended.

Found by running the reviewer script from `mcpb/SUBMISSION.md` against the
package as published, rather than against the working tree.

## [0.9.6.1] - 2026-08-02

Fourth-segment bumps from here. Six third-segment releases in a week made the
version number read as churn; the cadence is the same, the headline number stops
inflating.

### A desktop extension, ready to submit

`mcpb/` holds what Anthropic's Connectors Directory asks for: a `manifest.json`
declaring the seven tools and a privacy policy URL, a README whose Privacy
Policy section states plainly that the package contains no telemetry, and a
submission dossier with every portal answer drafted.

The manifest is checked against the running server by
`tests/test_mcp_server.py`, so it cannot drift into describing a connector that
no longer exists. That test caught this very release: the manifest said 0.9.6.1
while the package still said 0.9.6.

Nothing about the engine changed.

## [0.9.6] - 2026-08-02

### Every MCP tool declares what it does to your data

All seven tools now carry a `title` and an honest `readOnlyHint` /
`destructiveHint`. Six read and compute; `seed_database` is the only one that
writes, since it inserts into a database you point it at and can be asked to
truncate existing tables, and it is annotated accordingly.

This is a requirement for Anthropic's Connectors Directory, whose submission
portal groups tools by their declared behaviour and flags any that declare
neither. The honesty matters more than the listing: a client that trusted a
missing hint would be trusting the wrong thing.

## [0.9.5] - 2026-08-02

### The YAML loader accepts the names the rest of the language uses

`relationships:` in its dict form only understood
`parent`/`child`/`parent_col`/`child_col`. Every other surface, the Python API,
the JSON Schema, the dict path and every example in `LANGUAGE.md`, uses
`parent_table`/`child_table`/`parent_key`/`child_key` -- so the names a reader
naturally reaches for died on a bare `KeyError: 'parent'` with nothing to
explain it.

Both spellings now work, the long one also carries `partition_by`,
`min_children` and temporal eligibility (which the short form cannot express at
all), and a relationship missing a table gets a message naming what to write.

Found by generating a `schema.yaml` to ship inside the public sample datasets
and watching it fail to parse on a clean install.

## [0.9.4] - 2026-07-28

### Relationships describing the same edge are merged, not duplicated

A dict schema can describe one edge twice: inline on the column
(`foreign_key: {...}`) and explicitly in `__relationships__`. Only the explicit
form can carry `partition_by`, `min_children`, temporal eligibility or filters,
and the foreign-key generator takes the **first** relationship matching a
column. So a declaration could be silently shadowed by an inferred duplicate of
itself, depending on which happened to be built first.

`from_dict_schema` now merges them field by field, keeping whichever says more.
Found while wiring the studio canvas, which emits both.

## [0.9.3] - 2026-07-28

The three follow-ups named at the end of 0.9.2, and the four defects they
exposed on the way.

### A third shape: the Ledger

`benchmarks/ledger.py`, 48 assertions, awkward in two new ways.

**Bitemporal.** A fact has two independent time axes: when it was true
(`valid_from`/`valid_to`) and when the system was told
(`recorded_at`/`superseded_at`). `scd2` tiles one. The `Bitemporal` declaration
tiles both, independently, so a correction recorded today can restate last March
without destroying what we believed in between. Exactly one version is current,
system time hands over with no gap, and an as-of query at any instant returns
exactly one row per entity.

**Graph-shaped.** `DagEdges` keeps an edge *table* acyclic at any depth by
ranking nodes topologically and only ever drawing low rank to high. The forest
rule from 0.9.2 could not do this: it relies on insertion order, and an edge
table has none. `TransitiveClosure` does not generate a closure at all, it
computes one from the edges, because a closure that disagrees with its own edges
is exactly the defect.

Fifteen of the 48 assertions fail with the declarations removed. That control is
asserted in `tests/test_ledger_composition.py`, because a suite that passes with
the feature switched off is decorative.

### The composition audit

Every declaration is verified individually, and nothing checked that several on
one table compose. Four shipped defects had already come from precisely that:
the 0.8.8.5 roll-up overwriting a curve, `null_rate` undoing a `when_then`,
`TimeGrid` moving a timestamp behind causality, `EventLog` leaving a key in the
previous tenant. All four found by accident.

`misata.composition` looks on purpose. It reports which declarations write the
same column and in what order, and `misata lint` now shows it.

**It is deliberately static, and it says so.** The first version announced that
three declared null rates "will not hold" on a schema where all three held
exactly, because they had been chosen to match the lifecycle's weights. A static
reader cannot know whether the later pass happens to produce the same result, so
it reports the fact (who writes last) and leaves the outcome to the audit. Its
`PASS_ORDER` is read off `simulator.py` rather than remembered, after the first
attempt put `lifecycle` before `null_rate` and produced four confident false
positives.

### `typos` beyond categoricals

Restricted to declared `choices` in 0.9.2, which is what made it verifiable. It
now also accepts `pattern`: `choices` enumerates legal values, `pattern`
describes them, and Misata's pattern syntax is regex-shaped already, so it
doubles as the checker. A column with neither is still refused, because a typo
nobody can describe is unfalsifiable.

### Four defects found while doing the above

- **`[0-9]` in a pattern silently produced nothing.** The expander recognised
  `\d`, `[A-Z]` and `[a-z]`, and fell through to "literal" for everything else,
  emitting an empty string. `SKU-[0-9]{4}` came out as `SKU-`. Digit ranges and
  explicit sets like `[ABC]` now work.
- **The documented YAML form dropped every declaration added since 0.8.9.4.**
  There are two dict paths into `SchemaConfig`; 0.9.1 fixed
  `compat.from_dict_schema` and left `yaml_schema.load_yaml_schema` untouched, so
  a lifecycle written exactly as the docs show was parsed, validated, and
  discarded. All twelve declarations now load, with a test asserting the loader
  can produce every list field on `SchemaConfig`.
- **`null_rate` and `pattern` did not survive that loader either**, because the
  column parser's passthrough list never included them.
- **Resizing a closure table duplicated its primary key.** Recycling rows to fill
  a larger closure repeated their keys; unique columns are now rebuilt.

### Also

- Two new audit detectors: `bitemporal`, and `dag_cycle` / `closure_mismatch`.
- The Ledger is in CI beside the Gauntlet and the Warren. Three suites, 284
  assertions, all green, all with an empty `KNOWN_RED` and the mechanism intact.
- **`mcp` is pinned below 2.0.** mcp 2.0.0 removed `mcp.server.fastmcp` and took
  CI down on all four interpreters the day it shipped. The MCP server targets the
  FastMCP API as it exists in the 1.x line, so the bound is honest rather than
  defensive; it lifts when the server is ported. The import tolerates both 1.x
  layouts, and the tests skip rather than error when FastMCP is absent, because a
  dependency tidying its namespace should not fail an unrelated build.

## [0.9.2] - 2026-07-28

A second conformance suite, and the four declarations it forced.

The Gauntlet reached 126/126 in 0.9.1, which sounds like a finish line and is
actually a warning: a suite at 100% has stopped being able to find anything. So
this release starts by building a suite designed to be awkward.

### The Warren

`benchmarks/warren.py`: 10 tables, 110 DuckDB assertions, deliberately the wrong
shape. Multi-tenant, self-referential hierarchy, event-sourced state, two-hop
money. **It scored 83/105 on its first run.** Twenty-two failures, of which four
were my own schema's mistakes and the rest were real. Now 110/110, wired into CI
on the same `KNOWN_RED` contract as the Gauntlet, with `tests/test_warren.py`
enforcing it in pytest too.

### `partition_by` — the Fivetran bug, made unrepresentable

A foreign key that must resolve inside the child's own partition:

```python
Relationship(parent_table="projects", child_table="tasks",
             parent_key="project_id", child_key="project_id",
             partition_by=["tenant_id"])
```

Tenant isolation scored **0/12** before this existed. An ordinary foreign key
drawn from the whole parent table crossed the tenant boundary on 2,494 of 3,000
task rows. Named after the SQL clause on purpose: this is the defect confirmed in
`fivetran/dbt_stripe`, where a rolling total with no `partition by` reached
production because the test fixture had exactly one account.

It outranks every sampling strategy and composes with temporal eligibility rather
than replacing it. `min_children` learned it too, so coverage cannot re-open the
leak.

### Self-referential keys form a forest

Two defects, both found by the Warren:

- **Cycles.** "Any row may point at any row minus itself" permits them, and duly
  produced two orgs naming each other as parent plus a four-hop loop. Rows now
  reference only *earlier* rows in insertion order, so acyclicity holds by
  construction at any depth, per partition.
- **No roots could exist.** Foreign keys were unconditionally exempt from
  nulling, so every node had a parent and a cycle was arithmetically unavoidable.
  A foreign key declared both `nullable` and with an explicit `null_rate` is now
  an *optional* reference, and a null there is an absent reference rather than a
  broken one.

Plus a self-referential causality pass, since a row cannot predate the row it
nests inside.

### `event_logs` — the log says what the state says

`lifecycles` made a status column trustworthy. In an event-sourced system the
history lives in a child table, and nothing tied the two together: 602 done tasks
with no completion event, 332 open tasks that had somehow been completed, 667
completions dated before work started.

```python
EventLog(name="task_log", table="task_events", entity_table="tasks",
         entity_key="task_id", event_type_column="event_type",
         event_time_column="occurred_at",
         state_events={"open": "created", "done": "completed"})
```

It owns which entity each event belongs to, and that is necessary rather than
convenient: a done task needs three events and `min_children` can only promise
one, so rows are allocated by requirement. Reassigning a row moves its partition
columns and re-draws its other partitioned keys with it, because a row that
changes tenant cannot keep a reference to the old one.

### `outliers` and `typos` — the last of `noise` graduates

`noise_config`'s remaining probabilistic rates now have exact declared forms, so
§4 of `FOCUS.md` has nothing left half-way:

```python
Outliers(table="readings", column="value", count=30, sigma=6.0, direction="high")
Typos(table="invoices", column="status", count=18)
```

Both are answer keys rather than noise: an anomaly detector or a deduplication
routine can be scored against an exact count, which is impossible against a rate.
Outliers are measured in median and MAD, not mean and standard deviation, because
outliers inflate the very scale they would be measured against and the threshold
would drift as the count rose. `typos` refuses a column with no declared
`choices`, because a typo nobody can enumerate is unfalsifiable.

### Performance: retention was 100x slower than everything else

Nobody had profiled the post-generation passes. `benchmarks/bench_dynamics`
now does, and the first run was unambiguous: every pass ran at 2.4M-18M rows/sec
except `retention`, at **147k**.

The cause was a per-row Python loop that built two `pd.Timestamp` objects per row
to resolve a month boundary. Vectorised: **147k → 8.0M rows/sec**, 6.84s to 0.12s
at a million rows. `duplicates` also went from 9.3s to 5.4s at 10M rows by
replacing a groupby-transform over every column with two hash passes.

The same rewrite fixed a defect nobody had noticed: retention built its key array
as `dtype=object`, so an integer foreign key came out as object and stayed that
way through every downstream join.

### Also

- **A declared `when_then ... not_null` is no longer undone by `null_rate`.**
  The nulling pass runs after constraints, so the later declaration silently
  overwrote the earlier one on 77 rows. Both are satisfiable whenever the rate
  fits in the unprotected rows, so the engine now satisfies both and warns with
  the arithmetic when it cannot.
- **A pass registered on only one pipeline is dead code.** The self-referential
  causality fix first shipped wired into the legacy path while `anchored` is the
  default, so it did nothing at all. Both are wired now.
- Five new audit detectors: `partition_leak`, `hierarchy_cycle`, `event_log`,
  `outlier_count`, `typo_count`.
- Two new feasibility refusals: an event log whose declared state mix needs more
  events than its table has rows, and the capacity arithmetic to prove it.
- `event_logs`, `outliers` and `typos` are lintable and carried through the dict
  path, caught by the schema-coverage test added in 0.9.1 rather than by hand.
- The scaling verdict in `bench_dynamics` measures across the two largest sizes
  only. Including the smallest made it report 3.22x "superlinear" for a pass
  whose throughput was flat, because fixed costs dominate at 100k rows.

## [0.9.1] - 2026-07-27

The Gauntlet is 126/126. The last known-red is closed, and the two
half-declared features left in the repo are now real declarations.

### Temporal foreign-key eligibility

A child row can only reference a parent that already existed. `Relationship`
takes `parent_time`, `child_time`, and optionally `child_time_table`:

```python
Relationship(parent_table="products", child_table="order_items",
             parent_key="product_id", child_key="product_id",
             parent_time="created_at",
             child_time="order_date", child_time_table="orders")
```

An order line has no date of its own, so the moment that matters is inherited
from its order. Parents are sorted once by birth and `searchsorted` gives, per
child row, how many existed at that moment; the draw is uniform over that
prefix. One sort and one binary search per column, not a per-row filter.

Measured honestly: the one-hop case, where the child carries its own date, was
**already correct** without this. The cross-table causality pass shifts that
date to postdate the parent. What was broken, and is what this fixes, is the
junction case: a row with no date has nothing to shift, so `order_items` drew
products from the whole catalogue. That was the Gauntlet's last known-red and
`KNOWN_RED` is now empty.

`min_children` learned about eligibility too, so coverage cannot re-introduce
the violation the sampler just removed.

### `TimeGrid` — a declared clock

Misata has snapped timestamps onto grids since early on, guessed from the
column name, because `2022-08-29 06:36:12.995319155` is the fastest tell that
data is fake. The guess was load-bearing and never checkable. `TimeGrid` is the
declared form; the guess stays on as a default.

```python
TimeGrid(table="support_tickets", column="created_at",
         minute_grid=15, seconds="zero", hours=(9, 17))
```

**Forward-only, and that is the whole design.** The first implementation folded
values into the hour window by remainder, which is prettier and wrong: it moved
23:50 back to 16:50 and 86 support tickets ended up opened before their
customer had signed up. Every causal guarantee in Misata is a lower bound, and
causality is enforced before this pass runs, so a pass that lowers a timestamp
afterwards can silently undo one. A second, subtler version of the same bug:
rounding the minute up and then zeroing the seconds is not forward-only either,
and four rows slid back by 56 seconds. The ceiling has to happen in nanoseconds.

Where a value moves forward, the row's later timestamps move with it and keep
their exact gaps, so a ticket created at 16:52 and resolved at 16:58 cannot come
out created at 17:00 and resolved at 16:58.

### `Duplicates` — an exact number of copies

Deduplication is the most-written and least-tested logic in any pipeline, and
it cannot be tested against data with no duplicates in it.
`noise_config.duplicate_rate` sprayed copies at a probability and told you
nothing afterwards, so a test written against it could not assert a number.

```python
Duplicates(table="support_tickets", fraction=0.03, keys=["ticket_id"])
```

Rows are overwritten, never appended: the declared `row_count` still holds and
`keys` stay distinct, which is what a real re-ingest looks like — the same
record arriving twice under two surrogate keys. Afterwards
`len(df) - len(df[subset].drop_duplicates())` equals exactly what was declared.
Only rows currently unique on `subset` are eligible as donor or recipient,
which is what makes it exact rather than approximate.

### The YAML surface caught up

`lifecycles`, `retention`, `missingness` and `late_arrivals` all shipped
between 0.8.9.4 and 0.9.0, all reachable from `SchemaConfig`, and none of them
were in the JSON Schema. Since the top level sets
`additionalProperties: false`, **`misata lint` rejected the exact YAML the docs
told people to write.** All six declarations (those four plus `time_grids` and
`duplicates`) are now lintable and carried through the dict path, and a test
asserts the JSON Schema can never fall behind `SchemaConfig` again.

### Also

- Two new feasibility refusals: a parent whose declared birth window starts
  after the child's window ends can never be referenced, and a time grid with
  no slot inside its hour window.
- Three new audit detectors, each re-deriving the fact from the tables alone:
  `temporal_eligibility`, `time_grid`, `duplicate_count`.
- Gauntlet category **M** (grid + duplicates, 7 assertions). 126 assertions
  total; Misata **126/126**, Faker **72/126** on the same schema with the same
  columns.
- `Duplicates` copies column by column in each column's own dtype. Lifting the
  block into one 2-D array coerced every column to object and silently widened
  the integer columns on the way back in.
- **Every datetime conversion in `misata.dynamics` is now resolution-independent.**
  `Series.astype("int64")` returns the column's integers in the column's own
  unit, and that unit is not always nanoseconds: newer pandas builds hand back
  `datetime64[us]` from input older ones gave as `datetime64[ns]`. Reading
  microseconds as nanoseconds is wrong by a factor of 1000, and it put a 2024
  timestamp in January 1970 on three interpreters in CI and none on the machine
  the code was written on. This also hardens `retention` and `late_arrivals`,
  which shipped in 0.9.0 carrying the same latent assumption.

## [0.9.0] - 2026-07-26

The minor bump marks the language reaching a documented surface: seventeen
declarations, each enforced and each independently verified, written down as a
spec rather than a feature list.

### Added

- **`retention` — cohort curves that hold.** "Of the customers who signed up in
  month M, 55% order again in M+1" is the most-quoted invariant in SaaS and
  ecommerce analytics and was previously inexpressible: you could control how
  many events existed, but not *which* entities produced them over time, so the
  cohort query every analyst runs first returned a shape nobody chose.

      CohortRetention(table="orders", event_time="order_date",
                      cohort_key="customer_id", cohort_table="customers",
                      cohort_time="signup_date", unit="month",
                      curve={0: 1.0, 1: 0.55, 2: 0.40, 3: 0.34})

  For every cohort and offset, exactly `round(fraction x cohort_size)` distinct
  entities are active. Retention **nests** for a non-increasing curve, which is
  what real curves do. Honest limit: the count per cohort is exact, so the
  realised rate varies with cohort size (50 of 90 is 55.6%, not 55%).

- **`missingness` — MNAR, not MCAR.** A flat null rate produces the one pattern
  real data almost never has. Declaring the mechanism makes it exact: of rows
  matching the condition, exactly `rate` are null; of the rest, exactly
  `else_rate`. Integer columns widen rather than coerce.

- **`late_arrivals` — rows that land in a later partition.** Every incremental
  model assumes events arrive in order; every production system violates it.
  Ingest is always at or after the event, exactly `late_fraction` of rows cross
  into a later **calendar day**, and no delay exceeds `max_delay_days`.

  "Late" deliberately means the partition boundary rather than 24 hours, because
  the partition is what a watermark keys on. A row ingested 90 minutes after a
  23:30 event is not late in any sense a warehouse cares about.

- **Gauntlet categories K (missingness) and L (late arrival)**, 9 assertions.
  The suite is now **119 assertions and the engine scores 118**, with the single
  known-red unchanged. It previously had no coverage of the simulative axis.

- **`LANGUAGE.md`**, the reference the category needed. For every declaration:
  what it guarantees, which columns it owns, what it costs, and when it refuses.

- **Two feasibility refusals.** A retention curve needing more active
  entity-periods than the event table has rows. And an `outcome_curve` with
  `value_mode="absolute"` whose points carry `relative_value` instead of
  `target_value`, which silently produced totals four orders of magnitude off
  target with no warning at all. Found by making that exact mistake.

### Fixed

- **Derived timestamps no longer define a parent's birth.** Cross-table
  causality asks when a parent came into existence and answered with its
  earliest date, including timestamps the row acquires *later*: an ingest time,
  or a per-state lifecycle timestamp. That dragged the parent's apparent birth
  backwards and made genuine children look like they preceded it. Three Gauntlet
  temporal assertions were failing for this reason after 0.8.9.4 added lifecycle
  timestamps; both classes are now excluded.

### Not built, and why

**Joint satisfaction was on the roadmap as the largest remaining gap. It turned
out to already work.** An `OutcomeCurve` and `GroupShares` on the same measure
compose exactly: every period hits its target to 0.00 error *and* the shares
hold exactly within every period. That is the cross-classified exactness
iterative proportional fitting would have been for, so no solver was written.
The roadmap item was based on a wrong premise, and the honest fix was to measure
before building rather than after.

## [0.8.9.5] - 2026-07-26

### Added

- **Contradictory declarations are now refused, with the arithmetic that proves
  it.** This is the behaviour that separates a declarative engine from a
  generator with a lot of options: when two declarations cannot both hold, the
  engine owes a compiler error, not a warning followed by a specification it
  substituted on your behalf.

  The old behaviour, measured rather than assumed:

      declared:  smb .6 / mid .6 / ent .3   (sums to 1.5)
      realised:  smb .4 / mid .4 / ent .2   <- a spec nobody wrote

      declared:  200 rows, unique id capped at 50
      realised:  ids up to 301               <- the declared bound overridden

  Both emitted a warning first, which is worse than it sounds rather than
  better: you are still holding data that violates what you asked for, and the
  file looks authoritative afterwards. 0.8.8.5 was this class of defect (an
  inferred roll-up overwrote a declared curve, 23% off).

  `misata.feasibility.check_feasibility` now runs before generation and raises
  `InfeasibleSchema` naming every conflict at once, each with where it is, which
  declarations clash, the arithmetic, and a remedy:

      2 declarations cannot be satisfied together:
        1. [orders.segment] group_shares on amount
            declared shares sum to 1.500 (smb=0.6, mid=0.6, ent=0.3);
            a share of a whole cannot exceed 1.0
            -> Suggestion: scale the shares so they sum to 1.0, or drop a group.
               Misata will not renormalise them for you, because the result
               would be a specification you did not write
        2. [orders.order_id] unique + min/max on order_id vs row_count on orders
            200 unique values needed but the range [1, 50] holds only 50
            -> Suggestion: raise max to at least 200, lower row_count to 50,
               or drop unique

  Checks: shares exceeding a whole or naming absent groups; inverted numeric
  ranges; a unique integer column whose range cannot hold `row_count` distinct
  values; an inequality constraint whose columns' declared ranges cannot satisfy
  it; **an outcome curve and a roll-up both claiming the same column** (the
  0.8.8.5 defect, now unrepresentable); two lifecycles governing one state
  column; lifecycle weights on states no transition reaches; and `min_children`
  needing more child rows than the child table has.

  `InfeasibleSchema` subclasses `SchemaValidationError`, so existing handlers
  keep working. Pass `strict=False` to `generate_from_schema` for the old
  warn-and-override behaviour.

  Scope discipline: a conflict is reported only when declarations are
  *arithmetically* incompatible, never when they are merely unusual or when the
  engine can satisfy both. Verified against the full suite: **zero false
  refusals across ~1400 existing schemas.**

### Changed

- Two cases that previously warned at generation time are now refused up front,
  because they are decidable from the schema alone: `min_children` exceeding the
  child table's capacity, and lifecycle weights on unreachable states. The
  runtime warnings remain as the backstop for shortfalls feasibility cannot
  predict, such as a relationship filter shrinking the eligible parent pool.

## [0.8.9.4] - 2026-07-26

### Added

- **Declared entity lifecycles.** The most common shape in operational data is
  a status column beside a scatter of per-state timestamps, and it is the most
  commonly wrong: an "active" subscription carrying a cancellation date, a
  "cancelled" order with a delivery time, a "returned" order missing the
  shipment it must have passed through. Those are one defect, not three: a row
  whose columns describe a history that could not have happened.

  Declaring the machine makes the whole class impossible:

      Lifecycle(
          name="order_lifecycle", table="orders", state_column="status",
          start_column="order_date", initial="placed",
          states=[LifecycleState(name="placed", timestamp="placed_at"),
                  LifecycleState(name="shipped", timestamp="shipped_at"),
                  LifecycleState(name="completed", timestamp="completed_at"),
                  LifecycleState(name="returned", terminal=True),
                  LifecycleState(name="cancelled", timestamp="cancelled_at",
                                 terminal=True)],
          transitions=[("placed", "shipped"), ("shipped", "completed"),
                       ("completed", "returned"), ("placed", "cancelled")],
          weights={"placed": .10, "shipped": .15, "completed": .60,
                   "returned": .10, "cancelled": .05},
      )

  For a row in state S the engine derives the path from `initial` to S and
  guarantees: every state on the path has its timestamp populated, those
  timestamps ascend in path order, every state off the path has its timestamp
  NULL, and the whole chain postdates `start_column`. A returned order
  therefore carries its shipment and completion, because it necessarily had
  them. State shares are allocated by largest remainder, so a declared 60% is
  exactly 60% of rows rather than 60% in expectation.

  This **subsumes** hand-written `when_then` rules and status gating. Instead of
  enumerating an implication per pair, which grows quadratically and still
  cannot express ordering, you declare the machine once and every implication
  follows. Three primitives collapse into one that is strictly stronger.

  Unreachable states, missing columns, and weights on unreachable states all
  warn rather than silently producing an impossible row. `coherence_audit`
  re-derives the path independently and reports
  `lifecycle_illegal_state`, `lifecycle_missing_timestamp`,
  `lifecycle_impossible_timestamp`, `lifecycle_out_of_order`, and
  `lifecycle_precedes_start`.

- **Gauntlet category J, lifecycle legality**: 11 new assertions covering path
  membership, path ordering, and chain start. The benchmark is now 110
  assertions and the engine scores **109/110**, up from 98/99. The suite
  previously had no coverage of the simulative axis at all.

### Fixed

- A whole-table rewrite now refreshes the owning table's generation context, so
  a child whose relationship filters on a rewritten column matches the final
  values rather than stale ones. Lifecycles run during their table's generation
  for exactly this reason: rewriting `status` changes which parents a filtered
  relationship considers eligible, and children are generated afterwards.

## [0.8.9.3] - 2026-07-26

### Added

- **`misata dbt-mutate`: mutation coverage for dbt models.** Line coverage is
  meaningless for a data pipeline, because the SQL always runs. The question
  that matters is whether the rows you test with could *reveal* an error, and
  this measures it directly: each model is rewritten with a plausible mistake,
  rebuilt, and its output compared to the baseline. A mutation whose output is
  **identical** has survived, which means your data is blind to that entire
  class of error no matter how many tests are green.

  Five rules, each corresponding to a mistake that has actually shipped:
  `left join` to `inner join`, dropping a `partition by` from a window,
  `>` to `>=`, `min()` to `max()`, and `count(distinct x)` to `count(x)`.
  The list is deliberately tiny; mutation testing's classic failure is the
  equivalent mutant, and every extra rule is another chance to cry wolf.

  Verified against two real projects, and in both cases it independently found
  a blindness that had already been confirmed by hand:

  - `dbt-labs/jaffle-shop`, model `customers`: **2/5**. `left join` to
    `inner join` survives, because no customer in the warehouse has zero
    orders. That is the exact gap covered by dbt-labs/jaffle-shop#131.
  - `fivetran/dbt_stripe`, model `stripe__daily_overview`: **0/1**. Dropping
    the window's `partition by` survives, because the integration seed data
    holds exactly one account. That is fivetran/dbt_stripe#155, a real
    cross-account revenue contamination bug, found here automatically.

  Output comparison is order-independent (rows are canonicalised and sorted),
  so a pure reordering is never reported as a difference. Mutations the
  warehouse rejects are reported as `errored` and excluded from the score,
  because a change SQL refuses to compile is not a change your data caught.
  Model files are restored after every mutation, including when a build fails
  or the process dies. `--fail-under` makes it a CI gate; `--json` writes the
  full report.

### Fixed

- The dbt subprocess helpers now resolve the `dbt` executable next to the
  running interpreter before falling back to `PATH`, so `dbt-mutate` works in
  a virtualenv that has not been activated.
- dbt errors surfaced by these commands report the line that names the problem
  rather than the last line of output, which was often a bare `^` from a SQL
  pointer.

## [0.8.9.2] - 2026-07-25

### Added

This release was built against a new internal acceptance test, the Gauntlet
(`benchmarks/gauntlet.py`): an 11-table e-commerce schema — M:N junction,
diamond dependency, status-gated children — checked by 99 SQL assertions that
DuckDB runs against the emitted frames, so the verifier shares no code with the
generator. The engine scored 77/99 before this release and 98/99 after it.
Every feature below exists because an assertion failed.

- **`when_then` constraints: a status gates its dependent columns.** The most
  common realism failure in relational data is a violated implication nobody
  declared: an "active" subscription carrying a cancellation date, an "open"
  ticket with a `resolved_at`. Declare it and it is enforced at generation and
  checked in `coherence_audit`:
  `Constraint(type="when_then", when_column="status", when_op="in",
  when_value=["active"], then_column="cancelled_at", then="null")`.
  `then` supports `null`, `not_null` (fills from `then_value`, else by sampling
  the column's own non-null values so fills follow its real distribution), and
  `set`.
- **Multi-hop roll-ups.** `customers.lifetime_value = sum(payments.amount)`
  reached *through* orders now reconciles to the cent: declare
  `{"rollup": {"from_table": "payments", "via": ["orders"], "fk":
  "customer_id", "agg": "sum", "column": "amount"}}`. The chain is resolved
  from declared relationships only; a chain that cannot resolve warns loudly
  and leaves the column alone rather than aggregating a guessed path.
- **Cross-table bounds.** `lte_parent` clamps a child value against its FK
  parent (a refund never exceeds its order's total); `sum_lte_parent` rescales
  a parent's child rows proportionally when their sum overshoots (payments
  against one order never total more than the order). Both resolve the fk from
  the declared relationship — never guessed — and both are audited under a
  JOIN. Ordering is dependency-aware: roll-ups that produce a clamped-against
  column run first, then the clamps, then the roll-ups that aggregate clamped
  values upward.
- **`min_children` on relationships.** An order with zero line items does not
  exist in real data, and a zero-item order poisons everything downstream (its
  rolled-up total is 0, so payments clamped against it collapse to 0).
  `Relationship(..., min_children=1)` guarantees every parent at least N child
  rows, reassigning only from parents holding more than the minimum, and warns
  when the child table is too small to cover the parents.
- **List filters on relationships.** `filters={"status": ["shipped",
  "completed"]}` restricts FK sampling to parents in any of the allowed
  states; a scalar still means equality. A shipment can now only ever
  reference an order whose status makes shipping possible.
- **US geo chains are atomic.** A city determines its state and its zip range;
  they are facts, not distributions. Tables carrying city + state/zip with no
  country column (the signature of a US address table) now draw all three as
  one tuple from a 50-city map with a real, unique ZIP3 prefix per city.
  Before: Charlotte appeared in 25 different states, zips came out in Canadian
  format, and "Bavaria" showed up as a US state. After: one state per city and
  one city per zip hold by construction, and the state column keeps whatever
  format it already used (codes stay codes, names stay names).

### Fixed

- `coherence_audit` now verifies declared `when_then` rules, cross-table
  bounds, and multi-hop roll-up chains, so every new declaration has a
  matching independent check.

The one assertion still red (an order line referencing a product created after
the order was placed — FK sampling with temporal eligibility) is the next
release's work, and it stays visibly red in the benchmark rather than being
quietly dropped from it.

## [0.8.9.1] - 2026-07-24

### Fixed

Three defects that only surfaced by running 0.8.9 against a real project
(dbt-labs/jaffle_shop_duckdb on dbt 1.11.12), each of which produced a fixture
that would have tested the wrong thing:

- **A manifest's `columns` is not the schema.** jaffle_shop documents only the
  columns that carry tests: `stg_customers` documents `customer_id` while the
  model actually selects three columns. Generating from that subset produces a
  fixture missing columns the model reads. `target/catalog.json` is now
  preferred when present — it is the warehouse's own answer, with every column,
  its real type, and its real ordinal position — and its absence is reported so
  you know the column list may be partial.
- **Undeclared id columns were filled with prose.** jaffle_shop declares no
  data types at all, so every column fell back to text and `customer_id` came
  out containing product descriptions, which cannot be joined. An id-shaped
  name with no declared type is now an integer.
- **Foreign keys are inferred when the project declares none.** jaffle_shop has
  no `relationships` tests, so the fixtures did not line up and the model's
  joins would have returned nothing — a unit test that passes while proving
  nothing, which is the exact failure this feature exists to prevent.
  Inference is deliberately narrow: the column must be id-shaped, the candidate
  parent must have that exact column, and the column's stem must name the
  parent (`customer_id` → `stg_customers`), so two tables that merely share a
  column name are not mistaken for a key. Every inferred key is reported as
  inferred rather than presented as declared.

- **Float columns round for readability.** `74.03978153304986` in an `amount`
  column is noise in a file people have to read and diff. Money-shaped names
  round to 2 places, other floats to 4.

## [0.8.9] - 2026-07-24

### Added

- **`misata dbt-unit-test`: generate dbt unit test fixtures from your project's
  own manifest.** dbt unit tests are the accepted way to prove a model's logic
  is right, and adoption is blocked by one documented problem: the fixtures are
  hand-authored and rot. The specific failure is that hand-written fixtures do
  not agree with each other — `customers` has ids 1, 2, 3 and `orders`
  references `customer_id` 7, so the join returns nothing and the test either
  passes vacuously or fails for an unrelated reason.

  This reads `target/manifest.json`, so nothing is guessed. Every ref and
  source in `depends_on` is declared as an input (dbt fails compilation
  otherwise), columns and warehouse types come from your schema.yml, and
  foreign keys come from your own `relationships` tests. All inputs are
  generated in one pass, so the keys resolve across fixtures by construction.

  `--coverage` lists which models already have a unit test and which are ready
  for one. `--write` emits CSV fixtures to `tests/fixtures/` and the
  `unit_tests` block to `models/`, where dbt requires it. Verified end to end
  against real dbt 1.9.10: the generated fixtures pass
  `dbt test --select test_type:unit`.

  **What it deliberately does not do:** invent the `expect` rows. Knowing the
  correct output means knowing what the SQL should do; a fixture that asserts a
  wrong answer is worse than none, because noisy tests get ignored, which is
  the reason teams abandon unit tests in the first place. The `expect` block is
  emitted with your model's real column names and the values left to you.

### Fixed

- **Fixtures are serialised against their declared type, not the generated
  one.** The engine's `date` type yields a timestamp, so a column the warehouse
  declares as `date` was getting `2024-07-09 15:24:55` written into its
  fixture. Depending on the adapter that fails to cast or, worse, silently
  changes what a date comparison in the model means. Dates now serialise as
  dates, times as times, datetimes truncate to seconds, integers never render
  as `1.0`, and booleans render lowercase.

## [0.8.8.5] - 2026-07-21

### Fixed

- **An inferred roll-up no longer silently overwrites a declared outcome
  curve.** In the canonical `orders` + `order_items` schema, a child carrying
  `quantity` and `unit_price` makes Misata infer that the parent's
  `order_total` is the sum of its line items. That roll-up runs after
  generation, so it was overwriting a declared monthly revenue curve and
  quietly breaking the exactness guarantee (measured 23% off, with no
  warning). The declared target now wins, and Misata says so instead of
  staying silent. Found by hostile-auditing a real dataset, not by a
  synthetic test.

## [0.8.8.4] - 2026-07-21

### Fixed

- **Re-release of 0.8.8.3, which never reached PyPI.** Its CI run failed
  before the publish step: the new `seed_database` tests imported
  `misata.mcp.server` unconditionally, but that module needs the optional
  `[mcp]` extra, which CI does not install. `mcp` now ships in the `dev`
  extra so those guardrail tests actually run in CI (they cover the only
  tool that writes to a user's database, so running them matters more than
  skipping them), and the tests also `importorskip` so a minimal install
  skips rather than errors. No functional change to the engine.

## [0.8.8.3] - 2026-07-21 (failed to publish, superseded by 0.8.8.4)

### Added

- **MCP: `seed_database`.** A coding agent can now fill a live Postgres or
  SQLite development database from its own schema: it reads the tables,
  columns, and foreign keys from the database, inserts parents before
  children, and verifies every foreign key against the database afterwards.
  This closes the gap between the engine's `misata seed` command and what
  agents could reach over MCP.
- **Guardrails, because this is the only Misata tool that writes to a user's
  database.** It plans by default: the first call returns the table list,
  insert order, existing row counts, and what would be inserted, and writes
  nothing. Writing requires an explicit `apply=true` on a second call. If any
  target table already holds rows, the write is refused with the options
  spelled out rather than guessing between destructive truncate and additive
  append. Connection strings are never echoed back with credentials.

## [0.8.8.2] - 2026-07-21

### Changed (reproducibility note, please read)

- **Anchored generation is now the default.** Each column and pass draws from
  its own RNG stream derived from its stable name, so editing one part of a
  schema changes only that part and its true dependents. Adding a column
  leaves every other column byte-identical; adding a table leaves every other
  table byte-identical. This makes iterating on a schema far less disruptive.
- **This changes the bytes for a given seed.** Same version + same seed +
  same mode still yields the same bytes, but the default mode itself changed,
  so `seed=42` produces different (equally valid) data than it did in 0.8.8.1
  and earlier. Every structural guarantee is unchanged: exact row counts,
  zero-orphan foreign keys, declared outcomes, ranges, and enums all still
  hold. If you have pinned to specific byte output from an older version, set
  `generation_mode: "legacy"` on your schema to keep the old stream.

## [0.8.8.1] - 2026-07-21

### Added

- **`misata seed --append`: seed into a database that already has rows.**
  Populated tables are left exactly as they are, and only the empty tables are
  generated, drawing their foreign keys from the real existing rows rather than
  inventing fresh keys. This is the common "my auth/users table is already
  seeded, fill in the rest" case. Integrity is still verified against the
  database afterwards. `--append` and `--truncate` are mutually exclusive.
  Under the hood, `DataSimulator` gained optional `preloaded_context` and
  `skip_tables` parameters (both default to current behaviour).

### Fixed

- **Postgres sequences are realigned after seeding.** Inserting explicit
  primary-key values does not advance an identity/serial sequence, so the
  application's next insert could collide with a seeded key. After a seed,
  each table's sequence is now set to its column's current max. SQLite rowids
  already advance on their own, so this is Postgres-only and best-effort (a
  failure never fails the seed).

## [0.8.8] - 2026-07-20

### Added

- **`misata seed <db-url>`: fill a live database directly.** Point it at a
  Postgres or SQLite connection string and it reads the tables, columns, and
  foreign keys straight from the database, generates realistic data that
  respects them, inserts parents before children, then verifies against the
  database itself that every foreign key resolves — no schema file, no
  codegen, no ORM. Safe by default: it refuses to touch tables that already
  have rows unless you pass `--truncate`, and `--dry-run` prints the full
  plan (tables, insert order, row counts) without writing. `--skip` leaves
  named tables (migrations, auth) untouched and transitively skips any child
  whose parent was skipped, so the zero-orphan guarantee always holds.
  `--rows` sets the base count; reference and transaction tables scale from
  it. New: `misata.db.verify_referential_integrity` and `table_row_counts`.
  This is the free, open-source path for teams whose seeding tool was
  discontinued.

## [0.8.7.8] - 2026-07-20

### Fixed

- **A column named like "sentiment" no longer silently disables timestamp
  ordering.** The lifecycle-chain fixer matches columns by name tokens, and
  "sentiment" contains both "sent" and "time", so it joined the timestamp
  chain as an unparseable candidate and the whole created-before-resolved
  fix aborted (support tickets could resolve before they were created). The
  audit's temporal detector went blind the same way, since the all-NaT
  impostor sat between the two real dates in its adjacent-pair comparison.
  Both now drop non-parsing candidates and keep going.
- The spec-refinement whitelist now passes `formula` and `null_when`
  through, so derived numerics (amount = quantity times seat price) and
  conditional nulls (no resolved_date on open tickets) can be declared in
  refinements.

## [0.8.7.7] - 2026-07-20

### Fixed

Three fixes found by generating a full 6-table dataset from a field-reported
spec and auditing it end to end:

- **User-declared templates survive the review realism pass.** The
  sentiment-rewrite pass regenerates review text from the rating by default;
  it now skips columns with declared templates or couplings (the declaration
  wins). Template and coupling columns are also protected from every other
  mutating pass.
- **Dependency-aware column generation.** A column whose templates or mapping
  depend on another column is now generated after that column, even when the
  schema declares it first (review_text before sentiment). Output column
  order stays exactly as declared, and per-column anchored RNG streams are
  unaffected.
- **Coherence audit scale priors:** sentiment/polarity scores are -1..1 and
  NPS is -100..100; they are no longer flagged as absurd by the generic
  0-100 score envelope. Grouped templates plus depends_on now also count as
  a valid coupling in `merge_refinements`.

## [0.8.7.6] - 2026-07-20

### Added

- **Structured spec prompts are now parsed deterministically.** A prompt that
  is really a schema written in prose ("Table 1: customers / Rows: exactly
  500 / Columns: ... / customer_id must match values from customers table")
  no longer goes through an LLM at all. Both story paths (`StoryParser.parse`
  and `generate_from_story`) detect the shape and hand it to the new
  `misata/spec_prompt.py` parser: exact row counts are exact, FK rules in
  both syntaxes ("must match values from" and `parent.col -> child.col`)
  become enforced relationships, "must only be" lists become the exact value
  pools, "must be 1 to 5" becomes hard bounds, and template-based text with
  variable pools is realized into concrete sentence variants. Rules the
  parser cannot translate are reported in a warning, never guessed at. This
  also sidesteps token-cap truncation on long prompts.
- **The LLM still gets used, properly: refinement within the locked
  contract.** On the LLM path the parsed spec is not the end of the story.
  The model receives a compact schema skeleton (not the full spec text, so
  token-capped providers never truncate) plus the rules the parser left
  open, and may refine unlocked columns and translate couplings like
  "sentiment must match rating" into `depends_on` + `mapping` conditionals.
  Its answer is merged under hard enforcement (`merge_refinements`): tables,
  columns, row counts, FKs, and locked pools/bounds cannot change no matter
  what the model returns, and a coupling on a locked column is accepted only
  if every mapped value stays inside the declared pool. No key, model down,
  or bad JSON: the deterministic parse stands on its own.
- **Template text columns: bring your own templates.** A column can declare
  `templates` (a list, or a dict grouped by another column's values) plus
  `variables` pools, and the engine fills each `{placeholder}` per row,
  seeded and deterministic. Grouped templates follow `depends_on` (or
  auto-detect the grouping column), so an Integration ticket never carries a
  Bug sentence. Placeholders without a declared pool are left intact and
  warned about, never guessed at. The spec parser and the LLM schema
  contract both emit this shape, so "use my TICKET_TEMPLATES with
  {connector}/{error_code} variables" works end to end.

### Fixed

- A child column with explicitly declared choices is no longer overwritten by
  the denormalized-parent-copy pass when the parent's vocabulary differs (a
  support ticket's `category` is not the product's `category`).
- Product tables no longer turn every unmatched text column into a product
  name: only name-like columns (`name`, `title`) take the product-name pool,
  so `category`, `version`, and `pricing_tier` get sane values.
- Bare `*_tier`/`*_status`/`*_type`-style text columns fall back to short
  labels instead of lorem sentences, and `version` columns generate semver
  strings.

## [0.8.7.5] - 2026-07-19

### Added

- **`misata prisma-seed`: generate seed data from a Prisma schema.** Reads
  the `schema.prisma` your app already maintains (auto-detected like Prisma
  itself) and generates CSVs that respect it: `@relation` becomes foreign
  keys with zero orphans, enums become the exact value pools, `@id` and
  `@unique` are honoured, `@@id`/`@@unique` become composite-uniqueness
  constraints (enforced by dropping duplicate combinations), optional fields
  may be null, and string columns get semantic inference (emails that match
  names, real cities). Attributes Misata cannot honour are reported, never
  guessed at. New module: `misata/prisma_import.py`.

## [0.8.7.4] - 2026-07-17

### Added

- **dbt-utils tests are now part of the generation contract.** `misata
  dbt-seed --from-project` translates the common dbt-utils generic tests
  instead of skipping them: `accepted_range` becomes hard numeric bounds,
  `expression_is_true` becomes a bound (`">= 0"`) or a row-level inequality
  constraint (`"sale_price <= list_price"`), `unique_combination_of_columns`
  becomes a composite-uniqueness constraint, `not_empty_string` is satisfied
  by construction, and `relationships_where` becomes an FK with guaranteed
  integrity (a `to_condition` is reported as not enforced). Verified against
  the real dbt-utils package on dbt-duckdb: the demo project's `dbt build`
  passes 28/28. Unknown dbt-utils and custom generic tests are still
  reported, never guessed at.

## [0.8.7.3] - 2026-07-17

### Added

- **`misata dbt-seed` now reads your dbt project's own contract.** Run it
  bare (or with `--from-project`) inside any dbt project and it builds the
  schema from your properties YAML instead of a story: `relationships` tests
  become FK relationships, `accepted_values` become the exact category
  pools, `unique`/`not_null` become constraints, `data_type` and column-name
  semantics decide types. The generated seeds satisfy the project's own
  test suite — verified end-to-end against dbt-duckdb (`dbt build`: 24/24
  passing on the demo project, including model-level relationship tests).
  Both the legacy inline test syntax and the dbt 1.9+ `arguments:` nesting
  are parsed; columns dbt declares as `date` are written date-only.
  Untranslatable tests (`dbt_utils.*`, custom generics) are reported, not
  guessed at. New module: `misata/dbt_import.py`.

## [0.8.7.2] - 2026-07-16

### Added

- **Registry presence for the MCP server.** The repo now carries
  `server.json` (official MCP registry manifest) and `glama.json` (Glama
  auto-indexing), and the README carries the `mcp-name` ownership marker the
  official registry validates against the PyPI page. The server itself is
  unchanged: `pip install "misata[mcp]"` and the `misata-mcp` binary.

### Fixed

- **The published editor schema had drifted from the source.** The copy
  served at `schema/misata.schema.json` (the URL in the yaml-language-server
  header and the SchemaStore catalog entry) was missing every declaration
  added since it was created. It is now synced, and a suite test asserts the
  two files stay byte-identical so the drift cannot recur.

## [0.8.7.1] - 2026-07-16

### Added

- **Multi-tenant waterfalls.** A `WaterfallIdentity` can be scoped to a
  segment (`segment_column` + `segment_value`), so one movements table
  carries several tenants, each with its own declared balance trajectory,
  growing or declining independently. Rows are partitioned across tenants in
  proportion to declared gross movement, every tenant's running balance
  reconciles to the cent on its own, the audit flags exactly the sabotaged
  tenant and no other, and evalpack questions carry the segment filter in
  their gold SQL. Ambiguous declarations (shared segment values, mixed
  segment columns) are skipped loudly and caught by `misata lint` first.
- **SCD2 histories that tile correctly.** A table-level `scd2` declaration
  (entity column, valid_from/valid_to, optional current flag) generates
  slowly-changing-dimension type 2 data with the three invariants naive
  generation always breaks: within an entity every version closes exactly
  where the next opens (no gaps, no overlaps), exactly one version per
  entity is current, and only the last version is open-ended. Attribute
  columns still vary across versions. Three new audit detectors
  (`scd2_tiling`, `scd2_open_versions`, `scd2_current_flag`) recompute the
  invariants from the rows.
- **Stock-flow ledgers that reconcile to the unit.** A `stock_flows`
  declaration generates one row per SKU per period where
  closing = opening + received - shipped on every row, each period opens
  where the previous closed, shipments never exceed available stock, and no
  level goes negative. Row counts that do not divide evenly give the last
  SKU a shorter history whose chain still holds. Audited by three detectors;
  no evalpack questions ship from this identity because its trajectories are
  generated rather than declared, and measured answers would break the
  answer-key-first construction.
- **`misata provenance` and DATA-PROVENANCE.md.** The questions a
  procurement or security review asks, answered with the mechanism that
  makes each answer true: no real data, no network at generation time, no
  telemetry, deterministic bytes per (version, schema, seed, mode), LLM at
  design time only, license-clean vocabularies with per-value Wikidata
  provenance. With a directory argument the command adds a per-file sha256
  and row-count manifest.
- Every new declaration round-trips: misata.yaml, the dict-schema envelope,
  and the published JSON Schema (editor autocomplete included), with lint
  checks for missing columns, empty periods, and infeasible row counts.

## [0.8.7] - 2026-07-16

### Added

- **Anchored generation: schema edits now produce minimal data diffs.** With
  `generation_mode: "anchored"`, every generation site draws from an RNG
  stream derived from its own stable name (seed, table, column, pass) instead
  of one sequential stream. The consequences, each asserted byte-for-byte in
  the suite: adding a column leaves every other column identical, adding a
  table leaves every other table identical, and editing one column's
  parameters re-rolls only that column plus its true dependents. Edits flow
  down the dependency graph (a parent's key pool feeds its children), never
  sideways. The golden dataset can now evolve like code: the schema diff and
  the data diff have the same shape.
- **Every exactness guarantee survives anchoring.** Outcome curves, group
  shares, and waterfall reconciliation hold in anchored mode, and the story
  audit stays clean; row-count planning is anchored per relationship so a new
  table cannot shift another child's planned rows. Legacy mode stays the
  default and byte-stable: the two modes produce different bytes for the same
  seed, which is why anchored is opt-in. It becomes the default at 0.9.
- **`generation_mode` round-trips everywhere**: misata.yaml, the JSON Schema
  (editor autocomplete includes it), and both dict-schema forms.

### Fixed

- **Fact tables now get cross-table coherence.** Tables driven by exact
  curves returned early and skipped the denormalized-parent and causality
  fixes, so a fact table with an FK parent could carry hundreds of rows dated
  before their parent existed (the audit saw them; generation never fixed
  them). Both fixes now run inside the fact path with a new precedence rule:
  the causality shift is hard-capped at each row's period-bucket end, because
  a declared aggregate outranks the realism fix. When a row cannot both
  postdate its parent and stay in its declared period, the aggregate wins,
  the row keeps its period, and a warning names the conflict.

## [0.8.6] - 2026-07-15

### Added

- **`misata lint`: catch infeasible declarations before generating anything.**
  The new command runs generation's feasibility arithmetic against the schema
  alone, in milliseconds: aggregate targets versus declared bounds
  (lo * n <= target <= hi * n), Prop. 3 row-count clamps, reversed date
  ranges, unique columns whose range cannot host the row count,
  relationships pointing at missing tables or keys, group shares that cannot
  fit their period buckets or do not sum to 1, waterfalls with more
  period-type movements than rows, and rates outside 0..1. An error means
  generation would refuse or knowingly violate a declaration; a warning means
  it would proceed with a documented sacrifice. Exit codes gate CI: nonzero
  on errors, or on any finding with `--strict`. Accepts misata.yaml, native
  JSON, and the dict-schema envelope.
- **Exported schemas now carry the editor header.** `save_yaml_schema` writes
  a `yaml-language-server: $schema=...` first line, so VS Code (and any
  editor speaking the YAML language server) gets autocomplete and inline
  validation against the published JSON Schema for free.
- **The JSON Schema now covers every declaration.** `group_shares`,
  `waterfalls`, and `vocabularies` were missing from misata.schema.json, so
  editors flagged valid files.

### Fixed

- **The YAML round-trip is no longer lossy.** `save_yaml_schema` silently
  dropped `group_shares`, `waterfalls`, `noise`, `vocabularies`, and
  `realism`, and `load_yaml_schema` ignored them (plus the documented
  top-level `locale:` shorthand), so a saved-and-reloaded schema quietly
  lost its declarations. Every declaration now survives the trip; the suite
  asserts byte-identical generation across a save/load cycle covering every
  feature at once.

## [0.8.5.2] - 2026-07-15

### Fixed

- **The causality shift now respects the child's declared max date.** A
  parent born near the edge of a child table's declared date window could
  push the shifted child past that window (found live: a 2025-06-29 signup
  produced a 2025-07-01 attempt in a table declared to end 2025-06-30). The
  shift is now capped at each row's remaining headroom across its shifted
  columns while still clearing the hard causality floor (one second after
  the parent's birth). When even the floor exceeds the headroom, causality
  wins over the bound and a warning says so, matching the engine's
  declaration-precedence rules. Both properties verified together on the
  dataset that exposed the bug: zero rows past the declared end, zero
  children at or before their parent's birth.

## [0.8.5.1] - 2026-07-15

### Added

- **Waterfall identities: the MRR waterfall becomes a declaration.** The new
  `waterfalls` schema field (and `__waterfalls__` dict envelope) declares a
  movements table by its balances: a starting value and the ending value of
  every period. Generation emits new/expansion/contraction/churn rows whose
  signed sum per period equals the declared delta to the cent, so the running
  balance recomputed from the raw rows lands on every declared ending value,
  including declared decline months (gross outflow rises to cover the drop
  while both sides stay positive). Gross inflow and outflow each split across
  their movement types by declared shares, reusing the exact-group-shares
  arithmetic, and a table with fewer rows than period-type cells is skipped
  with a warning rather than partially applied.
- **Evalpacks gain running-balance questions.** Per period: the net movement
  (signed sum), each movement type's total, and the ending balance as a
  running total over `period <= label` (emitted only when the labels sort
  lexicographically, as ISO labels do). All answers come from the declaration
  through the same helper the generator uses; a 12-month schema ships 70
  questions, every one re-verified by DuckDB before shipping.
- **`story_audit` reconciles waterfalls.** A `waterfall_mismatch` detector
  (severity high) recomputes the running balance from the rows against the
  declared ending values. Validated two-sided: silent on honest output, loud
  when a single movement is inflated.

## [0.8.5] - 2026-07-14

### Added

- **Capsule price bands: a price now knows its category.** A domain capsule
  can declare `price_bands` ("Honey": 4 to 25, "Laptops": 400 to 3500) and
  every generated price draws inside the band of its row's category:
  log-uniform within the band (catalogs stack the cheap end), most tags
  snapped to retail endings, never outside the band. Combined with the
  existing conditional vocabularies (category to product pool), a capsule now
  pins name, category, and price to each other, which retires the "$500 jar
  of honey" class of defect for capsule-covered domains. Precedence is
  strict: an explicit user distribution ignores the band, declared min/max
  intersect it, and a contradictory declaration wins outright.
- **`story_audit` checks the bands.** A new `price_band_violation` detector
  (severity high) flags any row priced outside its category's declared band,
  with a one-unit tolerance for ending snaps at band edges. Fires only when
  a capsule with bands is attached; validated two-sided (clean on honest
  output, loud on a planted $500 honey).
- **Priors knowledge base, round two.** Four new researched shapes route by
  column name whenever no shape was declared: waits between events are
  exponential (`time_between_*`, `*_interarrival`), social counts are
  Pareto heavy-tailed (followers, views, likes: median tens, mean dragged
  far above it), discounts sit on marketing's round spikes
  (5/10/15/20/25/50, with `discount_rate` correctly landing in 0 to 1),
  and customer tenure decays exponentially (most customers recent, a long
  loyal tail).
- **Locale-aware money.** With a locale set, price and transaction columns
  scale to the locale's currency magnitude and adopt its tagging habits:
  yen prices land in the thousands with no cents, euro tags lean on round
  and .50 endings instead of .99 dominance, rupee prices scale to INR. A
  locale whose exact pack key is missing resolves through its country
  suffix (en_IN finds the hi_IN pack and its INR).

### Fixed

- **Semantic fallback bounds no longer masquerade as declarations.** A bare
  `price` column gets a generic 0 to 1000 range from semantic inference;
  those invented bounds are now marked internally and lose to better
  knowledge (a capsule band knows a laptop is 400 to 3500), while bounds the
  user actually declared still beat everything. Before the fix, the fallback
  silently clipped every laptop to 1000.

## [0.8.4.1] - 2026-07-13

### Fixed

- **Group shares now apply under NumPy 2 / pandas 3.** The generation pass
  wrote into a measure array taken from `.to_numpy()`, which those newer
  versions return as a read-only, copy-on-write view; the write raised, the
  pass was skipped with a warning, and the shares silently did not hold (the
  local NumPy 1.26 build masked it). The array is now taken with `copy=True`,
  matching the group-label array that already was. Reproduced on NumPy 2.4.6 /
  pandas 3.0.3 and covered by the existing group-share suite on both version
  lines.

## [0.8.4] - 2026-07-13

### Added

- **Exact group shares: "Electronics is 40% of revenue" is now a declaration,
  not a hope.** The new `group_shares` schema field (and `__group_shares__`
  dict envelope) splits a measure's total across the values of a categorical
  column at exact fractions. Paired with an outcome curve on the same table
  and measure, the shares hold to the cent inside every declared period, and
  the period totals themselves survive untouched; without a curve, the shares
  hold exactly over the table total. One helper
  (`misata.shares.split_total_by_shares`, rounding residual to the largest
  share) computes the targets for the generator, the evalpack questions, and
  the audit, so the three cannot drift apart.
- **Evalpacks gain their first composed question family.** When a
  `group_shares` declaration pairs with an exact-target curve, the pack ships
  per-period per-group filtered aggregations ("total revenue where category is
  'Electronics' during March 2025") and per-group grand totals, every answer
  taken from the declaration and re-verified by DuckDB before shipping. A
  6-month, 4-group schema yields 28 such questions, all verified exactly.
  Specs without a curve ship no group questions: their totals would be
  measured rather than declared, which breaks the answer-key-first
  construction.
- **`story_audit` checks declared shares.** A new `group_share_mismatch`
  detector (severity high) recomputes per-group sums against the same declared
  targets and catches both a rescaled measure and relabeled groups. Validated
  two-sided in the suite: clean on honest output, loud on sabotage.

### Notes

- A curve period with fewer rows than positive-share groups cannot host the
  split; it is skipped with a warning and documented in LIMITATIONS.md.
  Shares that do not sum to 1 are normalised with a warning.

## [0.8.3.1] - 2026-07-12

### Fixed

- **A known city carries its actual state even when the table has no country
  column.** The city-to-state truth map only applied when a country column was
  present, so a city/state/zip table (no country) could read "New York,
  Michigan". The exact mapping now fires from the city alone; unmapped cities
  keep the documented country-level behaviour.

## [0.8.3] - 2026-07-12

### Added

- **`misata audit <dir>`: audit anyone's data, not just ours.** Points the
  story-audit invariant catalog at any folder of CSVs, whoever made them: a
  faker script, SDV, Mockaroo, a hand-written seed file, or Misata itself. It
  reports orders that shipped before they were placed, ages that disagree with
  birth dates, cancelled orders carrying tracking numbers, negative counts,
  percents above 100, 50% fraud rates, and (given a schema) FK orphans, child
  events predating their parents, and parent totals that fail to sum from
  their children. Exit codes gate CI: nonzero on high-severity findings, or on
  any finding with `--strict`. Measured on the classic faker users+orders seed
  script: coherence score 42/100 with six finding classes; the same schema
  generated by Misata audits clean.

## [0.8.2.1] - 2026-07-12

Robustness patch from a degenerate-schema sweep: nine deliberately awkward
schemas (zero rows, one row, an empty FK parent, min equal to max, unicode
column names, a self-referential FK, 120 columns, a five-level FK chain, and
a single-day date range) were generated and audited. Eight passed; one crashed.

### Fixed

- **A date range of a single day no longer crashes.** Declaring
  `start: 2025-06-15, end: 2025-06-15` (the natural way to say "everything on
  launch day") raised `ValueError: low >= high` in both the date and datetime
  paths. A single-date range now means "within that day", and a reversed range
  is swapped with a warning instead of crashing.

### Added

- **A degenerate-schema robustness suite** (`tests/test_robustness.py`) keeps
  all nine awkward shapes generating, and adds the capstone self-audit
  property: across seeds, a full multi-table story generated by the engine
  must pass the engine's own `story_audit`. A generator that fails its own
  coherence check has shipped a defect by definition; this test makes that
  contract permanent.

## [0.8.2] - 2026-07-12

A realism-hardening release. The starting point was a simple exercise: generate
the most ordinary thing anyone asks Misata for, a users-and-orders database, and
read it the way a developer or a data scientist would in the first ten seconds.
Several things that should have been obvious were wrong, and this release fixes
them from the bottom up. Every item below started as a defect that was
reproduced and measured, not a hunch, and each is now covered by a test in
`tests/test_seed_realism.py` or `tests/test_balanced_ledger.py`. The
exact-aggregate outcome-curve engine is unchanged; all of this is about the
values themselves.

None of these need per-column configuration. Naming a column is enough.

This release also documents its own boundaries: [LIMITATIONS.md](LIMITATIONS.md)
lists, boundary by boundary, where the library is expected to fail or refuses to
guess (city-to-state exactness outside the 58 mapped cities, integer rounding of
declared rates, clamp saturation, memory buffering for roll-up tables, priors
being name-routed and US-flavoured, and more). Every entry started as a
reproduced defect or a deliberate design refusal, and entries move to this
changelog when they get fixed. Alongside it: Python 3.13 joined the CI matrix,
dependency auditing runs in CI, and the mypy configuration was corrected to
claim only the strictness the codebase actually meets.

### Added

- **The statistical priors knowledge base is now the default, not an opt-in.**
  The library has long shipped researched distribution profiles (a population
  age pyramid, lognormal salaries, J-shaped five-star ratings, Zipf order
  quantities, low-beta conversion and churn rates, retail price shapes), but
  they only applied through an explicit `generate_with_profile` call, so a
  column named `rating` still came out uniform and `quantity` came out
  bell-shaped. A semantic router now recognises these column names and draws
  from the matching profile automatically whenever the user declared no shape
  of their own. Measured on one generation with zero configuration: order
  quantities are 60% ones, unit prices end in .99 on 46% of rows around a $32
  median, age forms an adult pyramid instead of a flat line, salary is
  lognormal around a $60k median, and conversion_rate sits at a 3% median in
  the 0-1 convention. An explicit distribution, mean, or std always wins, and
  declared min/max bounds clip every draw. The router is deliberately
  conservative: exact and suffix name matches only, so a column it does not
  recognise behaves exactly as before.
- **`story_audit`: the dataset grades itself.** Every coherence class this
  release fixes is now also a detector, so the same defects can never return
  silently. `misata.story_audit(tables, schema)` audits a generated multi-table
  dataset against the full invariant catalog: everything `coherence_audit`
  already checked, plus the relationship-level story checks that need the
  schema (foreign-key orphans, cross-table temporal causality, roll-up
  agreement between a parent total and its child rows), and new table-local
  checks for status gating, count and percent bounds, rare-flag base rates,
  age against birth date, and sibling share columns that fail to partition a
  whole. `generate_from_schema(..., verify=True)` runs the audit after
  generation and emits a warning per finding. Validated in both directions: a
  clean generated story audits clean, and sabotaging four different invariants
  (orphaned keys, backdated events, inflated totals, negative quantities)
  produces four named findings and drops the coherence score from 100 to 40.
- **`balanced_ledger` constraint: double-entry data that actually balances.**
  Independently drawn debit and credit columns never reconcile: in a probe, 0
  of 476 journal entries balanced. With this constraint every entry sums to
  `debit == credit` to the cent, the global trial balance nets to zero, no line
  carries both a debit and a credit (a real ledger line is one or the other),
  and single-line entries are folded into genuine multi-line transactions while
  foreign-key integrity is preserved. Declared as
  `Constraint(type="balanced_ledger", group_by=["entry_id"], debit_column="debit", credit_column="credit")`.
  This is the cross-table-identity primitive real accounting data has and
  imitation synthesisers do not.
- **Evalpacks derive ledger-identity questions.** A `balanced_ledger`
  constraint now emits two group-by questions into an evalpack, each with a
  declared answer of zero that is verified independently by DuckDB: the count
  of entries that fail to balance, and the total-debit-minus-total-credit trial
  balance. These are the join- and group-by-requiring question families the
  answer-key-first paper (arXiv:2606.08736 line of work) named as its next
  step.

### Fixed

- **Every entry point flows through one pipeline.** A wiring audit ran the
  same realism markers (rating shape, quantity distribution, lifecycle
  ordering, geographic state, cross-table causality) through every public
  path: `generate_from_schema`, the dict-schema route the MCP server uses,
  streaming consumption, and the plain-English `generate(story)`. Three
  disconnections were found and closed. `generate(story)` reimplemented its
  own generation loop, so features added to the schema path (the priors
  knowledge base, `verify=`) silently did not apply to stories; it now
  delegates to `generate_from_schema`, so the two paths cannot drift apart
  again, and `verify=` works on both. The dict-schema shorthand
  `foreign_key: "users.user_id"` typed the column as a foreign key but never
  built the relationship, failing validation with a confusing message; the
  string form now builds the Relationship like the dict and `references`
  forms always did. And every evalpack manifest now carries the
  `story_audit` verdict (clean flag, score, findings), so a pack asserts
  both that its answers are right and that the data telling the story is
  internally coherent.
- **A multi-table story now reconciles across joins.** Testing a full
  e-commerce story (customers, products, orders, order items, payments) surfaced
  three cross-table value defects, all now fixed. A line item's `unit_price`
  matched the product it references 0% of the time, because the denormalised-copy
  pass only recognised parent attributes prefixed with the parent's name
  (`product_price`), not intrinsic attributes shared by exact name; a small,
  explicit set of parent-owned attributes (price, unit_price, category, brand,
  sku, currency, tax_rate, and similar) is now copied from the parent, so the
  price on a line matches the product and the recomputed `line_total` stays
  consistent. An order's `order_total` matched the sum of its line items 0% of
  the time, because roll-up inference recognised `total_orders` but not
  `order_total`; an entity-total column (`order_total`, `invoice_total`,
  `total`, `subtotal`) now rolls up the sum of a line-item child's line measure,
  but only when exactly one child is an unambiguous line-item table, so it never
  double counts a sibling such as payments. A generation crash was also fixed:
  the line-total rule called `.fillna` on a scalar when no `discount` column was
  present, which aborted any order-items table without a discount.
- **A child event can no longer predate the parent it belongs to.** Generated
  table by table, a child's timestamps had no knowledge of the parent's, so an
  order could be placed before its customer signed up and a review written
  before its order existed. In a probe, 40% of orders predated their customer
  and 44% of reviews predated their order. Now, after a table is generated, each
  child row's earliest timestamp is compared against the birth date of every FK
  parent it points to (the parent's earliest timestamp, looked up per row), and
  any row that starts too early is shifted forward by a single whole-second
  delta applied to all of its date columns. Causality holds across multi-level
  chains (customer to order to review), the row's own internal ordering and
  gaps are preserved (an order still ships after it is placed), the result is
  reproducible, and no sub-second noise is introduced. This required teaching
  context retention to keep a parent's date columns alive through trimming so
  the lookup is possible; columns with an explicit parent-relative rule
  (`relative_to`, `after_column`) are left untouched.
- **Lifecycle timestamps now flow forward.** A per-row date-chain sorter kept
  `created_at <= updated_at` correct but knew nothing about commerce, so 46% of
  orders "shipped" before they were placed. The ordering vocabulary now covers
  the e-commerce, SaaS, and logistics lifecycles (placed, paid, shipped,
  delivered, returned; signup, paid, cancelled; booked, picked_up, delivered).
  Order-before-ship went from 54% to 100%, and the fix generalises to any
  recognised sequence rather than a hard-coded pair.
- **`age` agrees with `date_of_birth`.** The two columns were generated
  independently and matched 4% of the time (age 24 for someone born in 1965).
  Age is now derived from the birth date as of the dataset's latest timestamp,
  which keeps it reproducible.
- **Event dates and tracking numbers are gated on status.** A cancelled or
  pending order no longer carries a `shipped_date` or a `tracking_number`. Any
  column matching ship, dispatch, deliver, or tracking is cleared unless the
  row's status has actually reached that stage. The gate only fires when the
  status vocabulary overlaps the expected set, so it never blanks a column
  whose statuses it does not recognise.
- **A `state` column is geographic again, and a known city carries its actual
  state.** Semantic inference mapped a bare `state` column to order-status
  values, so an address read "Los Angeles, pending, 00033". `state` now
  resolves to a region (order state should be named `status` or
  `order_status`), and it is resampled to belong to the row's country, so
  "Curitiba, Indiana, Brazil" no longer happens. State pools were added for
  Brazil, France, Japan, and the Netherlands. For the 58 cities the engine
  knows geodata for, the state is exact rather than merely country-coherent:
  Amsterdam is always in North Holland and São Paulo city in São Paulo state.
  Cities outside that set still fall back to a country-correct state, which
  can mismatch the city; that boundary is documented rather than hidden.
- **Postal codes match the row's city and national format.** The generator was
  emitting a random US-style five-digit code regardless of location, so a Tokyo
  row got a New York ZIP. Codes are now built from the row's city prefix in the
  correct national format: five digits for the US, Germany, and France; four for
  Australia; six for India; `NNN-NNNN` for Japan; `NNNN AA` for the Netherlands;
  `NNNNN-NNN` for Brazil; alphanumeric for the UK and Canada.
- **Phone numbers match the country.** Every number used the +1 North American
  format regardless of country. Phones now use the row's calling code and a
  plausible national format across 14 countries.
- **Monetary columns are right-skewed.** A `salary` column declared only with
  bounds produced a symmetric bell curve (skew about 0), which any histogram
  gives away as synthetic. Columns whose names read as money (salary, income,
  revenue, price, amount, balance, and similar) now draw a right-skewed
  distribution bounded by the declared range, with mean above median and a
  realistic upper tail (skew about 1.7). An explicitly declared distribution,
  mean, or standard deviation is never overridden.
- **Count columns never go negative.** An integer column named like a count
  (`num_items`, `session_count`, `quantity`) with a small mean and no standard
  deviation fell back to a flat standard deviation of 20, which drove about 45%
  of rows negative (a mean of 2 produced a minimum of -63). Counts now floor at
  zero (or the declared minimum) and use a Poisson-scale spread so a small count
  stays small. Legitimately signed columns such as `temperature` keep their
  negatives.
- **Percent columns are bounded.** A `discount_percent` column with no bounds
  ran to 162 (a 162% discount). Columns named as a percentage now fall in
  0 to 100, while rate, ratio, share, and probability columns fall in 0 to 1.
- **Boolean columns have believable base rates.** Every boolean defaulted to a
  50/50 split, so `is_fraud` was true half the time. Rare-event flags (fraud,
  deleted, cancelled, refunded, and similar) now default to about 3% true,
  healthy-state flags (active, verified, enabled, confirmed) to about 85%, and
  status flags with no clear prior stay a coin flip. An explicit probability is
  always honoured.
- **Reference and tracking numbers are codes, not prose.** A `tracking_number`
  column was filling with sentences. Tracking, reference, confirmation, invoice,
  and SKU columns now generate carrier-style and prefixed alphanumeric codes.
  The detection is deliberately narrow so columns with real vocabularies
  (`mcc_code`, `currency_code`, `country_code`) are left to their own generators.
- **A work or corporate email uses the company domain.** `work_email` was
  drawing from free webmail providers, so a person at "Blue Peak Labs" got a
  gmail address. When a company or employer column is present, the work-email
  domain is derived from it (vijaybecker@bluepeak.com), dropping trailing
  company-type words like Labs, Group, and Technologies.

## [0.8.1.29] - 2026-07-11

Value-quality release: a column's own name now beats table context wherever
the column is the more specific signal, in both directions.

### Fixed

- **A bare `title` column now follows its table's domain instead of always
  becoming a job title.** Semantic inference routed any column containing
  "title" to `job_title`, so a recipes table got "Software Engineer" as a
  recipe title. `title` now resolves by table context: dish names in
  recipe/dish/meal/menu tables, product names in product/listing/catalog
  tables, one-line issue subjects in ticket/issue tables, and show-style names
  in event tables. Genuinely job-shaped contexts (`employees.title`, any
  `job_title` column) still resolve to occupations, and the existing
  creative-work carve-out for media tables is unchanged.
- **`*_name` columns are routed by their exact qualifier before any table
  context.** `business_name` in a listings table is the business, not a
  listing; `seller_name` in an orders table is a person; `account_name` and
  `store_name` are organisations while `account_holder_name` stays a person.
  Facility columns (`warehouse_name`, `hotel_name`, `branch_name`, ...)
  compose readable facility names ("Salem Warehouse", "Riverside Hotel"),
  and `team_name` gets real team labels. Also fixed: `hotel_name` is no
  longer mistaken for a telephone column ("tel" must be its own token).
- `verify_integrity` reports per-relationship results, and evalpack results
  carry richer metadata.

### Performance

- **Unique integer ids over sparse ranges no longer permute the whole range.**
  Drawing 10k unique ids from a 500M id space allocated a 4 GB permutation;
  it now samples only what is needed. A 10k-row outcome-curve build dropped
  from 1023s to 0.3s.

## [0.8.1.28] - 2026-07-10

### Added

- **Evalpacks: answer-key-first eval databases for data agents**
  (`misata evalpack --config misata.yaml -o ./my_pack`, or
  `build_evalpack(schema, "my_pack")` from Python). An evalpack inverts the
  usual benchmark-construction order: instead of annotating question/answer
  pairs on top of an existing database (the step where published text-to-SQL
  benchmarks pick up answer-key errors), the ground truth is the declared
  spec itself: outcome curves, rate curves, and FK relationships. Misata
  generates a database that satisfies the spec, then every shipped question
  is verified by executing its gold SQL against the written CSV files with
  DuckDB, an engine that shares no code with the generator. Questions whose
  observed answer does not exactly match the declared answer are dropped and
  recorded in the manifest, so a wrong answer key is impossible by
  construction and double-checked by independent execution. Each pack ships
  the tables, `questions.jsonl`, a per-question verification certificate, a
  manifest (spec hash, seed, versions), and a standalone `verify.py` anyone
  can re-run with only `duckdb` installed. Requires
  `pip install "misata[evalpack]"`.
- The pack README and certificate state the SQL dialect and the
  numeric-comparison contract explicitly, so third-party verifiers know
  exactly what "match" means.

> Releases 0.8.1.15 through 0.8.1.27 (feasibility validation, text
> intelligence, vocabulary capsules and the 31-domain registry, coherence
> audit, field-report fix rounds, pandas 3 compatibility) are documented in
> their release notes and commit history on GitHub.

## [0.8.1.14] - 2026-07-02

Quality + resilience release. The theme: **generation never crashes, and never
silently produces senseless values.**

### Fixed

- **Explicit numeric distributions are no longer overridden (the big one).**
  Semantic inference (on by default) matched columns named exactly
  `price`/`cost`/`amount`/`salary`/etc. and overwrote the caller's declared
  distribution with a generic `uniform(0, 1000)` prior. A house price declared
  `normal(mean=500000)` came out as $1–$999. Semantic inference now only fills in
  **bare** columns (e.g. from DB introspection); any explicitly-parameterised
  distribution is left untouched. Money/measure columns also get a `min: 0` floor
  so a wide normal can't produce negative prices in its tail.
- **Impossible distribution params are repaired instead of crashing numpy.**
  Negative `std` → abs, inverted `min`/`max` → swapped, `scale`/`lambda` ≤ 0 →
  positive, `zipf`/`pareto` `a` ≤ 1 → 1.1.
- **Circular foreign-key chains are detected and broken.** Cross-table cycles
  (a→b→a) previously raised `ValueError` in the simulator. The closing edge is now
  dropped with a warning and the orphaned FK column demoted to int. Self-referential
  FKs (`employee.manager_id → employee`) are preserved — the simulator supports them.
- **Reference tables with no `inline_data` are auto-filled or demoted.** Previously
  they produced empty/garbled output. They now get rows from domain vocabulary, or
  are converted to a regular table. Rows missing `id` get sequential ids injected.

### Added

- **Deterministic domain vocabulary enforcement.** Hallucinated categorical values
  (SaaS-tier words like "Premium"/"Standard"/"Basic" used for property types, cities,
  statuses) are replaced with domain-correct vocabulary from a built-in library —
  in both column `choices` and reference-table `inline_data`. Domain is detected via
  word-boundary matching so "reorder"/"disorders" don't false-match "order".
- **Richer system prompt.** Replaced the brittle blacklist with a complete worked
  real-estate example showing correct `inline_data`, `correlations` (not
  `outcome_curves`) for "price rises with sqft", and `foreign_key`-typed FK columns.
- **FK auto-detect skips primary-key columns.** `*_id` columns that are a table's
  own unique PK are no longer wrongly promoted to foreign keys.

### Notes

- 962 tests pass. Verified end-to-end: a deliberately hostile schema (bad params,
  circular FKs, empty reference tables, blacklisted values, all at once) parses,
  validates, and generates without a single crash; and "price rises with square
  footage" now yields prices with mean ~$492k / min $0 / max ~$977k, correlation intact.
- Studio-side companion (separate repo): a **Refine Schema** chat bar in the Design
  view + `POST /engine/refine-schema` for token-efficient natural-language schema edits.

## [0.8.1.13] - 2026-07-01

### Fixed

- **Correlation language no longer hallucinated as outcome_curve.** Phrases like
  "price rises with square footage" and "price falls with distance from city center"
  describe cross-column statistical relationships, not time-series. The system prompt
  now has an explicit disambiguation rule (Tool 5) with a concrete real-estate example
  so the LLM emits `correlations` on the table instead of inventing a `listing_date`
  outcome_curve that was never requested.
- **Reference table inline_data now uses domain-specific values.** Tables like
  `cities`, `property_types`, and `amenity_types` previously received generic
  business-tier labels ("Standard", "Premium", "Business", "Primary"). A new
  DOMAIN-SPECIFIC VALUES rule with concrete examples (cities → ["San Francisco", …],
  property_types → ["Apartment", "House", …]) prevents the LLM from reusing SaaS-tier
  vocabulary for real-world entity tables.
- **bedrooms / bathrooms now typed as int (not enum/categorical).** Added explicit
  smart defaults: `Bedrooms: int, categorical, choices: [1,2,3,4,5,6]` and
  `Bathrooms: float, categorical, choices: [1.0,1.5,2.0,2.5,3.0,3.5]`.
- **FK columns (*_id) now correctly typed as foreign_key.** Added a CRITICAL rule
  to the TRANSACTIONAL TABLES section: every column ending in `_id` that references
  another table must use `"type": "foreign_key"`, not `"text"` or `"int"`.

## [0.8.1.12] - 2026-06-30

### Fixed

- **Reference-table label columns produced business sentences instead of labels.**
  When the LLM auto-creates a lookup table (`payment_methods`, `churn_reasons`, …)
  without `inline_data`, the engine filled its label column — and columns named
  `method` or `reason` fell to the lorem-sentence generator, so a payment method
  read "Client requested a follow-up call." They now resolve to short realistic
  labels: a curated payment-method vocabulary (Credit Card, PayPal, Bank Transfer,
  …), short churn/return reasons, and `*_method` → category labels.
- **Small reference tables no longer repeat labels.** Label-family columns
  (category/status/type/industry/event/payment/reason) now sample WITHOUT
  replacement when the row count fits the vocabulary, so a 4-row `payment_methods`
  table gets four distinct methods. Large fact-table columns keep sampling with
  replacement to preserve their distribution.

## [0.8.1.11] - 2026-06-30

### Fixed

- **A single malformed `__rate_curves__` / `__outcome_curves__` directive no longer
  aborts the whole generation.** `from_dict_schema` raised a `ValueError` on the
  first invalid curve, so one bad directive (e.g. a frontend sending the wrong
  shape) produced *no data at all* — "Schema rejected by engine". Invalid curves
  are now skipped with a warning and the rest of the schema still generates,
  matching the resilience the LLM-parser path already had.

## [0.8.1.10] - 2026-06-29

### Fixed

- **`from_dict_schema` silently dropped several distribution parameters**, so a
  declared distribution degraded to its default and produced wrong data. Found by
  an intensive engine-conformance sweep. Now forwarded: poisson `lambda` (the
  passthrough list had only `lam`, but the generator reads `lambda` — broken both
  ways), binomial `n`/`p`, and per-column `null_rate` / `outlier_rate`. Because the
  studio canvas round-trips every schema (including LLM output) through
  `from_dict_schema`, this affected hosted generation too.
- **The simulator's numeric path lacked `binomial` and `zipf`.** Both fell through
  to `uniform[0, 1000]`, silently. `zipf` matters most: it is the distribution the
  0.8.1.9 prompt instructs the model to emit for heavy-tailed columns ("a few get
  most"), so a power-law request was producing uniform noise. `binomial` is now
  implemented and `zipf` is accepted as an alias of the Pareto sampler (shape
  param `a`), on both the integer and float paths.
- **Cross-table formulas mis-joined when the parent PK name differed from the
  child FK name.** `billed = hours * @employees.hourly_rate` resolved correctly
  only when the parent key and child FK shared a name; with the standard
  convention (parent PK `id`, child FK `employee_id`) the resolver fell back to
  matching the child's own `id` column, joining the child to the parent on the
  child's primary key and producing wrong values for most rows. The formula engine
  now (a) receives the authoritative FK column from the declared relationships and
  (b) never falls back to a literal `id` when guessing the FK.
- **Categorical rate curves leaked the base incidence on top of the target.** A
  `rate_curve` on a non-boolean categorical column (e.g. `status`, `true_value:
  "refunded"`) set the positive rows to the target but left negatives untouched —
  so rows already holding `true_value` from the base distribution added on top,
  pushing every period above target (Jan 0.14 vs 0.05 declared). Negatives that
  still hold `true_value` are now reassigned to another label, so the realised rate
  equals the declared rate exactly. Boolean/numeric flags were already exact.
- **A correlation and an outcome curve on the same column now warn.** They cannot
  both hold (the curve reorders the column to hit its sums, scrambling the
  correlation); the engine previously dropped the correlation silently and now
  emits a warning naming the column.
- **Self-referential foreign keys are now supported.** A common pattern —
  `employees.manager_id → employees.id`, threaded comments, category trees — was
  rejected by the validator as a "circular relationship". The validator now skips
  self-edges (as the topological sort already did); the self-FK is sampled from the
  table's own generated primary keys with full integrity.
- **Empty (`__rows__: 0`) tables are honoured.** A 0-row table was silently coerced
  to the default row count (and, when standalone, dropped from the output). It now
  produces an empty table with its declared columns. The `Table.row_count` model
  accepts `0` (only negatives are rejected).
- **A child of an empty parent gets NULL foreign keys, not orphans.** When a parent
  table has no rows, child FK columns previously fabricated random ids that pointed
  at nothing; they are now null, preserving referential integrity.
- Added `tests/test_engine_conformance.py`: a standing suite that validates the
  engine's output statistically (distribution fidelity, rate/curve conformance
  incl. categorical, correlation, cross-table formula joins) so this class of
  silently-wrong-data bug cannot regress.

### Changed

- **Sharpened the quantitative-pattern disambiguation** after JSON-level testing
  of 0.8.1.9. Two refinements, both verified against live model output:
  - The per-call user prompt no longer reinforces "extract them as
    outcome_curves" (which contradicted the new decision tree); it now points at
    the full toolbox.
  - A static categorical split ("70% resolved, 20% pending, 10% escalated") was
    being mis-emitted as a `rate_curve` now that rate curves are prominent. The
    prompt now draws a sharp line: percentages that sum across categories at one
    point in time → categorical `probabilities` (Tool 3); a single percentage
    that moves between two periods → `rate_curve` (Tool 2). Confirmed: the
    proportion case now emits `probabilities` and the churn-rate case still emits
    a `rate_curve`.

## [0.8.1.9] - 2026-06-29

### Added

- **`rate_curves` are now extracted from natural language.** A rate / proportion
  of a boolean or categorical outcome that changes over time ("churn rate rises
  from 2% to 9% over the year") is now emitted as a `rate_curve` and parsed into
  the schema. Previously the LLM had no way to express this and folded everything
  into `outcome_curves`. The engine already supported rate curves end to end; only
  the extraction layer (system prompt + parser) was missing.
- **Table-level `correlations` are now parsed from LLM output.** "Default rate
  rises as credit score falls" becomes a pairwise `{col_a, col_b, r}` correlation
  on the table (negative `r` for inverse relationships) instead of a degenerate
  empty curve.

### Changed

- **System prompt rewritten with a quantitative-pattern decision tree.** The model
  was funnelling every quantitative statement into an `outcome_curve`. The prompt
  now teaches four distinct tools and when to use each: `outcome_curves`
  (magnitude over time), `rate_curves` (rate/proportion over time), categorical
  `probabilities` (a static split like "70/20/10"), and `distribution_params`
  (a shape like power-law/long-tail). It also documents `depends_on` for
  conditional rates ("approval 80% auto / 60% health") and table `correlations`.

### Fixed

- **Curves on id / primary-key / foreign-key columns are dropped.** Models
  routinely attached a curve to a key column when no real measure existed
  (e.g. a curve on `video_views.id` or a rate on `tickets.status_id`). Both
  `outcome_curves` and `rate_curves` are now validated; a curve on a non-measure
  column is skipped with a warning instead of producing meaningless output.
- **Spurious curves are no longer invented.** The prompt now instructs the model
  to emit a curve only when the story actually describes a time trend, rather than
  for "ANY time-based pattern".
- **A semantic type in the `type` field no longer crashes the parse.** When the
  model emits `type: "email"` (or `url`, `phone`, `name`, …) — a `text_type`
  mistakenly placed in the `type` field — it is coerced to a `text` column with
  the intent preserved as `text_type`. Any wholly-unknown type falls back to
  `text` with a warning instead of raising a `ValidationError`.
- **Product `title`/`category` coherence on marketplace tables.** A
  "27-inch Monitor" tagged `books` is an obvious tell. `category` is now made
  coherent with the product name on any product/listing/catalog/marketplace
  table (previously only tables literally named `*product*`/`*item*`, and only a
  `name` column — `title` was ignored). The fix is category-authoritative when the
  category column is the more diverse signal, so coherence does not collapse the
  category distribution to a single value.

## [0.8.1.8] - 2026-06-28

### Fixed

- **`plans.name` generates person names or lorem sentences (LLM path and
  dict-schema path).** Multi-layer root cause, fully fixed:
  - `simulator.py` `_REALISTIC_TYPE_MAP["name"]` was hard-wired to
    `"person_name"`, bypassing all table-context logic. Changed to `"name"` so
    the context-aware handler in `realism.py` is reached.
  - Added a table-context–aware `semantic == "name"` handler: person tables →
    full name; company/vendor/org tables → company name; product/catalog tables →
    product name; event/action columns → event-type slug; everything else
    (plans, statuses, lookup tables) → short tier label.
  - Added a guard on `semantic == "person_name"`: bare `name`/`full_name`/
    `display_name` in a non-person table (the LLM mislabelling pattern) now
    returns a tier label or company name instead of a human name. Qualified
    columns (`customer_name`, `recipient_name`) and person tables are unaffected.
  - Removed the erroneous `^name` pattern from `engine_public._SEMANTIC_RULES`
    that was stamping `text_type: "name"` on every `plans.name` column before
    it reached the generator.
- **`industry` / `sector` / `vertical` columns generate lorem sentences.** Added
  a pre-inference block in `simulator.py` that calls `_infer_semantic` for
  columns with no declared `text_type` before they fall to the legacy
  sentence-generator path. Added `"industry"` semantic type with a curated 30-item
  `_INDUSTRY_LABELS` vocabulary (FinTech, Manufacturing, EdTech, …).
- **`event_name` / `action_name` columns generate lorem sentences.** Fixed by
  the same simulator pre-inference block. `_infer_semantic` now routes
  `*_name` columns whose qualifier or table context indicates an event/action to
  the new `"event_type"` semantic type (24-item `_EVENT_TYPE_LABELS` vocabulary).
  Also fixed via column-name check in the `semantic == "name"` handler so
  `action_name` is caught even when `compat.py` sets `text_type: "name"`.
- **`companies.name` generates tier labels after the `plans.name` fix.**
  Added `_COMPANY_TABLE_HINTS` tuple; company/vendor/org/merchant/… tables
  now route bare `name` columns to the `company_name` generator.
- **`products.name` / `items.name` generates tier labels.** Added product-table
  detection to both the `semantic == "name"` handler and `_infer_semantic`,
  routing these columns to `product_name`.
- **`customer_name` in non-person tables (invoices, orders) returns category
  labels from `_infer_semantic`.** The `*_name` suffix branch now inspects the
  column qualifier directly (customer/user/recipient → person_name;
  company/vendor/merchant → company_name) independently of the table name.
- **`domain` columns generate product-description sentences.** Added
  `semantic in ("url", "domain")` alias so `text_type: "domain"` from
  `engine_public._SEMANTIC_RULES` routes to the URL generator.

## [0.8.1.7] - 2026-06-27

### Fixed

- **Crash-proof against imperfect LLM output.** Cross-domain testing surfaced
  several ways a slightly-off model schema aborted the whole generation (and, in
  hosted use, silently fell back to the keyless parser). All are now coerced or
  skipped rather than fatal:
  - A `foreign_key` column with **no matching `Relationship`** (e.g.
    `sellers.tier_id` with no link to `tiers`) — the most common model slip. The
    parser now infers the parent table from the column name and adds the
    relationship, or demotes a genuinely-orphan FK to a plain `int` so the schema
    still validates.
  - Categorical `probabilities` given as mixed ints/strings, the wrong length, or
    not summing to 1 — now coerced to floats and renormalised, or dropped so the
    engine falls back to a uniform distribution (previously crashed `sum()`).
  - An `outcome_curve` `time_unit` outside `{day, week, month}` (e.g. `"quarter"`)
    is normalised; any still-malformed curve is skipped instead of failing the
    whole schema.
- **LLM-path value quality on lookup/dimension columns.** On the LLM schema
  path, free-text columns whose values the model didn't pin via `inline_data`
  fell to bad generators: a `plans.name` / `status` / `type` became **person
  names** or **lorem sentences**, and a `domain` column became a **product
  description**. `realism._infer_semantic` now (a) maps `domain`/`website`/`*_url`
  to a URL, (b) treats a bare `name` as a person only in person tables
  (users/customers/…) and otherwise as a short neutral label, and (c) routes
  `status`/`type`/`tier`/`category`/… and `*_name` label columns (`batch_name`,
  `block_name`, …) to short labels instead of lorem sentences.
  The system prompt is also reinforced so plans/statuses/types reliably ship as
  `is_reference` tables with real `inline_data` (e.g. Starter/Pro/Enterprise),
  which the engine already honours exactly.

### Added

- **AWS Bedrock provider (Claude via the Converse API).** `LLMSchemaGenerator`
  gains a `bedrock` provider so the LLM schema path can run on Amazon Bedrock —
  ideal as a credit-funded server default (Claude Haiku/Sonnet) with BYOK still
  available as an override. Credentials come from the standard AWS chain (env
  vars / IAM role), the region from `AWS_REGION`, and the model from
  `BEDROCK_MODEL_ID` (default `anthropic.claude-sonnet-4-5-20250929-v1:0` — the
  quality pick for schema generation; set a Haiku id for cheaper/faster).
  Install with `pip install 'misata[bedrock]'`. Uses the modern provider-
  agnostic Converse API (`bedrock-runtime.converse`), with a JSON nudge,
  output-token cap, throttle-aware retries, and an opt-in prompt-cache point on
  large system prompts (≥4k tokens).

## [0.8.1.5] - 2026-06-25

### Added

- **Resilience Phase 1 — recognisable schemas for unseen domains.** The
  compositional path (`composer`, used when no built-in domain matches) now
  produces far more usable data for niche/unknown domains (see
  `docs/resilience.md`):
  - **Measured-value columns.** Event entities that record a measurement
    (`reading`, `measurement`, `sample`, `scan`, …) now carry a numeric payload
    instead of just a date+status — a `sensor_readings` table is no longer an
    empty measurement. Scored events (`test`, `inspection`, `survey`) get a
    `score`.
  - **Story attribute extraction.** Named quantities in the prompt become real
    columns: "machines emitting **temperature and vibration** readings" yields
    `temperature_celsius` and `vibration_mm_s` with sane units and ranges
    (29 quantities recognised).
  - **Cardinality realism.** Unstated entity counts track the largest *stated*
    count and events scale off their parents, so "200 legal cases" no longer
    spawns 10,000 attorneys, and a 50-machine fleet yields readings proportional
    to machines rather than a flat 30,000.
  - **Honest coverage note.** Composed schemas state which columns are
    archetype-inferred and how to upgrade fidelity (capsule or sample CSV).

### Fixed

- **Integer `max` was exclusive (off-by-one).** Integer columns sampled with
  `rng.integers(low, high)` (numpy default `endpoint=False`), so a column
  declared `min: 1, max: 5` (e.g. a 1–5 rating) **never produced 5**, and
  `min: 0, max: 1` (a binary flag) never produced 1. `max` is now inclusive for
  both random and `unique` integer columns, matching how every other tool — and
  every user — reads a declared max. The full test suite passes unchanged
  (nothing depended on the off-by-one). Regression tests added.

### Added

- **Entity catalog columns now get realistic values, not sentences.** Building on
  the text-type fix, unambiguous entity columns (`product_name`, `item_name`,
  `product_description`, `menu_item`, `dish_name`, `restaurant_name`,
  `review_text`/`review_body`, `bio`, `caption`) are routed to the realistic
  catalog generators, producing e.g. `"Portable SSD 1TB"` and `"Pepperoni
  Calzone"` instead of generic business sentences — while person columns
  (`customer_name`) still get names.

### Docs

- **`_apply_null_rates` docstring corrected.** It claimed `nullable: true`
  defaulted to ~5% nulls; the engine only injects nulls when an explicit
  `null_rate > 0` is set (since `nullable` defaults to true for every
  dict-schema column, an implicit rate would riddle every column with nulls).
  The docstring now matches the long-standing behaviour.

### Fixed (text-type)

- **Greedy substring matching turned entity columns into people.** `compat.py`'s
  `text_type` inference scanned for any hint key as a *substring* of the column
  name, so `product_name`, `file_name`, `category_name`, `hostname`,
  `event_name`, `table_name` (and every other `*_name`) produced **human full
  names**, while `ip_address` / `mac_address` / `wallet_address` produced
  **street addresses**, and text `*_id` columns could borrow unrelated
  generators. The dict-schema / MCP path (used by no-code callers) was the most
  exposed. Replaced with token-aware matching (`_infer_text_type`): exact name,
  then identifier suffixes (`_id`, `_uuid`, `_token`, …) → `uuid`, then
  whole-word compound keys (`billing_address`, `first_name`), then head tokens
  guarded so `*_name` is only a person name when the qualifier is a person word
  (and `company_name`/`brand_name` → company), and `*_address` is only a street
  address when it isn't a network/crypto address. Ambiguous names now stay free
  text instead of guessing wrong. Regression tests in `test_regression_fixes.py`.
  This generalises the earlier `anonymous_id` UUID fix to the whole bug class.

## [0.8.1.1] - 2026-06-19

### Fixed

- **`_TEXT_TYPE_HINTS` wrong mappings.** `first_name` now correctly maps to
  the `first_name` text generator (was `"name"`); `last_name` to `"last_name"`
  (was `"name"`). Columns named after either would have produced full names
  instead of the matching first/last name.
- **`_TEXT_TYPE_HINTS` greedy substring matching.** Lookup now tries an exact
  match first (`col_name == hint_key`) before falling back to substring scan,
  so `"company_name"` no longer gets `text_type: "name"` from the `"name"` entry.

### Added

- **Expanded `_TEXT_TYPE_HINTS` coverage (30 new entries).** `compat.py` now
  resolves `city`, `town`, `country`, `postcode`, `postal_code`, `zip`,
  `job`, `job_title`, `position`, `username`, `domain`, `mobile`, `telephone`,
  `surname`, `family_name`, `organization`, `org_name`, `employer`, `street`,
  `billing_address`, `shipping_address`, and `display_name` to their correct
  engine text generators, with no manual `text_type` hint required in the dict.
- **Post-parse semantic enrichment in `StoryParser`.** `_enrich_schema_text_types`
  runs at the end of every `parse()` call, filling `text_type` for any `text`
  column whose name matches an unambiguous pattern but had no explicit type set.
  This covers the compositional fallback and generic fallback paths that previously
  produced bare `text` columns with no semantic generator.
- **`misata.spark` — Apache Spark and Delta Lake integration module.** New submodule
  for Databricks, EMR, Glue, and any PySpark 3.3+ environment (`pip install misata[spark]`).
  - `to_spark(tables, spark)` — converts all Misata pandas DataFrames to Spark DataFrames
    using an explicit `StructType` schema, avoiding Spark's type-inference pitfalls
    (int-with-NaN widened to double, object columns mis-typed).
  - `write_delta(tables, spark, catalog, database, mode, partition_by, cluster_by, merge_keys, table_properties, optimize_after_write)`
    — writes all tables to Delta with full Unity Catalog 3-part naming, automatic database
    creation, per-table partitioning, **liquid clustering** (`cluster_by`, with graceful
    fallback on Delta builds that lack the `clusterBy` writer API), and optional `OPTIMIZE`.
    Schema-evolution semantics are mode-correct: `overwrite` uses `overwriteSchema` (replace),
    `append` uses `mergeSchema` (add columns), and `merge` performs an idempotent
    `MERGE INTO` upsert keyed on `merge_keys` (for CDC / SCD pipeline testing).
    Columns declared `type: "date"` are written as Spark `DateType` (not `TimestampType`)
    by passing `schema_config=` — Misata stores both `date` and `datetime` as
    `datetime64[ns]`, so the schema is threaded through as the source of truth.
  - `append_to_delta(schema_config, spark, n_rows, ...)` — generates additional rows with
    PK offsets read from existing Delta tables and appends without overwriting; FK integrity
    is maintained within the new batch.
  - `write_delta_stream(schema_config, spark, batch_size, ...)` — streaming write for
    100M+ row datasets; yields and writes batches without buffering the full dataset.
  - `from_spark_schema(source, spark)` — converts a `StructType`, `DataFrame`, or
    fully-qualified table name string into a Misata `SchemaConfig`; preserves nullable
    flags and Unity Catalog column comments in Spark field metadata.
  - `from_catalog_table(table_name, spark)` — single-table import from Spark catalog.
  - `from_catalog_schema(spark, database, catalog, row_counts, infer_foreign_keys)` —
    imports all tables in a Spark database and auto-infers FK relationships from
    `{parent}_id` column naming (de-pluralisation-aware: `order_id` → `orders.id`).
  - `verify_delta_integrity(spark, relationships, catalog, database)` — runs Spark SQL
    `LEFT ANTI JOIN` to count and sample orphan rows for each FK; returns
    `SparkIntegrityReport` with `.ok`, `.summary()`, `.raise_if_invalid()`.
  - `generate_to_spark(schema_or_story, spark)` — one-liner: generate + convert to Spark.
  - `generate_to_delta(schema_or_story, spark, catalog, database, mode, ...)` — one-liner:
    generate + write to Delta, accepting either a `SchemaConfig` or a story string.
  - `DeltaWriteResult`, `SparkIntegrityReport`, `SparkIntegrityViolation` result dataclasses.
  - `append_to_delta` conforms its date typing to the **existing** target table, so an
    append never conflicts with a base table written under different date semantics.
  - `from_catalog_schema` emits a `UserWarning` listing any `*_id` columns it could not
    map to a parent table, rather than silently dropping a possible FK.
  - `from_spark_schema` reads only the public `.schema` (no private `_jdf` JVM bridge),
    so it works on Spark Connect / Databricks serverless sessions.
  - Validated end-to-end against **PySpark 3.5.3 + delta-spark 3.2.1 on JDK 17** via a
    guarded `tests/test_spark.py` suite (24 tests: pure-Python helpers always run;
    Spark+Delta integration auto-skips when PySpark is absent).
- **`spark` optional extra** in `pyproject.toml` (`pip install misata[spark]`). On Databricks
  serverless / Free Edition, install plain `misata` instead — PySpark is pre-installed and the
  module imports it lazily; installing the extra would stop a serverless session.
- **Databricks medallion tutorial** — [`examples/databricks/`](examples/databricks/): a
  complete fraud-detection pipeline (Bronze → Silver → Gold) tested end-to-end on synthetic
  data. It declares an exact monthly fraud-rate curve, generates four FK-linked tables, runs
  the real Silver/Gold transformations, and **asserts the Gold output against that known
  ground truth** — a CI-grade correctness test impossible with Faker or dbldatagen, whose data
  has no declared target to check against. Every cell is verified against real Spark + Delta.
- **`docs/spark.md`** — complete `misata.spark` API reference and Databricks guide.

### Added

- **Constraints and correlations in dict schemas.** `from_dict_schema` now accepts
  two table-level directives, matching the `__outcome_curves__` / `__rate_curves__`
  idiom shipped in 0.8.0.5:
  - `__constraints__` — row-level integrity rules (`inequality`, `col_range`,
    `max_per_group`, …). A constraint's `name` is auto-synthesised from its shape,
    so dict/LLM/MCP callers no longer have to invent one.
  - `__correlations__` — pairwise Pearson targets between numeric columns, enforced
    post-generation via the existing Iman-Conover pass.

### Fixed

- **`inequality` and `col_range` constraints are now enforced during generation.**
  Both types existed on the `Constraint` model but the simulator never applied them —
  only the standalone `misata.constraints` toolkit knew how, and it was not wired into
  the generation pipeline. They now run in the post-batch constraint pass:
  - `inequality` (`column_a <op> column_b`) supports `action="drop"` (remove violating
    rows) and `action="cap"` (snap `column_a` onto `column_b`), and works on **datetime**
    columns — the common `visit_date >= enrollment_date` case the prior toolkit path
    could not handle.
  - `col_range` (`low_column <= column <= high_column`) clips the middle column row-wise
    (`cap`) or drops out-of-range rows (`drop`).
  Rows with nulls on either side are left untouched — the rules govern fully-populated
  pairs only.

## [0.8.1.0] - 2026-06-18

Deep statistical realism overhaul. Ten new engine features, three new export
targets, domain validation, reproducible diff mode, and a completely rewritten
MCP agent guide. This release closes the gap between synthetic data that passes
pipeline tests and synthetic data that passes statistical method validation.

### Added

**MNAR missingness.** `missing_if` now accepts `mechanism: MNAR` — the null
probability is tied to the column's own (unobserved) value rather than a
separate predictor. Use when the reason for missingness is the value itself
(e.g. patients with very high lab values are more likely to drop out).

**`@parent` in distribution parameters.** Float column `mean` and `std` can
now be a formula referencing a parent entity:
```python
"hba1c": {"type": "float", "distribution": "normal",
           "mean": {"formula": "@patients.hba1c_baseline"}, "std": 0.40}
```
The engine resolves the FK per-row, so each child row's distribution is
anchored to its parent entity's value. Enables realistic longitudinal data
where within-patient variation is modelled separately from between-patient
variation.

**Full correlation matrix syntax.** `__correlations__` now accepts a matrix
block in addition to the pairwise list:
```python
"__correlations__": {
    "matrix": {
        "columns": ["hba1c", "glucose", "bmi"],
        "values": {
            "hba1c":   [1.00, 0.65, 0.28],
            "glucose": [0.65, 1.00, 0.22],
            "bmi":     [0.28, 0.22, 1.00],
        }
    }
}
```
The matrix is expanded into pairwise pairs and passed to the existing
Iman-Conover pass. Pairwise list syntax still works unchanged.

**Hierarchical ICC cluster effects (`__cluster_effect__`).** Defined on the
parent table, applies per-entity random intercepts to child columns:
```python
"sites": {
    "__cluster_effect__": {
        "affects_table": "patients",
        "affects_columns": {"systolic_bp": {"icc": 0.18, "sd_total": 18.0}}
    }
}
```
`sd_between = sqrt(icc) * sd_total`. Alternatively supply `sd_between`
directly. Required for any multi-site or multi-centre design — without it
all sites look identical and any ICC test will detect the synthetic origin.

**Domain-aware validation (`misata.validate_domain`).** Runs after generation
to surface physiologically or financially impossible values:
```python
report = misata.validate_domain(tables, domain="clinical_trial")
print(report.summary())   # [ERROR] patients.hba1c: 3/1000 above max (14.0 %)
assert report.passed
```
Built-in registries for `clinical_trial` / `clinical` (HbA1c, glucose, BMI,
BP, heart rate, …) and `financial` / `fintech` (price, amount, discount, …).
Custom ranges via `custom_ranges` dict. Declare `__domain__` in the dict schema
to attach the domain to the `SchemaConfig` for downstream tooling.

**SQL INSERT export (`misata.to_sql`).** Writes `CREATE TABLE IF NOT EXISTS` +
chunked `INSERT INTO` statements per table. Dialect options: `ansi` (default),
`postgresql`, `mysql`.

**Apache Arrow IPC export (`misata.to_arrow`).** Writes `.arrow` files via
`pyarrow`. Requires `pip install pyarrow`; raises `ImportError` otherwise.

**`generate_diff` — reproducible incremental rows.** Reads existing PKs from a
directory, generates new rows with PKs offset above the existing maximum, and
writes the new-rows-only DataFrames. Safe to append to existing CSVs without ID
collisions:
```python
new_rows = misata.generate_diff(schema, existing_dir="./data/", new_rows={"orders": 500})
```

**Stratified distribution profiles (`profiles`).** A `profiles` list on any
column carries different distributions per subgroup. The `when` expression is
evaluated as pandas eval against already-generated columns.

**MAR informative missingness.** `null_when` (conditional expression) and
`missing_if` (predictor-scaled null probability) for Missing-At-Random dropout.

**Exact incidence control (`exact_incidence`).** `floor(n * rate)` exact True
values; per-group rates via `group_by` + `rates`.

**AR(1) / time-series autocorrelation (`time_series`).** Models: AR1,
LINEAR_TREND, RANDOM_WALK, MEAN_REVERSION within each entity group.

**State machine terminal states (`__state_machine__`).** Markov chain
traversal to terminal state, preserving declared transition probabilities.

**Fully rewritten MCP tool docstring.** The `generate_from_schema` tool
docstring is now a complete agent design guide covering every feature, when to
use each one, common mistakes, and 10 explicit design rules for getting the best
result in a single pass.

## [0.8.0.5] - 2026-06-18

Realism and contract-completeness release. 781 tests, 0 failures.

All unreleased work since 0.8.0.4 ships here: mimic now reproduces alphanumeric code
columns structurally, floats keep their decimals, charm-price quantization is blocked on
profiled data, outcome curves and rate curves are reachable from dict schemas, and
inequality/col_range constraints plus pairwise correlations are now enforced during
generation rather than silently ignored.

### Fixed

- **Code columns survive mimicry.** Alphanumeric identifier columns (Titanic's Ticket
  "A/5 21171", Cabin "C85") previously fell through to prose generation and came back as
  product-description sentences. The profiler now detects code-shaped columns, infers
  their character-class skeletons, and reproduces them as weighted patterns: same shapes,
  zero verbatim values copied.
- **Mimicked floats keep their cents.** `_infer_decimals` searched for a literal
  backslash-dot and never matched, so every profiled float column was generated with 0
  decimals. A mimicked Fare of 7.25 stayed 7.25-shaped again.
- **No charm-price quantization on profiled columns.** The fitted distribution from real
  data is ground truth; mimic now opts out of semantic quantization so a 7.25 fare cannot
  become 7.00.

### Added

- **Weighted pattern lists.** `pattern` accepts a list with optional `pattern_weights`,
  drawing one shape per row; `[a-z]` classes now expand in patterns. Both reachable from
  dict schemas.
- **Outcome curves in dict schemas.** `__outcome_curves__` and `__rate_curves__` as
  top-level directives: declared aggregate and rate targets are now reachable from the
  plain-dict contract (Studio, MCP agents, non-Python callers), validated at
  schema-compile time, hit exactly at generation time.

## [0.8.0.4] - 2026-06-11

Patch release. 761 tests, 0 failures.

### Fixed

- **`pattern` and `text_type` now reach the engine from dict schemas.** `from_dict_schema`
  dropped both keys, so the pattern codes shipped in 0.8.0.3 and explicit semantic text
  types were unreachable for Studio, MCP agents, and any non-Python caller.
- **Thousands separators in stories.** "A fintech with 2,000 customers" previously
  parsed the scale as 0 (the regex stopped at the comma) and crashed generation.
  Scale extraction now accepts `2,000`, `20,000`, and `1.5M` alike.
- **Declared `text_type` wins over column-name inference.** A column named `contact`
  declared as `person_name` previously generated description text because name-based
  inference outranked the explicit declaration. The schema's word is now final; inference
  only fills gaps.

## [0.8.0.3] - 2026-06-11

Enterprise simulation release. Misata can now generate a complete, internally-consistent
company dataset where every number ties together — the kind of deeply interconnected data
no other synthetic-data library produces. 757 tests, 0 failures.

### Added

- **Realism core.** Six deterministic mechanisms that kill the classic synthetic-data
  tells: joint name-gender-culture identities, semantic temporal profiles (appointments
  on 15-minute business grids; no nanosecond noise anywhere), Zipf-Mandelbrot categorical
  marginals, geographic facts (289 city coordinates; route distances and travel times are
  computed, not sampled), rating-conformant grammar microtext (lorem ipsum removed), and
  numeric quantization (durations on calendar grids, charm prices).
- **Compositional schema synthesis.** Unknown domains get structural multi-table schemas
  composed from the story's own entities (archetype lattice + FK wiring) instead of
  template confabulation or a single generic table; weak keyword matches are gated.
- **MCP schema-first agent contract.** New `generate_from_schema` tool: the agent designs
  the schema dict, Misata returns data plus a per-relationship integrity proof.
- **Capsules.** Shareable single-file domain vocabulary packs: mine from CSVs
  (`misata capsule create --from-csv`), generate once with an LLM, or write by hand;
  `generate(..., capsule=...)` makes them drive matching columns deterministically.
- **Pattern codes.** `pattern: "REC-\\d{5}"` on text columns for SKU/reference codes.


- **Flagship pharma CRO domain.** `misata.generate("A pharmaceutical CRO with 60
  employees, 20 clinical research projects, and clients")` now produces a full four-table
  company (clients → projects → employees → timesheets) whose figures reconcile end to
  end: `timesheets.billed_usd = hours * employee.hourly_rate`, `projects.revenue_usd =
  sum(billed)`, `projects.total_hours = sum(hours)`, timesheet dates inside each project's
  window, and a 24h/day capacity cap. Run a `GROUP BY ... JOIN` and the totals add up.
- **`from_dict_schema` full feature passthrough.** The plain-dict entry point (used by
  LLMs and non-Python callers) now exposes the complete engine: `distribution` and its
  shape parameters (`mu`/`sigma`/`mean`/`std`/`alpha`/...), `probabilities`, `formula`,
  `depends_on`, `mapping`, `zero_inflate`, `rollup`, `references`, `relative_to`,
  `null_if`, and boolean `probability`. Previously these were silently dropped, so a dict
  schema lost its distributions, exact percentages, and formulas.

### Fixed

- **Cross-table formula resolution.** `@parent.column` lookups (e.g. `hours *
  @employees.hourly_rate`) now resolve the parent's real primary key (`employee_id`,
  `customer_id`) instead of a hardcoded `id`, and the generation context retains the
  parent columns a child formula references. These lookups previously returned 0 / garbage
  on any schema not keyed on a literal `id`.
- **Constraint → formula ordering.** Formula columns are re-applied after business-rule
  constraints, so a derived value stays consistent when a constraint changes its inputs.
  Before this fix, a capacity cap that reduced `hours` left `billed_usd` computed from the
  pre-cap value, and the revenue roll-up summed the stale figures.

## [0.8.0.2] - 2026-06-10

Realism and correctness release. Focus: making generated relational data *reconcile* the
way real data does, and closing a multi-batch correctness gap. 633 tests, 0 failures.

### Added

- **Cross-table aggregate roll-ups** (`misata/rollups.py`) — parent summary columns now
  reconcile with child rows: `customers.total_spent` equals `sum(orders.amount)` per
  customer, surviving a `GROUP BY ... JOIN`. Declare on a column via
  `distribution_params={"rollup": {"from_table": "orders", "fk": "customer_id",
  "agg": "sum", "column": "amount"}}`. Aggregations: `sum`, `count`, `mean`, `max`, `min`.
  Optional `where` filter (`{"status": "completed"}`, scalar or list). Exact
  reconciliation, FK-safe, deterministic.
- **Zero-config roll-up inference** — when a parent column name explicitly names a child
  table (`num_orders`, `total_orders`), the roll-up is inferred automatically. Deliberately
  conservative: declines on ambiguous names (`total_sales`, `stock_count`) rather than
  produce a wrong number, so there are no false positives on the built-in domains.
- **Zero-inflated distributions** — `distribution_params={"zero_inflate": 0.3}` injects a
  spike of structural zeros (free-tier, no-spend periods) on top of any base distribution,
  applied after the `min` clamp so structural zeros are not lifted. Opt-in; not
  auto-applied to curated domains that already model semantic zeros.

### Fixed

- **Relative-curve cross-batch convergence** — relative outcome curves
  (`relative_value` control points) now hold their shape *exactly* regardless of
  `batch_size`. Previously, generating a >10k-row table in multiple batches drifted the
  shape (e.g. a 4× December/January ratio fell to ~3.5× at small batch sizes). Per-month
  factors are now interpolated for all months and corrected against actual accumulated row
  counts.
- **YAML round-trip for generation features** — `rollup`, `zero_inflate`, `depends_on`,
  `mapping`, `formula`, and `inherits_curve_from` now survive
  `save_yaml_schema` → `load_yaml_schema`. They were previously dropped on load, silently
  disabling these features for schemas committed to `misata.yaml`.

### Notes

- The accompanying arXiv preprint (arXiv:2606.08736v1) describes the exact-aggregate
  engine; this release extends it from temporal aggregate conformance toward *relational*
  aggregate coherence (parent/child roll-ups).

## [0.8.0] - 2026-05-10

### Research

- Posted **"Declarative Outcome-Conformant Synthesis: Exact, Closed-Form Specification Satisfaction and a Conformance Benchmark"** (arXiv:2606.08736v1) — an arXiv preprint formalising Misata's exact-aggregate engine. Shows the mechanism is exactly conditional-sum sampling of a Gamma population (Lukacs' characterisation), contributes **SpecBench** (a conformance benchmark for cold-start relational synthesis), and reports that off-the-shelf imitation synthesisers miss declared monthly aggregates by 74–86% (per-period-conditioned ~19%) while the closed-form engine reaches exactly 0.

### Added

#### Mimic mode — privacy-safe synthetic twins from real CSVs
- `misata/profiler.py` — `DataProfiler` class that analyzes every column: distribution fitting (lognormal/normal/uniform), cardinality detection, date range capture, semantic type inference
- `misata.mimic(source, rows, seed)` — one-liner public API; accepts CSV path, DataFrame, or list of either for multi-table mimicry
- `misata mimic <file.csv>` CLI command with `--rows`, `--output`, `--seed` flags
- Detects email, name, city, country, latitude, URL, phone, and more automatically

#### Geospatial realism
- `CITY_GEODATA` in `vocab_seeds.py` — 60+ cities across 20 countries with real centroid coordinates and postal prefixes
- `_generate_latitude`, `_generate_longitude` — coordinates cluster around real city centroids with natural Gaussian scatter (~20–35 km)
- `_generate_postal_code` — format-correct codes using per-country prefix patterns
- `text_type: "latitude"`, `"longitude"`, `"postal_code"` — auto-detected from column names `lat`, `lng`, `zip`, `postal_code`, etc.

#### Long-form text generators
- `_generate_review` — multi-sentence product reviews, sentiment-weighted 65/22/13% positive/neutral/negative
- `_generate_support_ticket` — realistic issue descriptions with context sentences
- `_generate_email_body` — greeting + business body + closing format
- All three auto-detected from column names and table context

#### Correlation engine (Iman-Conover)
- `Table.correlations` field — declare pairwise Pearson correlations: `[{"col_a": "age", "col_b": "salary", "r": 0.65}]`
- `DataSimulator._apply_correlations` — Cholesky decomposition → correlated normal scores → rank re-ordering; preserves marginal distributions exactly
- Supports multiple pairs simultaneously; silently skips if correlation matrix is not positive-definite

#### Anomaly injection
- `anomaly_rate` param on any `Column` — e.g. `"anomaly_rate": 0.02` injects outliers into 2% of rows
- Numeric: values at 3–6 standard deviations from the mean
- Categorical/text: sentinel `"__anomaly__"` value for downstream detection
- Applies after null_if and formulas, before outcome curves

#### Jupyter magic
- `misata/magic.py` — `%load_ext misata.magic` registers `%%misata` cell magic
- Options: `rows=N seed=N` on the magic line
- Injects `_misata` dict and per-table `<name>_df` variables into notebook namespace
- Renders HTML summary table with row counts and column previews

#### REST API — `POST /generate`
- New endpoint on the existing `misata serve` server
- Body: `{story, rows, seed, format}` — no API key required, uses rule-based StoryParser
- Response: `{tables: {...}, meta: {domain, row_counts}}`
- `format: "columns"` returns dict-of-arrays instead of list-of-records

#### Documentation
- `docs/guides/mimic.md` — full mimic mode reference
- `docs/guides/geospatial.md` — coordinate generation and postal codes
- `docs/guides/long-form-text.md` — reviews, tickets, email bodies, captions
- `docs/guides/correlations.md` — Iman-Conover engine with domain examples
- `docs/guides/anomaly-injection.md` — outlier injection with fraud detection example
- `docs/guides/jupyter.md` — magic setup and workflow
- `docs/guides/rest-api.md` — HTTP API reference with curl, JS, and Go examples
- All 7 pages added to `mkdocs.yml` navigation

#### Five new domain schemas
- **CRM** — `companies`, `contacts`, `deals`, `activities`; pipeline stages, deal values, close dates, activity types
- **Crypto / Web3** — `wallets`, `tokens`, `transactions`, `token_prices`; blockchain addresses, wallet balances, token symbols, USD prices
- **Insurance** — `customers`, `policies`, `claims`, `payments`; policy types, premium amounts, claim status, coverage limits
- **Travel** — `users`, `hotels`, `flights`, `bookings`, `reviews`; airport codes, seat classes, booking status, cancellation reasons (conditional null)
- **Streaming** — `subscribers`, `content`, `watch_history`, `ratings`; churn coherence (`churned_at` only set when `is_churned = true`), content genres, watch duration
- All five domains fully integrated into the 18-domain test matrix (113 tests: parse + validate, generate at two scales, FK integrity, YAML roundtrip, determinism, rows=1)

#### Locale-aware phone numbers
- `_generate_phone_number()` in `realism.py` — uses locale pack's `phone_prefix` to produce format-correct numbers (US: `+1-###-###-####`, UK: `+44 #### ######`, IN: `+91-#####-#####`, DE: `+49 ### #######`, etc.)
- Columns named `phone`, `mobile`, `telephone`, or `tel` automatically route to the locale-aware generator
- Removed phone from the Faker passthrough list so custom formatting is always applied

#### Temporal coherence improvements
- `after_column` + `max_date: "today"` — date columns derived from another column (e.g. `hire_date` after `date_of_birth`) are now capped at today, preventing future-dated hire dates
- `date_diff_to: "today"` — float column deriving exact tenure in fractional years from a reference date column (e.g. `tenure_years` from `hire_date`)
- Age coherence enforced in HR schema: employees are at least 18 years old at hire, never hired in the future
- Hire date → tenure derived on the same row without separate distributions

#### Name-derived email addresses
- Email columns adjacent to `first_name` + `last_name` columns in the same table automatically adopt the person's name (`jane.doe@acmecorp.com`) instead of generating unrelated random emails

#### DetectionReport and preview() API
- `DetectionReport` dataclass — structured account of what `StoryParser` understood: `domain`, `domain_confidence` (`"high"` / `"low"` / `"none"`), `matched_keywords`, `near_misses`, `scale_params`, `temporal_events`, `locale`, `table_preview`, `total_rows`, `warnings`
- `DetectionReport.summary()` — renders a concise multi-line human-readable summary with table widths and column counts
- `misata.preview(story, rows)` — one-liner public API returning a `DetectionReport`; call this before `generate()` for a confirmation step
- `StoryParser.detection_report()` — access the last parse's report directly on the parser instance

#### Scored domain detection
- Domain detection changed from first-match (dict order) to scored: **+5** if the literal domain name appears in the story, **+1** per matched keyword
- Prevents "fintech with crypto wallets" from matching SaaS just because "churn" appears; the "fintech" literal gives fintech +5 and wins
- `crypto` moved before `fintech` in `DOMAIN_KEYWORDS` (both have "wallet"; crypto keywords are more specific)
- `_matched_keywords` and `_near_misses` recorded on every parse for transparent reporting

#### JSON Schema for misata.yaml
- `schema/misata.schema.json` and `misata/_schemas/misata.schema.json` — Draft 2020-12 JSON Schema with descriptions on every field, all 18 domain names enumerated, all text types enumerated
- `misata.json_schema()` — public function returning the loaded schema dict
- `misata.JSON_SCHEMA_URL` — constant pointing to the published schema URL for the `yaml-language-server` header
- `misata init` scaffolds `misata.yaml` with `# yaml-language-server: $schema=...` header for editor auto-complete

#### Actionable validation error messages
- `SchemaValidationError.issues` now includes fix hints on every message:
  - Probability sum: `"Fix: scale all values down by ×0.8333, or adjust one value by -0.2000"`
  - Length mismatch: `"Fix: add N more probabilities entries"`
  - FK without relationship: suggests the exact `Relationship(parent_table='...', ...)` call to add
  - OutcomeCurve / ScenarioEvent column not found: `"Fix: columns in 'table': col1, col2, ..."`
  - Cycle detection: `"Circular dependency: A → B → A"`

#### MCP server — expose Misata to AI agents
- `misata/mcp/server.py` — FastMCP server exposing five tools over stdio:
  - `list_domains` — lists all 18 domains with trigger keywords and a sample story each
  - `preview_story` — dry-run detection, table preview, row counts, and warnings without generating
  - `inspect_schema` — full schema (every column, type, params, relationships, outcome curves)
  - `generate_dataset` — generates CSV files, returns paths + per-table row samples; `sample_rows` capped at 50
  - `validate_yaml` — two-layer structural (JSON Schema) + semantic (fix-hint) YAML validation
- All five tools wrap exceptions and return `{"ok": false, "error": "...", "suggestion": "..."}` — agents recover gracefully instead of seeing Python tracebacks
- `misata-mcp` console script — launch via stdio; Claude Desktop, Cursor, Windsurf, Zed, Continue all supported
- `pip install "misata[mcp]"` — new optional extra pulling `mcp>=1.0.0` and `jsonschema>=4.0.0`
- `smithery.yaml` in repo root — enables auto-indexing on Smithery.ai
- `docs/guides/mcp.md` — install guide, Claude Desktop config, tool reference, example prompts, MCP Inspector debugging

#### Narrative story patterns — quarterly, seasonal, and multiplier
- **Quarterly modifiers**: `"Q4 spike"`, `"dip in Q3"`, `"strong Q4"`, `"Q1 slump"` expand to all three constituent months with the appropriate factor
- **Quarter-level anchors**: `"$100k in Q2"` pins months 4, 5, and 6 all at $100k
- **Named seasonal events**: `"Black Friday"` → Nov ×1.55, `"Christmas"` → Dec ×1.40, `"holiday season"` → Dec ×1.35, `"summer slump"` → Jul+Aug ×0.75, `"back to school"` → Aug ×1.20, `"New Year"` → Jan ×1.25, `"tax season"` → Apr ×1.20
- **Relative multipliers**: `"doubled"` → 2×, `"tripled"` → 3×, `"10x growth"` → 10×, `"halved"` → 0.5×, `"Nx"` notation, `"grew 300%"` → 4× factor
- **One-anchor multiplier**: `"$50k in January, doubled by December"` pins Jan at $50k and derives Dec at $100k exactly
- **Extended qualitative keywords**: `slump`, `boom`, `crash`, `slow`, `strong`, `push`, `flat` alongside existing `dip`, `peak`, `spike`, `surge`
- `CURVE_SIGNAL_TOKENS` extended to trigger on `"q1"–"q4"`, `"black friday"`, `"christmas"`, `"summer slump"`, `"doubled"`, `"tripled"`, `"halved"`

#### Examples and test coverage
- `examples/narrative_to_data.py` — end-to-end demo: `preview()` → generate → ASCII monthly bar chart → assertions on curve shape
- `tests/test_mcp_server.py` — 17 tests covering all five tools, error recovery contract, determinism, temp-dir behaviour, sample cap
- `tests/test_narrative_patterns.py` — 30 tests: quarter modifiers, named events, multipliers, extended keywords, integration stories
- `tests/test_domain_hardening.py` — 113 tests: 18 domains × (parse+validate, generate at 2 scales, FK integrity, YAML roundtrip, determinism, rows=1)
- `tests/test_detection_report.py` — 13 tests: DetectionReport contract, confidence levels, near_misses, table preview, no-domain warnings
- Total test count: **581 passing**

## [0.7.2] - 2026-04-20

### Added

#### Food delivery domain
- `StoryParser._build_fooddelivery_schema` — new domain with 5 tables: `restaurants`, `customers`, `couriers`, `orders`, `order_items`
- Cuisine type, delivery fee, avg prep time, vehicle type, payment method, customer rating columns — all with calibrated distributions
- `delivered_at` uses `after_column: placed_at` so every order delivery is chronologically valid
- `DOMAIN_KEYWORDS["fooddelivery"]` moved before `ecommerce` so UberEats/DoorDash stories don't fall through to the generic ecommerce schema

#### Social domain improvements
- `_generate_caption` — realistic social media captions with emoji and hashtags via template engine (replaces product-description Lorem Ipsum)
- `_generate_bio` — role + vibe + optional emoji format (e.g. "Developer | sharing what I love 🚀")
- `caption` and `bio` text types now route correctly through `_infer_semantic` in `RealisticTextGenerator`

#### Ecommerce domain improvements
- `products` table added (product_id, name, category, price, stock_count, rating)
- `orders` now FK to `products` for realistic item linkage

#### Realism engine hardening
- Fixed `Set[str]` / `List[str]` typing imports in `realism.py` (Python 3.10 built-in generics)
- `_infer_semantic` extended to handle `bio`, `caption`, `description`, and product/item/listing tables

#### Simulator improvements
- Integer columns with only `min`/`max` (no `mean`) now default to `"uniform"` distribution (was `"normal"` — produced mean-heavy clusters)
- `after_column` date param: generated date is always ≥ base column + `min_delta_days`
- `_REALISTIC_TYPE_MAP` expanded with `city`, `state`, `country`, `username`, `product_name`, `description`

#### Distribution fixes
- Logistics `estimated_hours`: lognormal instead of uniform
- Logistics `delivered_at`: `after_column: shipped_at` — eliminates delivery-before-shipment rows
- HR `net_pay`: formula column (`gross_pay * (1 - tax_withheld)`) — eliminates net > gross violations
- Social `follower_count`: lognormal power-law (median ~245, tail ~50M) — replaced broken Pareto
- Fintech `transaction_amount` / `amount`: sigma lowered to 1.3 for realistic spread
- Real estate `state`: US states categorical with real population-weighted probabilities
- Marketplace `price` / `amount`: lognormal with realistic e-commerce spread

### Fixed
- `parent_comment_id` in social `comments` was compressing to max ~167; now uniform up to `num_comments`

## [0.7.1] - 2026-04-16

### Added

#### Localisation system — 15 locale data packs, automatic story detection
- `misata/locales/packs.py` — `LocalePack` dataclass with real statistical data per country: salary medians (OECD/World Bank/ILO 2023–24), lognormal salary priors, age distributions, currency codes and symbols, phone prefixes, postcode patterns, national ID formats (SSN, NIN, Steuer-IdNr, NIE, CPF, Aadhaar, etc.), ranked top cities, company suffixes, VAT rates, timezones
- 15 built-in locales: `en_US`, `en_GB`, `de_DE`, `fr_FR`, `pt_BR`, `es_ES`, `hi_IN`, `ja_JP`, `zh_CN`, `ar_SA`, `ko_KR`, `nl_NL`, `it_IT`, `pl_PL`, `tr_TR`
- `misata/locales/detector.py` — `detect_locale_from_story(story)`: keyword + currency symbol + city scoring with per-signal weights; fires automatically from any story string — no annotation needed
- `misata/locales/registry.py` — `LocaleRegistry` with per-locale Faker instance cache (process-level singleton); `supported_locales()` list
- `TextGenerator(locale=)` — Faker-backed locale-aware generation for names, addresses, phone numbers, postcodes, and national IDs; pure-Python `_expand_pattern()` handles regex patterns (`\d{5}`, `[A-Z]{2}\d{3}`) with no additional dependencies
- `RealisticTextGenerator(locale=)` — uses Faker for locale-specific names, cities, and company suffixes; asset-backed vocabulary (Kaggle enrichment) always takes precedence over locale defaults
- `apply_locale_priors(column, params, locale)` in `domain_priors.py` — automatically overlays locale-specific lognormal salary distributions and age normal priors; only fires when the user has not explicitly set distribution parameters
- `StoryParser` auto-detects locale and injects it into `schema.realism.locale` — "Brazilian fintech with R$ payments" → `pt_BR` with no extra code
- `misata generate --locale de_DE` — CLI flag to force or override locale at generation time
- `misata.LocalePack`, `misata.LocaleRegistry`, `misata.LOCALE_PACKS`, `misata.detect_locale`, `misata.get_locale_pack` all exported from top-level `__init__.py`
- `faker>=20.0.0` added as a core dependency (was already used transitively; now declared)

#### YAML schema-as-code (`misata init`)
- `misata/yaml_schema.py` — first-class YAML schema format: more readable than Synth's JSON, no LLM required (unlike syda)
- `misata.load_yaml_schema(path)` — load a `misata.yaml` file into a `SchemaConfig` for immediate generation
- `misata.save_yaml_schema(schema, path)` — round-trip serialize any `SchemaConfig` back to YAML; commit it to git
- Arrow shorthand for relationships: `"users.user_id → orders.user_id"` (also accepts ASCII `->`)
- Per-table and top-level constraints in YAML with explicit `table:` field for unambiguous assignment
- `MISATA_YAML_TEMPLATE` — commented starter schema written by `misata init`
- `misata generate` auto-detects `misata.yaml` in the working directory if no other source is given

#### `misata init` CLI command
- Three modes: `misata init` (template scaffold), `misata init --db <url>` (DB introspection), `misata init --story "..."` (story parse)
- `--output` / `--force` flags; refuses to overwrite without `--force`
- Makes Misata's workflow parallel to `synth init` — schema lives in git, reproducible across the whole team

#### New constraint types
- `InequalityConstraint(col_a, operator, col_b)` — enforces `col_a OP col_b` (e.g. `price > cost`) on every row; fixes violations by adjusting `col_a` with a small offset
- `ColumnRangeConstraint(column, low_col, high_col)` — clips `column` to `[low_col, high_col]` per row
- `ConstraintEngine.from_schema_constraint(c)` — factory method dispatching all constraint types from a `schema.Constraint` Pydantic model
- `schema.Constraint` model extended with `inequality` and `col_range` types and five new optional fields: `column_a`, `operator`, `column_b`, `low_column`, `high_column`
- Both constraint types available in `misata.yaml` constraints list and in `__all__`

### Changed
- README restructured to show all six generation entry points with DB seeding as a hero workflow; comparison table now includes Synth and syda
- Version badge and `__version__` updated to 0.8.0

### Tests
- 31 new tests: `tests/test_yaml_schema.py` (load/save/round-trip, arrow relationships, constraint parsing), `TestInequalityConstraint`, `TestColumnRangeConstraint`, `TestCLIInit`; suite grows from 283 → 314 passing

---

## [0.7.0] - 2026-04-14

### Added

#### Document generation
- `misata.generate_documents(tables, template, table, output_dir, format)` — renders one document per row from any generated table; output can be `"html"` (default), `"markdown"`, `"txt"`, or `"pdf"` (requires `pip install "misata[documents]"`)
- `DocumentTemplate` — Jinja2-backed renderer; accepts a built-in name, a raw template string, or a file path
- Five built-in templates: `"invoice"`, `"patient_report"`, `"user_profile"`, `"transaction_receipt"`, `"generic"`
- `"auto"` mode: picks the best built-in template by inspecting column names
- `misata.list_document_templates()` — returns all built-in template names
- Added `jinja2>=3.1.0` to core dependencies; added `documents` optional extras group (`weasyprint`)

#### Multi-provider LLM support
- `LLMSchemaGenerator` now supports five providers: `"openai"`, `"groq"`, `"anthropic"`, `"gemini"`, `"ollama"`
- Anthropic uses its native SDK wire format; Gemini uses the OpenAI-compatible endpoint; Ollama works fully locally (no API key)
- Provider detected automatically from environment keys or explicit `provider=` argument

#### Custom callable generators
- `generate_from_schema(schema, custom_generators={table: {col: fn}})` — override any column with a Python callable
- Two supported signatures: vectorized `fn(df, context_tables)` returning an array, or per-row `fn(row, col_name, context_tables)` returning a scalar
- Signature detected automatically via `inspect.signature`

#### Schema import and FK integrity
- `misata.from_dict_schema(schemas, row_count, seed)` — converts a plain `{table: {col: {type, constraints}}}` dict into a `SchemaConfig`; supports 20+ type aliases, `enum`/`choices`, `min`/`max`, `nullable`, `unique`, `foreign_key`, `primary_key`, `min_date`/`max_date`
- `misata.verify_integrity(tables, schema)` → `IntegrityReport` — post-generation referential integrity check with orphan counts and sample values; call `.raise_if_invalid()` to turn failures into exceptions

#### Incremental generation
- `misata.generate_more(tables, schema, n, seed)` — append `n` more rows to an existing dataset; scales all tables proportionally, offsets IDs to avoid collisions

#### Kaggle vocabulary enrichment
- `misata.enrich_from_kaggle(domain)` — downloads CC0-licensed datasets from Kaggle and stores vocabulary (names, companies, cities, etc.) in `~/.misata/assets/`; all subsequent `generate()` calls use the richer vocabulary automatically
- `misata.kaggle_find(domain)` — list candidate datasets without downloading
- `misata.kaggle_status()` — print a summary of locally stored vocabulary assets with value counts
- `misata.ingest_csv_vocab(path, domain, column_map)` — import any local CSV into the asset store without Kaggle credentials
- `misata.detect_column_assets(columns)` — heuristically map 60+ column name patterns to semantic asset names
- Requires `pip install kaggle` and Kaggle credentials for auto-download; manual CSV import has no extra deps

#### Domain-aware text generation
- Name, email, company, city, state, and job-title columns now route through `RealisticTextGenerator` (domain capsule + Kaggle asset store) by default, replacing the lorem-ipsum pool

### Fixed
- Country columns no longer output lorem-ipsum text — changed to categorical with 15 real country names and realistic probability weights
- `customer_id`, `user_id`, `order_id` in generated schemas now produce unique values instead of repeating the `max` bound
- Duplicate names/emails on small datasets fixed (pool size was capped at `min(n, 10 000)`, now scales at `5×n` with a 200-item floor)
- Multi-batch outcome curve generation no longer crashes with `ValueError: Exhausted unique values` — unique pools auto-extend instead of raising

## [0.6.1] - 2026-04-11

### Changed
- Bump Development Status classifier to Production/Stable
- Add `Testing::Mocking` and `Utilities` PyPI classifiers

### Documentation
- Rewrote all 5 `docs/` pages with working one-liner API and real output numbers
- Rewrote `QUICKSTART.md` to use `misata.generate()` / `misata.parse()` / `misata.generate_from_schema()`
- Added Colab quickstart notebook (`notebooks/quickstart.ipynb`) with matplotlib charts
- Added Colab badge to README
- Added "Run the examples" section to README

## [0.6.0] - 2026-04-11

### Added

#### One-liner public API
- `misata.generate(story, rows, seed)` — story → dict of DataFrames in one call, no imports needed beyond `import misata`
- `misata.parse(story, rows)` — parse a story to a `SchemaConfig` for inspection before generation
- `misata.generate_from_schema(schema)` — generate from an already-built schema
- `SchemaConfig.summary()` — human-readable schema overview for REPL and notebooks

#### Schema validation
- `validate_schema(schema)` — pre-generation validation that collects all issues at once and raises `SchemaValidationError` with a full bullet-list of problems
- Checks: duplicate table names, FK columns without a backing Relationship, categorical probability sums, outcome curve references, circular dependency detection

#### LLM parser hardening
- Exponential backoff retry (1s / 2s / 4s) on transient errors (rate limit, 429, timeout, 5xx)
- `_extract_json()` strips markdown fences and extracts the first JSON object from prose responses
- Graceful handling of malformed LLM output: skips tables without names, skips non-dict columns, normalizes type aliases — warns instead of crashing

#### Story parser fixes
- Fixed pharma domain crash when `rows < 100` (integer division produced zero projects)
- Fixed logistics `delivered_at` column using a nonsensical relative-date reference
- Added `UserWarning` when no domain keyword is detected (tells user which keywords to use)

#### Examples (all verified)
- `examples/saas_revenue_curve.py` — all 12 monthly MRR targets hit exactly, log-normal distribution proof
- `examples/fintech_fraud_detection.py` — FICO credit score matches real-world statistics, fraud rate = 2.00%
- `examples/healthcare_multi_table.py` — ABO/Rh blood type frequencies, 2 FK edges with 0 orphans
- `examples/ecommerce_seasonal.py` — seasonal revenue curve with Black Friday and December peaks

#### CI / CD
- GitHub Actions CI matrix (Python 3.10 / 3.11 / 3.12) on every push and PR
- Trusted publishing workflow (OIDC) — PyPI publish on GitHub release, no stored API tokens

### Fixed
- `test_version_command` was asserting a hardcoded version string; now reads `misata.__version__`
- `test_formula_engine` skipped when optional `simpleeval` dependency is absent (was crashing CI)

## [0.5.3] - 2026-03-22

### Added

#### Reusable Runs
- Added `RecipeSpec` and `RunManifest` models for repeatable generation workflows
- Added `misata recipe init` to create YAML recipe files
- Added `misata recipe run --config recipe.yaml` to execute saved runs

#### Run Artifacts
- Every recipe run now writes a machine-readable `run_manifest.json`
- Optional `validation_report.json` is generated from the existing validation engine
- Optional `quality_report.json` is generated from the existing quality checker
- Optional `audit_report.json` is generated when audit mode is enabled

### Changed
- Normalized exposed version metadata to `0.5.3` across package, CLI, API, and Studio
- Primary-key style `id` columns now generate stable sequential values, which fixes SQLite/Postgres seeding collisions for generated tables

## [0.5.2] - 2026-03-08

### 🧠 The Realism Engine — Beyond Faker
**Every column is now aware of every other column. Misata no longer generates random independent values — it generates data that is mathematically consistent, temporally ordered, and proportionally scaled.**

#### Proportional Row Counts (NEW)
Stop getting flat 100 rows per table. Misata now analyzes your FK graph to assign realistic proportions:
- **Reference tables** (categories, tags): 15% of base count
- **Entity tables** (users, products): 100% of base count
- **Transaction tables** (orders, invoices): 250% of base count
- **Line-item tables** (order_items): 500% of base count
- **Activity tables** (reviews, logs): 150% of base count

```bash
misata generate --db-url sqlite:///mydb.db --rows 100
# categories: 15, users: 100, orders: 250, order_items: 500, reviews: 150
```

#### Column Enrichment (NEW)
Auto-detects column semantics from names and sets proper constraints:
- `price` → uniform $5–$999, 2 decimal places
- `rating` → categorical 1–5 (37% five-star, J-curve distribution)
- `status` in orders → `delivered` (45%), `shipped` (15%), `pending` (15%)
- `email` → composed from `first_name` + `last_name`
- `phone` → formatted numbers like `+1 (312) 555-0167`
- `quantity` → uniform 1–10 (not 50–150)
- `tier` → `free` (60%), `premium` (30%), `enterprise` (10%)

#### Cross-Column Consistency (NEW)
11 post-generation rules that enforce mathematical and logical relationships:

| Rule | What It Does |
|------|-------------|
| `total = subtotal + tax + shipping` | Exact arithmetic, always |
| `cost < price` | cost = 30–70% of price (realistic margins) |
| `line_total = qty × unit_price − discount` | Exact arithmetic |
| `discount ≤ 30% of unit_price` | Hard cap |
| `delivered_at > created_at` | +1–14 days |
| `delivered_at = NULL when not delivered` | Status-dependent |
| `email = first.last@domain` | Composed from name columns |
| `slug = slugify(name)` | Auto-derived |
| `updated_at ≥ created_at` | Temporal ordering |
| `end_date ≥ start_date` | Temporal ordering |
| `plan → price mapping` | free=\$0, premium=\$19.99 |

### Bug Fixes
- Fixed `sqlite3.ProgrammingError: type 'Timestamp' not supported` when seeding SQLite databases
- Fixed `LLMSchemaGenerator.generate_from_story()` missing `default_rows` parameter
- Fixed circular dependency detection for self-referencing tables

---

## [0.5.0] - 2026-02-03

### 🎯 Production-Ready Realism (Major Release)
**Synthetic data that looks and behaves like real data. No more placeholders!**

#### Value Pool Enrichment
- **15 NEW domain pools** with 300+ curated realistic values:
  - `medical_specialty`: 25 clinical specialties (Cardiology, Neurology, etc.)
  - `transaction_type`: 23 financial transaction types
  - `account_type`: 15 bank/financial account types
  - `brand`: 35 real-world brand names
  - `payment_method`: 18 payment options (Credit Card, PayPal, etc.)
  - `order_status`: 15 e-commerce order states
  - `customer_segment`: 17 B2B/B2C segments
  - `subscription_plan`: 16 SaaS plan types
  - `priority_level`: 10 priority/urgency values
  - `license_type`: 16 software license types
  - `file_type`: 18 document/file types
  - Generic fallbacks: `name`, `description`, `title`, `status`, `type`

#### Zero Placeholder Guarantee
- **`get_pool()` now NEVER returns empty** - cascading fallback logic ensures every column gets realistic values
- Automatic domain inference from column names (e.g., `product_name` → product pool)
- Ultimate fallback to curated generic pools when all else fails

#### Enhanced Domain Detection
- **8 NEW domain patterns** for automatic column matching
- Improved pattern matching for common column suffixes (`_name`, `_type`, `_status`)
- Generic pattern matching for ambiguous columns

### Changed
- Upgraded from beta (0.4.0b0) to stable release
- Improved LLM fallback behavior - never crashes on API failures

---

## [0.4.0b0] - 2026-01-03

### 📊 Outcome Curve Designer (KILLER FEATURE!)
**Draw the business outcome you want. Misata generates transactions that aggregate to your exact curve.**

```
User draws: Revenue from $100K → $700K over 12 months (hockey stick)
Misata generates: 36,863 individual transactions
When aggregated: 94.85% match score to target curve!
```

- 8 preset curve shapes: Linear, Exponential, Hockey Stick, Seasonal, SaaS, Churn Decline, V-Recovery, Plateau
- Configure metric type, time granularity, scale
- Dirichlet-based amount distribution for realistic variance
- Instant verification of generated vs target curve

### 🎨 Misata Studio GUI
- **4 Input Modes**: Outcome Curve, LLM Story, Distribution Designer, Sample Data
- **Schema Builder**: Review and edit columns before generating
- **Schema Inference**: Auto-detect types from uploaded CSV

### Installation
```bash
pip install misata[studio]
misata studio
```

### New Files
- `misata/studio/outcome_curve.py` - Reverse time-series generation engine
- `misata/studio/inference.py` - Schema inference from data
- `misata/studio/app.py` - Streamlit UI with 3-step wizard

---

## [0.3.1b0] - 2026-01-03

### Performance (3.8x Faster Text Generation!)
- **Text Pooling**: Generate pool of 10k values once, sample with NumPy
  - Before: 390K rows/sec → After: **1.48M rows/sec**
  - 1 million names now generates in 0.6s instead of 2.5s
- `TEXT_POOL_SIZE = 10,000` configurable constant

### Realism (Correlated Columns!)
- **`depends_on` parameter**: Columns can now depend on other column values
  - Numeric mapping: `salary` based on `job_title` (Intern→$40k, CTO→$250k)
  - Categorical mapping: `state` based on `country`
  - Boolean probability: `churned` based on `plan` (free→40%, enterprise→2%)
- Vectorized conditional generation using `np.select` for speed

### Memory Efficiency
- **`MAX_CONTEXT_ROWS = 50,000`**: Context storage capped to prevent RAM explosion
- Large parent tables (10M+ rows) no longer crash child generation
- Reservoir sampling for random FK selection from capped context

---

## [0.3.0b0] - 2025-12-29

### Added

#### Distribution Profiles (`misata.profiles`)
- **12+ pre-built statistical distributions** matching real-world patterns
- `salary_tech` - Gaussian mixture ($50k-$500k, mean ~$145k)
- `salary_usd` - Lognormal for general US salaries
- `age_adult` / `age_population` - Realistic age demographics
- `price_retail` / `price_saas` - E-commerce and SaaS pricing
- `transaction_amount` - Pareto distribution for transactions
- `rating_5star` - Beta distribution skewed toward high ratings
- `nps_score`, `conversion_rate`, `churn_rate` - Business metrics
- Helper functions: `get_profile()`, `list_profiles()`, `generate_with_profile()`

#### Conditional Generation
- **New Class**: `ConditionalCategoricalGenerator` for hierarchical data
- Generate values dependent on parent column (e.g., state matches country)
- 4 built-in lookup tables:
  - `country_to_state` - 8 countries with states/provinces
  - `department_to_role` - 7 departments with job titles
  - `category_to_subcategory` - Product category hierarchies
  - `industry_to_company_type` - Industry-specific company types
- Factory: `create_conditional_generator(lookup_name, parent_column)`

#### Realistic Edge Cases
- **Null Injection**: `BaseGenerator.inject_nulls(values, null_rate)`
- **Outlier Injection**: `BaseGenerator.inject_outliers(values, outlier_rate)`
- **Post-processing**: `BaseGenerator.post_process(values, params)`

#### Template Composition
- `SmartValueGenerator.generate_with_template()` for unlimited variety
- `SmartValueGenerator.generate_composite_pool()` for domain templates
- Templates: `address`, `email`, `product`, `company_name`
- ID templates: `order_id`, `invoice_number`, `sku`, `username`

#### Enhanced Exports
- All generators: `IntegerGenerator`, `FloatGenerator`, `BooleanGenerator`, etc.
- All constraints: `SumConstraint`, `RangeConstraint`, `UniqueConstraint`, etc.
- New: `GenerationContext`, `SmartValueGenerator`, `DistributionProfile`
- Exceptions: `MisataError`, `ColumnGenerationError`, `LLMError`, etc.

### Changed
- `SmartValueGenerator.get_pool()` now defaults to larger pool sizes
- Improved `smart_generate()` sampling with `random.choices()`

---

## [0.2.0-beta] - 2024-12-28

### Added

#### Data Quality Improvements
- **35 domain patterns** for smart value generation (up from 15)
  - 🍽️ Food: restaurant_name, cuisine_type, menu_item
  - 🎓 Education: course_name, university, degree
  - 📅 Events: event_name, venue
  - 📋 Projects: project_name, task_name, milestone
  - ⭐ Reviews: review_title, review_text
  - 📍 Location: city, country, address
  - 🏢 Business: company_name, industry
  - 💻 Tech: feature_name, bug_type, api_endpoint, skill

- **30 curated fallback pools** for domain-specific values without LLM
- **Smart distribution defaults** in LLM prompt for realistic data:
  - Age: normal(mean=35, std=12)
  - Rating: realistic 1-5 star skew
  - Price: exponential distribution
  - Status: 70/20/10 active/inactive/pending

#### New Modules
- `misata.quality` - Data quality validation
  - `DataQualityChecker` class
  - `check_quality()` convenience function
  - Distribution plausibility checks
  - Referential integrity validation
  - Temporal consistency checks
  - Quality scoring (0-100)

- `misata.templates.library` - Pre-built schema templates
  - `load_template("ecommerce")` - 7 tables, ~230K rows
  - `load_template("saas")` - 5 tables, ~527K rows
  - `load_template("healthcare")` - 5 tables, ~135K rows
  - `load_template("fintech")` - 5 tables, ~560K rows
  - `list_templates()` - Show available templates

### Changed
- Enhanced LLM system prompt with smart distribution guidelines
- Expanded `__all__` exports to include new modules

## [0.1.0-beta] - 2024-11-15

### Added
- Initial beta release
- Core `DataSimulator` for synthetic data generation
- `SchemaConfig` for defining tables, columns, relationships
- LLM-powered schema generation (Groq, OpenAI, Ollama)
- CLI tool: `misata generate --story "..."`
- Reference tables with inline data
- Transactional tables with foreign keys
- Business rule constraints
- Noise injection for ML training data
- Streaming support for 10M+ rows
- Performance: 390K rows/second
