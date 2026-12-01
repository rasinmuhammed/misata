# The misata.yaml format, version 1

A `misata.yaml` file describes a synthetic dataset: its tables, their columns,
how the tables relate, and the facts the rows must hold. A generator reads the
file and writes rows; anyone can then check those rows against the file. This
document specifies the format for implementers and for authors. It does not
depend on any one implementation; where it names Misata, it describes the
reference implementation's choices.

The normative definition of the structure is the JSON Schema
[`misata.schema.json`](https://raw.githubusercontent.com/rasinmuhammed/misata/main/spec/v1/misata.schema.json)
(Draft 2020-12). This document adds what a schema cannot say: what each
declaration guarantees about the generated rows.

The key words "must", "must not", "should" and "may" are used as in RFC 2119.

## Files and editors

- A document is a YAML 1.2 mapping, conventionally named `misata.yaml` or
  `<name>.misata.yaml`. JSON is valid YAML, so the same document can be JSON.
- Editors find the schema through SchemaStore for those names, or through a
  first-line comment:

  ```text
  # yaml-language-server: $schema=https://raw.githubusercontent.com/rasinmuhammed/misata/main/schema/misata.schema.json
  ```

  That URL serves the current schema. The URL of a fixed version is
  `spec/v<N>/misata.schema.json` under the same root.

## Document structure

The top level is a mapping. Only `tables` is required, and no key outside the
list below is allowed; see [Unknown keys and extensions](#unknown-keys-and-extensions).

| Key | Meaning |
|---|---|
| `spec_version` | The format version, `1`. Optional; a document without it is version 1. |
| `name` | The dataset's name. Optional; a document without it takes its file name without the extension. |
| `description` | Prose for the reader. It changes no data. |
| `seed` | Integer seed. See [Seeds and determinism](#seeds-and-determinism). |
| `rows` | Default row count for tables that do not state one. |
| `domain` | A business domain (`saas`, `ecommerce`, `fintech`, ...) that selects default distributions. |
| `locale` | Locale for names, addresses and other locale-bound text, such as `de_DE`. |
| `generation_mode` | `anchored` (the default) or `legacy`; see [Seeds and determinism](#seeds-and-determinism). |
| `preset` | A use-case profile (`demo`, `test`, `load`, `ml`, `eval`) that sets defaults. Declarations override it. |
| `tables` | The tables, keyed by name. |
| `relationships` | Foreign keys between tables. |
| `constraints` | Row and group rules, each naming its table. |
| `vocabularies` | Column name to a list of real values for text columns of that name. |
| `realism`, `noise` | Generator settings and probabilistic noise. They are conveniences, not guarantees. |
| declaration keys | Every key listed under [Declarations](#declarations). |

Every declaration key holds a list of entries. Most entries name the table
they apply to with `table`; the others name their tables in their own fields
(`processes` by `cases_table`, `rules` by role).

### Unknown keys and extensions

Every mapping whose keys the schema lists holds only those keys, at every
depth: the document, a table, a column and each structured column parameter
(`rollup`, `null_if`, `missing_if`, ...), a relationship, a declaration entry
and the mappings inside it (a lifecycle's states, a waterfall's points, a
stock flow's `entity`, `sources` and `fee`), a constraint, `noise` and
`realism`. A generator must refuse a document holding any other key, naming
where it is and, when one is close, the key that was probably meant:

```text
shop.yaml: tables.orders.columns.amount: unknown key 'nullabel'; did you mean 'nullable'?
```

It should report every unknown key at once rather than the first only.

A key starting with `x-` is an extension. Every one of those mappings accepts
it, and a generator must ignore it: it changes no data. Extensions are the
place for an author's own metadata. A mapping keyed by name (`tables`,
`columns`) holds names, not keys, so a column called `x-ray_count` is a
column:

```yaml
x-owner: data-platform
tables:
  orders:
    x-source: billing.orders
    rows: 1000
    columns:
      amount: {type: float, min: 1, max: 900, x-unit: USD}
```

## Tables

A table is a mapping:

| Key | Meaning |
|---|---|
| `rows` | Row count, at least 1. Defaults to the document's `rows`, else to a generator default (1000 in Misata). |
| `columns` | The columns, keyed by name. |
| `description` | Prose for the reader. |
| `constraints` | Constraints on this table; `table` is implied. |
| `correlations` | Pearson correlations held between numeric columns: a list of `{col_a, col_b, r}` pairs, or `{method, matrix: {columns, values}}` with one row of `values` per column. |
| `inline_data` | The table's rows as written, one mapping per row. They set the row count unless `rows` is given, and are emitted unchanged. |
| `is_reference` | True for a lookup table whose rows are given rather than generated. |
| `scd2` | A type 2 slowly changing dimension: per `entity_column`, `valid_from` and `valid_to` tile time without gap or overlap, and exactly one version is current. |
| declaration keys | Any declaration whose entries name a table may be written inside that table. An entry written there takes that table unless it names another, and means exactly what it means at the top level. |

## Columns

A column is a mapping. Its `type` is text when omitted, and SQL and JSON
Schema spellings (`varchar`, `bigint`, `timestamp`, `decimal`, `list`, ...)
read as the type they name:

| `type` | Values |
|---|---|
| `int`, `integer` | Integers. `min`, `max`, `distribution`. |
| `float`, `number` | Real numbers. `min`, `max`, `decimals`, `distribution`. |
| `categorical` | One of `choices`, weighted by `probabilities` when given. |
| `text`, `string` | Text. `text_type` names its kind (`name`, `email`, `city`, `review`, ...). |
| `email`, `uuid` | Email addresses; UUIDs. |
| `boolean`, `bool` | True or false. |
| `date`, `datetime`, `time` | Calendar values from `start` to `end`, both included: a `date` draws whole days through the `end` day, and a `datetime` whose `end` is a midnight draws through the end of that day. |
| `foreign_key` | A key of another table, resolved through a relationship. |
| `json`, `object`, `array` | Structured values described by `fields`, `items` and related keys. |

Common keys, valid on every type:

- `unique`: every non-null value is distinct.
- `nullable`: whether the column may hold NULL. A column with `nullable:
  false` holds no NULL; a document that would leave one is refused.
- `primary_key`: the column is the table's key: unique, never NULL and, unless
  a distribution is declared, drawn from 1 to the table's row count.
- `description`: prose for the reader.

Further keys shape values: distributions and their parameters (`mean`,
`std`, `mu`, `sigma`, `alpha`, `a`, `b`, `scale`, `lambda`, `quantiles`),
dependencies between columns (`after_column`, `relative_to`, `depends_on` with
`mapping`, `formula`, `rollup`, `profiles`, `null_if`), time rhythms
(`hour_weights`, `weekday_weights`) and text (`text_type`, `pattern`,
`templates`, `generator`). The schema lists every column key with its
meaning; a column holds no other key but extensions.

A time declared `after_column` (a column of the same row) or `relative_to`
(`parent_table.column`, reached through a relationship) follows that base by
a whole number of days from `min_delta_days` to `max_delta_days`, both
included, so equal bounds give exactly that gap. A minimum above the maximum,
or a base the table cannot reach, is refused before any row exists.

## Relationships

A relationship makes a child column a foreign key to a parent column. It is
written as `parent_table.parent_key -> child_table.child_key` (`→` may replace
`->`), or as a mapping:

```yaml
relationships:
  - orders.order_id -> order_items.order_id
  - parent: customers.customer_id
    child: orders.customer_id
    min_children: 1
```

In the mapping form, `parent` and `child` may carry the key after a dot, or
the keys come from `parent_key` (default `id`) and `child_key` (default
`<parent>_id`); `parent_table`, `child_table`, `parent_col` and `child_col`
are equivalent spellings. A `foreign_key` column with `references:
table.column` declares the same relationship.

Every relationship guarantees that each non-null child key equals a key of an
existing parent row: no orphans. Optional fields add guarantees:

| Field | Guarantee |
|---|---|
| `min_children` | Every parent has at least this many children; with `min_children_when`, only the parents whose columns hold the given values. |
| `max_children` | No parent has more than this many children. |
| `filters` | Only parents whose columns hold the given values have children. |
| `partition_by` | A child shares these columns' values with its parent. |
| `parent_time`, `child_time` | A child's time is not before its parent's time. |
| `parent_end` | With `parent_time`, a child's time also falls before the parent's end. |
| `first_child` | Each parent's first child holds the given values, at the parent's time. |

A relationship from a table to itself forms a forest: no key is its own
ancestor.

## Declarations

A declaration states a fact about the generated rows. Each guarantee below
holds exactly on the emitted rows, not in expectation:

- A declared fraction of rows is a count, allocated by largest remainder
  rounding: 40% of 1,001 rows is 400 rows.
- A declared total is met to the column's declared rounding.
- When two declarations cannot both hold, the generator refuses the document
  before writing any rows and names both.

### Totals, rates and shares

| Key | Guarantee |
|---|---|
| `outcome_curves` | A measure's total (`value_mode: absolute`) or row count (`count`) in each period equals the declared value. `relative` values shape the curve without fixing totals. |
| `rate_curves` | The share of rows holding `true_value` in each period equals the declared rate, to the nearest row. |
| `group_shares` | Each group's share of a measure's total equals the declared share, inside every period of an outcome curve on the same measure, else over the table. |
| `joint_distributions` | Several categorical margins over the same rows hold together; combinations declared `forbidden` never occur. |

### Ledgers and balances

| Key | Guarantee |
|---|---|
| `waterfalls` | Opening plus inflows minus outflows equals the declared ending balance in every period, per segment. |
| `stock_flows` | On every row, closing equals opening plus received minus shipped, and each period opens where the previous closed. A ledger posted from `sources` matches its postings, its balances and its fees. |
| `constraints` of type `balanced_ledger` | Debits equal credits within every group. |

### Row and group rules

`constraints` entries hold on every row or group of their table:

| `type` | Guarantee |
|---|---|
| `inequality` | `column_a operator column_b` on every row. |
| `col_range` | `low_column <= column <= high_column` on every row. |
| `max_per_group`, `min_per_group` | No value of `column` is above, or below, `value`. |
| `sum_limit` | Each `group_by` group's total of `column` is at most `value`. |
| `unique_combination` | Each combination of the `group_by` columns appears once. |
| `when_then` | Rows meeting the condition hold the declared consequence. |
| `lte_parent`, `sum_lte_parent` | A child's value, or the sum of a parent's children, does not exceed the parent's column. |

### State and history

| Key | Guarantee |
|---|---|
| `lifecycles` | A row in state S has a timestamp for every state on the path to S, in order, and NULL for every other state. With `overrun: stop`, no state is entered after `end`. |
| `event_logs` | An entity's event log holds exactly one event for each state on its path that maps to an event type, none for states it never reached, in path order. |
| `processes` | Each case starts in `initial`, takes only declared transitions, with steps numbered from 1 and timestamps that never go backwards, and ends in a terminal state or at `max_steps`. Path shares and durations are drawn, not exact. |
| `bitemporal` | Per entity, exactly one version is current in system time, system time tiles without gap or overlap, and every interval ends after it starts. |

### Time

| Key | Guarantee |
|---|---|
| `time_grids` | A timestamp column falls on a multiple of `minute_grid` minutes, inside the declared hours. |
| `no_overlap` | For each key, its `[start, end)` intervals never overlap. |
| `capacity` | At every instant, the rows occupying a resource number at most its capacity. |
| `late_arrivals` | Ingest time is never before event time, and exactly `late_fraction` of rows arrive in a later period than their event. |
| `retention` | For every cohort and declared offset k, exactly the declared fraction of the cohort's entities have an event in period cohort + k. |

### Graphs

| Key | Guarantee |
|---|---|
| `dag_edges` | The edge table has no self-edges, no duplicate pairs and no cycle. |
| `closures` | The closure table holds exactly the reachable pairs of its edge table, each once, with the shortest path length. |
| `graph_motifs` | The declared patterns (rings, fans, chains) appear at the declared rate and mix, each labelled with a case id; edges with no case id form no cycle. |

### Data quality with an answer key

| Key | Guarantee |
|---|---|
| `missingness` | Exactly `rate` of the rows meeting the condition, and exactly `else_rate` of the rest, are NULL. |
| `duplicates` | Exactly `count` rows duplicate another row, without changing the row count or repeating a key. |
| `outliers` | Exactly `count` rows lie beyond `sigma` robust standard deviations from the median. |
| `typos` | Exactly `count` values of a column with `choices` are not among its choices. |

### Labels and sensors

| Key | Guarantee |
|---|---|
| `window_labels` | The label is 1 exactly when an event of the same entity falls within the window after the row's time. |
| `degradations` | Each unit's cycles run from 1 to its failure, the failure label is set on the last cycle only, remaining life falls by one per cycle to 0, monotonic readings never reverse, and no reading leaves its declared floor or ceiling. |

### Domain rules

`rules` binds named rules from a rule pack (format:
[`rule-pack.schema.json`](https://raw.githubusercontent.com/rasinmuhammed/misata/main/spec/rule-pack.schema.json))
to the document's tables and columns by role. Each rule carries a SQL query
counting the rows that break it; a bound rule must count zero on the generated
rows. A binding names `rule` as `<pack>.<name>` and may pin a `version`; a
generator must refuse a pinned version it does not define.

### Scenario and texture

`events` (conditional changes such as a seasonal dip), `domain`, `locale`,
`preset`, `vocabularies`, `realism` and `noise` shape values without a
checkable guarantee. Where they disagree with a declaration, the declaration
wins.

## Seeds and determinism

- A generator must be deterministic: the same document, the same seed and the
  same generator version produce the same rows. A document without `seed` is
  generated with a fixed default seed (42 in Misata), so it is reproducible
  too.
- Determinism is promised within one generator version. Different versions
  and different implementations may produce different rows; the declared
  guarantees hold for every seed and every conforming generator.
- `generation_mode: anchored` gives each column and each pass its own random
  stream derived from the seed, so editing one column or declaration leaves
  the others' values unchanged. `legacy` draws from one sequential stream.
- A content fingerprint of the generated tables (Misata's `fingerprint()`)
  identifies a dataset independently of file format; commit it beside a
  fixture to detect any change.

## Versioning

- `spec_version` names the version a document is written in. This document
  specifies version 1, and a document without the key is version 1.
- A generator must refuse a document whose `spec_version` it does not
  support, naming the versions it does support.
- Adding an optional key, a declaration or an enumerated value keeps the
  version. A change to the meaning of an existing key, or the removal of one,
  makes a new version.
- Each released version is published at `spec/v<N>/misata.schema.json` and is
  changed afterwards only by additions. `schema/misata.schema.json` and
  `spec/misata.schema.json` always describe the newest version.

## Conformance

A conforming generator:

1. accepts every document valid against the schema of a version it supports,
   or refuses it with an error naming the key it cannot honour;
2. refuses, before writing any rows, a document whose declarations cannot all
   hold, naming the declarations in conflict;
3. writes rows on which every relationship, column rule and declaration
   above holds exactly;
4. never ignores a declaration it accepted.

A conforming checker reads only the written rows and the document. Misata's
checker is `misata attest`: it loads the written files into DuckDB, re-checks
every declared invariant it can express in SQL, pins each file by SHA-256 and
writes an in-toto Statement with a standalone `verify.py`, so the result can be
re-checked without Misata. Its `result` is `PASSED` only when every invariant
holds on disk:

```bash
misata generate -c misata.yaml -o out
misata attest out -s misata.yaml
python out/verify.py
```

The certificate covers outcome and rate curves, group shares, ledgers,
waterfalls, stock flows, foreign keys, `min_children`, `max_children`,
`partition_by`, `first_child`, `lte_parent`, `sum_lte_parent`, unique
columns, row rules, time grids, temporal eligibility and containment,
`no_overlap`, `capacity`, graph structure, lifecycles, `propagate_to`
cascades, degradations, window labels and bound domain rules. The other declarations are re-checked from the
rows by Misata's audit after generation.

Four SQL suites in the Misata repository (`benchmarks/gauntlet.py`,
`warren.py`, `ledger.py` and `borough.py`) state 345 facts about four
documents; a generator that holds all of them on its own output conforms for
those documents.

## Related schemas

- [`rule-pack.schema.json`](https://raw.githubusercontent.com/rasinmuhammed/misata/main/spec/rule-pack.schema.json):
  rule packs for `rules`.
- [`cli-envelope.schema.json`](https://raw.githubusercontent.com/rasinmuhammed/misata/main/spec/cli-envelope.schema.json):
  the JSON envelope every `misata` command prints with `--json`.
