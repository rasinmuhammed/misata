"""Shared rule-pack data and fixtures for the rules test suites.

``SUPPORT_PACK`` holds the insurance rules the binding, enforcement and
certificate tests exercise, and ``EVENT_LABELS_PACK`` the windowed-label rule
window labels imply. The ``support_packs`` fixture installs both beside the
packs Misata ships, in a temporary packs directory, so those tests resolve
rule ids through the same loader production code uses.
"""

import shutil

import pytest

SUPPORT_PACK = """\
pack: insurance
description: Claims paid, filed and resolved within the terms of their policy.
rules:
  - id: insurance.paid_le_claimed
    version: 1
    title: A claim is never paid above the amount claimed
    statement: For every claim with both amounts, the amount paid is at most the amount claimed.
    roles:
      claims: {kind: table, hints: ["claims?"]}
      paid:
        kind: column
        table: claims
        type: numeric
        hints: ["amount_paid|paid_amount|paid"]
      claimed:
        kind: column
        table: claims
        type: numeric
        hints: ["amount_claimed|claimed_amount|claim_amount"]
    applies_when: "{paid} IS NOT NULL AND {claimed} IS NOT NULL"
    violations: SELECT COUNT(*) FROM {claims} WHERE {applies_when} AND {paid} > {claimed}
    examples: SELECT * FROM {claims} WHERE {applies_when} AND {paid} > {claimed}
    enforce:
      - constraint:
          type: inequality
          table: "{claims}"
          column_a: "{paid}"
          operator: "<="
          column_b: "{claimed}"
          action: cap
    fixtures:
      positive:
        roles: {claims: c, paid: p, claimed: q}
        tables:
          c: [{p: 80.0, q: 100.0}, {p: 100.0, q: 100.0}, {p: null, q: 50.0}]
        violations: 0
      negative:
        roles: {claims: c, paid: p, claimed: q}
        tables:
          c:
            - {p: 120.0, q: 100.0}
            - {p: 50.01, q: 50.0}
            - {p: 40.0, q: 50.0}
            - {p: null, q: 50.0}
        violations: 2

  - id: insurance.filed_within_policy
    version: 1
    title: A claim is filed within its policy's coverage window
    statement: >-
      Every claim is filed on or after its policy's start date and, when the
      policy has an end date, on or before it.
    roles:
      claims: {kind: table, hints: ["claims?"]}
      filed:
        kind: column
        table: claims
        type: temporal
        hints: ["filed_at|filed_on|filed_date"]
      policies: {kind: table, hints: ["polic(y|ies)"]}
      start:
        kind: column
        table: policies
        type: temporal
        hints: ["start_date|effective_date|coverage_start"]
      end:
        kind: column
        table: policies
        type: temporal
        hints: ["end_date|expiry_date|coverage_end"]
      policy: {kind: join, from: claims, to: policies}
    exercised: >-
      SELECT COUNT(*) FROM {claims} JOIN {policies} ON {policy}
      WHERE {claims.filed} IS NOT NULL
    violations: >-
      SELECT COUNT(*) FROM {claims} JOIN {policies} ON {policy}
      WHERE {claims.filed} < {policies.start} OR {claims.filed} > {policies.end}
    examples: >-
      SELECT * FROM {claims} JOIN {policies} ON {policy}
      WHERE {claims.filed} < {policies.start} OR {claims.filed} > {policies.end}
    enforce:
      - relationship:
          parent_table: "{policies}"
          child_table: "{claims}"
          set: {parent_time: "{start}", parent_end: "{end}", child_time: "{filed}"}
    fixtures:
      positive:
        roles:
          claims: c
          filed: f
          policies: p
          start: s
          end: e
          policy: {keys: [[pid, pid]]}
        tables:
          p:
            - {pid: 1, s: "2024-01-01", e: "2024-12-31"}
            - {pid: 2, s: "2024-06-01", e: null}
          c:
            - {pid: 1, f: "2024-01-01"}
            - {pid: 1, f: "2024-12-31"}
            - {pid: 2, f: "2025-03-15"}
        violations: 0
      negative:
        roles:
          claims: c
          filed: f
          policies: p
          start: s
          end: e
          policy: {keys: [[pid, pid]]}
        tables:
          p:
            - {pid: 1, s: "2024-01-01", e: "2024-12-31"}
          c:
            - {pid: 1, f: "2023-12-31"}
            - {pid: 1, f: "2025-01-01"}
            - {pid: 1, f: "2024-07-04"}
        violations: 2
"""

EVENT_LABELS_PACK = """\
pack: event_labels
description: Labels that say whether an event happens within a window ahead of each row.
rules:
  - id: event_labels.window_label_agrees
    version: 1
    title: A windowed label is 1 exactly when the event falls within the window
    statement: >-
      For every row with a time, the label is 1 when an event of the same
      entity falls in the closed interval from the row's time to the row's
      time plus the window, and 0 otherwise; the event row itself is
      labelled. A missing label counts as a violation.
    roles:
      rows: {kind: table, hints: [".*"]}
      rows_time:
        kind: column
        table: rows
        hints: ["(^|_)(time|timestamp|ts|at|date|cycle|step)$"]
      rows_entity:
        kind: column
        table: rows
        hints: ["(^|_)(id|key)$"]
      label:
        kind: column
        table: rows
        type: integer
        hints: ["within|next|soon|label"]
      events: {kind: table, hints: ["events?|failures?|incidents?"]}
      events_time:
        kind: column
        table: events
        hints: ["(^|_)(time|timestamp|ts|at|date|cycle|step)$"]
      events_entity:
        kind: column
        table: events
        hints: ["(^|_)(id|key)$"]
      events_kind:
        kind: column
        table: events
        hints: ["type|kind|status|failure|event"]
    params:
      event_values: {kind: string_list}
      window: {kind: window}
    applies_when: "{rows_time} IS NOT NULL"
    violations: >-
      SELECT COUNT(*) FROM {rows} WHERE {applies_when}
      AND {rows.label} IS DISTINCT FROM CASE WHEN EXISTS (
        SELECT 1 FROM {events}
        WHERE {events.events_entity} = {rows.rows_entity}
        AND {events.events_time} BETWEEN {rows.rows_time} AND {rows.rows_time} + {$window}
        AND {events.events_kind} IN ({$event_values})) THEN 1 ELSE 0 END
    examples: >-
      SELECT * FROM {rows} WHERE {applies_when}
      AND {rows.label} IS DISTINCT FROM CASE WHEN EXISTS (
        SELECT 1 FROM {events}
        WHERE {events.events_entity} = {rows.rows_entity}
        AND {events.events_time} BETWEEN {rows.rows_time} AND {rows.rows_time} + {$window}
        AND {events.events_kind} IN ({$event_values})) THEN 1 ELSE 0 END
    enforce:
      - window_label:
          table: "{rows}"
          time_column: "{rows_time}"
          entity_key: "{rows_entity}"
          label_column: "{label}"
          window: "{$window}"
          event:
            table: "{events}"
            time_column: "{events_time}"
            entity_key: "{events_entity}"
            where: {"{events_kind}": "{$event_values}"}
    fixtures:
      positive:
        roles: &failure_roles
          rows: r
          rows_time: cycle
          rows_entity: unit
          label: soon
          events: r
          events_time: cycle
          events_entity: unit
          events_kind: failed
        params: {event_values: ["1"], window: 2}
        tables:
          r:
            - {unit: 1, cycle: 1, failed: 0, soon: 0}
            - {unit: 1, cycle: 2, failed: 0, soon: 1}
            - {unit: 1, cycle: 3, failed: 0, soon: 1}
            - {unit: 1, cycle: 4, failed: 1, soon: 1}
            - {unit: 2, cycle: 1, failed: 0, soon: 0}
        violations: 0
      negative:
        roles: *failure_roles
        params: {event_values: ["1"], window: 2}
        tables:
          r:
            - {unit: 1, cycle: 1, failed: 0, soon: 1}
            - {unit: 1, cycle: 2, failed: 0, soon: 0}
            - {unit: 1, cycle: 3, failed: 0, soon: 1}
            - {unit: 1, cycle: 4, failed: 1, soon: 0}
            - {unit: 2, cycle: 1, failed: 0, soon: 0}
        violations: 3
"""


@pytest.fixture
def support_packs(tmp_path, monkeypatch):
    """Point the rule loader at the shipped packs plus ``SUPPORT_PACK`` and ``EVENT_LABELS_PACK``."""
    from misata.rules import loader

    packs = tmp_path / "packs"
    packs.mkdir()
    if loader.PACKS_DIR.is_dir():
        for path in loader.PACKS_DIR.glob("*.yaml"):
            shutil.copy(path, packs / path.name)
    (packs / "insurance.yaml").write_text(SUPPORT_PACK)
    (packs / "event_labels.yaml").write_text(EVENT_LABELS_PACK)
    monkeypatch.setattr(loader, "PACKS_DIR", packs)
    loader.builtin_packs.cache_clear()
    yield packs
    loader.builtin_packs.cache_clear()
