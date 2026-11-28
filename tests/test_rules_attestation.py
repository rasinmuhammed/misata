"""The standalone verifier: the ``gt`` comparator, the ``rules`` section and UTC evaluation."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import duckdb

from misata.attestation_verify import (
    PREDICATE_TYPE,
    STATEMENT_FILE,
    STATEMENT_TYPE,
    evaluate,
    greater_than,
    verify,
)

RULE_ID = "rule.demo.paid_le_claimed@1[c]"
POSITIVE = {"sql": "SELECT 3", "valueType": "integer", "expected": "0", "comparator": "gt"}


def _write(directory: Path, statement: dict) -> None:
    (directory / STATEMENT_FILE).write_text(json.dumps(statement), encoding="utf-8")


def _statement(directory: Path, csv: str, invariants: list, **predicate) -> dict:
    (directory / "c.csv").write_text(csv, encoding="utf-8")
    digest = hashlib.sha256((directory / "c.csv").read_bytes()).hexdigest()
    return {
        "_type": STATEMENT_TYPE,
        "subject": [{"name": "c.csv", "digest": {"sha256": digest}}],
        "predicateType": PREDICATE_TYPE,
        "predicate": {"invariants": invariants, **predicate},
    }


def _count_invariant() -> dict:
    return {"id": "rows", "sql": "SELECT COUNT(*) FROM c", "valueType": "integer", "expected": "2"}


def _rule_entry(**fields) -> dict:
    return {"id": RULE_ID, "title": "Paid is at most claimed", **fields}


def _with_rules(directory: Path, entry: dict, **predicate) -> dict:
    statement = _statement(directory, "p\n1\n2\n", [_count_invariant()],
                           rules=[entry], **predicate)
    _write(directory, statement)
    return statement


def test_greater_than_compares_exact_decimals():
    assert greater_than("3", "0") and greater_than("0.0000000000000000001", "0")
    assert not greater_than("0", "0") and not greater_than("-1", "0")
    assert not greater_than("error: boom", "0") and not greater_than("null", "0")


def test_gt_comparator():
    con = duckdb.connect()
    assert evaluate(con, POSITIVE) == ("3", True)
    assert evaluate(con, {**POSITIVE, "sql": "SELECT 0"}) == ("0", False)


def test_verifier_warns_on_unexercised_rules_and_fails_when_required(tmp_path):
    statement = _with_rules(tmp_path, _rule_entry(status="not_exercised",
                                                  reason="no row met the rule's condition"))
    ok, lines = verify(tmp_path)
    assert ok and any(line.startswith(f"warn  {RULE_ID}: not exercised (no row") for line in lines)
    assert lines[-1].endswith("; 1 rule(s), 1 not exercised")

    statement["predicate"]["requireExercised"] = True
    _write(tmp_path, statement)
    assert verify(tmp_path)[0] is False


def test_an_exercised_rule_is_rechecked_and_must_still_be_exercised(tmp_path):
    _with_rules(tmp_path, _rule_entry(exercised=POSITIVE))
    ok, lines = verify(tmp_path)
    assert ok and lines[-1].endswith("; 1 rule(s), 0 not exercised")

    _with_rules(tmp_path, _rule_entry(exercised={**POSITIVE, "sql": "SELECT 0"}))
    ok, lines = verify(tmp_path)
    assert not ok and f"FAIL  {RULE_ID}: no longer exercised" in lines


def test_a_certificate_without_rules_reads_as_before(tmp_path):
    _write(tmp_path, _statement(tmp_path, "p\n1\n2\n", [_count_invariant()]))
    ok, lines = verify(tmp_path)
    assert ok and "rule(s)" not in lines[-1]


def test_a_frozen_v1_reader_verifies_a_certificate_that_carries_rules(tmp_path):
    from tests.fixtures import attestation_verify_v1 as v1

    _with_rules(tmp_path, _rule_entry(exercised=POSITIVE), requireExercised=True)
    ok, lines = v1.verify(tmp_path)
    assert ok, lines
    assert lines[-1].endswith("1 of 1 invariant(s) hold")


def test_timestamptz_invariants_give_the_same_verdict_in_any_process_zone(tmp_path):
    invariant = {"id": "day", "valueType": "string", "expected": "2024-01-31",
                 "sql": "SELECT CAST(CAST(ts AS DATE) AS VARCHAR) FROM c"}
    _write(tmp_path, _statement(tmp_path, "ts\n2024-01-31 20:00:00+00\n", [invariant]))
    script = ("import sys; from pathlib import Path; "
              "from misata.attestation_verify import verify; "
              "ok, lines = verify(Path(sys.argv[1])); print(ok, lines)")
    for zone in ("UTC", "Asia/Tokyo", "America/Los_Angeles"):
        done = subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=False,
                              capture_output=True, text=True, env={**os.environ, "TZ": zone})
        assert done.stdout.startswith("True"), (zone, done.stdout, done.stderr)
