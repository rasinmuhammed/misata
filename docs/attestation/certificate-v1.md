---
title: "Misata Certificate Predicate v1, an in-toto Predicate for Data"
description: "Specification of https://misata.studio/attestation/certificate/v1: the in-toto predicate that records every declared invariant of a dataset as DuckDB SQL with its expected and observed values."
---

# Misata certificate predicate, v1

Predicate type: `https://misata.studio/attestation/certificate/v1`

A Misata certificate states that a set of files holds the invariants a
declarative schema implies, and records each check so that anyone can rerun
it. It is the predicate of an
[in-toto Statement v1](https://github.com/in-toto/attestation/blob/main/spec/v1/statement.md)
whose subjects are those files.

```diagram
# Where the predicate sits in an attestation
in-toto Statement v1  (attestation.intoto.json)
├── subject[]          one entry per file: name, sha256, annotations.tables
├── predicateType      https://misata.studio/attestation/certificate/v1
└── predicate
    ├── result         PASSED only when every invariant passed
    ├── spec           the schema file and its sha256
    ├── producer       pkg:pypi/misata@<version>
    ├── seed · verifiedAt · engine (duckdb + version)
    ├── invariants[]   id · kind · table · sql · expected · observed
    │                  valueType · comparator · tolerance? · passed
    ├── rules[]?       one entry per bound domain rule: id · rule · version
    │                  title · statement · status · exercised
    ├── skipped[]?     declared claims left out, each with its reason
    └── requireExercised?  true when every bound rule must apply to a row

attestation.dsse.json  the same Statement in an unsigned DSSE envelope
verify.py              reruns every check with Python and duckdb only
```

## Example

```json
{
  "_type": "https://in-toto.io/Statement/v1",
  "subject": [
    {"name": "customers.csv", "digest": {"sha256": "4b1d..."},
     "annotations": {"tables": ["customers"]}},
    {"name": "orders/status=paid/part-00000.parquet", "digest": {"sha256": "9e07..."},
     "annotations": {"tables": ["orders"]}}
  ],
  "predicateType": "https://misata.studio/attestation/certificate/v1",
  "predicate": {
    "result": "PASSED",
    "spec": {"name": "misata.yaml", "digest": {"sha256": "c3a0..."}},
    "producer": {"name": "misata", "uri": "pkg:pypi/misata@0.9.8"},
    "seed": 42,
    "verifiedAt": "2026-11-20T10:00:00Z",
    "engine": {"name": "duckdb", "version": "1.4.1"},
    "invariants": [
      {
        "id": "orders.amount.month:3.outcome_curve_period",
        "kind": "outcome_curve_period",
        "table": "orders",
        "sql": "SELECT ROUND(SUM(\"amount\"), 2) FROM \"orders\" WHERE ...",
        "expected": "31000.00",
        "observed": "31000.00",
        "valueType": "decimal",
        "comparator": "eq",
        "passed": true
      }
    ]
  }
}
```

## Fields

| Field | Type | Meaning |
|---|---|---|
| `result` | `"PASSED"` or `"FAILED"` | `PASSED` only when every invariant passed. A consumer that ignores the predicate never treats missing evidence as a pass. |
| `spec.name` | string | The schema file, or `schema.json` when the schema was built in code. |
| `spec.digest.sha256` | hex | SHA-256 of the schema file's bytes, or of the schema's canonical JSON (sorted keys, no whitespace). |
| `producer.uri` | purl | The Misata release that derived and checked the invariants. |
| `seed` | integer or null | The generation seed recorded in the schema. |
| `verifiedAt` | RFC 3339 UTC | When the invariants were run against the subjects. |
| `engine` | object | The SQL engine that ran them, with its version. |
| `invariants[]` | array | One entry per check, in derivation order. |
| `rules[]` | array, optional | One entry per bound domain rule, in binding order; see [Rules](#rules). Present only when a rule is bound. |
| `skipped[]` | array, optional | Declared claims left out of `invariants` because another declaration rewrites the column they read: each has `id`, `kind`, `table` and `reason`. Present only when one is skipped. |
| `requireExercised` | `true`, optional | Every bound rule must apply to at least one row; one that does not fails the predicate. Present only when required. |

Each invariant:

| Field | Meaning |
|---|---|
| `id` | Stable, readable identifier built from the declaration (`table.column.period.kind`). Unique within the predicate: a second invariant that would share an id gets `#2`, `#3` and so on. |
| `kind` | The declaration it comes from. See the table of kinds below. |
| `table` | The table the check is about; a relationship belongs to its child table. |
| `sql` | DuckDB SQL that returns one value. Table names are the subject files' stems. |
| `expected` | The declared answer as a string. |
| `observed` | The answer the SQL returned, written the same way. |
| `valueType` | `decimal`, `integer`, `boolean` or `string`. Decimals are compared at the number of places `expected` has. |
| `comparator` | `eq`: `observed` must equal `expected` as a string. `within_tolerance`: `abs(observed - expected) <= tolerance * abs(expected)`, in exact decimals. `gt`: `observed > expected` in exact decimals, used only by a rule's `exercised` query. |
| `tolerance` | Present only with `within_tolerance`: the relative tolerance as a decimal string (`"0.005"` for 0.5%). |
| `passed` | Whether it held. |

### Kinds

| `kind` | Declared by | Checks |
|---|---|---|
| `outcome_curve_period` | `outcome_curves` | one period's total |
| `outcome_curve_total` | `outcome_curves` | the curve's grand total |
| `outcome_curve_argmax` | `outcome_curves` | which period is the peak |
| `plan_row_count` | `outcome_curves` | the planned number of rows in a period |
| `rate_curve_anchor` | `rate_curves` | the matching count is within one row of rate times rows (`valueType` boolean) |
| `group_share_period`, `group_share_total` | `group_shares` | a group's total in a period, and over the whole table |
| `ledger_entry_balance`, `ledger_trial_balance` | `balanced_ledger` | each journal entry, and the trial balance, nets to zero |
| `waterfall_net`, `waterfall_component`, `waterfall_balance` | `waterfalls` | opening plus movements equals closing |
| `fk_integrity` | relationships | no child row points at a missing parent |
| `min_children` | a relationship's `min_children` | parents with fewer children than declared, which must be 0; only parents matching `filters` and `min_children_when` count, and under containment only those in force over the child time's declared window |
| `max_children` | a relationship's `max_children` | child keys appearing more often than declared, which must be 0 |
| `partition_by` | a relationship's `partition_by` | children whose partition columns differ from their parent's, which must be 0 |
| `unique` | `unique` columns, primary keys | no value appears twice |
| `inequality`, `col_range` | row constraints, a DDL `CHECK (a > b)` | rows breaking the rule, which must be 0 |
| `domain` | `choices`, a DDL `CHECK (x IN (...))` | values outside the declared set, which must be 0 |
| `not_null` | `nullable: false`, DDL `NOT NULL` | nulls, which must be 0 |
| `acyclic` | `dag_edges` | nodes on or below a cycle outside a declared motif case, which must be 0 |
| `motif_edges`, `flagged_edges` | `graph_motifs` | edges of each motif shape, and flagged edges |
| `lifecycle_history` | `lifecycles` | rows whose timestamps are not one of their state's routes from `initial`, set in order and not before `start_column`, with every other timestamp null, which must be 0 |
| `lifecycle_mix` | `lifecycles` | states whose row count is a full row or more from its weighted share of the table, which must be 0 |
| `lifecycle_end` | `lifecycles` with `overrun: stop` | rows that entered a state after `end`, which must be 0 (in place of `lifecycle_mix`) |
| `temporal_eligibility`, `temporal_containment` | a relationship's `parent_time`, and `parent_end` | children whose moment precedes their parent, or falls outside its span, which must be 0 |
| `first_child` | a relationship's `first_child` | parents with children but none at the parent's time holding the declared values, which must be 0 |
| `stock_flow_arithmetic`, `stock_flow_chain`, `stock_flow_opening`, `stock_flow_negative` | `stock_flows` | rows where closing is not opening plus received minus shipped, periods that do not open at the prior closing, first openings that differ from the declared `opening` (zero for a posted ledger with no `entity`), and negative balances, each of which must be 0 |
| `stock_flow_sources`, `stock_flow_entity_opening`, `stock_flow_entity_balance`, `stock_flow_fee` | `stock_flows` posted from `sources` | periods whose flows differ from their postings, entities whose first opening or final balance differs from the entity table, and fees the replayed balance does not call for or that are missing, each of which must be 0 |
| `window_label` | `window_labels` | labels that differ from their value recomputed from the event times, which must be 0 |
| `cycle_sequence`, `failure_label`, `failure_mode`, `rul_terminal`, `rul_monotonic`, `sensor_monotonic` | `degradations` | units whose cycles do not run 1 to n, failure labels or modes off the last cycle, remaining life not 0 at failure or not falling by one a cycle, and monotonic responses that reverse, each of which must be 0 |
| `sensor_floor`, `sensor_ceiling` | a sensor response's `floor`, `ceiling` | readings below the floor or above the ceiling, which must be 0 |
| `domain_rule` | `rules`, and rules a declaration implies | rows breaking the rule, which must be 0 |
| `domain_rule_exercised` | `rules` | rows the rule applies to, which must be above 0 (`gt`); recorded inside the rule's `rules[]` entry, not in `invariants` |
| `domain_rule_required` | `rules` with `requireExercised` | for each rule not exercised, id `<rule id>.required`: 0 when the rule applies to some row, else 1 (`SELECT 1` when the data lacks a bound table or column), which must be 0 |
| `solved_target` | `misata solve` with a SQL pipeline | the pipeline's metric for a period, with `within_tolerance` |

A lifecycle's state column carries no `domain` invariant: its domain is the
lifecycle's states, which `lifecycle_history` checks row by row.

Row rules are left out on a column that a dirt declaration (`typos`,
`outliers`, `missingness`, `late_arrivals`, or `noise` that injects nulls,
outliers or typos) breaks on purpose. A consumer must treat an unknown
`kind` as opaque: the SQL, the expected value and the comparator are enough
to check it.

## Rules

A certificate names every bound [domain rule](../guides/domain-rules.md).
Each entry of `rules[]`:

| Field | Meaning |
|---|---|
| `id` | `rule.<rule id>@<version>[<table>]`, with `#2`, `#3` and so on when the same id is bound again. |
| `rule`, `version` | The rule id (`<pack>.<name>`) and the version the data was checked against. |
| `title`, `statement`, `citation` | The property as the rule pack states it; `citation` is null when the rule cites nothing. |
| `source` | How the binding arose: `declared` in the schema, `template` from a sentence template, or `implied` by a declaration that makes the rule hold. |
| `table` | The table bound to the rule's subject role. |
| `status` | `passed`, `failed` or `not_exercised`. |
| `reason` | Why the rule was not exercised; for a failed rule, how many stored values of a typed column do not convert, when any do; otherwise null. |
| `invariant` | The id of the rule's `domain_rule` invariant in `invariants`, or null when the rule was not exercised. |
| `exercised` | The companion invariant counting the rows the rule applies to (`kind` `domain_rule_exercised`, `comparator` `gt`, `expected` `"0"`), or null when the data lacks a table or column the binding names. |

```json
{
  "id": "rule.accounting.journal_balanced@1[journal_lines]",
  "rule": "accounting.journal_balanced",
  "version": 1,
  "title": "Every journal entry balances",
  "statement": "Under double-entry bookkeeping every journal entry records equal debits and credits: ...",
  "citation": null,
  "source": "declared",
  "table": "journal_lines",
  "status": "passed",
  "reason": null,
  "invariant": "rule.accounting.journal_balanced@1[journal_lines]",
  "exercised": {
    "id": "rule.accounting.journal_balanced@1[journal_lines].exercised",
    "kind": "domain_rule_exercised",
    "table": "journal_lines",
    "sql": "SELECT COALESCE((SELECT COUNT(DISTINCT \"posting_id\") FROM ...",
    "expected": "0",
    "observed": "12000",
    "valueType": "integer",
    "comparator": "gt",
    "passed": true
  }
}
```

A rule that applies to no row is `not_exercised`: it contributes no
invariant and does not affect `result`, unless `requireExercised` is true,
when it fails the predicate through a `domain_rule_required` invariant, so a
reader that ignores `rules` fails it too. A `failed` rule fails the
predicate through its `domain_rule` invariant.

## Verifying

1. Check each subject's SHA-256 against the file.
2. Build one DuckDB view per table. A subject's `annotations.tables` names
   the tables it holds; a subject without annotations holds one table, named
   by its file stem. A table held by several Parquet parts is read as one
   (`read_parquet` with `union_by_name`), with Hive partition columns taken
   from `column=value` folders. A `.duckdb` subject is attached read-only
   and each of its tables becomes a view.
   A row-format subject (CSV, TSV, JSON) may carry
   `annotations.columnTypes`, a map from column to one of `BIGINT`,
   `DOUBLE`, `DATE`, `TIMESTAMP`, `BOOLEAN` or `VARCHAR`: the schema's type
   for each column its reader would otherwise type differently, such as a
   CSV column with no values, which is read as text, or a text column of
   `yes` and `no`, which is read as booleans. It is recorded only when every
   stored value of the column converts, with or without bound rules. A
   `VARCHAR` column of a CSV or TSV file is read as text by the reader
   itself (`types = {'column': 'VARCHAR'}`), so its stored text is kept as
   written. For the other types, read the file first (in a subquery the
   optimiser cannot fold, such as one with `OFFSET 0`, so the cast is not
   applied strictly inside the reader), then read those columns through
   `TRY_CAST` to the given type and every other column as detected. The
   key is optional and appears only when needed. A reader that ignores it
   reads the file as detected, and may then report an invariant over such
   a column as failed, or unable to run, where the certificate passed.
3. Run each invariant's `sql`, write the value as `valueType` at the
   precision of `expected`, and compare with `comparator`.
4. For each `rules[]` entry: a `not_exercised` entry fails only when
   `requireExercised` is true, as its `domain_rule_required` invariant does
   in step 3. Any other entry must name an `invariant`
   present in `invariants`, and its `exercised` query, run as in step 3,
   must still pass.
5. The predicate passes only when every subject's digest matches, every
   invariant passes and every `rules[]` entry passes step 4.

Misata ships this procedure as `verify.py` beside every attestation; it
needs only Python and `duckdb`.

## Signing

The predicate is unsigned. The Statement is the standard input of
`cosign attest-blob` and GitHub's `actions/attest`; see
[Attest a dataset](../guides/attest.md#sign-it). To verify a GitHub
attestation of a file:

```bash
gh attestation verify out/orders.csv --repo OWNER/REPO \
  --predicate-type https://misata.studio/attestation/certificate/v1
```

## Versioning

Fields may be added within v1. A change to the meaning of an existing field
gets a new predicate type. `rules` and the `gt` comparator appear only when
a rule is bound, `skipped` only when a claim is skipped, and
`requireExercised` only when every bound rule must apply to a row; a reader
that ignores them still checks every invariant, and a required rule that was
not exercised carries a `domain_rule_required` invariant that fails for it.
`annotations.columnTypes` appears on a subject whose reader would mistype a
column; a reader that ignores it reads the file as detected and may report
that column's invariants as failed where the certificate passed. New
invariant kinds are opaque to an older reader, which checks them by their
SQL, expected value and comparator.
