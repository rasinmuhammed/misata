"""Loading rule packs from YAML and resolving rule ids against the shipped packs."""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import yaml
from pydantic import ValidationError

from misata import _schemas
from misata.errors import SchemaValidationError
from misata.format_keys import check_document
from misata.rules.model import ParamSpec, RoleSpec, Rule, RuleError, RulePack

PACKS_DIR: Path = Path(__file__).resolve().parent / "packs"


def _rule_label(raw: Any, loc: tuple) -> str:
    """Name the rule an error location points into, by id when the pack gives one."""
    if len(loc) < 2 or loc[0] != "rules" or not isinstance(loc[1], int):
        return ""
    rules = raw.get("rules") if isinstance(raw, dict) else None
    rule = rules[loc[1]] if isinstance(rules, list) and loc[1] < len(rules) else None
    rule_id = rule.get("id") if isinstance(rule, dict) else None
    return f"rule {rule_id if isinstance(rule_id, str) else f'#{loc[1] + 1}'}: "


def _describe(raw: Any, exc: ValidationError) -> List[str]:
    lines = []
    for error in exc.errors():
        loc = tuple(error["loc"])
        label = _rule_label(raw, loc)
        field = ".".join(str(part) for part in (loc[2:] if label else loc))
        message = error["msg"].removeprefix("Value error, ")
        lines.append(f"{label}{field + ': ' if field else ''}{message}")
    return lines


def load_pack(path: Union[str, Path]) -> RulePack:
    """Read and validate one rule-pack file.

    Raises ``RuleError`` naming the file, and the failing rule's id where one
    applies, when the file is not valid YAML or not a valid pack.
    """
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise RuleError(f"{path}: cannot read rule pack: {exc}") from exc
    if not isinstance(raw, dict):
        raise RuleError(f"{path}: a rule pack is a mapping with 'pack', 'description' and 'rules'")
    try:
        raw = check_document(raw, schema=_schemas.load("rule-pack.schema.json"))
    except SchemaValidationError as exc:
        raise RuleError(f"{path}: " + "; ".join(exc.issues)) from exc
    try:
        pack: RulePack = RulePack.model_validate(raw)
    except ValidationError as exc:
        raise RuleError(f"{path}: " + "; ".join(_describe(raw, exc))) from exc
    return pack


@functools.lru_cache(maxsize=None)
def builtin_packs() -> Dict[str, RulePack]:
    """Every pack in ``PACKS_DIR``, keyed and ordered by pack name.

    Loaded once per process; two files declaring the same pack are refused.
    """
    found: Dict[str, Tuple[RulePack, Path]] = {}
    paths = sorted(PACKS_DIR.glob("*.yaml")) if PACKS_DIR.is_dir() else []
    for path in paths:
        pack = load_pack(path)
        if pack.pack in found:
            raise RuleError(f"pack {pack.pack!r} is declared by both {found[pack.pack][1]} "
                            f"and {path}")
        found[pack.pack] = (pack, path)
    return {name: found[name][0] for name in sorted(found)}


def get_rule(rule_id: str, version: Optional[int] = None) -> Rule:
    """The shipped rule ``rule_id``, checked against ``version`` when one is given."""
    pack = builtin_packs().get(rule_id.partition(".")[0])
    rule = next((r for r in pack.rules if r.id == rule_id), None) if pack else None
    if rule is None:
        known = ", ".join(r.id for p in builtin_packs().values() for r in p.rules) or "none"
        raise RuleError(f"unknown rule {rule_id!r}; known rules: {known}")
    if version is not None and version != rule.version:
        raise RuleError(f"rule {rule_id} is at version {rule.version}; "
                        f"the binding asks for version {version}")
    return rule


def _role_entry(spec: RoleSpec) -> Dict[str, Any]:
    """What a binding gives a role: a table, a typed column of a table role, or a join."""
    entry: Dict[str, Any] = {"kind": spec.kind}
    if spec.kind == "column":
        entry.update(table=spec.table, type=spec.type)
        if spec.finite:
            entry["finite"] = True
    elif spec.kind == "join":
        entry.update({"from": spec.from_, "to": spec.to})
    if spec.description:
        entry["description"] = spec.description
    return entry


def _param_entry(spec: ParamSpec) -> Dict[str, Any]:
    """A param's kind and default, with its choices and description when it has them."""
    entry: Dict[str, Any] = {"kind": spec.kind, "default": spec.default}
    if spec.choices is not None:
        entry["choices"] = list(spec.choices)
    if spec.description:
        entry["description"] = spec.description
    return entry


def rule_catalog(pack: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every shipped rule, or those of ``pack``, as plain JSON values, in pack order.

    Each entry gives the rule's ``id``, ``version``, ``pack`` and ``title``;
    its ``roles``, each with its ``kind`` (a column role adds its ``table``
    role and ``type``, a join role its ``from`` and ``to`` table roles); and
    its ``params``, each with its ``kind`` and ``default``. That is what a
    binding names and may set.

    Raises:
        RuleError: ``pack`` names no shipped pack; the message lists them.
    """
    packs = builtin_packs()
    if pack is not None and pack not in packs:
        raise RuleError(f"no shipped pack {pack!r}; shipped packs: {', '.join(packs) or 'none'}")
    chosen = [packs[pack]] if pack is not None else list(packs.values())
    return [{"id": rule.id, "version": rule.version, "pack": shipped.pack, "title": rule.title,
             "roles": {role: _role_entry(spec) for role, spec in rule.roles.items()},
             "params": {name: _param_entry(spec) for name, spec in rule.params.items()}}
            for shipped in chosen for rule in shipped.rules]
