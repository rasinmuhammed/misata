---
title: "Insurance rules: the Misata insurance rule pack"
description: "Claims paid, filed and resolved within the terms of their policy: never paid above the amount claimed, never resolved before they were filed, and filed while the policy was in force."
---

# Insurance rules

Claims paid, filed and resolved within the terms of their policy: never paid above the amount claimed, never resolved before they were filed, and filed while the policy was in force.

Pack file: [`misata/rules/packs/insurance.yaml`](https://github.com/rasinmuhammed/misata/blob/main/misata/rules/packs/insurance.yaml).
How rules are bound, enforced and certified: [Domain rules](../guides/domain-rules.md).

| Rule | Title |
|---|---|
| [`insurance.paid_le_claimed@1`](#insurancepaid_le_claimed1) | A claim is never paid above the amount claimed |
| [`insurance.resolved_after_filed@1`](#insuranceresolved_after_filed1) | A claim is resolved no earlier than it was filed |
| [`insurance.filed_within_policy@1`](#insurancefiled_within_policy1) | A claim is filed within its policy's coverage window |

## `insurance.paid_le_claimed@1`

**A claim is never paid above the amount claimed**

Every claim that records both an amount paid and an amount claimed is paid at most the amount claimed. A claim missing either amount is not checked, so a dataset in which nothing has been paid does not exercise the rule. A NaN or infinite amount is not an amount and counts as a violation.

**Roles**

- `claims`: table. Suggested from names matching `(.+_)?claims?`.
- `paid`: numeric column of `claims`, finite. Suggested from names matching `amount_paid|paid_amount|paid`.
- `claimed`: numeric column of `claims`, finite. Suggested from names matching `amount_claimed|claimed_amount|claim_amount`.

**Enforced by**

```yaml
- constraint: {type: inequality, table: '{claims}', column_a: '{paid}', operator: <=, column_b: '{claimed}',
    action: cap}
```

**Example binding**

```yaml
rules:
- rule: insurance.paid_le_claimed
  version: 1
  roles: {claims: claims, paid: amount_paid, claimed: amount_claimed}
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.
A role marked finite also reads a stored NaN or infinity as missing and
counts each one as a violation; that check is left out here too.

```sql
SELECT COUNT(*) FROM main."claims" AS "claims" WHERE ("amount_paid" IS NOT NULL AND "amount_claimed" IS NOT NULL) AND "amount_paid" > "amount_claimed"
```

## `insurance.resolved_after_filed@1`

**A claim is resolved no earlier than it was filed**

Every claim that records both when it was filed and when it was resolved is resolved at or after the moment it was filed. A claim missing either time is not checked; a stored time that is not a date or timestamp counts as a violation.

**Roles**

- `claims`: table. Suggested from names matching `(.+_)?claims?`.
- `filed`: temporal column of `claims`. Suggested from names matching `filed_at|filed_on|filed_date`.
- `resolved`: temporal column of `claims`. Suggested from names matching `(resolved|closed|settled)_(at|on|date)`.

**Enforced by**

```yaml
- constraint: {type: inequality, table: '{claims}', column_a: '{resolved}', operator: '>=',
    column_b: '{filed}', action: cap}
```

**Example binding**

```yaml
rules:
- rule: insurance.resolved_after_filed
  version: 1
  roles: {claims: claims, filed: filed_at, resolved: closed_at}
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM main."claims" AS "claims" WHERE ("filed_at" IS NOT NULL AND "closed_at" IS NOT NULL) AND "closed_at" < "filed_at"
```

## `insurance.filed_within_policy@1`

**A claim is filed within its policy's coverage window**

Every claim is filed on or after its policy's start and, when the policy has an end, no later than that end; a policy with no end covers every moment from its start. An end that is a date, or a timestamp at midnight, covers the whole of that day, so a claim filed at 15:00 on the last covered date is within cover; an end with a time of day is the last covered instant. A claim with no filing date, a claim whose policy has no start, and a claim that names no policy present in the policies table are not checked.

**Roles**

- `claims`: table. Suggested from names matching `(.+_)?claims?`.
- `filed`: temporal column of `claims`. Suggested from names matching `filed_at|filed_on|filed_date`.
- `policies`: table. Suggested from names matching `(.+_)?polic(y|ies)`.
- `start`: temporal column of `policies`. Suggested from names matching `start_date|effective_date|coverage_start`.
- `end`: temporal column of `policies`. Suggested from names matching `end_date|expiry_date|coverage_end`.
- `policy`: join from `claims` to `policies`.

**Enforced by**

```yaml
- relationship:
    parent_table: '{policies}'
    child_table: '{claims}'
    set: {parent_time: '{start}', parent_end: '{end}', child_time: '{filed}'}
```

**Example binding**

```yaml
rules:
- rule: insurance.filed_within_policy
  version: 1
  roles:
    claims: claims
    filed: filed_on
    policies: policies
    start: start_date
    end: end_date
    policy:
      keys:
      - [policy_id, policy_id]
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM main."claims" AS "claims" JOIN main."policies" AS "policies" ON "claims"."policy_id" = "policies"."policy_id" WHERE "claims"."filed_on" IS NOT NULL AND "policies"."start_date" IS NOT NULL AND ("claims"."filed_on" < "policies"."start_date" OR CASE
  WHEN "policies"."end_date" = date_trunc('day', "policies"."end_date")
  THEN CAST("claims"."filed_on" AS DATE) > CAST("policies"."end_date" AS DATE)
  ELSE "claims"."filed_on" > "policies"."end_date" END)
```
