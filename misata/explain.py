"""What a schema will do, before a row is generated.

:func:`explain` gathers, in one JSON-able object, everything Misata decides
about a schema up front: the tables and how many rows each will get, the
declarations and the columns each one writes, the conflicts that would make
generation refuse, the conformance preview of every outcome curve, every
bound domain rule with the declarations it compiles to, and the invariants
an attestation of the output will check, with each declared guarantee it
will skip and why. Nothing is generated.

    >>> report = misata.explain(schema)
    >>> report.will_generate
    True
    >>> print(report.summary())
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from misata.schema import SchemaConfig

#: In-memory bytes per value, by column type, as pandas holds them. Text and
#: categories are Python strings: a 49-byte object header, the characters,
#: and the 8-byte pointer in the column.
_BYTES_PER_VALUE = {
    "int": 8, "float": 8, "date": 8, "datetime": 8, "time": 8, "foreign_key": 8,
    "boolean": 1, "categorical": 66, "text": 90, "json": 120, "array": 120,
}
_DEFAULT_BYTES = 66


@dataclass
class Explanation:
    """The plan for one schema. ``to_dict()`` is what the CLI and MCP tool return."""

    name: str
    seed: Any
    tables: list[dict[str, Any]] = field(default_factory=list)
    relationships: list[dict[str, Any]] = field(default_factory=list)
    declarations: list[dict[str, Any]] = field(default_factory=list)
    writers: dict[str, list[str]] = field(default_factory=dict)
    overlaps: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[Any] = field(default_factory=list)
    conformance: dict[str, Any] = field(default_factory=dict)
    invariants: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    rules: list[dict[str, Any]] = field(default_factory=list)
    omitted_rules: list[dict[str, Any]] = field(default_factory=list)

    @property
    def will_generate(self) -> bool:
        """False when generation would refuse with ``InfeasibleSchema``."""
        return not self.conflicts

    @property
    def total_rows(self) -> int:
        return sum(int(t["rows"]) for t in self.tables if t["rows"] is not None)

    @property
    def estimated_bytes(self) -> int:
        """Approximate in-memory size of every table held at once.

        ``generate_from_schema`` returns all tables together, so this is the
        floor of its peak memory. ``generate_stream`` holds one batch at a time.
        """
        return sum(int(t["estimated_bytes"]) for t in self.tables)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "seed": self.seed,
            "will_generate": self.will_generate,
            "total_rows": self.total_rows,
            "estimated_bytes": self.estimated_bytes,
            "tables": self.tables,
            "relationships": self.relationships,
            "declarations": self.declarations,
            "writers": self.writers,
            "overlaps": self.overlaps,
            "conflicts": [{"kind": c.kind, "where": c.where,
                           "declarations": list(c.declarations),
                           "arithmetic": c.arithmetic, "remedy": c.remedy}
                          for c in self.conflicts],
            "conformance": self.conformance,
            "invariants": self.invariants,
            "skipped": self.skipped,
            "rules": self.rules,
            "omitted_rules": self.omitted_rules,
        }

    def summary(self) -> str:
        lines = [(f"{self.name}: {len(self.tables)} table(s), {self.total_rows:,} rows, "
                  f"about {_megabytes(self.estimated_bytes)} in memory, seed {self.seed}")]
        for t in self.tables:
            note = f"  ({t['rows_from']})" if t["rows_from"] != "row_count" else ""
            rows = "?" if t["rows"] is None else f"{t['rows']:,}"
            lines.append(f"  {t['name']:<24} {rows:>10} rows  {t['columns']:>3} cols{note}")
        if self.declarations:
            lines.append("Declarations:")
            for d in self.declarations:
                lines.append(f"  {d['key']} x{d['count']}: {d['summary']}")
        for r in self.relationships:
            if r.get("first_child_placed"):
                lines.append(f"  first_child: {r['first_child_placed']}")
                lines += [f"  ! {warning}" for warning in r.get("first_child_warnings", [])]
        for o in self.overlaps:
            lines.append(f"  ! {o['table']}.{o['column']}: {o['later']} runs after "
                         f"{o['earlier']}; {o['note']}")
        for warning in self.conformance.get("warnings", []):
            lines.append(f"  ! {warning}")
        lines.extend(_rule_lines(self.rules, self.omitted_rules))
        lines.append(f"An attestation will check {len(self.invariants)} invariant(s).")
        lines += [f"  skips {c['id']}: {c['reason']}" for c in self.skipped]
        if self.conflicts:
            lines.append(f"Generation would refuse: {len(self.conflicts)} conflict(s).")
        return "\n".join(lines)


def _rule_lines(rules: list[dict[str, Any]], omitted: list[dict[str, Any]]) -> list[str]:
    """The ``Rules:`` block: each bound rule, what it compiled to, and each omitted one."""
    if not rules and not omitted:
        return []
    lines = ["Rules:"]
    for r in rules:
        lines.append(f"  {r['rule']}@{r['version']} [{r['table']}] ({r['source']}): "
                     f"added {len(r['added'])}, already declared {len(r['satisfied'])}")
        lines += [f"    added: {line}" for line in r["added"]]
        lines += [f"    declared: {line}" for line in r["satisfied"]]
    for r in omitted:
        lines.append(f"  {r['rule']}@{r['version']} [{r['table']}] ({r['source']}): "
                     f"omitted: {r['reason']}")
    return lines


def _rule_entry(binding: Any, rule: Any, added: Any, satisfied: Any) -> dict[str, Any]:
    subject = binding.roles.get(rule.subject_role)
    return {"rule": rule.id, "version": rule.version, "source": binding.source,
            "table": subject if isinstance(subject, str) else None, "title": rule.title,
            "added": list(added), "satisfied": list(satisfied)}


def _rules(schema: SchemaConfig, compilation: Any) -> tuple[list[dict[str, Any]],
                                                              list[dict[str, Any]]]:
    """Every bound rule with the declarations it compiled to, and each implied rule omitted.

    Declared and template rules list what compiling added and what the schema
    already declared; implied rules list the declaration that makes them
    hold. A binding feasibility refuses is named among the conflicts instead.
    """
    from misata.rules.binding import covers, implied_rules
    from misata.rules.loader import get_rule

    out = [_rule_entry(c.binding, c.rule, c.added, c.satisfied) for c in compilation.rules]
    stated = list(schema.rules) + [c.binding for c in compilation.rules]
    omitted = []
    for implied in implied_rules(schema):
        if any(covers(own, implied.binding) for own in stated):
            continue
        entry = _rule_entry(implied.binding, get_rule(implied.binding.rule), (),
                            (implied.basis,))
        if implied.omitted is None:
            out.append(entry)
        else:
            omitted.append({key: entry[key] for key in ("rule", "version", "source", "table",
                                                        "title")} | {"reason": implied.omitted})
    return out, omitted


def _megabytes(n: int) -> str:
    return f"{n / 1_000_000:,.1f} MB" if n >= 100_000 else f"{n / 1000:,.0f} kB"


def _declarations(schema: SchemaConfig) -> list[dict[str, Any]]:
    from misata.registry import DECLARATIONS

    out = []
    for decl in DECLARATIONS:
        if decl.key == "constraints":
            count = sum(len(getattr(t, "constraints", None) or []) for t in schema.tables)
        elif decl.key == "noise":
            count = int(bool(getattr(schema, "noise_config", None)))
        else:
            value = getattr(schema, decl.key, None)
            count = len(value) if isinstance(value, (list, dict)) else int(bool(value))
        if count:
            out.append({"key": decl.key, "count": count, "summary": decl.summary})
    return out


def _writers(schema: SchemaConfig) -> dict[str, list[str]]:
    """Each column a declaration writes, with its writers in the order they run."""
    from misata.composition import _claims

    by_column: dict[str, list[Any]] = {}
    for claim in _claims(schema):
        if claim.writes:
            by_column.setdefault(f"{claim.table}.{claim.column}", []).append(claim)
    return {column: [c.declaration for c in sorted(claims, key=lambda c: c.rank)]
            for column, claims in sorted(by_column.items())}


def _tables(schema: SchemaConfig, planned: dict[str, int]) -> list[dict[str, Any]]:
    """Each table's planned rows and where they come from.

    A table a posted ledger writes (the ledger and its fee table) has as many
    rows as its postings call for, which no count fixes before generation, so
    its ``rows`` is None and its estimated size zero.
    """
    from misata.stockflow import posted_tables

    posted = {name for flow in schema.stock_flows for name in posted_tables(flow)}
    out = []
    for table in schema.tables:
        columns = schema.get_columns(table.name) or []
        per_row = sum(_BYTES_PER_VALUE.get(str(c.type), _DEFAULT_BYTES) for c in columns)
        if table.name in posted:
            rows, source = None, "posted from sources"
        elif table.name in planned:
            rows, source = planned[table.name], "outcome curve plan"
        else:
            rows, source = int(table.row_count or 0), "row_count"
        out.append({
            "name": table.name,
            "rows": rows,
            "rows_from": source,
            "columns": len(columns),
            "estimated_bytes": (rows or 0) * per_row,
        })
    return out


def _relationship(schema: SchemaConfig, rel: Any) -> dict[str, Any]:
    """One relationship, with the children each parent is owed and which parents owe them."""
    from misata.intervals import owed_window

    out: dict[str, Any] = {"parent": rel.parent_table, "child": rel.child_table,
                           "parent_key": rel.parent_key, "child_key": rel.child_key}
    if rel.min_children > 0:
        out["min_children"] = rel.min_children
        window = owed_window(schema, rel)
        if window is not None:
            first, last = (t.date().isoformat() for t in window)
            out["owed_by"] = (f"{rel.parent_table} in force at some moment of "
                              f"{rel.child_table}.{rel.child_time} {first} to {last}")
    if rel.max_children is not None:
        out["max_children"] = rel.max_children
    if rel.first_child:
        from misata.feasibility import first_child_shared

        held = ", ".join(f"{column}={value}" for column, value in rel.first_child.items())
        out["first_child"] = dict(rel.first_child)
        out["first_child_placed"] = (
            f"each {rel.parent_table} row's first {rel.child_table} row holds {held}, at "
            f"{rel.parent_table}.{rel.parent_time} in {rel.child_table}.{rel.child_time}")
        shared = first_child_shared(schema, rel)
        if shared:
            out["first_child_warnings"] = shared
    return out


def explain(schema: SchemaConfig) -> Explanation:
    """Everything Misata will do with ``schema``, without generating a row.

    Args:
        schema: A :class:`~misata.schema.SchemaConfig`, or the dict form
            :func:`misata.compat.from_dict_schema` accepts.
    """
    from misata.attestation import derive_invariants, skipped_claims
    from misata.composition import find_overlaps
    from misata.conformance import conformance_preview
    from misata.feasibility import find_conflicts
    from misata.rules.enforce import compile_rules

    if isinstance(schema, dict):
        from misata.compat import from_dict_schema
        schema = from_dict_schema(schema)

    conflicts = find_conflicts(schema)
    compilation = compile_rules(schema)
    rules, omitted = _rules(schema, compilation)
    if not compilation.conflicts:
        schema = compilation.schema
    preview = conformance_preview(schema) if getattr(schema, "outcome_curves", None) else None
    planned: dict[str, int] = {}
    for curve in preview.curves if preview else []:
        planned[curve.table] = max(planned.get(curve.table, 0), int(curve.total_rows))

    return Explanation(
        name=schema.name,
        seed=schema.seed,
        tables=_tables(schema, planned),
        relationships=[_relationship(schema, r) for r in schema.relationships or []],
        declarations=_declarations(schema),
        writers=_writers(schema),
        overlaps=[{"table": o.table, "column": o.column, "earlier": o.earlier,
                   "later": o.later, "note": o.note}
                  for o in find_overlaps(schema)
                  if "may or may not be what was intended" not in o.note],
        conflicts=conflicts,
        conformance=preview.to_dict() if preview else {},
        invariants=[{"id": i.id, "kind": i.kind, "table": i.table, "expected": i.expected}
                    for i in (derive_invariants(schema) if not conflicts else [])],
        skipped=skipped_claims(schema) if not conflicts else [],
        rules=rules,
        omitted_rules=omitted,
    )
