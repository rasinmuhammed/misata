---
title: "Event labels rules: the Misata event_labels rule pack"
description: "Labels that say whether an event of the same entity happens within a window ahead of each row: churn within 30 days, fraud within a week, failure within 24 cycles."
---

# Event labels rules

Labels that say whether an event of the same entity happens within a window ahead of each row: churn within 30 days, fraud within a week, failure within 24 cycles.

Pack file: [`misata/rules/packs/event_labels.yaml`](https://github.com/rasinmuhammed/misata/blob/main/misata/rules/packs/event_labels.yaml).
How rules are bound, enforced and certified: [Domain rules](../guides/domain-rules.md).

| Rule | Title |
|---|---|
| [`event_labels.window_label_agrees@1`](#event_labelswindow_label_agrees1) | A window label is 1 exactly when an event falls within the window |

## `event_labels.window_label_agrees@1`

**A window label is 1 exactly when an event falls within the window**

Every row's label is 1 when an event of the same entity, that is a row of the events table whose kind is one of the event values, has a time in the closed interval from the row's time to the row's time plus the window, and 0 otherwise, so a row at the instant of an event is labelled 1. Times are compared as numbers when the window is a number and as instants in UTC when it is a duration such as 24h or 7d. Event values are compared as the kind column's type, so "1" matches an integer flag and "true" a boolean one. A row with no time or no entity, and an event with no time, entity or kind, never match, so such a row is labelled 0. A missing label, a label other than 0 or 1, and a time that is NaN, infinite or not a time each count as a violation.

**Roles**

- `rows`: table. Suggested from names matching `(.+_)?(readings?|telemetry|measurements?|observations?|cycles?|sessions?|transactions?|snapshots?)`.
- `rows_time`: time column of `rows`, finite. Suggested from names matching `(.+_)?(time|timestamp|ts|at|on|date|datetime|cycle|step)`.
- `rows_entity`: column of `rows`. Suggested from names matching `(.+_)?(id|key)`, `unit|machine|device|asset|engine`.
- `label`: numeric column of `rows`. Suggested from names matching `(.+_)?(within|next|in)_[0-9]+[a-z]*`, `(.+_)?label`.
- `events`: table. Suggested from names matching `(.+_)?(events?|failures?|incidents?|alerts?|alarms?|purchases?|orders?|cancellations?|chargebacks?)`.
- `events_time`: time column of `events`, finite. Suggested from names matching `(.+_)?(time|timestamp|ts|at|on|date|datetime|cycle|step)`.
- `events_entity`: column of `events`. Suggested from names matching `(.+_)?(id|key)`, `unit|machine|device|asset|engine`.
- `events_kind`: column of `events`. Suggested from names matching `(.+_)?(type|kind|status|state|event|outcome|failure|failed|fraud|churned?)`, `is_.+`.

**Params**

- `event_values`: string_list, no default. The values of the kind column that make a row an event.
- `window`: window, no default. How far ahead of each row's time to look: a number in the time column's units, or a duration such as 30m, 24h or 7d.

**Enforced by**

```yaml
- window_label:
    table: '{rows}'
    time_column: '{rows_time}'
    entity_key: '{rows_entity}'
    label_column: '{label}'
    window: '{$window}'
    event:
      table: '{events}'
      time_column: '{events_time}'
      entity_key: '{events_entity}'
      where: {'{events_kind}': '{$event_values}'}
```

**Example binding**

```yaml
rules:
- rule: event_labels.window_label_agrees
  version: 1
  roles: {rows: sessions, rows_time: started_at, rows_entity: user_id, label: pays_within_24h,
    events: purchases, events_time: purchased_at, events_entity: user_id, events_kind: status}
  params:
    event_values: [paid]
    window: 24h
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.
A role marked finite also reads a stored NaN or infinity as missing and
counts each one as a violation; that check is left out here too.

```sql
SELECT COUNT(*) FROM main."sessions" AS "rows" WHERE "rows"."pays_within_24h" IS DISTINCT FROM CASE WHEN EXISTS (
  SELECT 1 FROM main."purchases" AS "events"
  WHERE "events"."user_id" = "rows"."user_id"
  AND "events"."purchased_at" BETWEEN "rows"."started_at" AND "rows"."started_at" + INTERVAL 24 HOUR
  AND "events"."status" IN ('paid')) THEN 1 ELSE 0 END
```
