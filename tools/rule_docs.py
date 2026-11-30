"""Write the rule-pack reference pages under docs/rules from the shipped packs.

    python tools/rule_docs.py           # rewrite docs/rules/*.md, removing pages no pack renders
    python tools/rule_docs.py --check   # exit 1 when a page is stale, missing or extra

Each pack gets one page with one section per rule: its key, title and
statement, the roles and params a binding supplies, the declarations it
compiles into, its citation, an example binding and the SQL that counts its
violations. Everything is read from the pack and rendered by Misata itself, so
a page cannot drift from the rule it documents. ``docs/rules/index.md`` lists
every pack and rule.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from misata.rules import Rule, RulePack, builtin_packs  # noqa: E402
from misata.rules.evaluate import _fixture_binding  # noqa: E402
from misata.rules.model import UNCONVERTED  # noqa: E402
from misata.rules.render import render  # noqa: E402

TARGET = ROOT / "docs" / "rules"
GUIDE = "../guides/domain-rules.md"
PACK_SOURCE = "https://github.com/rasinmuhammed/misata/blob/main/misata/rules/packs"


def _title(pack: RulePack) -> str:
    return pack.pack.replace("_", " ").capitalize() + " rules"


def _anchor(rule: Rule) -> str:
    """The heading id MkDocs gives ``## `<key>```: the key lowercased, punctuation dropped."""
    return "".join(ch for ch in rule.key.lower() if ch.isalnum() or ch in "_-")


def _yaml(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, default_flow_style=None, width=88,
                          allow_unicode=True).rstrip()


def _role_line(name: str, rule: Rule) -> str:
    spec = rule.roles[name]
    if spec.kind == "table":
        kind = "table"
    elif spec.kind == "join":
        kind = f"join from `{spec.from_}` to `{spec.to}`"
    else:
        typed = "" if spec.type == "any" else f"{spec.type} "
        finite = ", finite" if spec.finite else ""
        kind = f"{typed}column of `{spec.table}`{finite}"
    line = f"- `{name}`: {kind}."
    if spec.description:
        line += f" {spec.description.strip()}"
    if spec.hints:
        hints = ", ".join(f"`{hint}`" for hint in spec.hints)
        line += f" Suggested from names matching {hints}."
    return line


def _param_line(name: str, rule: Rule) -> str:
    spec = rule.params[name]
    default = "no default" if spec.default is None else f"default `{_inline(spec.default)}`"
    line = f"- `{name}`: {spec.kind}, {default}."
    if spec.choices is not None:
        line += " One of " + ", ".join(f"`{_inline(c)}`" for c in spec.choices) + "."
    if spec.description:
        line += f" {spec.description.strip()}"
    return line


def _inline(value: Any) -> str:
    return yaml.safe_dump(value, default_flow_style=True, width=10_000).strip().removesuffix(
        "\n...").removesuffix("...").strip()


def _plain_rule(rule: Rule) -> Rule:
    """``rule`` with every role read as stored, so its SQL renders without typed reads."""
    roles = {name: spec.model_copy(update={"type": "any", "finite": False})
             for name, spec in rule.roles.items()}
    plain: Rule = rule.model_copy(update={"roles": roles})
    return plain


def _example(rule: Rule) -> Dict[str, Any]:
    binding = _fixture_binding(rule, rule.fixtures["positive"])
    entry: Dict[str, Any] = {"rule": rule.id, "version": rule.version,
                             "roles": binding.model_dump(mode="json")["roles"]}
    if binding.params:
        entry["params"] = dict(binding.params)
    return entry


def _enforce(rule: Rule) -> List[str]:
    if not rule.enforce:
        return ["None. Binding this rule in a schema Misata generates is refused as",
                "`rule_unenforceable`; check data against it with `misata check`, or pass",
                "it to `misata.attest(..., rules=...)`."]
    entries = [{entry.kind: entry.spec} for entry in rule.enforce]
    return ["```yaml", _yaml(entries), "```"]


def _section(rule: Rule) -> List[str]:
    lines = [f"## `{rule.key}`", "", f"**{rule.title}**", "", rule.statement.strip(), ""]
    lines += ["**Roles**", ""] + [_role_line(name, rule) for name in rule.roles] + [""]
    if rule.params:
        lines += ["**Params**", ""] + [_param_line(name, rule) for name in rule.params] + [""]
    lines += ["**Enforced by**", ""] + _enforce(rule) + [""]
    if rule.requires_formula:
        named = ", ".join(f"`{role}`" for role in rule.requires_formula)
        lines += [f"The column bound to {named} is checked but written by no enforce entry,",
                  "so it must be a formula column; a binding to any other column is refused",
                  "as `rule_role_unbound`.", ""]
    if rule.citation:
        lines += ["**Citation**", "", rule.citation.strip(), ""]
    plain = _plain_rule(rule)
    binding = _fixture_binding(plain, rule.fixtures["positive"])
    sql = render(plain, binding).violations_sql.strip()
    lines += ["**Example binding**", "", "```yaml", _yaml({"rules": [_example(rule)]}), "```",
              "", "**Violations**", "",
              "The query counting the rows that break the rule, rendered for the example",
              "binding. When it runs, each column whose role declares a type is read",
              "through `TRY_CAST` to that type, and every stored value that does not",
              "convert adds one violation; those reads are left out here."]
    if any(spec.finite for spec in rule.roles.values()):
        lines += ["A role marked finite also reads a stored NaN or infinity as missing and",
                  "counts each one as a violation; that check is left out here too."]
    if UNCONVERTED.search(rule.violations):
        lines += ["A rule over sums leaves unchecked the group holding a row whose value",
                  "does not convert, since that row is already counted once; with the reads",
                  "left out no row fails to convert, so that subquery reads `WHERE FALSE`."]
    lines += ["", "```sql", sql, "```", ""]
    return lines


def _front_matter(title: str, description: str) -> List[str]:
    return ["---", f"title: {json.dumps(title)}", f"description: {json.dumps(description)}",
            "---", ""]


def render_pack(pack: RulePack) -> str:
    """The reference page for one pack."""
    summary = " ".join(pack.description.split())
    lines = _front_matter(f"{_title(pack)}: the Misata {pack.pack} rule pack", summary)
    lines += [f"# {_title(pack)}", "", pack.description.strip(), "",
             f"Pack file: [`misata/rules/packs/{pack.pack}.yaml`]({PACK_SOURCE}/{pack.pack}.yaml).",
             f"How rules are bound, enforced and certified: [Domain rules]({GUIDE}).", "",
             "| Rule | Title |", "|---|---|"]
    lines += [f"| [`{rule.key}`](#{_anchor(rule)}) | {rule.title} |" for rule in pack.rules]
    lines.append("")
    for rule in pack.rules:
        lines += _section(rule)
    return "\n".join(lines).rstrip() + "\n"


def render_index(packs: Dict[str, RulePack]) -> str:
    """``docs/rules/index.md``: every shipped pack and its rules."""
    lines = _front_matter(
        "Rule Packs: Misata's Named, Versioned Domain Rules",
        "Every domain rule Misata ships, by pack: accounting, banking, event labels, "
        "healthcare, insurance and physical, each with its statement, roles, params, "
        "enforcement and the SQL that checks it.")
    lines += ["# Rule packs", "",
             "Every rule Misata ships, by pack. A rule is named `<pack>.<name>` and",
             "certified as `<pack>.<name>@<version>`; each page gives a rule's statement,",
             "roles, params, the declarations it compiles into and the SQL that checks it.",
             f"How to bind, enforce and certify them: [Domain rules]({GUIDE}).", "",
             "| Pack | Rules | What it covers |", "|---|---|---|"]
    for name, pack in packs.items():
        summary = " ".join(pack.description.split())
        lines.append(f"| [{name}]({name}.md) | {len(pack.rules)} | {summary} |")
    lines += ["", "| Rule | Title |", "|---|---|"]
    for name, pack in packs.items():
        lines += [f"| [`{rule.key}`]({name}.md#{_anchor(rule)}) | {rule.title} |"
                  for rule in pack.rules]
    return "\n".join(lines) + "\n"


def pages() -> Dict[str, str]:
    """Every page under ``docs/rules``, by file name."""
    packs = builtin_packs()
    out = {"index.md": render_index(packs)}
    out.update({f"{name}.md": render_pack(pack) for name, pack in packs.items()})
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 when a page is stale")
    args = parser.parse_args()
    rendered = pages()
    stale = []
    extra = sorted(path.name for path in TARGET.glob("*.md") if path.name not in rendered)
    for name in extra:
        stale.append(name)
        if not args.check:
            (TARGET / name).unlink()
    for name, text in rendered.items():
        path = TARGET / name
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == text:
            continue
        stale.append(name)
        if not args.check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    if args.check and stale:
        print(f"stale or unknown: {', '.join(stale)}; run python tools/rule_docs.py",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
