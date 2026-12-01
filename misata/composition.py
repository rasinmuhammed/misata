"""Which declarations own which column, and who writes last.

Every declaration in Misata is verified individually. Several declarations on
one table must also compose, and the ways they can fail are ordering problems:

* an inferred roll-up overwriting a declared curve;
* `null_rate` running after `apply_constraints` and undoing a declared
  `when_then ... not_null`;
* `TimeGrid` moving a timestamp backwards after causality has placed it, so a
  ticket predates its own customer;
* `EventLog` reassigning a row's owner and leaving its other foreign key
  pointing into another tenant.

This module looks for them on purpose.

It is deliberately **static**: it reads the schema and reports which declarations
claim the same column, ranked by whether the later writer can actually destroy
the earlier one's guarantee. That is a different question from `feasibility`,
which asks whether declarations are arithmetically compatible. Two declarations
can be perfectly compatible and still fight over who writes last.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Tuple

# The order passes actually run in, latest last, read off the simulator rather
# than remembered: a composition checker that is wrong about the order reports
# confident false positives, which is worse than not having one.
#
#   per batch      (DataSimulator.generate_batches); formulas run before the
#                  constraints, so a constraint can read a derived value, and
#                  again after them, so a derived value follows its constrained
#                  inputs; the second run writes last and is the rank here. An
#                  outcome curve is fitted as its table is generated, before
#                  null rates
#   identity phase (DataSimulator._apply_table_identities); containment of a
#                  moment a posted ledger reads runs here, just before the ledger;
#                  a formula reading a roll-up runs again after the roll-ups
#   dynamics       (misata.dynamics.apply_dynamics)
#   window labels  (DataSimulator._apply_window_labels, after every structure
#                  and dynamics pass)
PASS_ORDER = [
    # per batch, in pipeline order
    "columns", "causality", "constraints", "formula", "curve", "null_rate",
    # identity phase, in pipeline order
    "lifecycle", "cascade", "group_shares", "waterfall", "posted_containment", "stock_flow",
    "scd2", "rollup", "rollup_formula",
    "graphs", "joint", "bitemporal", "event_log", "process",
    # dynamics, last, in apply_dynamics order
    "retention", "late_arrival", "time_grid", "no_overlap", "capacity",
    "containment", "missingness", "outliers",
    "typos", "duplicates",
    # derived labels, from the final timestamps
    "window_label",
]
_RANK = {name: i for i, name in enumerate(PASS_ORDER)}


@dataclass
class Claim:
    """One declaration's claim on one column."""

    table: str
    column: str
    declaration: str          # human name, e.g. "time_grids"
    pass_name: str            # entry in PASS_ORDER
    writes: bool = True       # False when it only reads the column

    @property
    def rank(self) -> int:
        return _RANK.get(self.pass_name, len(PASS_ORDER))


@dataclass
class Overlap:
    """Two writers on one column, in the order they actually run."""

    table: str
    column: str
    earlier: str
    later: str
    note: str

    def __str__(self) -> str:
        return (f"[{self.table}.{self.column}] {self.later} runs after "
                f"{self.earlier}\n      {self.note}")


#: Declarations that write named columns of their own table, as
#: (schema key, label, whether the label carries the declaration's name, pass,
#: the fields that name the written columns).
_FIELD_WRITERS: Tuple[Tuple[str, str, bool, str, Tuple[str, ...]], ...] = (
    ("group_shares", "group_shares", False, "group_shares", ("measure", "group_column")),
    ("bitemporal", "bitemporal", True, "bitemporal",
     ("valid_from", "valid_to", "recorded_at", "superseded_at")),
    ("dag_edges", "dag_edges", True, "graphs", ("from_column", "to_column")),
    ("closures", "closure", True, "graphs",
     ("ancestor_column", "descendant_column", "depth_column")),
    ("graph_motifs", "graph_motifs", True, "graphs",
     ("from_column", "to_column", "label_column", "case_column", "flag_column")),
    ("event_logs", "event_log", True, "event_log",
     ("event_type_column", "event_time_column", "entity_key")),
    ("retention", "retention", False, "retention", ("cohort_key", "event_time")),
    ("late_arrivals", "late_arrivals", False, "late_arrival", ("ingest_time",)),
    ("time_grids", "time_grids", False, "time_grid", ("column",)),
    ("no_overlap", "no_overlap", False, "no_overlap", ("start", "end")),
    ("capacity", "capacity", False, "capacity", ("resource",)),
    ("missingness", "missingness", False, "missingness", ("column",)),
    ("outliers", "outliers", False, "outliers", ("column",)),
    ("typos", "typos", False, "typos", ("column",)),
    ("window_labels", "window_labels", False, "window_label", ("label_column",)),
)

_Raw = Tuple[Any, Any, str, str, bool]


def _specs(config: Any, key: str) -> List[Any]:
    return list(getattr(config, key, None) or [])


def _field_claims(config: Any) -> Iterator[_Raw]:
    for key, label, named, pass_name, fields in _FIELD_WRITERS:
        for spec in _specs(config, key):
            decl = f"{label} '{spec.name}'" if named else label
            for name in fields:
                yield spec.table, getattr(spec, name, None), decl, pass_name, True


def _column_claims(config: Any) -> Iterator[_Raw]:
    """Formulas, roll-ups and null rates declared on a column itself.

    A formula reading a roll-up, directly or through another formula, is
    computed again once the roll-ups have run, so it writes last in
    ``rollup_formula``.
    """
    late = _formulas_after_rollups(config)
    for table, columns in (getattr(config, "columns", None) or {}).items():
        for column in columns or []:
            params = column.distribution_params or {}
            if "formula" in params:
                pass_name = "rollup_formula" if (table, column.name) in late else "formula"
                yield table, column.name, "formula", pass_name, True
            if "rollup" in params:
                yield table, column.name, "rollup", "rollup", True
            if params.get("null_rate"):
                yield table, column.name, "null_rate", "null_rate", True


def _formulas_after_rollups(config: Any) -> set[tuple[str, str]]:
    """``(table, column)`` of each formula that reads a roll-up's target, directly or through another formula."""
    from misata.formulas import formula_references
    from misata.rollups import effective_rollups

    reached = {(s.parent_table, s.target_column) for s in effective_rollups(config)}
    if not reached:
        return set()
    refs = {(table, c.name): formula_references(str(c.distribution_params["formula"]))
            for table, columns in (getattr(config, "columns", None) or {}).items()
            for c in columns or [] if (c.distribution_params or {}).get("formula")}
    late: set[tuple[str, str]] = set()
    grew = True
    while grew:
        grew = False
        for key, (local, cross) in refs.items():
            if key not in late and ({(key[0], n) for n in local} | cross) & (reached | late):
                late.add(key)
                grew = True
    return late


def _table_claims(config: Any) -> Iterator[_Raw]:
    """Row constraints and SCD2 histories declared on a table."""
    for table in _specs(config, "tables"):
        for con in (getattr(table, "constraints", None) or []):
            for attr in ("column", "then_column", "column_a", "column_b"):
                yield (table.name, getattr(con, attr, None), f"constraint '{con.name}'",
                       "constraints", attr != "column_b")
        scd2 = getattr(table, "scd2", None)
        for key in ("valid_from", "valid_to", "current_flag") if scd2 else ():
            column = scd2.get(key) if isinstance(scd2, dict) else getattr(scd2, key, None)
            yield table.name, column, "scd2", "scd2", True


def _identity_claims(config: Any) -> Iterator[_Raw]:
    """Lifecycles, outcome curves, joint distributions, cascades and processes."""
    for lc in _specs(config, "lifecycles"):
        for column in [lc.state_column, *(getattr(st, "timestamp", None) for st in lc.states)]:
            yield lc.table, column, f"lifecycle '{lc.name}'", "lifecycle", True
    for curve in _specs(config, "outcome_curves"):
        if getattr(curve, "value_mode", None) != "count":
            yield curve.table, curve.column, "outcome_curve", "curve", True
        yield curve.table, curve.time_column, "outcome_curve", "curve", True
    for joint in _specs(config, "joint_distributions"):
        for column in joint.margins:
            yield joint.table, column, f"joint_distribution '{joint.name}'", "joint", True
    for event in _specs(config, "events"):
        for child, overrides in (event.propagate_to or {}).items():
            for column in overrides:
                yield child, column, f"cascade '{event.name}'", "cascade", True
    for process in _specs(config, "processes"):
        yield (process.cases_table, process.final_state_column, f"process '{process.name}'",
               "process", True)


def _dynamics_claims(config: Any) -> Iterator[_Raw]:
    """Containment moves and duplicated subsets.

    Containment of a moment a posted ledger reads runs before the ledger is
    posted (``posted_containment``) and reads its parent's span there.
    """
    from misata.intervals import posted_times

    posted = posted_times(config)
    for rel in _specs(config, "relationships"):
        if not (rel.parent_time and rel.child_time) or rel.child_time_table:
            continue
        link = f"{rel.parent_table}->{rel.child_table}"
        if (rel.child_table, rel.child_time) in posted:
            decl = f"{'parent_end' if rel.parent_end else 'parent_time'} {link}"
            yield rel.child_table, rel.child_time, decl, "posted_containment", True
            for column in (rel.parent_time, rel.parent_end):
                if column:
                    yield rel.parent_table, column, decl, "posted_containment", False
        elif rel.parent_end:
            yield rel.child_table, rel.child_time, f"parent_end {link}", "containment", True
    for spec in _specs(config, "duplicates"):
        for column in spec.subset or []:
            yield spec.table, column, "duplicates", "duplicates", True


def _stock_flow_claims(config: Any) -> Iterator[_Raw]:
    """Stock flows write their ledger columns; a posted ledger also writes each
    entity's balance and its fee rows, and reads the columns it posts from."""
    from misata.stockflow import read_columns, written_columns

    for spec in _specs(config, "stock_flows"):
        decl = f"stock_flow '{spec.table}'"
        for table, column, _ in written_columns(spec):
            yield table, column, decl, "stock_flow", True
        for table, column, _ in read_columns(spec):
            yield table, column, decl, "stock_flow", False


def _relationship_claims(config: Any) -> Iterator[_Raw]:
    """Parent columns a relationship reads, and child columns it sets, as its keys are drawn.

    ``filters`` decide which parents a child may point at and
    ``min_children_when`` which of them are owed children; both read the
    parent as it stands once its lifecycles have run. ``first_child`` writes
    the child's time and its declared columns as the key is drawn; the time
    is the parent's own, inside the parent's span, so the relationship's
    containment never moves it.
    """
    for rel in _specs(config, "relationships"):
        link = f"{rel.parent_table}->{rel.child_table}"
        for key in ("filters", "min_children_when"):
            for column in getattr(rel, key, None) or {}:
                yield rel.parent_table, column, f"{key} {link}", "lifecycle", False
        first = getattr(rel, "first_child", None) or {}
        for column in [rel.child_time, *first] if first else []:
            yield rel.child_table, column, f"first_child {link}", "columns", True


def _claims(config: Any) -> List[Claim]:
    """Every declaration's claim on a column, writers and readers alike."""
    sources = (_column_claims, _table_claims, _identity_claims, _field_claims,
               _dynamics_claims, _relationship_claims, _stock_flow_claims)
    return [Claim(table, column, decl, pass_name, writes)
            for source in sources
            for table, column, decl, pass_name, writes in source(config)
            if table and column]


def row_rewriters(config: Any, table: str) -> List[str]:
    """Declarations that replace whole rows of ``table`` after it is generated.

    Retention rebuilds its event table from the cohort curve, and duplicates
    without a ``subset`` copies every column outside its keys from one row
    onto another. Either can change any column, not only the ones it names.
    """
    out = ["retention" for spec in _specs(config, "retention") if spec.table == table]
    out += ["duplicates" for spec in _specs(config, "duplicates")
            if spec.table == table and not spec.subset]
    return list(dict.fromkeys(out))


def column_writers(config: Any, table: str) -> Dict[str, List[str]]:
    """Each column of ``table`` a declaration writes, with its writers in the order they run."""
    out: Dict[str, List[Claim]] = {}
    for claim in _claims(config):
        if claim.writes and claim.table == table:
            out.setdefault(claim.column, []).append(claim)
    return {column: list(dict.fromkeys(
                c.declaration for c in sorted(claims, key=lambda c: c.rank)))
            for column, claims in out.items()}


def writers_after(config: Any, table: str, column: str, pass_name: str) -> list[str]:
    """Declarations that write ``table.column`` in a pass running after ``pass_name``, in run order."""
    after = _RANK[pass_name]
    late = sorted((c for c in _claims(config)
                   if c.writes and (c.table, c.column) == (table, column) and c.rank > after),
                  key=lambda c: c.rank)
    return list(dict.fromkeys(c.declaration for c in late))


# Pairs worth a second look, with the sentence explaining what to check.
#
# These are stated as facts about ORDER, never as claims of breakage. A static
# reader cannot know whether the later pass happens to produce the same result:
# the first version of this file announced that three declared null rates "will
# not hold" on a schema where all three held exactly, because the rates had been
# chosen to agree with the lifecycle's weights. Report what is true (who writes
# last) and let the audit report what actually came out.
_DESTRUCTIVE: Dict[Tuple[str, str], str] = {
    ("null_rate", "lifecycle"):
        "the lifecycle writes this timestamp last, so the emitted null rate is "
        "whatever its state weights imply; the declared null_rate only holds if "
        "the two agree",
    ("constraints", "null_rate"):
        "null_rate runs after constraints and could undo a "
        "`when_then ... not_null`; the null pass skips the rows a when_then "
        "protects, and this check guards that protection",
    ("causality", "time_grid"):
        "a grid that moved a timestamp backwards would undo causality; "
        "TimeGrid is forward-only for exactly this reason",
    ("time_grid", "no_overlap"):
        "no_overlap moves intervals forward after the grid ran; a moved "
        "interval stays on the grid when the interval it follows ends on it",
    ("time_grid", "containment"):
        "containment moves a child's moment into its parent's span after the "
        "grid ran and picks a grid slot, so the grid holds unless the span "
        "has no slot",
    ("constraints", "formula"):
        "the formula runs again after constraints and recomputes every row of "
        "this column: a when_then that writes it is refused as "
        "when_then_on_formula, and an inequality on it never rewrites it but "
        "checks the formula's values, refusing generation as "
        "inequality_on_formula where the formula breaks it",
    ("formula", "missingness"):
        "if this column is an input to a formula, nulling it afterwards leaves "
        "the derived column computed from a value no longer present",
    ("rollup", "duplicates"):
        "a duplicates subset naming a column a roll-up totals is refused as "
        "duplicates_on_aggregate; without a subset the copies keep it as generated",
    ("curve", "duplicates"):
        "a duplicates subset naming a curve's value or time column is refused as "
        "duplicates_on_aggregate; without a subset the copies keep both as generated",
    ("rollup", "outliers"):
        "outliers are placed after the roll-up, so the parent total will not "
        "match unless the roll-up is recomputed",
    ("curve", "outliers"):
        "outliers are placed after the curve, so a period total will move",
    ("event_log", "retention"):
        "retention reassigns event ownership after the event log matched it to "
        "each entity's state; one of the two will not survive",
}


def find_overlaps(config: Any) -> List[Overlap]:
    """Columns two or more declarations write, in the order they run."""
    by_col: Dict[Tuple[str, str], List[Claim]] = {}
    for c in _claims(config):
        if c.writes:
            by_col.setdefault((c.table, c.column), []).append(c)

    out: List[Overlap] = []
    for (table, column), claims in sorted(by_col.items()):
        names = {c.declaration for c in claims}
        if len(names) < 2:
            continue
        claims.sort(key=lambda c: c.rank)
        for i in range(len(claims) - 1):
            a, b = claims[i], claims[i + 1]
            if a.declaration == b.declaration:
                continue
            note = _DESTRUCTIVE.get((a.pass_name, b.pass_name))
            out.append(Overlap(
                table=table, column=column,
                earlier=a.declaration, later=b.declaration,
                note=note or ("both write this column; the later one wins, "
                              "which may or may not be what was intended"),
            ))
    return out


def composition_report(config: Any) -> str:
    """A readable summary, for `misata lint` and for humans."""
    overlaps = find_overlaps(config)
    if not overlaps:
        return "No column is written by more than one declaration."
    risky = [o for o in overlaps
             if "may or may not be what was intended" not in o.note]
    lines = [f"{len(overlaps)} column(s) are written by more than one "
             f"declaration ({len(risky)} worth checking, because the later pass "
             f"decides the outcome):"]
    for i, o in enumerate(sorted(overlaps,
                                 key=lambda x: ("may or may not" in x.note,
                                                x.table, x.column)), 1):
        lines.append(f"  {i}. {o}")
    return "\n".join(lines)
