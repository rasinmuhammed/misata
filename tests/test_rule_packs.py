"""Every shipped rule pack: fixtures hold and break by their pinned counts."""

import json
from pathlib import Path

import pytest
import yaml

from misata.rules import builtin_packs, loader
from misata.rules.evaluate import run_fixture, validate_pack

NEGATIVE_COUNTS = {
    "physical.non_negative@1": 2, "physical.kelvin_positive@1": 1,
    "physical.running_draws_power@1": 2, "physical.no_negative_zero@1": 1,
    "accounting.journal_balanced@1": 1, "accounting.trial_balance_zero@1": 1,
    "accounting.opening_equals_prior_closing@1": 2, "accounting.statement_totals_match@1": 2,
    "accounting.first_statement_opening@1": 1,
}
ALL_RULES = [r for p in builtin_packs().values() for r in p.rules]


@pytest.mark.parametrize("rule", ALL_RULES, ids=lambda r: r.key)
def test_positive_fixture_holds(rule):
    out = run_fixture(rule, "positive")
    assert out.status == "passed" and out.exercised > 0


@pytest.mark.parametrize("rule", ALL_RULES, ids=lambda r: r.key)
def test_negative_fixture_fails_by_its_count(rule):
    out = run_fixture(rule, "negative")
    assert out.status == "failed"
    assert out.violations == rule.fixtures["negative"].violations
    assert out.examples, "a failing rule shows the rows that break it"


def test_negative_counts_are_pinned():
    assert {r.key: r.fixtures["negative"].violations for r in ALL_RULES} == NEGATIVE_COUNTS


def test_every_shipped_pack_validates():
    assert {name: validate_pack(p) for name, p in builtin_packs().items()} == \
        {name: [] for name in builtin_packs()}


@pytest.mark.parametrize("rule", ALL_RULES, ids=lambda r: r.key)
def test_every_rule_is_described_for_people_and_suggestions(rule):
    assert rule.title and rule.statement.strip().endswith(".")
    for name, spec in rule.roles.items():
        if spec.kind != "join":
            assert spec.hints, f"role {name} has no hints"


def test_rules_without_enforcement_are_the_documented_ones():
    unenforced = {r.id for r in ALL_RULES if not r.enforce}
    assert unenforced == {"physical.running_draws_power", "physical.no_negative_zero"}


@pytest.mark.parametrize("path", sorted(loader.PACKS_DIR.glob("*.yaml")), ids=lambda p: p.stem)
def test_shipped_pack_files_validate_against_the_json_schema(path):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((Path(loader.__file__).parents[1] / "_schemas" /
                         "rule-pack.schema.json").read_text())
    data = yaml.safe_load(path.read_text())
    assert list(jsonschema.Draft202012Validator(schema).iter_errors(data)) == []
