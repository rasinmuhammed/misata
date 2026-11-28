# Domain rules: design

Workstream 2 of the trust programme. Status: draft for maintainer approval.

## Intent

A synthetic dataset can satisfy every key, range and declared total and
still be wrong in a way a domain expert sees at once: a claim paid above
what was claimed, a patient marked "admitted" who already has a discharge
date, a cutting tool with negative wear. Misata's certificate today proves
integrity and declared outcomes. This work makes it prove domain
correctness too, rule by rule and by name, so an agent can tell a user
"these 14 banking rules hold, here is the SQL that proves each" instead of
"looks fine".

The goal behind it: Misata becomes the default an agent reaches for, so
its output has to survive the expert's first glance as well as the
schema's. A rule that is checked but not generated correctly is half the
job; a rule that is generated correctly but not named in the certificate
is unprovable. Both halves ship together.

## What recon established (2026-11-28, on main)

| Family | Status in this repo |
|---|---|
| Physical bounds | Confirmed: `degradation.py:160-171` adds unfloored Gaussian noise, so wear and acoustic energy go negative (25 rows, 23 units in the published predictive-maintenance recipe at seed 2020; 52 rows of `ae_energy_mv2s` in `examples/predictive_maintenance_full.py`), and `np.round` emits `-0.0` (41 cells). Degradation schemas derive zero certificate invariants, so `attest` refuses them. Kelvin floors and failure-label agreement already hold. |
| Accounting | Declared ledgers, waterfalls and stock flows already certify (52/52 hold). No generator produces statements or opening deposits. |
| Banking | No generator produces fees, overdraft opt-in, account sides or end-of-day balances. Unlisted defects: the fintech template's `accounts.balance` matches its transactions for 0 of 580 accounts; 365 of 5,000 transactions (template) and 1,280 of 9,000 (`bank_in_a_box.py`) fall on closed or dormant accounts. |
| Event labels | The only label, `machine_failure`, agrees with remaining useful life on every row. No windowed label (`failure_next_24h`) exists. |
| Healthcare | No generator produces claims or payer outcomes. Unlisted defect: `examples/healthcare_hospital.py` gives every "admitted" patient a discharge date (107/107). |
| Insurance (unlisted) | Template at `story_parser.py:3254-3266`, seed 42: `amount_paid > amount_claimed` on 40/117 claims, `resolved_at < filed_at` on 38/117 despite `after_column`, `filed_at` after the policy's end on 18/117. |

The published predictive-maintenance recipe lives on Hugging Face, not in
this repo. The banking, statement, windowed-label and healthcare-claims
examples in the request match no recipe in this repo, the local Studio
checkout or the maintainer's public datasets; this work implements their
rules and the generator support they need here regardless.

`misata.conformance` is a pre-generation preview of outcome curves, not a
checker. The certificate lives in `misata/attestation.py`: each
`Invariant` is a named SQL query DuckDB evaluates, recorded in an in-toto
Statement and re-run by the standalone `verify.py`. `attest()` already
accepts `extra_invariants`. That is where named rules plug in.

## Goals, non-goals, anti-goals

Goals
- A library of named, versioned domain rules, each with a plain-English
  statement, the column roles it needs, a citation where one exists, and
  SQL that counts violations.
- Every rule bound to a dataset appears in the certificate by its name and
  is re-run by `verify.py` with no Misata installed.
- Every rule Misata's own generators bind holds by construction, or the
  generation is refused with the rule named.
- The confirmed and unlisted defects above are fixed at the source.
- `misata check` runs rule packs over any folder of CSV or Parquet,
  including data Misata did not make.

Non-goals
- Guessing rules from column names for certification. A suggestion
  command may propose bindings; only an explicit binding certifies.
- Legal or regulatory advice. A citation says which rule inspired the
  check, not that a dataset is compliant.
- A general expression language for rules beyond SQL over bound roles.

Anti-goals
- Repairing rows after generation to make a rule pass. A rule holds by
  construction or the generation is refused.
- A rule that passes vacuously. A rule whose bound columns are absent, or
  whose applicability filter selects zero rows, is reported as "not
  exercised", never "passed".
- Silent changes to existing output: every changed fingerprint is listed
  under Output changes.

## Approaches considered

- **A. Named rules as data, bound by role, compiled to declarations and
  invariants (chosen).** Rules are YAML entries in rule packs. A binding
  maps a rule's roles to columns. Binding compiles each rule two ways: to
  an `Invariant` for the certificate, and, where Misata generates the data,
  to the existing declarations that make it hold (`constraints`
  inequality and `when_then`, `lifecycles`, `stock_flows`, bounds,
  rollups, temporal eligibility), plus a small number of new engine
  capabilities listed below. Rules as data are implementation-independent,
  so they can live in `spec/` beside the schema for the TypeScript CLI and
  any other checker, and rule packs become a community contribution unit
  alongside capsules.
- **B. Auto-detect rules from column names.** No schema change, but a
  name guess certifies the wrong thing as often as the right one: false
  passes on a trust feature. Kept only as advisory suggestions.
- **C. Extend the coherence audits.** They already find contradictions,
  but they are advisory, unnamed in the certificate and not re-runnable
  outside Misata. They stay as they are and gain links to the rules that
  supersede them.

## Design

### Rule definition

A rule pack is a YAML file. Each rule:

```yaml
id: insurance.paid_le_claimed          # stable, namespaced, never reused
version: 1                             # bumped when semantics change
title: A claim is never paid above the amount claimed
statement: >
  For every claim, the amount paid is at most the amount claimed.
roles:                                 # what a binding must supply
  claims: {kind: table}
  paid: {kind: column, table: claims, type: numeric}
  claimed: {kind: column, table: claims, type: numeric}
applies_when: null                     # optional SQL predicate over roles
violations: |                          # SQL counting violating rows
  SELECT COUNT(*) FROM {claims} WHERE {paid} > {claimed}
enforce:                               # how a Misata schema makes it hold
  - constraint: {type: inequality, table: "{claims}", column_a: "{paid}",
                 operator: "<=", column_b: "{claimed}", action: cap}
citation: null
```

`violations` must return a single integer; the invariant expects `0`. A
second query, `exercised`, defaults to the row count of the applicability
filter and must be positive, so an unexercised rule is reported as such.
Placeholders are role names, substituted with quoted identifiers; values
never reach the SQL as text.

A JSON Schema for rule packs ships next to the misata.yaml schema, and
`misata rules validate <pack>` checks a pack against it and dry-runs every
rule's SQL against an empty table set of the declared shape.

### Rule packs shipped

| Pack | Rules |
|---|---|
| `physical` | non-negative quantity; strictly positive absolute temperature (kelvin); running implies non-zero current and speed; no negative zero in numeric columns |
| `accounting` | journal entries balance; trial balance nets to zero; a period's opening balance equals the previous period's closing; statement totals equal the period's transactions; a first statement does not count an opening deposit twice |
| `banking` | transfer sign agrees with category and account side; no overdraft fee on a one-time debit-card transaction unless the account opted in (Regulation E, 12 CFR 1005.17); end-of-day balance includes same-day fees; no activity on a closed account after it closed; account balance equals opening balance plus posted transactions |
| `event_labels` | a windowed label (`label = 1` exactly when the event occurs within the window after the row's time) agrees with the timing columns on every row, including the event row |
| `healthcare` | a claim for an encounter type that requires one is submitted at or after discharge; a payer outcome is dated at or after submission; an admitted patient has no discharge date |
| `insurance` | paid at most claimed; resolved at or after filed; filed within the policy's coverage window |

Each rule ships with a positive fixture (holds) and a negative fixture
(violated by exactly a known count), and both are tests.

### Binding

Three ways, all producing the same `RuleBinding(rule_id, version, roles)`:

1. **Declared** in `misata.yaml`:
   ```yaml
   rules:
     - rule: insurance.paid_le_claimed
       roles: {claims: claims, paid: amount_paid, claimed: amount_claimed}
   ```
2. **Built in**: each domain template and capsule that produces data of a
   family declares the bindings its columns satisfy, so
   `misata.generate("an insurance company with 2k claims")` certifies the
   insurance pack by name.
3. **Implied** by a declaration: a degradation with a sensor bound implies
   `physical.non_negative`; a `stock_flows` declaration implies
   `accounting.opening_equals_prior_closing`.

`misata rules suggest <schema or data folder>` proposes bindings from
column names and types, printed as YAML the user or an agent can paste.
Suggestions never certify on their own.

### Enforcement

Binding a rule to a schema Misata generates compiles its `enforce`
entries into declarations before generation. If a rule has no `enforce`
entry that the schema can express, generation is refused with the rule
named and the missing capability stated: a declaration is honoured or
refused, never substituted. `misata explain` lists every bound rule and the
declarations it compiled to.

New engine capabilities, each a declaration with its own invariant and
test, added only where the existing vocabulary cannot express a shipped
rule:

- **Physical floor on sensor responses** (`floor`, defaulting to 0 for
  quantities declared non-negative) applied before rounding, and
  normalisation of `-0.0` to `0.0` on every float column at write.
- **Window labels**: a derived column set exactly from event timestamps
  (`label = 1` when the entity's next event falls in `(t, t + window]`,
  including the event row when the window is declared closed), so the
  label is true by construction.
- **Conditional child requirement**: `min_children` with a parent filter,
  so "every inpatient encounter has at least one claim" is expressible.
- **Fee posting into balances**: a stock-flow variant whose flows include
  a fee table, so end-of-day balance includes same-day fees by
  construction.

Opening and closing balances across statements reuse `stock_flows`; sign
and side consistency and Regulation E reuse `constraints` `when_then`;
claim and payer ordering reuse temporal containment.

### Certificate

Each bound rule becomes one `Invariant` with `kind: "domain_rule"` and
`id: "rule.<rule_id>@<version>[<table>]"`, plus an `exercised` companion
invariant. Rule invariants are listed in a `rules` section of the
Statement predicate with title, statement and citation, so the certificate
reads as a list of named domain properties. `verify.py` needs no change
beyond printing the section. `misata attest` and the MCP `attest_dataset`
include bound rules; the Hugging Face card from `misata publish` lists them
by title.

Degradation schemas gain derived invariants (sensor floors, failure-label
agreement, RUL monotonicity) so the published predictive-maintenance
recipe attests.

### Checking data Misata did not make

`misata check <folder> --rules <bindings.yaml>` (and `misata.check(...)`)
runs bound rules over CSV or Parquet with DuckDB and prints each rule's
title, violation count, exercised count and a few example violating rows.
`--json` returns the CLI envelope; exit code follows the envelope's
existing meanings. `--attest` writes the same certificate `attest` does.

### Generator fixes at the source

- `degradation.py`: floor before rounding; `-0.0` normalised.
- Insurance template: paid capped at claimed; `resolved_at` after `filed_at`
  by construction (the existing `after_column` is not taking effect and is
  investigated as a defect); `filed_at` within the policy window via
  temporal containment.
- `examples/healthcare_hospital.py`: discharge date only for discharged
  states, via a lifecycle.
- Fintech template: `accounts.balance` as opening balance plus posted
  transactions (rollup); transactions only while the account is open
  (temporal eligibility); `bank_in_a_box.py` the same.

Every fix binds its pack, so each template's certificate names the rules
it now satisfies. All changed fingerprints are listed under Output
changes, measured with `tools/output_diff.py`.

### Where rules live

Rule packs live in `misata/rules/packs/*.yaml` (shipped in the wheel) and
are mirrored to `spec/rules/` when Workstream 4 creates `spec/`, so the
format is implementation-independent from the start. The rule-pack JSON
Schema lives beside them.

## Constraints

- STABILITY.md: no public name removed; a valid schema stays valid; new
  declarations are additions. `rules` is a new optional top-level key.
- Determinism: same seed, same fingerprint, with rules bound.
- The repository never calls the hosted Studio service.
- Comments and docstrings in production language; no history references.
- Quality ratchets hold; no function over complexity 15.

## Decided by the maintainer

- Extend the certificate with named, re-runnable domain rules; fix
  generators at the source; implement here even where recipes live
  elsewhere (Workstream 2 brief).
- The how (rules as data, binding by role, honoured or refused) was
  delegated to the builder on 2026-11-28.

## Builder's calls (settled before planning)

1. **Generators are in scope, not only checks.** Each shipped pack gets a
   generator that produces its tables: the fintech template and
   `bank_in_a_box.py` gain account side, opening balance, fees linked to
   their transaction, card channel and recurring flag, overdraft opt-in,
   and end-of-day balances; a hospital template and example gain
   encounters with type, claims and payer outcomes; an accounting example
   gains statements built on `stock_flows`. A rule's column shape follows
   the generator that fills it. Why: a checker for tables nobody can
   generate leaves agents writing scripts, which is what Misata replaces.
2. **Unexercised rules.** A rule whose applicability selects zero rows is
   listed with `status: "not_exercised"` and excluded from the verdict;
   the certificate verdict stays PASSED or FAILED over exercised rules.
   `misata check` and `attest` print unexercised rules as warnings, and
   `--require-exercised` makes them fail. `verify.py` gains a `gt`
   comparator for the companion query. Why: a seeded dataset with no
   inpatient encounters is not wrong, but it must never read as proof.
3. **Implied rules certify, they never refuse.** A rule implied by an
   existing declaration adds an invariant only; refusal applies to rules
   bound explicitly or by a template Misata owns. Why: STABILITY.md, a
   valid schema stays valid.
4. **The sensor floor is opt-in.** `SensorResponse` gains `floor` (and
   `ceiling`), unset by default; the published recipe's wear and energy
   responses, the examples and tests set `floor: 0`. `-0.0` is normalised
   to `0.0` on every float column at write (values compare equal; the
   change is listed under Output changes). Why: a default floor would clip
   legitimately signed sensors such as a temperature delta.
5. **Certificate format stays v1, additively.** `domain_rule` is a new
   invariant kind and `rules` a new optional predicate section; readers
   ignore what they do not know. The format change is documented for
   Workstream 4's `spec/`, with a test that a v1 reader verifies a
   certificate carrying rules. Why: no existing reader breaks.
6. **Window labels are a general declaration.** `window_labels: [{table,
   time_column, entity_key, event: {table, time_column, entity_key,
   where}, window, label_column}]`; the label is 1 when an event for the
   same entity falls in the closed interval `[t, t + window]`, so the
   event row itself is labelled. Degradation failures are one event
   source. Why: churn-in-30-days and fraud-within-a-week labels are the
   same shape.
7. **Templates may regenerate values, not only clamp.** Fixes change
   distributions where the honest data requires it (an opening-balance
   column, a balance rollup). `benchmarks/results/summary.json` is rerun
   and any moved number updated with its command. Why: clamping produces
   pile-ups at the bound, which the realism tells catch.
8. **Cross-table roles declare their join.** A role may be `{kind: join,
   from: <table role>, to: <table role>}`; a binding supplies its
   `keys: [[<from col>, <to col>]]` (`keys`, not `on`, which YAML 1.1
   parsers read as the boolean true). Joined and qualified placeholders
   render against role-named aliases (`"employees" AS "manager"`), so two
   roles bound to one table join unambiguously. Bindings generated from a
   Misata schema render joins from its relationships explicitly, so every
   binding file is self-contained and `misata check` works on data Misata
   did not make.

## Left to the builder

Module layout under `misata/rules/`, the exact SQL of each rule, fixture
data, the wording of refusals, how `explain` renders bindings, and the
internal representation of compiled enforcement, within the interfaces
above.
