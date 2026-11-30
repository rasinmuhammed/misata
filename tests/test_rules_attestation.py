"""Domain rules in the certificate: what ``attest`` writes and what ``verify.py`` reads.

The verifier half covers the ``gt`` comparator, the ``rules`` section and UTC
evaluation on hand-written Statements; the writer half binds the shipped
insurance rules, attests real files and re-verifies them with the
script the certificate ships.
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest
import yaml

import misata
from misata.attestation import AttestationError, attest
from misata.attestation_verify import (
    PREDICATE_TYPE,
    STATEMENT_FILE,
    STATEMENT_TYPE,
    connect,
    evaluate,
    greater_than,
    verify,
)
from misata.schema import RuleBinding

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


def _rule_invariant() -> dict:
    return {"id": RULE_ID, "kind": "domain_rule", "sql": "SELECT 0", "valueType": "integer",
            "expected": "0"}


def _rule_entry(**fields) -> dict:
    return {"id": RULE_ID, "title": "Paid is at most claimed", "invariant": RULE_ID, **fields}


def _with_rules(directory: Path, entry: dict, certified: bool = True, **predicate) -> dict:
    """A Statement carrying ``entry``; an exercised entry's invariant is included when ``certified``."""
    invariants = [_count_invariant()]
    if certified and entry.get("status") != "not_exercised":
        invariants.append(_rule_invariant())
    statement = _statement(directory, "p\n1\n2\n", invariants, rules=[entry], **predicate)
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
    ok, lines = verify(tmp_path)
    assert ok is False
    assert any(line.startswith(f"FAIL  {RULE_ID}: not exercised (no row") for line in lines)
    assert lines[-1].startswith("FAIL  1 of 1 invariant(s) hold")


def test_an_exercised_rule_is_rechecked_and_must_still_be_exercised(tmp_path):
    _with_rules(tmp_path, _rule_entry(exercised=POSITIVE))
    ok, lines = verify(tmp_path)
    assert ok and lines[-1].endswith("; 1 rule(s), 0 not exercised")

    _with_rules(tmp_path, _rule_entry(exercised={**POSITIVE, "sql": "SELECT 0"}))
    ok, lines = verify(tmp_path)
    assert not ok and f"FAIL  {RULE_ID}: no longer exercised" in lines
    assert lines[-1].startswith("FAIL  2 of 2 invariant(s) hold")


def test_an_exercised_rule_without_its_invariant_fails(tmp_path):
    _with_rules(tmp_path, _rule_entry(exercised=POSITIVE), certified=False)
    ok, lines = verify(tmp_path)
    assert not ok and f"FAIL  {RULE_ID}: invariant {RULE_ID} missing" in lines

    _with_rules(tmp_path, _rule_entry(exercised=POSITIVE, invariant=None))
    ok, lines = verify(tmp_path)
    assert not ok and f"FAIL  {RULE_ID}: invariant None missing" in lines


def test_a_certificate_without_rules_reads_as_before(tmp_path):
    _write(tmp_path, _statement(tmp_path, "p\n1\n2\n", [_count_invariant()]))
    ok, lines = verify(tmp_path)
    assert ok and "rule(s)" not in lines[-1]


def test_a_frozen_v1_reader_verifies_a_certificate_that_carries_rules(tmp_path):
    from tests.fixtures import attestation_verify_v1 as v1

    _with_rules(tmp_path, _rule_entry(exercised=POSITIVE), requireExercised=True)
    ok, lines = v1.verify(tmp_path)
    assert ok, lines
    assert lines[-1].endswith("2 of 2 invariant(s) hold")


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


def test_a_malformed_rule_entry_fails_without_stopping_the_run(tmp_path):
    _with_rules(tmp_path, _rule_entry(status="passed"))
    ok, lines = verify(tmp_path)
    assert not ok and f"FAIL  {RULE_ID}: malformed rule entry" in lines
    assert lines[-1].endswith("; 1 rule(s), 0 not exercised")


# --------------------------------------------------------------------------- #
# The writer: attest() with bound rules
# --------------------------------------------------------------------------- #

SPEC = {
    "name": "claims",
    "description": "Insurance claims with the amount claimed and the amount paid.",
    "seed": 3,
    "tables": {"claims": {"rows": 2, "columns": {
        "claim_id": {"type": "int", "unique": True, "min": 1, "max": 1000},
        "paid": {"type": "float", "min": 0, "max": 100},
        "claimed": {"type": "float", "min": 0, "max": 100}}}},
}
SCHEMA = misata.compat.from_dict_schema(
    {"claims": {"__rows__": 2, "claim_id": {"type": "integer", "unique": True},
                "paid": {"type": "float"}, "claimed": {"type": "float"}}}, seed=3)
PAID_LE_CLAIMED = "rule.insurance.paid_le_claimed@1[claims]"
BINDING = RuleBinding(rule="insurance.paid_le_claimed",
                      roles={"claims": "claims", "paid": "paid", "claimed": "claimed"})
UNEXERCISED = RuleBinding(rule="insurance.filed_within_policy", roles={
    "claims": "claims", "filed": "filed_at", "policies": "policies", "start": "start_date",
    "end": "end_date", "policy": {"keys": [["policy_id", "policy_id"]]}})


def _claims_dir(directory: Path, paid: list, claimed: list) -> Path:
    """``directory`` holding ``claims.parquet`` with one row per paid and claimed pair."""
    pd.DataFrame({"claim_id": pd.Series(range(1, len(paid) + 1), dtype="int64"),
                  "paid": pd.Series(paid, dtype="float64"),
                  "claimed": pd.Series(claimed, dtype="float64")},
                 ).to_parquet(directory / "claims.parquet", index=False)
    return directory


def test_bound_rule_is_certified_by_name(tmp_path):
    result = attest(_claims_dir(tmp_path, paid=[1, 2], claimed=[2, 2]), SCHEMA, rules=[BINDING])
    rule = result.rules[0]
    assert rule["id"] == PAID_LE_CLAIMED and rule["status"] == "passed"
    assert rule["title"] == "A claim is never paid above the amount claimed"
    assert (rule["rule"], rule["version"], rule["table"], rule["source"]) == (
        "insurance.paid_le_claimed", 1, "claims", "declared")
    assert rule["invariant"] == PAID_LE_CLAIMED and rule["reason"] is None
    assert any(i["id"] == rule["id"] and i["kind"] == "domain_rule" for i in result.invariants)
    assert rule["exercised"]["comparator"] == "gt" and rule["exercised"]["observed"] == "2"
    assert rule["exercised"]["id"] == f"{PAID_LE_CLAIMED}.exercised"
    assert rule["exercised"]["kind"] == "domain_rule_exercised" and rule["exercised"]["passed"]
    assert result.passed and "requireExercised" not in result.statement["predicate"]


def test_violated_rule_fails_the_certificate(tmp_path):
    result = attest(_claims_dir(tmp_path, paid=[3, 1], claimed=[2, 2]), SCHEMA, rules=[BINDING])
    assert not result.passed and result.rules[0]["status"] == "failed"
    failure = next(f for f in result.failures if f["id"] == PAID_LE_CLAIMED)
    assert failure["observed"] == "1" and failure["expected"] == "0"


def test_zero_row_table_is_not_exercised(tmp_path):
    result = attest(_claims_dir(tmp_path, paid=[], claimed=[]), SCHEMA, rules=[BINDING])
    assert result.passed and result.rules[0]["status"] == "not_exercised"
    assert result.rules[0]["invariant"] is None
    assert result.rules[0]["exercised"]["observed"] == "0"
    assert not result.rules[0]["exercised"]["passed"]
    assert not any(i["kind"] == "domain_rule" for i in result.invariants)
    required = attest(_claims_dir(tmp_path, paid=[], claimed=[]), SCHEMA, rules=[BINDING],
                      require_exercised=True)
    assert not required.passed and required.statement["predicate"]["requireExercised"] is True


def _required_unexercised(directory: Path, binding: RuleBinding, **rows):
    return attest(_claims_dir(directory, **rows), SCHEMA, rules=[binding], require_exercised=True)


@pytest.mark.parametrize("binding,rows,sql", [
    (BINDING, {"paid": [], "claimed": []}, "SELECT CASE WHEN ("),
    (UNEXERCISED, {"paid": [1], "claimed": [2]}, "SELECT 1"),
])
def test_a_required_rule_not_exercised_fails_every_reader(tmp_path, binding, rows, sql):
    data = tmp_path / "data"
    data.mkdir()
    result = _required_unexercised(data, binding, **rows)
    assert result.statement["predicate"]["result"] == "FAILED"
    (entry,) = result.rules
    (required,) = [i for i in result.invariants if i["kind"] == "domain_rule_required"]
    assert required["id"] == f"{entry['id']}.required" and required["sql"].startswith(sql)
    assert (required["expected"], required["observed"], required["passed"]) == ("0", "1", False)
    assert required in result.failures and entry["invariant"] is None

    v1 = Path(__file__).parent / "fixtures" / "attestation_verify_v1.py"
    frozen = subprocess.run([sys.executable, "-I", str(v1), str(data)], capture_output=True,
                            text=True, check=False)
    assert frozen.returncode == 1, frozen.stdout
    assert f"FAIL  {required['id']}" in frozen.stdout
    shipped = _shipped_verifier(data, _duckdb_only_path(tmp_path / "path"))
    assert shipped.returncode == 1, shipped.stdout
    assert f"FAIL  {entry['id']}: not exercised" in shipped.stdout
    assert shipped.stdout.rstrip().splitlines()[-1].startswith("FAIL  ")


def test_a_required_rule_that_is_exercised_adds_no_requirement(tmp_path):
    result = attest(_claims_dir(tmp_path, paid=[1], claimed=[2]), SCHEMA, rules=[BINDING],
                    require_exercised=True)
    assert result.passed
    assert not [i for i in result.invariants if i["kind"] == "domain_rule_required"]


def test_a_rule_whose_tables_are_absent_is_not_exercised_with_the_reason(tmp_path):
    result = attest(_claims_dir(tmp_path, paid=[1], claimed=[2]), SCHEMA, rules=[UNEXERCISED])
    entry = result.rules[0]
    assert entry["status"] == "not_exercised" and entry["exercised"] is None
    assert entry["reason"] == ("table policies not found, column claims.filed_at not found, "
                               "column claims.policy_id not found")
    assert result.not_exercised == [entry]
    assert result.passed


def test_certificate_without_rules_has_no_rules_key(tmp_path):
    predicate = attest(_claims_dir(tmp_path, [1], [2]), SCHEMA).statement["predicate"]
    assert "rules" not in predicate and "requireExercised" not in predicate


def test_one_rule_bound_twice_to_a_table_gets_distinct_ids(tmp_path):
    result = attest(_claims_dir(tmp_path, [1], [2]), SCHEMA, rules=[BINDING, BINDING])
    ids = [entry["id"] for entry in result.rules]
    assert ids == [PAID_LE_CLAIMED, f"{PAID_LE_CLAIMED}#2"]
    assert result.rules[1]["exercised"]["id"] == f"{PAID_LE_CLAIMED}#2.exercised"
    assert set(ids) <= {i["id"] for i in result.invariants}


def test_rules_alone_are_something_to_attest(tmp_path):
    bare = misata.compat.from_dict_schema({"claims": {"__rows__": 2, "paid": {"type": "float"},
                                               "claimed": {"type": "float"}}}, seed=1)
    pd.DataFrame({"paid": [1.0], "claimed": [2.0]}).to_csv(tmp_path / "claims.csv", index=False)
    with pytest.raises(AttestationError, match="nothing to attest"):
        attest(tmp_path, bare)
    result = attest(tmp_path, bare, rules=[BINDING])
    assert result.passed and [i["id"] for i in result.invariants] == [PAID_LE_CLAIMED]


def test_summary_counts_rules_and_warns_on_unexercised_ones(tmp_path):
    summary = attest(_claims_dir(tmp_path, [1], [2]), SCHEMA,
                     rules=[BINDING, UNEXERCISED], write=False).summary()
    assert "  rules: 1 passed, 0 failed, 1 not exercised" in summary
    assert ("  warn rule.insurance.filed_within_policy@1[claims]: not exercised "
            "(table policies not found") in summary


def test_attest_evaluates_in_utc_whatever_the_process_zone(tmp_path):
    _claims_dir(tmp_path, [1], [2])
    script = (
        "import sys, misata\n"
        "from misata.attestation import Invariant, attest\n"
        "zone = Invariant(id='session.zone', kind='session', expected='UTC',\n"
        "                 sql=\"SELECT current_setting('TimeZone')\", value_type='string')\n"
        "schema = misata.from_dict_schema({'claims': {'__rows__': 1, 'paid': {'type': 'float'}}})\n"
        "print(attest(sys.argv[1], schema, write=False, extra_invariants=[zone]).passed)\n")
    for zone in ("America/Los_Angeles", "Asia/Kolkata"):
        done = subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=False,
                              capture_output=True, text=True, env={**os.environ, "TZ": zone})
        assert done.stdout.startswith("True"), (zone, done.stdout, done.stderr)


def test_v1_reader_verifies_a_certificate_carrying_rules(tmp_path):
    attest(_claims_dir(tmp_path, paid=[1, 2], claimed=[2, 2]), SCHEMA, rules=[BINDING, UNEXERCISED])
    v1 = Path(__file__).parent / "fixtures" / "attestation_verify_v1.py"
    done = subprocess.run([sys.executable, "-I", str(v1), str(tmp_path)], capture_output=True,
                          text=True, check=False)
    assert done.returncode == 0, done.stdout
    assert subprocess.run([sys.executable, "-I", str(tmp_path / "verify.py")],
                          capture_output=True, check=False).returncode == 0


def _duckdb_only_path(directory: Path) -> Path:
    """A directory holding links to DuckDB and its metadata, and nothing else importable."""
    directory.mkdir()
    site = Path(duckdb.__file__).resolve().parent.parent
    for entry in site.iterdir():
        if entry.name.split("-")[0].split(".")[0] in {"duckdb", "_duckdb"}:
            try:
                (directory / entry.name).symlink_to(entry)
            except OSError as exc:
                pytest.skip(f"this filesystem cannot hold symbolic links: {exc}")
    return directory


def _shipped_verifier(directory: Path, path: Path) -> subprocess.CompletedProcess:
    """Run ``verify.py`` with the standard library and DuckDB alone on its import path."""
    return subprocess.run(
        [sys.executable, "-S", "-s", str(directory / "verify.py")], capture_output=True,
        text=True, check=False, cwd=path, env={"PYTHONPATH": str(path), "PATH": ""})


def test_the_shipped_verifier_rechecks_rules_and_names_a_broken_one(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    attest(_claims_dir(data, paid=[1, 2], claimed=[2, 2]), SCHEMA, rules=[BINDING, UNEXERCISED])
    path = _duckdb_only_path(tmp_path / "path")

    done = _shipped_verifier(data, path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "warn  rule.insurance.filed_within_policy@1[claims]: not exercised" in done.stdout
    assert done.stdout.rstrip().endswith("; 2 rule(s), 1 not exercised")

    _claims_dir(data, paid=[1, 5], claimed=[2, 2])
    done = _shipped_verifier(data, path)
    assert done.returncode == 1
    assert f"FAIL  {PAID_LE_CLAIMED}: expected 0, observed 1" in done.stdout


def test_dataset_card_lists_rules_by_title(tmp_path):
    from misata.publish import prepare_hub_release
    from misata.yaml_schema import load_yaml_schema

    spec_path = tmp_path / "misata.yaml"
    spec_path.write_text(yaml.safe_dump(SPEC, sort_keys=False), encoding="utf-8")
    _claims_dir(tmp_path, paid=[1, 2], claimed=[2, 2])
    attest(tmp_path, load_yaml_schema(spec_path), spec_path=spec_path,
           rules=[BINDING, UNEXERCISED])
    card = prepare_hub_release(tmp_path, "acme/claims").card
    assert card.index("## Verified invariants") < card.index("## Domain rules")
    assert ("| A claim is never paid above the amount claimed | "
            "`insurance.paid_le_claimed@1` | `claims` | passed |") in card
    assert "`insurance.filed_within_policy@1` | `claims` | not exercised |" in card


# --------------------------------------------------------------------------- #
# Row-format files read with the schema's column types
# --------------------------------------------------------------------------- #

PAID_SCHEMA = {"name": "c", "seed": 1, "tables": {"claims": {"rows": 2, "columns": {
    "claim_id": {"type": "int"}, "amount_paid": {"type": "float"},
    "amount_claimed": {"type": "float"}}}},
    "rules": [{"rule": "insurance.paid_le_claimed", "roles": {
        "claims": "claims", "paid": "amount_paid", "claimed": "amount_claimed"}}]}


def _unpaid_claims(directory: Path, suffix: str) -> Path:
    directory.mkdir()
    frame = pd.DataFrame({"claim_id": [1, 2], "amount_paid": [None, None],
                          "amount_claimed": [1.0, 2.0]})
    if suffix == ".csv":
        frame.to_csv(directory / "claims.csv", index=False)
    else:
        frame.astype({"amount_paid": "float64"}).to_parquet(directory / "claims.parquet",
                                                            index=False)
    return directory


def _paid_schema(tmp_path: Path) -> Path:
    path = tmp_path / "misata.yaml"
    path.write_text(yaml.safe_dump(PAID_SCHEMA), encoding="utf-8")
    return path


def _verdict(result) -> tuple:
    predicate = result.statement["predicate"]
    return (predicate["result"],
            [(i["id"], i["observed"]) for i in predicate["invariants"]],
            [(r["id"], r["status"], r["reason"]) for r in predicate["rules"]])


def test_csv_and_parquet_attest_to_the_same_verdict(tmp_path):
    schema = misata.yaml_schema.load_yaml_schema(_paid_schema(tmp_path))
    csv = attest(_unpaid_claims(tmp_path / "csv", ".csv"), schema)
    parquet = attest(_unpaid_claims(tmp_path / "pq", ".parquet"), schema)
    assert csv.passed and _verdict(csv) == _verdict(parquet)
    (subject,) = csv.statement["subject"]
    assert subject["annotations"]["columnTypes"] == {"amount_paid": "DOUBLE"}
    assert "columnTypes" not in parquet.statement["subject"][0]["annotations"]
    done = subprocess.run([sys.executable, "-I", str(tmp_path / "csv" / "verify.py")],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout


def test_a_csv_read_as_declared_records_no_column_types(tmp_path):
    (tmp_path / "claims.csv").write_text("claim_id,paid,claimed\n1,1.5,2\n2,2,2\n",
                                         encoding="utf-8")
    result = attest(tmp_path, SCHEMA, rules=[BINDING], write=False)
    assert result.statement["subject"][0]["annotations"] == {"tables": ["claims"]}


def test_v1_reader_verifies_a_certificate_carrying_column_types(tmp_path):
    (tmp_path / "claims.csv").write_text("claim_id,paid,claimed\n1,,2\n2,,2\n",
                                         encoding="utf-8")
    result = attest(tmp_path, SCHEMA, rules=[BINDING])
    assert result.statement["subject"][0]["annotations"]["columnTypes"] == {"paid": "DOUBLE"}
    v1 = Path(__file__).parent / "fixtures" / "attestation_verify_v1.py"
    done = subprocess.run([sys.executable, "-I", str(v1), str(tmp_path)], capture_output=True,
                          text=True, check=False)
    assert done.returncode == 0, done.stdout


def test_an_unsupported_column_type_is_a_failed_read(tmp_path):
    (tmp_path / "claims.csv").write_text("claim_id,paid,claimed\n1,,2\n", encoding="utf-8")
    attest(tmp_path, SCHEMA, rules=[BINDING])
    statement = json.loads((tmp_path / STATEMENT_FILE).read_text(encoding="utf-8"))
    statement["subject"][0]["annotations"]["columnTypes"] = {"paid": "DOUBLE) FROM x; --"}
    _write(tmp_path, statement)
    passed, lines = verify(tmp_path)
    assert not passed and any("unsupported column type" in line for line in lines)


def _verify_script(directory: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(directory / "verify.py")],
                          capture_output=True, text=True, check=False)


def test_an_unparsable_value_leaves_a_column_read_as_detected(tmp_path):
    schema = misata.compat.from_dict_schema({"claims": {
        "__rows__": 3, "claim_id": {"type": "integer", "unique": True},
        "amount": {"type": "float"}}}, seed=3)
    (tmp_path / "claims.csv").write_text("claim_id,amount\n1,1.5\n2,N/A\n3,2\n",
                                         encoding="utf-8")
    result = attest(tmp_path, schema)
    assert result.passed
    assert result.statement["subject"][0]["annotations"] == {"tables": ["claims"]}
    done = _verify_script(tmp_path)
    assert done.returncode == 0, done.stdout


def test_a_bound_value_that_does_not_convert_fails_the_certificate(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "claims.csv").write_text(
        "claim_id,amount_paid,amount_claimed\n1,1,2\n2,abc,2\n", encoding="utf-8")
    result = attest(data, misata.yaml_schema.load_yaml_schema(_paid_schema(tmp_path)))
    (entry,) = result.rules
    assert entry["status"] == "failed"
    assert entry["reason"] == "1 value of claims.amount_paid is not finite DOUBLE"
    done = _verify_script(data)
    assert done.returncode == 1 and PAID_LE_CLAIMED in done.stdout


def test_an_unreadable_file_is_an_attestation_error_naming_it(tmp_path):
    (tmp_path / "claims.parquet").write_bytes(b"PAR1 not parquet")
    with pytest.raises(AttestationError, match="claims.parquet"):
        attest(tmp_path, SCHEMA)


def test_column_types_are_applied_after_the_read_not_pushed_into_it(tmp_path):
    from misata.attestation_verify import connect

    (tmp_path / "c.csv").write_text("a,b\n1.5,x\nN/A,y\n,z\n", encoding="utf-8")
    con = connect(tmp_path, [{"name": "c.csv",
                              "annotations": {"tables": ["c"], "columnTypes": {"a": "DOUBLE"}}}])
    assert con.execute("SELECT a, b FROM c ORDER BY b").fetchall() == [
        (1.5, "x"), (None, "y"), (None, "z")]


def test_cli_attest_names_an_unreadable_file_as_a_usage_error(tmp_path):
    from click.testing import CliRunner

    from misata.cli import main

    data = tmp_path / "data"
    data.mkdir()
    (data / "claims.parquet").write_bytes(b"PAR1 not parquet")
    env = json.loads(CliRunner().invoke(main, ["attest", str(data), "-s",
                                               str(_paid_schema(tmp_path)), "--json"]).output)
    assert (env["exit_code"], env["code"]) == (2, "usage") and "claims.parquet" in env["message"]


TEXT_CHOICES = {
    "name": "flags", "seed": 5,
    "tables": {"readings": {"rows": 300, "columns": {
        "reading_id": {"type": "int", "unique": True, "min": 1, "max": 300},
        "unit_id": {"type": "int", "min": 1, "max": 6},
        "cycle": {"type": "int", "min": 1, "max": 50},
        "failed": {"type": "categorical", "choices": ["yes", "no"],
                   "probabilities": [0.1, 0.9]},
        "shift": {"type": "categorical", "choices": ["t", "f"]}}}},
    "window_labels": [{"table": "readings", "time_column": "cycle", "entity_key": "unit_id",
                       "label_column": "fails_within_5", "window": 5,
                       "event": {"table": "readings", "time_column": "cycle",
                                 "entity_key": "unit_id", "where": {"failed": "yes"}}}],
}


@pytest.mark.parametrize("fmt", ["csv", "parquet"])
def test_text_choices_a_reader_would_read_as_booleans_attest_as_declared(tmp_path, fmt):
    config = misata.compat.from_dict_schema(TEXT_CHOICES)
    frame = misata.generate_from_schema(config)["readings"]
    getattr(frame, f"to_{fmt}")(tmp_path / f"readings.{fmt}", index=False)
    result = attest(tmp_path, config)
    assert result.passed, result.summary()
    annotations = result.statement["subject"][0]["annotations"]
    if fmt == "csv":
        assert annotations["columnTypes"] == {"failed": "VARCHAR", "shift": "VARCHAR"}
    else:
        assert "columnTypes" not in annotations
    ok, lines = verify(tmp_path)
    assert ok, lines
    assert _verify_script(tmp_path).returncode == 0


def test_v1_reader_verifies_a_certificate_carrying_text_column_types(tmp_path):
    config = misata.compat.from_dict_schema({"codes": {
        "__rows__": 30, "code_id": {"type": "int", "unique": True, "min": 1, "max": 30},
        "branch": {"type": "categorical", "choices": ["10", "20", "30"]}}}, seed=2)
    misata.generate_from_schema(config)["codes"].to_csv(tmp_path / "codes.csv", index=False)
    result = attest(tmp_path, config)
    assert result.passed, result.summary()
    assert result.statement["subject"][0]["annotations"]["columnTypes"] == {"branch": "VARCHAR"}
    con = connect(tmp_path, result.statement["subject"])
    assert sorted(r[0] for r in con.execute("SELECT DISTINCT branch FROM codes").fetchall()) == \
        ["10", "20", "30"]
    v1 = Path(__file__).parent / "fixtures" / "attestation_verify_v1.py"
    done = subprocess.run([sys.executable, "-I", str(v1), str(tmp_path)], capture_output=True,
                          text=True, check=False)
    assert done.returncode == 0, done.stdout
