"""Checking bound rules over data folders Misata did not write.

``misata.check`` and ``misata check`` read CSV, JSON Lines, Parquet or a
DuckDB file, run each bound rule with DuckDB and report its violations, the
rows it applies to and a few violating rows, here for the shipped insurance
rules.
"""

import hashlib
import json
import subprocess
import sys
from importlib import resources

import duckdb
import pandas as pd
import pytest
import yaml
from click.testing import CliRunner

import misata
from misata.attestation import available_tables
from misata.cli import main
from misata.rules.check import CheckReport, check, load_bindings
from misata.rules.model import RuleError
from misata.schema import JoinBinding, RuleBinding

jsonschema = pytest.importorskip("jsonschema")

ENVELOPE = json.loads(resources.files("misata._schemas")
                      .joinpath("cli-envelope.schema.json").read_text(encoding="utf-8"))

ROLES = {"claims": "claims", "paid": "amount_paid", "claimed": "amount_claimed"}
BINDING_DICT = {"rule": "insurance.paid_le_claimed", "roles": ROLES}
TITLE = "A claim is never paid above the amount claimed"
FILED = {"rule": "insurance.filed_within_policy", "roles": {
    "claims": "claims", "filed": "filed_at", "policies": "policies",
    "start": "start_date", "end": "end_date", "policy": {"keys": [["policy_id", "id"]]}}}


def _claims(directory, paid=(10, 300, 5), claimed=(20, 200, 5)):
    directory.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame({"amount_paid": list(paid), "amount_claimed": list(claimed)})
    frame.to_csv(directory / "claims.csv", index=False)
    return directory


def _bindings_file(path, *entries):
    path.write_text(yaml.safe_dump({"rules": list(entries) or [BINDING_DICT]}), encoding="utf-8")
    return path


def _listing(directory):
    return sorted(p.relative_to(directory).as_posix() for p in directory.rglob("*"))


# --------------------------------------------------------------------------- #
# misata.check
# --------------------------------------------------------------------------- #

def test_check_runs_rules_over_csv_misata_did_not_make(tmp_path):
    pd.DataFrame({"amount_paid": [10, 300, 5], "amount_claimed": [20, 200, 5]}).to_csv(
        tmp_path / "claims.csv", index=False)
    report = misata.check(tmp_path, [BINDING_DICT])
    (o,) = report.outcomes
    assert (o.status, o.violations, o.exercised) == ("failed", 1, 3)
    assert o.examples == [{"amount_paid": 300, "amount_claimed": 200}]
    assert not report.passed
    assert report.failed == [o] and report.not_exercised == []


def test_a_rule_that_holds_passes(tmp_path):
    report = check(_claims(tmp_path, paid=(1, 2), claimed=(2, 2)), [BINDING_DICT])
    (o,) = report.outcomes
    assert (o.status, o.violations, o.exercised, o.examples) == ("passed", 0, 2, [])
    assert report.passed and isinstance(report, CheckReport)


def _unexercised_and_exercised(directory):
    """``claims`` with no paid amount, so the rule applies to no row, and ``settled``, where it holds."""
    directory.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"amount_paid": [None, None], "amount_claimed": [1.0, 2.0]}).to_csv(
        directory / "claims.csv", index=False)
    pd.DataFrame({"amount_paid": [1.0], "amount_claimed": [2.0]}).to_csv(
        directory / "settled.csv", index=False)
    return directory


def test_a_bound_column_the_data_lacks_is_refused_by_name(tmp_path):
    pd.DataFrame({"amount_claimed": [1], "status": ["open"]}).to_csv(
        tmp_path / "claims.csv", index=False)
    with pytest.raises(RuleError) as caught:
        check(tmp_path, [BINDING_DICT])
    message = str(caught.value)
    assert "insurance.paid_le_claimed" in message and "binding 1" in message
    assert "column claims.amount_paid not found" in message
    assert "claims has columns amount_claimed, status" in message


def test_a_bound_table_the_data_lacks_is_refused_by_name(tmp_path):
    pd.DataFrame({"amount_paid": [1], "amount_claimed": [2]}).to_csv(
        tmp_path / "payments.csv", index=False)
    with pytest.raises(RuleError) as caught:
        check(tmp_path, [BINDING_DICT], require_exercised=True)
    message = str(caught.value)
    assert "insurance.paid_le_claimed" in message and "table claims not found" in message
    assert "the data holds tables payments" in message
    with pytest.raises(RuleError, match="the data holds no table"):
        empty = tmp_path / "empty"
        empty.mkdir()
        check(empty, [BINDING_DICT])


def test_a_rule_applying_to_no_row_warns_unless_required(tmp_path):
    settled = {"rule": "insurance.paid_le_claimed", "roles": {**ROLES, "claims": "settled"}}
    _unexercised_and_exercised(tmp_path)
    report = check(tmp_path, [BINDING_DICT, settled])
    (o,) = report.not_exercised
    assert o.reason == "applies to no rows" and report.passed
    assert not check(tmp_path, [BINDING_DICT, settled], require_exercised=True).passed


def test_a_check_where_no_rule_applies_to_any_row_does_not_pass(tmp_path):
    _unexercised_and_exercised(tmp_path)
    report = check(tmp_path, [BINDING_DICT])
    assert [o.status for o in report.outcomes] == ["not_exercised"]
    assert not report.passed and not report.to_dict()["passed"]
    assert report.summary().splitlines()[-1].startswith("FAIL  no rule applies to any row")


def test_examples_are_deterministic_and_bounded(tmp_path):
    _claims(tmp_path, paid=(9, 7, 8, 1), claimed=(1, 1, 1, 5))
    (o,) = check(tmp_path, [BINDING_DICT], examples=2).outcomes
    assert o.violations == 3
    assert o.examples == [{"amount_paid": 7, "amount_claimed": 1},
                          {"amount_paid": 8, "amount_claimed": 1}]
    (none,) = check(tmp_path, [BINDING_DICT], examples=0).outcomes
    assert none.examples == [] and none.violations == 3


def test_a_join_rule_runs_on_its_explicit_keys(tmp_path):
    pd.DataFrame({"id": [1, 2], "start_date": ["2024-01-01", "2024-06-01"],
                  "end_date": ["2024-12-31", "2024-12-31"]}).to_csv(
        tmp_path / "policies.csv", index=False)
    pd.DataFrame({"claim_id": [1, 2, 3], "policy_id": [1, 2, 2],
                  "filed_at": ["2024-03-01", "2024-02-01", "2024-07-01"]}).to_csv(
        tmp_path / "claims.csv", index=False)
    (o,) = check(tmp_path, [FILED]).outcomes
    assert (o.status, o.violations, o.exercised) == ("failed", 1, 3)
    assert o.examples[0]["claim_id"] == 2


def test_check_writes_nothing_into_the_folder(tmp_path):
    _claims(tmp_path)
    before = _listing(tmp_path)
    report = check(tmp_path, [BINDING_DICT])
    assert _listing(tmp_path) == before and report.attestation is None


def test_check_attest_writes_a_verifiable_certificate(tmp_path):
    data = _claims(tmp_path / "data", paid=(1, 2), claimed=(2, 2))
    bindings = _bindings_file(tmp_path / "rules.yaml")
    report = check(data, bindings, attest=True)
    assert report.passed and report.attestation.passed
    predicate = report.attestation.statement["predicate"]
    assert predicate["seed"] is None
    assert predicate["spec"] == {"name": "rules.yaml", "digest": {
        "sha256": hashlib.sha256(bindings.read_bytes()).hexdigest()}}
    assert [rule["status"] for rule in predicate["rules"]] == ["passed"]
    done = subprocess.run([sys.executable, str(data / "verify.py")], capture_output=True,
                          text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr


def test_attest_in_memory_bindings_digests_their_canonical_json(tmp_path):
    report = check(_claims(tmp_path), [BINDING_DICT], attest=True)
    canonical = json.dumps({"rules": [BINDING_DICT]}, sort_keys=True, separators=(",", ":"))
    assert report.attestation.statement["predicate"]["spec"] == {
        "name": "rules.json",
        "digest": {"sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}}
    assert not report.passed and not report.attestation.passed


def test_attest_requiring_exercised_fails_an_unexercised_rule(tmp_path):
    _unexercised_and_exercised(tmp_path)
    report = check(tmp_path, [BINDING_DICT], attest=True, require_exercised=True)
    assert not report.passed and not report.attestation.passed
    assert report.attestation.statement["predicate"]["requireExercised"] is True


def test_parquet_and_duckdb_layouts_are_found(tmp_path):
    frame = pd.DataFrame({"amount_paid": [10, 300, 5], "amount_claimed": [20, 200, 5]})
    parquet = tmp_path / "pq"
    (parquet / "tables").mkdir(parents=True)
    frame.to_parquet(parquet / "tables" / "claims.parquet", index=False)
    database = tmp_path / "db"
    database.mkdir()
    with duckdb.connect(str(database / "data.duckdb")) as con:
        con.register("frame", frame)
        con.execute("CREATE TABLE claims AS SELECT * FROM frame")
    parts = tmp_path / "parts" / "claims"
    parts.mkdir(parents=True)
    frame.iloc[:2].to_parquet(parts / "part-0.parquet", index=False)
    frame.iloc[2:].to_parquet(parts / "part-1.parquet", index=False)
    for folder in (parquet, database, parts.parent):
        (o,) = check(folder, [BINDING_DICT]).outcomes
        assert (o.status, o.violations, o.exercised) == ("failed", 1, 3), folder
        assert o.examples == [{"amount_paid": 300, "amount_claimed": 200}]


def test_available_tables_lists_every_layout(tmp_path):
    (tmp_path / "tables" / "events").mkdir(parents=True)
    pd.DataFrame({"a": [1]}).to_csv(tmp_path / "orders.csv", index=False)
    pd.DataFrame({"a": [1]}).to_json(tmp_path / "logs.jsonl", orient="records", lines=True)
    pd.DataFrame({"a": [1]}).to_parquet(tmp_path / "tables" / "items.parquet")
    pd.DataFrame({"a": [1]}).to_parquet(tmp_path / "tables" / "events" / "p.parquet")
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "attestation.intoto.json").write_text("{}")
    with duckdb.connect(str(tmp_path / "data.duckdb")) as con:
        con.execute("CREATE TABLE accounts (a INTEGER)")
    assert available_tables(tmp_path) == ["accounts", "events", "items", "logs", "orders"]


def test_table_names_match_without_regard_to_case(tmp_path):
    _claims(tmp_path)
    binding = {"rule": "insurance.paid_le_claimed", "roles": {**ROLES, "claims": "Claims"}}
    (o,) = check(tmp_path, [binding]).outcomes
    assert (o.status, o.violations) == ("failed", 1)


def test_check_needs_a_folder_and_a_rule(tmp_path):
    with pytest.raises(NotADirectoryError):
        check(tmp_path / "absent", [BINDING_DICT])
    with pytest.raises(RuleError, match="bind no rule"):
        check(tmp_path, [])


# --------------------------------------------------------------------------- #
# Bindings
# --------------------------------------------------------------------------- #

def test_bindings_in_memory_may_be_a_document_with_rules(tmp_path):
    (binding,) = load_bindings({"rules": [BINDING_DICT]})
    assert binding.rule == "insurance.paid_le_claimed"
    report = misata.check(_claims(tmp_path), {"rules": [BINDING_DICT]})
    assert report.outcomes[0].violations == 1
    with pytest.raises(RuleError, match="'rules'"):
        load_bindings({"bindings": [BINDING_DICT]})


def test_load_bindings_reads_a_bindings_file(tmp_path):
    (binding,) = load_bindings(_bindings_file(tmp_path / "rules.yaml", FILED))
    assert binding.roles["policy"] == JoinBinding(keys=[("policy_id", "id")])
    assert load_bindings([RuleBinding(**BINDING_DICT)]) == [RuleBinding(**BINDING_DICT)]


def test_a_join_role_without_keys_is_refused_by_name(tmp_path):
    roles = {k: v for k, v in FILED["roles"].items() if k != "policy"}
    entry = {"rule": FILED["rule"], "roles": roles}
    with pytest.raises(RuleError, match="join role 'policy'"):
        load_bindings([entry])
    with pytest.raises(RuleError, match="join role 'policy'"):
        load_bindings(_bindings_file(tmp_path / "rules.yaml", entry))


def test_load_bindings_reads_a_schema_with_joins_completed(tmp_path):
    spec = {"name": "pc", "tables": {
        "policies": {"rows": 2, "columns": {"id": {"type": "int", "unique": True},
                                            "start_date": {"type": "date"},
                                            "end_date": {"type": "date"}}},
        "claims": {"rows": 3, "columns": {"policy_id": {"type": "int"},
                                          "filed_at": {"type": "date"}}}},
        "relationships": ["policies.id -> claims.policy_id"],
        "rules": [{"rule": FILED["rule"], "roles": {
            k: v for k, v in FILED["roles"].items() if k != "policy"}}]}
    path = tmp_path / "misata.yaml"
    path.write_text(yaml.safe_dump(spec), encoding="utf-8")
    (binding,) = load_bindings(path)
    assert binding.roles["policy"] == JoinBinding(keys=[("policy_id", "id")])


@pytest.mark.parametrize("text,match", [
    ("- just a list\n", "mapping with 'rules'"),
    ("rules: nope\n", "mapping with 'rules'"),
    ("rules: [{rule: insurance.paid_le_claimed, roles: {claims: c}, bogus: 1}]\n", "bogus"),
    ("rules: [{rule: nobody.nothing, roles: {}}]\n", "unknown rule"),
    ("rules: [{rule: insurance.paid_le_claimed, roles: {claims: c}}]\n", "does not bind"),
    ("rules: [\n", "cannot read"),
])
def test_unreadable_bindings_are_rule_errors(tmp_path, text, match):
    path = tmp_path / "rules.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(RuleError, match=match):
        load_bindings(path)


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #

def test_summary_lists_each_rule_and_its_examples(tmp_path):
    _claims(tmp_path)
    lines = check(tmp_path, [BINDING_DICT]).summary().splitlines()
    assert lines[0] == (f"FAIL  {TITLE}  [insurance.paid_le_claimed@1 on claims]  "
                        f"violations 1 of 3")
    assert lines[1] == "      amount_paid=300.0, amount_claimed=200.0"


def test_summary_warns_on_unexercised_and_fails_them_when_required(tmp_path):
    _unexercised_and_exercised(tmp_path)
    settled = {"rule": "insurance.paid_le_claimed", "roles": {**ROLES, "claims": "settled"}}
    warn = check(tmp_path, [BINDING_DICT, settled]).summary().splitlines()[0]
    assert warn == (f"WARN  {TITLE}  [insurance.paid_le_claimed@1 on claims]  "
                    f"not exercised: applies to no rows")
    strict = check(tmp_path, [BINDING_DICT, settled], require_exercised=True).summary()
    assert strict.startswith("FAIL  ")


def test_to_dict_is_plain_json(tmp_path):
    data = check(_claims(tmp_path), [BINDING_DICT]).to_dict()
    assert json.loads(json.dumps(data)) == data
    assert data["passed"] is False and data["require_exercised"] is False
    assert data["counts"] == {"passed": 0, "failed": 1, "not_exercised": 0}
    assert data["rules"][0]["examples"] == [{"amount_paid": 300, "amount_claimed": 200}]
    assert data["attestation"] is None


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #

def test_cli_check_envelope_and_exit_codes(tmp_path):
    good = _claims(tmp_path / "good", paid=(1, 2), claimed=(2, 2))
    bad = _claims(tmp_path / "bad")
    bindings = _bindings_file(tmp_path / "rules.yaml")
    runner = CliRunner()
    assert runner.invoke(main, ["check", str(good), "-r", str(bindings)]).exit_code == 0
    assert runner.invoke(main, ["check", str(bad), "-r", str(bindings)]).exit_code == 1
    assert runner.invoke(main, ["check", str(good), "-r", str(tmp_path / "missing.yaml")]).exit_code == 2
    env = json.loads(runner.invoke(main, ["check", str(bad), "-r", str(bindings), "--json"]).output)
    jsonschema.validate(env, ENVELOPE)
    assert env["exit_code"] == 1 and env["data"]["check"]["rules"][0]["violations"] == 1
    assert env["command"].endswith(" check") and "violations 1 of 3" in env["text"]


def test_cli_check_prints_rules_and_writes_nothing(tmp_path):
    bad = _claims(tmp_path / "bad")
    before = _listing(bad)
    result = CliRunner().invoke(main, ["check", str(bad), "--rules",
                                       str(_bindings_file(tmp_path / "rules.yaml"))])
    assert "FAIL  " + TITLE in result.output and "amount_paid=300.0" in result.output
    assert _listing(bad) == before


def test_cli_check_refuses_bindings_naming_absent_data(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    pd.DataFrame({"amount_claimed": [1]}).to_csv(data / "claims.csv", index=False)
    bindings = _bindings_file(tmp_path / "rules.yaml")
    env = json.loads(CliRunner().invoke(main, ["check", str(data), "-r", str(bindings),
                                               "--json"]).output)
    jsonschema.validate(env, ENVELOPE)
    assert (env["exit_code"], env["code"]) == (2, "usage")
    assert "column claims.amount_paid not found" in env["message"]
    assert not (data / "verify.py").exists()


def test_cli_check_usage_errors_are_enveloped(tmp_path):
    good = _claims(tmp_path / "good")
    unknown = tmp_path / "unknown.yaml"
    unknown.write_text("rules: [{rule: nobody.nothing, roles: {}}]\n", encoding="utf-8")
    runner = CliRunner()
    env = json.loads(runner.invoke(main, ["check", str(good), "-r", str(unknown),
                                          "--json"]).output)
    jsonschema.validate(env, ENVELOPE)
    assert (env["exit_code"], env["code"]) == (2, "usage") and "unknown rule" in env["message"]
    missing_dir = runner.invoke(main, ["check", str(tmp_path / "nope"), "-r", str(unknown)])
    assert missing_dir.exit_code == 2


def test_cli_check_require_exercised_and_attest(tmp_path):
    data = _unexercised_and_exercised(tmp_path / "data")
    settled = {"rule": "insurance.paid_le_claimed", "roles": {**ROLES, "claims": "settled"}}
    bindings = _bindings_file(tmp_path / "rules.yaml", BINDING_DICT, settled)
    runner = CliRunner()
    assert runner.invoke(main, ["check", str(data), "-r", str(bindings)]).exit_code == 0
    assert not (data / "verify.py").exists()
    strict = runner.invoke(main, ["check", str(data), "-r", str(bindings),
                                  "--require-exercised", "--attest", "--json"])
    env = json.loads(strict.output)
    jsonschema.validate(env, ENVELOPE)
    assert env["exit_code"] == 1
    assert env["data"]["check"]["attestation"]["result"] == "FAILED"
    assert env["data"]["statement"]["predicate"]["requireExercised"] is True
    assert (data / "verify.py").is_file()


def test_cli_attest_require_exercised_fails_an_unexercised_rule(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    pd.DataFrame({"claim_id": [1, 2], "amount_paid": [None, None],
                  "amount_claimed": [1.0, 2.0]}, dtype="float64").to_parquet(
        data / "claims.parquet", index=False)
    schema = tmp_path / "misata.yaml"
    schema.write_text(yaml.safe_dump({"name": "c", "tables": {"claims": {"rows": 2, "columns": {
        "claim_id": {"type": "int"}, "amount_paid": {"type": "float"},
        "amount_claimed": {"type": "float"}}}}, "rules": [BINDING_DICT]}), encoding="utf-8")
    runner = CliRunner()
    plain = runner.invoke(main, ["attest", str(data), "-s", str(schema)])
    assert plain.exit_code == 0, plain.output
    strict = runner.invoke(main, ["attest", str(data), "-s", str(schema),
                                  "--require-exercised", "--json"])
    env = json.loads(strict.output)
    assert env["exit_code"] == 1
    assert env["data"]["statement"]["predicate"]["requireExercised"] is True


# --------------------------------------------------------------------------- #
# Typed reads, table lookup and error messages
# --------------------------------------------------------------------------- #

def test_an_all_empty_bound_column_is_read_as_its_declared_type(tmp_path):
    pd.DataFrame({"id": [1, 2], "start_date": ["2024-01-01", "2024-06-01"],
                  "end_date": [None, None]}).to_csv(tmp_path / "policies.csv", index=False)
    pd.DataFrame({"claim_id": [1, 2, 3], "policy_id": [1, 2, 2],
                  "filed_at": ["2025-03-01", "2024-02-01", "2026-07-01"]}).to_csv(
        tmp_path / "claims.csv", index=False)
    (o,) = check(tmp_path, [FILED]).outcomes
    assert (o.status, o.violations, o.exercised) == ("failed", 1, 3)
    assert o.examples[0]["claim_id"] == 2


def test_a_parquet_part_table_named_tables_is_found(tmp_path):
    parts = tmp_path / "tables"
    parts.mkdir()
    frame = pd.DataFrame({"amount_paid": [10, 300, 5], "amount_claimed": [20, 200, 5]})
    frame.to_parquet(parts / "part-0.parquet", index=False)
    binding = {"rule": "insurance.paid_le_claimed", "roles": {**ROLES, "claims": "tables"}}
    (o,) = check(tmp_path, [binding]).outcomes
    assert (o.status, o.violations, o.exercised) == ("failed", 1, 3)


def test_cli_names_the_bindings_file_or_the_data_file(tmp_path):
    data = _claims(tmp_path / "data")
    unknown = tmp_path / "unknown.yaml"
    unknown.write_text("rules: [{rule: nobody.nothing, roles: {}}]\n", encoding="utf-8")
    runner = CliRunner()
    env = json.loads(runner.invoke(main, ["check", str(data), "-r", str(unknown),
                                          "--json"]).output)
    assert env["message"].startswith(f"{unknown}: unknown rule")
    (data / "claims.csv").unlink()
    (data / "claims.parquet").write_bytes(b"PAR1 not parquet")
    bindings = _bindings_file(tmp_path / "rules.yaml")
    env = json.loads(runner.invoke(main, ["check", str(data), "-r", str(bindings),
                                          "--json"]).output)
    jsonschema.validate(env, ENVELOPE)
    assert env["exit_code"] == 2 and "claims.parquet" in env["message"]
    assert not env["message"].startswith(str(bindings))


def test_a_value_that_does_not_convert_is_a_violation(tmp_path):
    pd.DataFrame({"amount_paid": ["10", "abc", "5"], "amount_claimed": [20, 200, 5]}).to_csv(
        tmp_path / "claims.csv", index=False)
    (o,) = check(tmp_path, [BINDING_DICT]).outcomes
    assert (o.status, o.violations, o.exercised) == ("failed", 1, 3)
    assert o.reason == "1 value of claims.amount_paid is not finite DOUBLE"
    assert o.examples == [{"amount_paid": "abc", "amount_claimed": 200}]


def test_an_unreadable_end_date_does_not_read_as_an_open_policy(tmp_path):
    pd.DataFrame({"id": [1], "start_date": ["2024-01-01"], "end_date": ["2024-13-40"]}).to_csv(
        tmp_path / "policies.csv", index=False)
    pd.DataFrame({"claim_id": [1], "policy_id": [1], "filed_at": ["2030-01-01"]}).to_csv(
        tmp_path / "claims.csv", index=False)
    (o,) = check(tmp_path, [FILED]).outcomes
    assert (o.status, o.violations) == ("failed", 1)
    assert o.reason == "1 value of policies.end_date is not TIMESTAMP"


def test_nan_money_counts_as_a_violation_not_an_error(tmp_path):
    (tmp_path / "journal.csv").write_text(
        "entry_id,debit,credit\n1,100,0\n1,0,100\n2,nan,0\n2,0,5\n")
    roles = {"lines": "journal", "entry": "entry_id", "debit": "debit", "credit": "credit"}
    entries = [{"rule": "accounting.journal_balanced", "roles": roles},
               {"rule": "accounting.trial_balance_zero", "roles": roles}]
    report = check(tmp_path, entries)
    assert [o.status for o in report.outcomes] == ["failed", "failed"]
    assert all("journal.debit" in o.reason and "not finite" in o.reason for o in report.outcomes)
    # The NaN counts once, and entry 2, whose sums it makes unknown, is not also unbalanced.
    assert [o.violations for o in report.outcomes] == [1, 1]


def test_nan_money_fails_the_certificate_rule_not_the_run(tmp_path):
    (tmp_path / "journal.csv").write_text("entry_id,debit,credit\n1,100,0\n1,0,100\n2,nan,0\n")
    roles = {"lines": "journal", "entry": "entry_id", "debit": "debit", "credit": "credit"}
    report = check(tmp_path, [{"rule": "accounting.journal_balanced", "roles": roles}],
                   attest=True)
    (entry,) = report.attestation.rules
    assert entry["status"] == "failed" and "not finite" in entry["reason"]


# --------------------------------------------------------------------------- #
# Certificate ids and one evaluation per rule
# --------------------------------------------------------------------------- #

def test_a_binding_repeated_gets_the_certificate_id_with_its_number(tmp_path):
    _claims(tmp_path)
    plain = check(tmp_path, [BINDING_DICT, BINDING_DICT])
    ids = ["rule.insurance.paid_le_claimed@1[claims]",
           "rule.insurance.paid_le_claimed@1[claims]#2"]
    assert [o.id for o in plain.outcomes] == ids
    assert [rule["id"] for rule in plain.to_dict()["rules"]] == ids
    attested = check(tmp_path, [BINDING_DICT, BINDING_DICT], attest=True)
    assert [entry["id"] for entry in attested.attestation.rules] == ids
    assert [o.id for o in attested.outcomes] == ids
    assert [o.to_dict()["invariant"] for o in attested.outcomes] == ids


def test_an_unexercised_outcome_names_no_invariant(tmp_path):
    _unexercised_and_exercised(tmp_path)
    settled = {"rule": "insurance.paid_le_claimed", "roles": {**ROLES, "claims": "settled"}}
    (first, second) = check(tmp_path, [BINDING_DICT, settled]).to_dict()["rules"]
    assert first["id"] == "rule.insurance.paid_le_claimed@1[claims]"
    assert first["invariant"] is None
    assert second["invariant"] == "rule.insurance.paid_le_claimed@1[settled]"


def test_attesting_reports_what_checking_reports_from_one_evaluation(tmp_path, monkeypatch):
    import misata.rules.evaluate as evaluate

    _unexercised_and_exercised(tmp_path)
    pd.DataFrame({"amount_paid": [10, 300], "amount_claimed": [20, 200]}).to_csv(
        tmp_path / "disputed.csv", index=False)
    settled = {"rule": "insurance.paid_le_claimed", "roles": {**ROLES, "claims": "settled"}}
    disputed = {"rule": "insurance.paid_le_claimed", "roles": {**ROLES, "claims": "disputed"}}
    bindings = [BINDING_DICT, settled, disputed]
    expected = [o.to_dict() for o in check(tmp_path, bindings).outcomes]

    def refuse(*args, **kwargs):
        raise AssertionError("a rule was evaluated outside the certificate")

    monkeypatch.setattr(evaluate, "evaluate_rule", refuse)
    monkeypatch.setattr(evaluate, "evaluate_rendered", refuse, raising=False)
    report = check(tmp_path, bindings, attest=True)
    assert [o.to_dict() for o in report.outcomes] == expected
    assert [o.status for o in report.outcomes] == ["not_exercised", "passed", "failed"]
    assert report.outcomes[2].examples == [{"amount_paid": 300, "amount_claimed": 200}]
