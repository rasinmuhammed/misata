"""Rule packs: the model, the loader and the published JSON Schema."""

from pathlib import Path

import pytest
import yaml

from misata import _schemas
from misata.rules import RuleError, builtin_packs, get_rule, load_pack

PACK = """
pack: demo
description: Rules for tests.
rules:
  - id: demo.paid_le_claimed
    version: 1
    title: A claim is never paid above the amount claimed
    statement: For every claim, the amount paid is at most the amount claimed.
    roles:
      claims: {kind: table}
      paid: {kind: column, table: claims, type: numeric}
      claimed: {kind: column, table: claims, type: numeric}
    violations: SELECT COUNT(*) FROM {claims} WHERE {paid} > {claimed}
    enforce:
      - constraint: {type: inequality, table: "{claims}", column_a: "{paid}", operator: "<=", column_b: "{claimed}", action: cap}
    fixtures:
      positive: {roles: {claims: c, paid: p, claimed: q}, tables: {c: [{p: 1, q: 2}]}, violations: 0}
      negative: {roles: {claims: c, paid: p, claimed: q}, tables: {c: [{p: 3, q: 2}, {p: 1, q: 2}]}, violations: 1}
"""

NEGATIVE_LINE = (
    "      negative: {roles: {claims: c, paid: p, claimed: q}, "
    "tables: {c: [{p: 3, q: 2}, {p: 1, q: 2}]}, violations: 1}\n"
)


def _pack_schema():
    return _schemas.load("rule-pack.schema.json")


def _write(tmp_path, text, name="demo.yaml"):
    path = tmp_path / name
    path.write_text(text)
    return path


@pytest.fixture
def demo_packs(tmp_path, monkeypatch):
    from misata.rules import loader

    _write(tmp_path, PACK)
    monkeypatch.setattr(loader, "PACKS_DIR", tmp_path)
    loader.builtin_packs.cache_clear()
    yield tmp_path
    loader.builtin_packs.cache_clear()


def test_pack_loads_and_keys_rules(tmp_path):
    pack = load_pack(_write(tmp_path, PACK))
    rule = pack.rules[0]
    assert rule.key == "demo.paid_le_claimed@1"
    assert rule.subject_role == "claims"
    assert rule.enforce[0].kind == "constraint"
    assert rule.enforce[0].spec["operator"] == "<="


def test_rule_id_must_carry_its_pack(tmp_path):
    with pytest.raises(RuleError, match="demo.paid_le_claimed"):
        load_pack(_write(tmp_path, PACK.replace("pack: demo", "pack: other")))


def test_column_role_must_name_a_table_role(tmp_path):
    text = PACK.replace("table: claims, type: numeric}\n      claimed",
                        "table: nope, type: numeric}\n      claimed")
    with pytest.raises(RuleError, match="nope"):
        load_pack(_write(tmp_path, text))


def test_a_rule_without_a_negative_fixture_is_refused(tmp_path):
    assert NEGATIVE_LINE in PACK
    with pytest.raises(RuleError, match="negative"):
        load_pack(_write(tmp_path, PACK.replace(NEGATIVE_LINE, "")))


def test_a_negative_fixture_must_violate(tmp_path):
    text = PACK.replace("{p: 1, q: 2}]}, violations: 1}", "{p: 1, q: 2}]}, violations: 0}")
    with pytest.raises(RuleError, match="negative"):
        load_pack(_write(tmp_path, text))


def test_join_roles_must_name_table_roles(tmp_path):
    text = PACK.replace("      claimed: {kind: column",
                        "      link: {kind: join, from: claims, to: ghosts}\n"
                        "      claimed: {kind: column")
    with pytest.raises(RuleError, match="ghosts"):
        load_pack(_write(tmp_path, text))


def test_subject_must_name_a_table_role(tmp_path):
    text = PACK.replace("    violations:", "    subject: paid\n    violations:")
    with pytest.raises(RuleError, match="subject"):
        load_pack(_write(tmp_path, text))


def test_duplicate_rule_ids_are_refused(tmp_path):
    body = PACK.split("rules:\n", 1)[1]
    with pytest.raises(RuleError, match="demo.paid_le_claimed"):
        load_pack(_write(tmp_path, PACK + body))


def test_unknown_keys_are_refused(tmp_path):
    with pytest.raises(RuleError, match="colour"):
        load_pack(_write(tmp_path, PACK.replace("    version: 1", "    version: 1\n    colour: red")))


def test_enforce_entry_takes_exactly_one_known_kind(tmp_path):
    text = PACK.replace("      - constraint: {", "      - teleport: {")
    with pytest.raises(RuleError, match="teleport"):
        load_pack(_write(tmp_path, text))


def test_invalid_hint_regex_is_refused(tmp_path):
    text = PACK.replace("paid: {kind: column, table: claims, type: numeric}",
                        "paid: {kind: column, table: claims, type: numeric, hints: ['(paid']}")
    with pytest.raises(RuleError, match="hint"):
        load_pack(_write(tmp_path, text))


def test_errors_name_the_pack_file(tmp_path):
    path = _write(tmp_path, PACK.replace("version: 1", "version: 0"), name="broken.yaml")
    with pytest.raises(RuleError, match="broken.yaml.*demo.paid_le_claimed"):
        load_pack(path)


def test_unknown_rule_and_version_mismatch_are_named(demo_packs):
    assert get_rule("demo.paid_le_claimed").version == 1
    with pytest.raises(RuleError, match="demo.nope"):
        get_rule("demo.nope")
    with pytest.raises(RuleError, match="version 2.*version 1|version 1.*version 2"):
        get_rule("demo.paid_le_claimed", version=2)


def test_builtin_packs_are_sorted_and_cached(demo_packs):
    _write(demo_packs, PACK.replace("demo", "alpha"), name="alpha.yaml")
    from misata.rules import loader
    loader.builtin_packs.cache_clear()
    packs = builtin_packs()
    assert list(packs) == ["alpha", "demo"]
    assert builtin_packs() is packs


def test_two_files_declaring_one_pack_are_refused(demo_packs):
    _write(demo_packs, PACK, name="again.yaml")
    with pytest.raises(RuleError, match="demo"):
        builtin_packs()


def test_the_insurance_pack_ships_with_joined_rules():
    rule = get_rule("insurance.filed_within_policy", version=1)
    assert rule.roles["policy"].from_ == "claims"
    assert rule.roles["policy"].to == "policies"
    assert rule.fixtures["negative"].violations == 2
    assert get_rule("insurance.paid_le_claimed").subject_role == "claims"
    assert all(spec.hints for spec in rule.roles.values() if spec.kind == "column")


def test_pack_schema_copies_match():
    root = Path(__file__).resolve().parents[1]
    assert (root / "schema" / "rule-pack.schema.json").read_text() == \
        (root / "spec" / "rule-pack.schema.json").read_text()


def test_packs_validate_against_the_json_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema = _pack_schema()
    jsonschema.Draft202012Validator.check_schema(schema)
    assert list(jsonschema.Draft202012Validator(schema).iter_errors(yaml.safe_load(PACK))) == []


@pytest.mark.parametrize("mutate", [
    lambda d: d["rules"][0].update(colour="red"),
    lambda d: d["rules"][0]["enforce"].append({"teleport": {}}),
    lambda d: d["rules"][0]["enforce"].append({"constraint": {}, "relationship": {}}),
    lambda d: d["rules"][0]["fixtures"].pop("negative"),
    lambda d: d["rules"][0]["roles"]["paid"].pop("table"),
    lambda d: d["rules"][0].update(id="Demo.x"),
], ids=["unknown-key", "unknown-enforce", "two-enforce-kinds", "no-negative",
        "column-without-table", "bad-id"])
def test_json_schema_refuses_malformed_packs(mutate):
    jsonschema = pytest.importorskip("jsonschema")
    data = yaml.safe_load(PACK)
    mutate(data)
    assert list(jsonschema.Draft202012Validator(_pack_schema()).iter_errors(data))


MALFORMED = {
    "role-name": lambda d: d["rules"][0]["roles"].update({'bad"; DROP': {"kind": "table"}}),
    "param-name": lambda d: d["rules"][0].update(params={"Bad-Param": {"kind": "number"}}),
    "pack-name": lambda d: d.update(pack="Demo"),
    "rule-id": lambda d: d["rules"][0].update(id="demo.Paid"),
    "enforce-kind": lambda d: d["rules"][0]["enforce"].append({"teleport": {}}),
    "role-name-newline": lambda d: d["rules"][0]["roles"].update({"extra\n": {"kind": "table"}}),
    "param-name-newline": lambda d: d["rules"][0].update(params={"window\n": {"kind": "number"}}),
    "pack-name-newline": lambda d: d.update(pack="demo\n"),
    "rule-id-newline": lambda d: d["rules"][0].update(id="demo.paid_le_claimed\n"),
    "finite-string-role": lambda d: d["rules"][0]["roles"]["paid"].update(type="string",
                                                                          finite=True),
    "finite-untyped-role": lambda d: d["rules"][0]["roles"]["paid"].update(type="any",
                                                                           finite=True),
    "finite-table-role": lambda d: d["rules"][0]["roles"]["claims"].update(finite=True),
}


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_model_and_json_schema_refuse_the_same_packs(name, tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    data = yaml.safe_load(PACK)
    MALFORMED[name](data)
    assert list(jsonschema.Draft202012Validator(_pack_schema()).iter_errors(data))
    with pytest.raises(RuleError):
        load_pack(_write(tmp_path, yaml.safe_dump(data)))


def test_role_fields_are_the_json_schema_role_properties():
    from misata.rules.model import RoleSpec

    fields = {field.alias or name for name, field in RoleSpec.model_fields.items()}
    assert fields == set(_pack_schema()["$defs"]["role"]["properties"])


def test_finite_numeric_column_role_is_accepted_by_model_and_json_schema(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    data = yaml.safe_load(PACK)
    data["rules"][0]["roles"]["paid"]["finite"] = True
    assert list(jsonschema.Draft202012Validator(_pack_schema()).iter_errors(data)) == []
    pack = load_pack(_write(tmp_path, yaml.safe_dump(data)))
    assert pack.rules[0].roles["paid"].finite is True


TIME_PACK = """
pack: demo
description: Rules for tests.
rules:
  - id: demo.after_start
    version: 1
    title: Nothing happens before the start
    statement: Every row's time is at or after the start plus the lead.
    roles:
      rows: {kind: table}
      t: {kind: column, table: rows, type: time, finite: true}
      start: {kind: column, table: rows, type: time}
    params:
      lead: {kind: window}
    violations: SELECT COUNT(*) FROM {rows} WHERE {t} < {start} + {$lead}
    fixtures:
      positive: {roles: {rows: r, t: t, start: s}, params: {lead: 1}, tables: {r: [{t: 3, s: 1}]}, violations: 0}
      negative: {roles: {rows: r, t: t, start: s}, params: {lead: 24h}, tables: {r: [{t: "2024-01-01T12:00:00", s: "2024-01-01T00:00:00"}]}, violations: 1}
"""


def test_a_time_role_reads_numbers_or_instants_by_its_window(tmp_path):
    from misata.rules.evaluate import validate_pack

    jsonschema = pytest.importorskip("jsonschema")
    assert list(jsonschema.Draft202012Validator(_pack_schema()).iter_errors(
        yaml.safe_load(TIME_PACK))) == []
    pack = load_pack(_write(tmp_path, TIME_PACK))
    rule = pack.rules[0]
    assert rule.column_type("t", {"lead": 2}) == "numeric"
    assert rule.column_type("t", {"lead": "24h"}) == "temporal"
    assert rule.column_type("rows", {}) == "any"
    assert validate_pack(pack) == []


def test_a_time_role_needs_exactly_one_window(tmp_path):
    two = TIME_PACK.replace("      lead: {kind: window}\n",
                            "      lead: {kind: window}\n      lag: {kind: window}\n")
    none = (TIME_PACK.replace("    params:\n      lead: {kind: window}\n", "")
            .replace(" + {$lead}", "").replace("params: {lead: 1}, ", "")
            .replace("params: {lead: 24h}, ", ""))
    for text in (two, none):
        with pytest.raises(RuleError, match="time role.*exactly one window param"):
            load_pack(_write(tmp_path, text))


def test_json_schema_patterns_are_the_model_patterns():
    from misata.rules.model import NAME_PATTERN, PACK_NAME_PATTERN, RULE_ID_PATTERN

    schema = _pack_schema()
    rule = schema["$defs"]["rule"]["properties"]
    assert schema["properties"]["pack"]["pattern"] == PACK_NAME_PATTERN
    assert rule["id"]["pattern"] == RULE_ID_PATTERN
    assert rule["roles"]["propertyNames"]["pattern"] == NAME_PATTERN
    assert rule["params"]["propertyNames"]["pattern"] == NAME_PATTERN
    assert rule["requires_formula"]["items"]["pattern"] == NAME_PATTERN


@pytest.mark.parametrize("pattern", ["NAME_PATTERN", "PACK_NAME_PATTERN", "RULE_ID_PATTERN"])
def test_name_patterns_refuse_a_trailing_newline_under_search(pattern):
    """JSON Schema validators search for ``pattern``; a trailing newline must not slip past."""
    import re

    from misata.rules import model

    regex = getattr(model, pattern)
    valid = "demo.ok" if pattern == "RULE_ID_PATTERN" else "ok"
    assert re.search(regex, valid)
    assert re.search(regex, valid + "\n") is None


def test_param_name_with_a_trailing_newline_is_named(tmp_path):
    data = yaml.safe_load(PACK)
    MALFORMED["param-name-newline"](data)
    with pytest.raises(RuleError, match="window"):
        load_pack(_write(tmp_path, yaml.safe_dump(data)))


def test_invalid_role_name_is_named(tmp_path):
    data = yaml.safe_load(PACK)
    MALFORMED["role-name"](data)
    with pytest.raises(RuleError, match="DROP"):
        load_pack(_write(tmp_path, yaml.safe_dump(data)))


@pytest.mark.parametrize("change, message", [
    (lambda roles: roles.pop("claimed"), "negative fixture.*claimed"),
    (lambda roles: roles.update(ghost="g"), "negative fixture.*ghost"),
], ids=["missing", "unknown"])
def test_fixture_roles_match_the_rule_roles(change, message, tmp_path):
    data = yaml.safe_load(PACK)
    change(data["rules"][0]["fixtures"]["negative"]["roles"])
    with pytest.raises(RuleError, match=f"demo.paid_le_claimed.*{message}"):
        load_pack(_write(tmp_path, yaml.safe_dump(data)))


def test_fixture_params_must_be_declared(tmp_path):
    data = yaml.safe_load(PACK)
    data["rules"][0]["fixtures"]["positive"]["params"] = {"window": 3}
    with pytest.raises(RuleError, match="positive fixture.*window"):
        load_pack(_write(tmp_path, yaml.safe_dump(data)))


def test_a_pack_takes_extension_keys_at_every_level(tmp_path):
    marked = PACK.replace("pack: demo\n", "pack: demo\nx-owner: rules team\n", 1)
    path = _write(tmp_path, marked)
    assert load_pack(path).pack == "demo"


def test_a_pack_with_an_unknown_key_is_refused_with_a_suggestion(tmp_path):
    path = _write(tmp_path, PACK.replace("pack: demo\n", "pack: demo\ndescriptoin: x\n", 1))
    with pytest.raises(RuleError, match="did you mean 'description'"):
        load_pack(path)
