---
title: "Healthcare rules: the Misata healthcare rule pack"
description: "Encounters and the claims billed for them: a claim submitted once the patient is discharged, a payer decision dated no earlier than the claim, and no discharge date on a patient still admitted."
---

# Healthcare rules

Encounters and the claims billed for them: a claim submitted once the patient is discharged, a payer decision dated no earlier than the claim, and no discharge date on a patient still admitted.

Pack file: [`misata/rules/packs/healthcare.yaml`](https://github.com/rasinmuhammed/misata/blob/main/misata/rules/packs/healthcare.yaml).
How rules are bound, enforced and certified: [Domain rules](../guides/domain-rules.md).

| Rule | Title |
|---|---|
| [`healthcare.claim_after_discharge@1`](#healthcareclaim_after_discharge1) | A claim for an inpatient stay is submitted at or after discharge |
| [`healthcare.outcome_after_submission@1`](#healthcareoutcome_after_submission1) | A payer decision is dated no earlier than the claim's submission |
| [`healthcare.admitted_has_no_discharge@1`](#healthcareadmitted_has_no_discharge1) | A patient still admitted has no discharge date |

## `healthcare.claim_after_discharge@1`

**A claim for an inpatient stay is submitted at or after discharge**

Every claim with a submission time, for an encounter of one of the listed types, is submitted at or after the encounter's discharge; a claim for such an encounter with no discharge is a violation. Claims for encounters of other types, claims with no submission time and claims whose encounter is not found are not checked.

**Roles**

- `claims`: table. Suggested from names matching `(.+_)?claims?`.
- `submitted`: temporal column of `claims`. Suggested from names matching `submitted_(at|on|date)|submission_(date|time)`.
- `encounters`: table. Suggested from names matching `(.+_)?(encounters?|admissions?|visits?|stays?)`.
- `type`: string column of `encounters`. Suggested from names matching `(encounter_|visit_|admission_)?(type|class)`.
- `discharged`: temporal column of `encounters`. Suggested from names matching `discharged_(at|on)|discharge_(date|time|at)`.
- `encounter`: join from `claims` to `encounters`.

**Params**

- `types`: string_list, default `[inpatient]`. The encounter types billed only once the patient is discharged.

**Enforced by**

```yaml
- relationship:
    parent_table: '{encounters}'
    child_table: '{claims}'
    set: {parent_time: '{discharged}', child_time: '{submitted}'}
    parent_required: '{discharged}'
```

**Example binding**

```yaml
rules:
- rule: healthcare.claim_after_discharge
  version: 1
  roles:
    claims: claims
    submitted: submitted_at
    encounters: encounters
    type: encounter_type
    discharged: discharged_at
    encounter:
      keys:
      - [encounter_id, encounter_id]
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM main."claims" AS "claims" JOIN main."encounters" AS "encounters" ON "claims"."encounter_id" = "encounters"."encounter_id" WHERE ("encounters"."encounter_type" IN ('inpatient')) AND "claims"."submitted_at" IS NOT NULL
  AND ("encounters"."discharged_at" IS NULL OR "claims"."submitted_at" < "encounters"."discharged_at")
```

## `healthcare.outcome_after_submission@1`

**A payer decision is dated no earlier than the claim's submission**

Every claim that records both when it was submitted and when the payer decided it is decided at or after its submission. A claim missing either time is not checked; a stored time that is not a date or timestamp counts as a violation.

**Roles**

- `claims`: table. Suggested from names matching `(.+_)?claims?`.
- `submitted`: temporal column of `claims`. Suggested from names matching `submitted_(at|on|date)|submission_(date|time)`.
- `decided`: temporal column of `claims`. Suggested from names matching `(decided|adjudicated|decision|outcome|paid|denied)_(at|on|date)`.

**Enforced by**

```yaml
- constraint: {type: inequality, table: '{claims}', column_a: '{decided}', operator: '>=',
    column_b: '{submitted}', action: cap}
```

**Example binding**

```yaml
rules:
- rule: healthcare.outcome_after_submission
  version: 1
  roles: {claims: claims, submitted: submitted_at, decided: decided_at}
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM main."claims" AS "claims" WHERE ("submitted_at" IS NOT NULL AND "decided_at" IS NOT NULL) AND "decided_at" < "submitted_at"
```

## `healthcare.admitted_has_no_discharge@1`

**A patient still admitted has no discharge date**

Every encounter whose status is one of the admitted values has no discharge time. Encounters of any other status, or with no status, are not checked; a stored discharge that is not a date or timestamp counts as a violation.

**Roles**

- `encounters`: table. Suggested from names matching `(.+_)?(encounters?|admissions?|visits?|stays?)`.
- `status`: string column of `encounters`. Suggested from names matching `(encounter_|admission_|visit_)?status`.
- `discharged`: temporal column of `encounters`. Suggested from names matching `discharged_(at|on)|discharge_(date|time|at)`.

**Params**

- `admitted_values`: string_list, default `[admitted]`. The statuses of an encounter whose patient is still admitted.

**Enforced by**

```yaml
- constraint: {type: when_then, table: '{encounters}', when_column: '{status}', when_op: in,
    when_value: '{$admitted_values}', then_column: '{discharged}', then: 'null'}
```

**Example binding**

```yaml
rules:
- rule: healthcare.admitted_has_no_discharge
  version: 1
  roles: {encounters: encounters, status: status, discharged: discharge_date}
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM main."encounters" AS "encounters" WHERE ("status" IN ('admitted')) AND "discharge_date" IS NOT NULL
```
