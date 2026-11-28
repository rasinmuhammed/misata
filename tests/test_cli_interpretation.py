"""`misata generate --story` shows how the sentence was interpreted."""

from __future__ import annotations

import json
from importlib import resources

import pytest
from click.testing import CliRunner

jsonschema = pytest.importorskip("jsonschema")

from misata.cli import main
from misata.cli_output import EXIT_OK, EXIT_REFUSED

SCHEMA = json.loads(resources.files("misata._schemas")
                    .joinpath("cli-envelope.schema.json").read_text(encoding="utf-8"))

HONORED = "A SaaS company with 200 users and 20% churn in Q3"
REFUND = "SaaS startup with 500 users and 7% refund rate"


def _run(tmp_path, story, *flags):
    out = tmp_path / "out"
    result = CliRunner().invoke(
        main, ["generate", "--story", story, "--output-dir", str(out), "--seed", "7", *flags])
    return result, out


def _envelope(result) -> dict:
    payload = json.loads(result.stdout)
    jsonschema.validate(payload, SCHEMA)
    return payload


def test_text_output_shows_what_was_declared_before_the_write_summary(tmp_path):
    result, out = _run(tmp_path, HONORED, "--rows", "200")
    assert result.exit_code == EXIT_OK, result.output
    assert "Declared from the sentence" in result.output
    assert result.output.index("Declared from the sentence") < result.output.index("Data saved to")
    assert (out / "users.csv").exists()


def test_text_output_lists_what_was_not_honoured_without_failing(tmp_path):
    result, out = _run(tmp_path, REFUND)
    assert result.exit_code == EXIT_OK, result.output
    assert "Not honoured" in result.output
    assert "7% refund rate" in result.output
    assert (out / "users.csv").exists()


def test_json_envelope_carries_the_measured_interpretation(tmp_path):
    result, _ = _run(tmp_path, HONORED, "--rows", "200", "--json")
    payload = _envelope(result)
    assert payload["exit_code"] == EXIT_OK
    interpretation = payload["data"]["interpretation"]
    assert interpretation["sentence"] == HONORED
    statuses = {c["text"]: c["status"] for c in interpretation["claims"]}
    assert statuses["20% churn in Q3"] in {"honored", "interpreted"}
    assert any(c["actual"] is not None for c in interpretation["claims"])


def test_json_without_strict_keeps_the_exit_code_for_unhonoured_claims(tmp_path):
    result, _ = _run(tmp_path, REFUND, "--json")
    payload = _envelope(result)
    assert payload["exit_code"] == EXIT_OK
    assert payload["conflicts"] == []
    claims = payload["data"]["interpretation"]["claims"]
    assert any(c["status"] == "not_honored" for c in claims)


def test_strict_refuses_a_parse_that_leaves_a_claim_unhonoured(tmp_path):
    result, out = _run(tmp_path, REFUND, "--strict", "--json")
    payload = _envelope(result)
    assert payload["exit_code"] == EXIT_REFUSED
    assert payload["code"] == "infeasible"
    (conflict,) = payload["conflicts"]
    assert conflict["kind"] == "interpretation"
    assert "7% refund rate" in conflict["declarations"]
    assert "^" in conflict["where"]
    assert conflict["arithmetic"]
    assert conflict["remedy"]
    assert not out.exists()


def test_strict_text_names_the_claim_and_writes_nothing(tmp_path):
    result, out = _run(tmp_path, REFUND, "--strict")
    assert result.exit_code == EXIT_REFUSED
    assert "7% refund rate" in result.output
    assert not out.exists()


def test_strict_passes_a_sentence_that_holds(tmp_path):
    result, out = _run(tmp_path, HONORED, "--rows", "200", "--strict", "--json")
    payload = _envelope(result)
    assert payload["exit_code"] == EXIT_OK
    assert payload["conflicts"] == []
    assert (out / "users.csv").exists()


def test_strict_refuses_before_writing_when_measurement_contradicts_a_claim(tmp_path, monkeypatch):
    from misata import interpretation as module

    def contradict(report, tables, schema=None):
        claims = [module._refuted(c, 0, "the rows carry 0") if c.kind == "count" else c
                  for c in report.claims]
        return report.with_claims(claims)

    monkeypatch.setattr(module, "measure", contradict)
    result, out = _run(tmp_path, HONORED, "--rows", "200", "--strict", "--json")
    payload = _envelope(result)
    assert payload["exit_code"] == EXIT_REFUSED
    assert payload["conflicts"][0]["kind"] == "interpretation"
    assert not out.exists()


def test_strict_is_a_usage_error_for_config_and_llm_sources(tmp_path, monkeypatch):
    from misata.cli_output import EXIT_USAGE

    def no_llm(*_args, **_kwargs):
        raise AssertionError("the LLM must not be reached")

    monkeypatch.setattr("misata.llm_parser.LLMSchemaGenerator.generate_from_story", no_llm,
                        raising=False)
    schema = tmp_path / "schema.yaml"
    schema.write_text("name: s\nseed: 1\ntables:\n  a:\n    rows: 5\n    columns:\n"
                      "      n: {type: int, min: 1, max: 9}\n", encoding="utf-8")
    runner = CliRunner()
    for args in (["--config", str(schema)], ["--story", HONORED, "--use-llm"],
                 ["--db-url", "sqlite:///x.db"]):
        result = runner.invoke(main, ["generate", "--strict", "--json", *args,
                                      "--output-dir", str(tmp_path / "o")])
        payload = _envelope(result)
        assert payload["exit_code"] == EXIT_USAGE, args
        assert "--strict checks a --story sentence" in payload["message"]
    assert not (tmp_path / "o").exists()


def _seed(tmp_path, story, *flags):
    db = tmp_path / "seed.db"
    result = CliRunner().invoke(main, ["generate", "--story", story, "--db-url", f"sqlite:///{db}",
                                       "--db-create", "--seed", "7", "--rows", "200", *flags])
    return result, db


def _tables(db) -> list[str]:
    import sqlite3

    if not db.exists():
        return []
    with sqlite3.connect(db) as conn:
        return [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]


def test_strict_seeding_measures_the_rows_before_inserting_them(tmp_path):
    result, db = _seed(tmp_path, HONORED, "--strict", "--json")
    payload = _envelope(result)
    assert payload["exit_code"] == EXIT_OK, result.output
    assert payload["data"]["interpretation"]["measured"] is True
    assert "users" in _tables(db)


def test_strict_seeding_refuses_before_writing_when_measurement_contradicts_a_claim(tmp_path, monkeypatch):
    from misata import interpretation as module

    def contradict(report, tables, schema=None):
        claims = [module._refuted(c, 0, "the rows carry 0") if c.kind == "count" else c
                  for c in report.claims]
        return report.with_claims(claims)

    monkeypatch.setattr(module, "measure", contradict)
    result, db = _seed(tmp_path, HONORED, "--strict", "--json")
    payload = _envelope(result)
    assert payload["exit_code"] == EXIT_REFUSED
    assert payload["conflicts"][0]["kind"] == "interpretation"
    assert _tables(db) == []


def test_strict_refusal_counts_phrases_of_the_sentence(tmp_path):
    result, _ = _run(tmp_path, REFUND, "--strict", "--json")
    message = _envelope(result)["message"]
    assert message.startswith("1 phrase in the sentence was not honoured")
    assert "declaration" not in message.splitlines()[0]
    result, _ = _run(tmp_path, REFUND + " and 9% refund rate", "--strict", "--json")
    assert _envelope(result)["message"].startswith("2 phrases in the sentence were not honoured")


def test_the_parse_warning_suggests_a_schema_not_a_provider():
    import warnings

    from misata.exceptions import MisataInterpretationWarning
    from misata.story_parser import StoryParser

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        StoryParser().parse(REFUND)
    [message] = [str(w.message) for w in caught if w.category is MisataInterpretationWarning]
    assert "misata.yaml schema" in message and "LLM" not in message
