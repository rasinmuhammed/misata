"""Listing the shipped rules: what each binds and takes, from Python, the CLI and MCP."""

import json
from importlib import resources

import pytest
from click.testing import CliRunner

from misata.cli import main
from misata.rules import builtin_packs, rule_catalog

jsonschema = pytest.importorskip("jsonschema")

ENVELOPE = json.loads(resources.files("misata._schemas")
                      .joinpath("cli-envelope.schema.json").read_text(encoding="utf-8"))
SHIPPED = [rule.id for pack in builtin_packs().values() for rule in pack.rules]


def _entry(rule_id):
    return next(entry for entry in rule_catalog() if entry["id"] == rule_id)


def test_the_catalog_lists_every_shipped_rule_in_pack_order():
    assert [entry["id"] for entry in rule_catalog()] == SHIPPED


def test_an_entry_names_its_roles_by_kind_and_type_and_its_params_with_defaults():
    entry = _entry("insurance.filed_within_policy")
    assert (entry["version"], entry["pack"]) == (1, "insurance")
    assert entry["title"] == "A claim is filed within its policy's coverage window"
    assert entry["roles"]["claims"] == {"kind": "table"}
    assert entry["roles"]["filed"] == {"kind": "column", "table": "claims", "type": "temporal"}
    assert entry["roles"]["policy"] == {"kind": "join", "from": "claims", "to": "policies"}
    overdraft = _entry("banking.overdraft_fee_only_when_overdrawn")
    assert overdraft["params"]
    for param in overdraft["params"].values():
        assert set(param) >= {"kind", "default"}
    assert json.loads(json.dumps(rule_catalog())) == rule_catalog()


def test_cli_rules_list_prints_each_rule_and_its_roles():
    result = CliRunner().invoke(main, ["rules", "list"])
    assert result.exit_code == 0, result.output
    assert "insurance.paid_le_claimed@1" in result.output
    assert "A claim is never paid above the amount claimed" in result.output
    assert "paid (column numeric on claims)" in result.output


def test_cli_rules_list_json_carries_the_catalog():
    result = CliRunner().invoke(main, ["rules", "list", "--json"])
    env = json.loads(result.output)
    jsonschema.validate(env, ENVELOPE)
    assert env["exit_code"] == 0 and env["data"]["rules"] == rule_catalog()


def test_mcp_list_rules_is_a_closed_world_read():
    import asyncio

    from misata.mcp.server import list_rules, mcp

    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    a = tools["list_rules"].annotations
    assert (a.readOnlyHint, a.destructiveHint, a.idempotentHint, a.openWorldHint) == (
        True, False, True, False)
    result = list_rules()
    assert result["ok"] is True and result["rules"] == rule_catalog()
    assert [r["id"] for r in list_rules(pack="insurance")["rules"]] == [
        rule_id for rule_id in SHIPPED if rule_id.startswith("insurance.")]
    unknown = list_rules(pack="nope")
    assert unknown["ok"] is False and "insurance" in unknown["message"]
