"""Shared rule-pack data and fixtures for the rules test suites.

``SUPPORT_PACK`` holds the insurance rules the binding, enforcement and
certificate tests exercise. The ``support_packs`` fixture installs it beside
the packs Misata ships, in a temporary packs directory, so those tests resolve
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
      SELECT {claims}.* FROM {claims} JOIN {policies} ON {policy}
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
          policy: {on: [[pid, pid]]}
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
          policy: {on: [[pid, pid]]}
        tables:
          p:
            - {pid: 1, s: "2024-01-01", e: "2024-12-31"}
          c:
            - {pid: 1, f: "2023-12-31"}
            - {pid: 1, f: "2025-01-01"}
            - {pid: 1, f: "2024-07-04"}
        violations: 2
"""


@pytest.fixture
def support_packs(tmp_path, monkeypatch):
    """Point the rule loader at the shipped packs plus ``SUPPORT_PACK``."""
    from misata.rules import loader

    packs = tmp_path / "packs"
    packs.mkdir()
    if loader.PACKS_DIR.is_dir():
        for path in loader.PACKS_DIR.glob("*.yaml"):
            shutil.copy(path, packs / path.name)
    (packs / "insurance.yaml").write_text(SUPPORT_PACK)
    monkeypatch.setattr(loader, "PACKS_DIR", packs)
    loader.builtin_packs.cache_clear()
    yield packs
    loader.builtin_packs.cache_clear()
