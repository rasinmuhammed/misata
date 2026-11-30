"""The ``rules`` command group: list, validate and suggest rule packs.
"""

import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import click
import yaml

from misata.cli_output import EXIT_USAGE, emit, fail
from misata.cli._common import console, main


@main.group("rules")
def rules_group() -> None:
    """Work with domain rule packs.

    A rule pack is a YAML file of named, versioned domain rules, each with
    the SQL that checks it and two fixtures that prove the SQL.

    Example:

        misata rules list                       # every shipped rule
        misata rules validate                   # every shipped pack
        misata rules validate my_rules.yaml physical
    """


def _role_text(name: str, role: Dict[str, Any]) -> str:
    """One role as ``name (kind ...)``: a column's type and table, a join's tables."""
    if role["kind"] == "column":
        return f"{name} (column {role['type']} on {role['table']})"
    if role["kind"] == "join":
        return f"{name} (join {role['from']} to {role['to']})"
    return f"{name} (table)"


@rules_group.command("list")
@click.option("--pack", default=None, help="List only the rules of this shipped pack.")
def rules_list(pack: Optional[str]) -> None:
    """List every shipped rule, with the roles a binding fills and its params.

    Each rule prints its id, version and title, then its roles and its
    params with their defaults. With --json the envelope's data.rules holds each rule's roles (kind, and
    a column's type and table role or a join's from and to) and params (kind
    and default).

    Example:

        misata rules list --pack insurance
    """
    from misata.rules import RuleError, rule_catalog

    try:
        catalog = rule_catalog(pack)
    except RuleError as exc:
        fail(str(exc), EXIT_USAGE)
    for entry in catalog:
        console.print(f"{entry['id']}@{entry['version']}  {entry['title']}", markup=False,
                      highlight=False, soft_wrap=True)
        roles = ", ".join(_role_text(name, role) for name, role in entry["roles"].items())
        console.print(f"    roles: {roles}", markup=False, highlight=False, soft_wrap=True)
        if entry["params"]:
            params = ", ".join(f"{name}={json.dumps(param['default'])}"
                               for name, param in entry["params"].items())
            console.print(f"    params: {params}", markup=False, highlight=False,
                          soft_wrap=True)
    emit(rules=catalog)


def _rule_pack_source(target: str) -> Tuple[str, Any]:
    """The pack ``target`` names, as ``(name, RulePack or the reason it does not load)``.

    A path to a file is read as a pack; any other argument names a shipped
    pack. Input that is not a YAML mapping, or names nothing, stops the
    command as unreadable.
    """
    from misata.rules import RuleError, builtin_packs, load_pack

    path = Path(target)
    if not path.is_file():
        shipped = builtin_packs()
        if target not in shipped:
            fail(f"{target}: no such file and no shipped pack of that name; shipped packs: "
                 f"{', '.join(shipped) or 'none'}", EXIT_USAGE)
        return target, shipped[target]
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        fail(f"{path}: cannot read rule pack: {exc}", EXIT_USAGE)
    if not isinstance(raw, dict):
        fail(f"{path}: a rule pack is a mapping with 'pack', 'description' and 'rules'",
             EXIT_USAGE)
    name = raw["pack"] if isinstance(raw.get("pack"), str) else path.stem
    try:
        return name, load_pack(path)
    except RuleError as exc:
        return name, str(exc)


@rules_group.command("validate")
@click.argument("packs", nargs=-1)
def rules_validate(packs: Tuple[str, ...]) -> None:
    """Prove every rule in each PACK on its fixtures and dry-run its SQL.

    PACK is a rule-pack file or the name of a shipped pack; with none, every
    shipped pack is validated. Exits 1 when any pack has a problem.
    """
    from misata.rules import builtin_packs
    from misata.rules.evaluate import validate_pack

    sources = [_rule_pack_source(target) for target in packs] or list(builtin_packs().items())
    report = []
    for name, pack in sources:
        problems = [pack] if isinstance(pack, str) else validate_pack(pack)
        rules = 0 if isinstance(pack, str) else len(pack.rules)
        report.append({"pack": name, "rules": rules, "problems": problems})
        if problems:
            console.print(f"[red]✗[/red] [bold]{name}[/bold]: {len(problems)} problem(s)")
            for problem in problems:
                console.print(f"    {problem}", markup=False, highlight=False)
        else:
            console.print(f"[green]✓[/green] [bold]{name}[/bold]: {rules} rule(s) valid")
    emit(packs=report)
    failing = sum(1 for entry in report if entry["problems"])
    if failing:
        fail(f"{failing} of {len(report)} rule pack(s) have problems")


SUGGESTION_HEADER = ("# Suggested from column names and types. A suggestion certifies nothing "
                     "until it is in misata.yaml or a bindings file.")


@rules_group.command("suggest")
@click.argument("path", type=click.Path(exists=True))
def rules_suggest(path: str) -> None:
    """Propose rule bindings for a schema file or a data folder, as YAML.

    Each shipped rule is bound when every one of its roles matches exactly
    one table or column by name and type; an ambiguous role is left out.
    Paste the output under `rules:` in misata.yaml, or save it as a bindings
    file for `misata check`. Nothing is written, and a suggestion certifies
    nothing until it is bound. Exits 0 when there are no suggestions.

    Example:

        misata rules suggest ./exports > rules.yaml
    """
    from misata.rules import RuleError
    from misata.rules.binding import bindings_document
    from misata.rules.suggest import suggest_from_path

    try:
        suggestions = suggest_from_path(path)
    except RuleError as exc:
        fail(str(exc), EXIT_USAGE)
    document = bindings_document(suggestions)
    body = yaml.safe_dump(document, sort_keys=False, default_flow_style=False)
    console.print(f"{SUGGESTION_HEADER}\n{body}", end="", markup=False, highlight=False,
                  soft_wrap=True)
    emit(suggestions=document["rules"])
