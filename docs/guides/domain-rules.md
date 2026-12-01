---
title: "Domain Rules: Named, Versioned Properties Misata Enforces and Certifies"
description: "Bind accounting, banking, healthcare, insurance, physical and event-label rules to a schema or to any data folder. Misata compiles each rule into the declarations that make it hold, refuses what it cannot enforce, and certifies every rule by name with the SQL that checks it."
---

# Domain rules

A domain rule is a property a domain expert would check first: a journal
entry balances, an overdraft fee follows a debit that overdrew the account, a
claim is filed while its policy is in force. Misata ships these as named,
versioned rules in YAML packs. Each rule carries the SQL that counts the rows
breaking it, the declarations that make a generated dataset hold it, and two
fixtures that prove the SQL.

Binding a rule does three things:

1. **Before generation**, it compiles into declarations (a constraint, a
   relationship's fields, a ledger, a sensor bound, a window label), or the
   schema is refused with the rule named.
2. **In the certificate**, `misata attest` records it by name
   (`accounting.journal_balanced@1`) with its title, statement, verdict and
   the query anyone can rerun.
3. **On any data**, `misata check` runs it over a folder of CSV, JSON Lines or
   Parquet files that Misata did not write.

The shipped rules, with each one's statement, roles, params and SQL, are
listed under [Rule packs](../rules/index.md).

## The format

A rule pack is a YAML file of rules sharing one namespace. This is
`insurance.paid_le_claimed`, fixtures left out:

```yaml
- id: insurance.paid_le_claimed
  version: 1
  title: A claim is never paid above the amount claimed
  statement: >-
    Every claim that records both an amount paid and an amount claimed is
    paid at most the amount claimed. ...
  roles:
    claims: {kind: table, hints: ["(.+_)?claims?"]}
    paid: {kind: column, table: claims, type: numeric, finite: true,
           hints: ["amount_paid|paid_amount|paid"]}
    claimed: {kind: column, table: claims, type: numeric, finite: true,
              hints: ["amount_claimed|claimed_amount|claim_amount"]}
  applies_when: "{paid} IS NOT NULL AND {claimed} IS NOT NULL"
  violations: SELECT COUNT(*) FROM {claims} WHERE {applies_when} AND {paid} > {claimed}
  examples: SELECT * FROM {claims} WHERE {applies_when} AND {paid} > {claimed}
  enforce:
    - constraint: {type: inequality, table: "{claims}", column_a: "{paid}",
                   operator: "<=", column_b: "{claimed}", action: cap}
```

| Field | Meaning |
|---|---|
| `id` | `<pack>.<name>`, never reused for another meaning. |
| `version` | Bumped whenever the rule's meaning changes. A certificate records `id@version`. |
| `title`, `statement` | One line naming the property, and the property in full, including how missing, NaN and unconvertible values count. |
| `roles` | What a binding supplies. A `table` role binds a table; a `column` role a column of the table its `table` names, read as its `type` (`numeric`, `integer`, `temporal`, `string`, `boolean`, `time` or `any`); a `join` role the column pairs linking its `from` and `to` tables. `finite` counts a stored NaN or infinity as a violation. `hints` are the name patterns `misata rules suggest` matches. |
| `subject` | The table role the rule is about, and the certificate's `table`. Defaults to the first table role. |
| `params` | Values a binding may set: `string`, `string_list`, `number` or `window` (a number of zero or more, or a duration such as `30m`, `24h` or `7d`), with a `default` and optional `choices`. |
| `applies_when` | SQL selecting the rows the rule applies to. |
| `violations` | SQL returning one integer, the rows breaking the rule; the rule holds when it is 0. |
| `exercised` | SQL counting the rows the rule applies to. Defaults to the subject table filtered by `applies_when`. |
| `examples` | SQL returning violating rows, shown by `misata check`. |
| `enforce` | The declarations that make the rule hold in generated data: `constraint`, `relationship`, `lifecycle`, `stock_flow`, `sensor_bound` or `window_label`. |
| `requires_formula` | Column roles the rule checks and no enforce entry writes; a binding must point them at a formula column. |
| `citation` | Where the property comes from, when it comes from a regulation or standard. |
| `fixtures` | `positive` tables the rule holds on (and applies to), and `negative` tables that break it exactly `violations` times. |

Placeholders in the SQL name roles (`{paid}`), a table role's column role
(`{claims.paid}`), params (`{$window}`) and `{applies_when}`. Rendering
quotes every bound name and writes every param as a literal, finite number or
whitelisted interval, so a hostile table name or param value cannot change
what a query does. Two roles bound to one table render as a self-join, each
under its role's name.

A column whose role declares a type is read through `TRY_CAST` to that type,
so a rule compares typed values whatever the file format. A stored value that
is neither blank nor convertible (`"n/a"` in a numeric column) would read as
null and escape the rule, so each one counts as a violation instead. A rule
over sums names such rows with `{unconverted:<table role>}` and leaves their
group unchecked, so each is counted once.

## Binding a rule

Every binding has the same shape, whatever its source:

```yaml
rules:
  - rule: insurance.filed_within_policy
    version: 1                    # optional: pin the meaning you checked
    roles:
      claims: claims
      filed: filed_at
      policies: policies
      start: start_date
      end: end_date
      policy: {keys: [[policy_id, id]]}
    params: {}                    # optional: override param defaults
```

A schema binds rules three ways, and each binding records its `source`:

- **Declared** (`declared`): written under `rules:` in `misata.yaml`
  (`__rules__` in a dict schema). A join role left out is completed from the
  one relationship between its two tables, in either direction; when none or
  more than one links them the binding is refused, and you name the `keys`.
- **Template** (`template`): the fintech, healthcare and insurance
  sentence templates bind the packs their columns satisfy, so
  `misata.generate("an insurance company with 2k claims")` certifies
  `insurance.paid_le_claimed`, `resolved_after_filed` and
  `filed_within_policy` by name.
- **Implied** (`implied`): computed from declarations that already make a
  rule hold, never written. A `stock_flows` ledger implies
  `accounting.opening_equals_prior_closing`; a degradation sensor response
  with a `floor` of zero or above implies `physical.non_negative`; a
  `window_labels` entry whose event `where` names one column implies
  `event_labels.window_label_agrees`. An implied rule is omitted when it
  would not hold in the form it states (a ledger whose period labels do not
  sort in declared order, a floored column another declaration rewrites), and
  `misata explain` lists each omission with its reason. An implied binding
  that a declared one already covers is certified once.

Bindings can also sit beside the schema: `misata.attest(dir, schema,
rules=[...])`, a bindings file for `misata check`, or the MCP `check_rules`
tool. A bindings file carries no relationships, so it names every join with
`keys`. A schema's `rules` cannot carry `source: implied`; it is refused
when the schema loads.

## Enforcement and refusal

Before generation each declared and template binding renders its rule's
`enforce` entries with the bound names and compiles each into the schema: it
is `added`, or `already declared` when the schema states it. `misata explain`
prints both per rule:

```text
Rules:
  accounting.statement_totals_match@1 [statements] (declared): added 0, already declared 1
    declared: statements: stock_flow sku_column=account_id, period_column=period, ...
  accounting.opening_equals_prior_closing@1 [statements] (implied): added 0, already declared 1
```

A declaration is honoured or refused, never replaced. A binding that cannot
hold is refused before any row exists (`InfeasibleSchema`; `misata generate`
exits 3), with one conflict per problem:

| Conflict | Raised when |
|---|---|
| `rule_unknown` | The binding names no shipped rule. |
| `rule_version_mismatch` | The binding pins a version the installed pack does not define. |
| `rule_role_unbound` | A role is unbound, bound to the wrong kind of thing or to a table or column the schema lacks, a join cannot be completed, or a `requires_formula` role is bound to a column without a formula. |
| `rule_param_invalid` | A param has a value of the wrong kind or outside its `choices`, or the rule declares no such param. |
| `rule_unenforceable` | The rule has no `enforce` entry (`physical.running_draws_power`, `physical.no_negative_zero`), or an entry cannot be expressed in the schema. Check such a rule with `misata check` or `attest(rules=...)` instead. |
| `rule_enforcement_conflict` | The schema already declares something the entry contradicts, such as a lower floor on the bound sensor response. |
| `rule_source_implied` | A binding marked `implied` was placed in `rules` past validation (`model_copy(update=...)`, or appending to the list). Implied bindings are computed, never stored. |

```text
1 declaration cannot be satisfied together:
  1. [readings] rules: physical.running_draws_power@1
      physical.running_draws_power@1 has no enforce entry: no Misata declaration makes it hold
      → Suggestion: check data against physical.running_draws_power with `misata check`, or declare the property directly and remove the binding
```

Implied bindings never compile and never refuse a schema: they only certify.

## Certified by name

`misata attest` certifies the schema's bindings, then its implied rules, then
any passed with `rules=`:

```text
Attestation: out
  result: PASSED
  files pinned: 4
  invariants held: 25 of 25
  rules: 5 passed, 0 failed, 0 not exercised
```

Each exercised rule adds a `domain_rule` invariant whose SQL counts its
violations and must observe 0, and every bound rule adds an entry to the
predicate's `rules` list with its id (`rule.<rule id>@<version>[<table>]`),
title, statement, citation, source, status and the companion query counting
the rows it applied to. The fields are specified in
[Certificate predicate v1](../attestation/certificate-v1.md#rules).

### Not exercised

A rule that applies to no row is `not_exercised`: nothing in the data falls
under the rule (a dataset with nothing paid does not exercise
`insurance.paid_le_claimed`) or, under `misata attest`, the data lacks a
table or column the binding names. Passing on no rows proves nothing, so the
rule is listed with its reason and left out of the verdict, and
`misata attest` and `misata check` print it as a warning. `misata check`
refuses a binding naming a table or column the folder lacks, as it reads
the bindings beside the data, and does not pass when no rule applies to any
row.
`--require-exercised` (`require_exercised=True`) fails it instead and records
`requireExercised` in the certificate, with a failing `domain_rule_required`
invariant for the rule. `verify.py` re-runs each exercised
rule's companion query, which must still count at least one row.

## Checking any data: `misata check`

```bash
misata check ./exports --rules rules.yaml
misata check ./exports -r misata.yaml --require-exercised --attest
```

`misata check` runs bound rules over a folder of CSV, JSON Lines or Parquet
files, or a `data.duckdb` file, whoever wrote it, and prints each rule's
title, violation count out of the rows it applies to, and a few violating
rows. `--attest` writes the same certificate `misata attest` writes. In
Python, `misata.check(folder, rules)` returns the report; the MCP tool is
`check_rules`. Exit codes and the JSON envelope are in the
[CLI reference](../cli.md#misata-check).

## Listing the rules: `misata rules list`

`misata rules list` prints every shipped rule with the roles a binding fills
and the params it may set, with their defaults; `--pack insurance` narrows
it to one pack and `--json` gives the same list as data. In Python it is
`misata.rules.rule_catalog()`; the MCP tool is `list_rules`.

## Proposing bindings: `misata rules suggest`

<!-- stranger: skip (needs a directory of generated files) -->
```bash
misata rules suggest out
```

```yaml
# Suggested from column names and types. A suggestion certifies nothing until it is in misata.yaml or a bindings file.
rules:
- rule: accounting.opening_equals_prior_closing
  version: 1
  roles:
    ledger: statements
    entity: account_id
    period: period
    opening: opening_balance
    closing: closing_balance
```

Given a schema file or a data folder, it binds each shipped rule whose every
role matches exactly one table or column by its hints and type. A rule with
an ambiguous or unmatched role is left out, and so is a binding in which no
table or column matches more than a catch-all hint such as `.*`. Joins come
from the schema's relationships, else from the one column name two tables
share. Each suggestion pins the rule version it was proposed for, so a
later change to the rule's meaning refuses the binding instead of checking
it under the new meaning. Read the suggestions before using them: a
suggestion matches names, not meaning, and certifies nothing until it is
bound.

## Validating a pack: `misata rules validate`

```bash
misata rules validate                      # every shipped pack
misata rules validate my_rules.yaml physical
```

Each pack is checked against the rule-pack model (ids in the pack's
namespace, every placeholder resolving, roles and params well formed), every
query is dry-run on empty tables typed from the roles, the positive fixture
must apply to at least one row and break the rule on none, and the negative
fixture must break it exactly the declared number of times. It exits 1 when
any pack has a problem.

## Writing a pack

1. Start from the [JSON Schema](https://github.com/rasinmuhammed/misata/blob/main/schema/rule-pack.schema.json)
   (`schema/rule-pack.schema.json`), which an editor can validate against.
2. Write the statement first, including what a missing, NaN or unconvertible
   value means, then SQL that counts exactly the rows the statement forbids.
3. Give each role a type, and `hints` for every table and column role.
4. Add a positive fixture with rows near every boundary the statement draws,
   and a negative fixture that breaks it a known number of times.
5. Add `enforce` entries when a Misata declaration makes the rule hold, and
   `requires_formula` for checked values no entry writes.
6. Run `misata rules validate my_pack.yaml` until it passes.

Bindings resolve against the packs shipped in `misata/rules/packs`; a pack
file elsewhere can be validated but not bound. A shipped rule's id is never
reused, and any change to what it accepts bumps its `version`.

## Audit findings and the rules that certify them

`misata audit` and `coherence_audit` look for contradictions in any data and
report what they find. Where a rule states the same property, binding it
moves the check into the certificate, by name and with the SQL:

| Audit finding | Rules that certify the property |
|---|---|
| `when_then_violation` | `banking.sign_matches_side`, `healthcare.admitted_has_no_discharge` |
| `temporal_causality` | `healthcare.claim_after_discharge`, `insurance.filed_within_policy` |
| `wear_reversed` | none: the degradation's own `rul_monotonic` invariant certifies it; `physical.non_negative` certifies a wear reading never below zero |
| `stock_flow_chain` | `accounting.opening_equals_prior_closing`, implied by every `stock_flows` ledger whose period labels sort in declared order |

## What a rule certifies

A passing rule certifies what its SQL checks on the data it was run on, and
nothing more. `banking.reg_e_overdraft_opt_in` checks one consequence of
Regulation E in the rows; it does not say a bank's programme complies with
the regulation. A suggestion certifies nothing until it is bound, and a rule
that was not exercised certifies nothing at all.
