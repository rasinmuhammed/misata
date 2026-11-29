---
title: "Physical rules: the Misata physical rule pack"
description: "Physical bounds on sensor and process readings: quantities that cannot be negative, temperatures above absolute zero, machines that draw power while they run, and zeros written without a sign."
---

# Physical rules

Physical bounds on sensor and process readings: quantities that cannot be negative, temperatures above absolute zero, machines that draw power while they run, and zeros written without a sign.

Pack file: [`misata/rules/packs/physical.yaml`](https://github.com/rasinmuhammed/misata/blob/main/misata/rules/packs/physical.yaml).
How rules are bound, enforced and certified: [Domain rules](../guides/domain-rules.md).

| Rule | Title |
|---|---|
| [`physical.non_negative@1`](#physicalnon_negative1) | A non-negative quantity is never below zero |
| [`physical.kelvin_positive@1`](#physicalkelvin_positive1) | An absolute temperature is above absolute zero |
| [`physical.running_draws_power@1`](#physicalrunning_draws_power1) | A running machine draws current and turns |
| [`physical.no_negative_zero@1`](#physicalno_negative_zero1) | A zero is written without a sign |

## `physical.non_negative@1`

**A non-negative quantity is never below zero**

Every recorded value of a quantity that cannot be negative (a wear depth, an energy, a mass, a count) is zero or greater. A NaN is not a quantity and counts as a violation; missing values are not checked.

**Roles**

- `table`: table. Suggested from names matching `.*`.
- `quantity`: numeric column of `table`. Suggested from names matching `wear|energy|mass|weight|volume|quantity|qty|distance|duration|length|depth`, `(^|_)count(_|$)`.

**Enforced by**

```yaml
- sensor_bound: {table: '{table}', column: '{quantity}', floor: 0}
```

**Example binding**

```yaml
rules:
- rule: physical.non_negative
  version: 1
  roles: {table: readings, quantity: wear_mm}
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM main."readings" AS "table" WHERE ("wear_mm" IS NOT NULL) AND ("wear_mm" < 0 OR isnan("wear_mm"))
```

## `physical.kelvin_positive@1`

**An absolute temperature is above absolute zero**

Every temperature recorded in kelvin is strictly greater than zero: 0 K is absolute zero, which the third law of thermodynamics makes unattainable, and no temperature lies below it. A NaN is not a temperature and counts as a violation; missing values are not checked.

**Roles**

- `table`: table. Suggested from names matching `.*`.
- `temperature`: numeric column of `table`. Suggested from names matching `kelvin|.*_kelvin|.*temp(erature)?_k`.

**Enforced by**

```yaml
- sensor_bound: {table: '{table}', column: '{temperature}', floor: 0.001}
```

**Example binding**

```yaml
rules:
- rule: physical.kelvin_positive
  version: 1
  roles: {table: readings, temperature: process_temp_k}
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM main."readings" AS "table" WHERE ("process_temp_k" IS NOT NULL) AND ("process_temp_k" <= 0 OR isnan("process_temp_k"))
```

## `physical.running_draws_power@1`

**A running machine draws current and turns**

Every row whose state is one of the running values, compared as text without regard to case (so integer state codes work), records both a current and a speed, and neither is zero or NaN: a machine that is running draws power and moves. Rows in any other state are not checked.

**Roles**

- `table`: table. Suggested from names matching `.*`.
- `state`: string column of `table`. Suggested from names matching `state|status|mode`.
- `current`: numeric column of `table`. Suggested from names matching `current|amps?|amperage`.
- `speed`: numeric column of `table`. Suggested from names matching `speed|rpm|velocity|rotation`.

**Params**

- `running_values`: string_list, default `[running]`. The state values that mean the machine is running.

**Enforced by**

None. Binding this rule in a schema Misata generates is refused as
`rule_unenforceable`; check data against it with `misata check`, or pass
it to `misata.attest(..., rules=...)`.

**Example binding**

```yaml
rules:
- rule: physical.running_draws_power
  version: 1
  roles: {table: telemetry, state: machine_state, current: current_a, speed: spindle_rpm}
  params:
    running_values: [running, under_load]
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM main."telemetry" AS "table" WHERE (lower(CAST("machine_state" AS VARCHAR)) IN (SELECT lower(CAST(running_value AS VARCHAR)) FROM unnest(['running', 'under_load']) AS running_values(running_value))) AND ("current_a" IS NULL OR "current_a" = 0 OR isnan("current_a")
  OR "spindle_rpm" IS NULL OR "spindle_rpm" = 0 OR isnan("spindle_rpm"))
```

## `physical.no_negative_zero@1`

**A zero is written without a sign**

No numeric value is stored as negative zero (-0.0). It equals zero, so no comparison sees it, but it prints and exports as "-0.0" and splits any grouping of the column by its text.

**Roles**

- `table`: table. Suggested from names matching `.*`.
- `value`: numeric column of `table`. Suggested from names matching `.*`.

**Enforced by**

None. Binding this rule in a schema Misata generates is refused as
`rule_unenforceable`; check data against it with `misata check`, or pass
it to `misata.attest(..., rules=...)`.

**Example binding**

```yaml
rules:
- rule: physical.no_negative_zero
  version: 1
  roles: {table: readings, value: delta_c}
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM main."readings" AS "table" WHERE ("delta_c" IS NOT NULL) AND "delta_c" = 0 AND CAST("delta_c" AS VARCHAR) LIKE '-%'
```
