"""Answer keys for dbt models, written from a schema's declarations.

A known-answer test checks that a model computes the number the data was
declared to produce: monthly revenue, a churn rate, a channel's share. The
number comes from the declaration itself (an outcome curve's period totals, a
rate curve's anchors, a group share's split of a curve), so changing the
declaration and regenerating keeps the test true, and a model that computes
the number wrongly fails it.

:func:`answer_key` resolves a declaration to one row per period (and group),
each with the tolerance it holds to. :meth:`AnswerKey.seed_csv` renders the
rows as a dbt seed, and :meth:`AnswerKey.test_sql` renders a singular test
that returns every period where the model disagrees with the seed:

    ==============  ===================================  ==========================
    declaration     the seed holds, per period           tolerance
    ==============  ===================================  ==========================
    outcome curve   the declared total                   half a unit of the measure
    group shares    each group's declared share of it    half a unit of the measure
    rate curve      the declared rate                    one row: 1 / the period's
                                                         planned row count
    ==============  ===================================  ==========================

A declaration is named by the column it writes, ``table.column``, optionally
prefixed with its kind (``outcome_curve:orders.amount``) when two declarations
write the same column.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    import pandas as pd

    from misata.dbt import DbtProjectInfo
    from misata.schema import SchemaConfig

#: Grains an answer key can be written at, finest first.
GRAINS = ("day", "week", "month", "quarter", "year")

#: The first line of every test this module writes; a file that starts with
#: it may be rewritten without ``force``.
TEST_HEADER = "-- Written by `misata dbt-known-answer`"


class KnownAnswerError(ValueError):
    """The declaration cannot give an answer key as asked, and why."""


@dataclass(frozen=True)
class Declaration:
    """An outcome curve, rate curve or group share, named by the column it writes."""

    kind: str
    table: str
    column: str
    spec: Any

    @property
    def name(self) -> str:
        return f"{self.table}.{self.column}"

    @property
    def qualified(self) -> str:
        return f"{self.kind}:{self.name}"


@dataclass(frozen=True)
class AnswerRow:
    period: Any
    group: Optional[str]
    value: float
    tolerance: float


@dataclass
class AnswerKey:
    """The rows a model must reproduce, and how to compare them."""

    declaration: Declaration
    model: str
    column: str
    period_column: str
    grain: str
    group_column: Optional[str]
    rows: List[AnswerRow]
    decimals: int
    #: ``sum`` compares the model's per-period total; ``rate`` each row's value.
    measure: str = "sum"

    def seed_frame(self) -> "pd.DataFrame":
        import pandas as pd

        records = []
        for row in self.rows:
            record: Dict[str, Any] = {self.period_column: row.period.strftime("%Y-%m-%d")}
            if self.group_column:
                record[self.group_column] = row.group
            record[self.column] = (f"{row.value:.{self.decimals}f}" if self.measure == "sum"
                                   else repr(row.value))
            record["tolerance"] = repr(row.tolerance)
            records.append(record)
        return pd.DataFrame.from_records(records)

    def seed_csv(self) -> str:
        """The answer key as a dbt seed: one row per period (and group)."""
        text: str = self.seed_frame().to_csv(index=False, lineterminator="\n")
        return text

    def test_sql(self, seed_name: str, schema_file: str) -> str:
        """A singular dbt test that returns each period the model gets wrong."""
        group = self.group_column
        keys = ["period"] + (["grp"] if group else [])
        truncated = f"{{{{ dbt.date_trunc('{self.grain}', '{self.period_column}') }}}}"
        expected_group = (f"\n        cast({group} as {{{{ dbt.type_string() }}}}) as grp,"
                          if group else "")
        observed_group = (f"\n        cast({group} as {{{{ dbt.type_string() }}}}) as grp,"
                          if group else "")
        observed_value = f"sum({self.column})" if self.measure == "sum" else self.column
        group_by = (f"\n    group by {', '.join(str(i + 1) for i in range(len(keys)))}"
                    if self.measure == "sum" else "")
        join = " and ".join(f"observed.{k} = expected.{k}" for k in keys)
        what = {"outcome_curve": "outcome curve", "rate_curve": "rate curve",
                "group_shares": "group shares"}[self.declaration.kind]
        return f"""{TEST_HEADER} from {schema_file}; regenerate it rather than editing it.
-- Known answer: {self.model}.{self.column} per {self.grain}{f' and {group}' if group else ''}
-- equals the {what} declared on {self.declaration.name}, held in seed {seed_name}.
-- Each row returned is a {self.grain} where the model disagrees with the declaration.
with expected as (
    select
        cast({self.period_column} as date) as period,{expected_group}
        cast({self.column} as {{{{ dbt.type_float() }}}}) as expected,
        cast(tolerance as {{{{ dbt.type_float() }}}}) as tolerance
    from {{{{ ref('{seed_name}') }}}}
),
observed as (
    select
        cast({truncated} as date) as period,{observed_group}
        {observed_value} as observed
    from {{{{ ref('{self.model}') }}}}{group_by}
)
select {', '.join(f'expected.{k}' for k in keys)}, expected.expected, observed.observed
from expected
left join observed on {join}
where observed.observed is null
   or abs(observed.observed - expected.expected) > expected.tolerance
"""


# --------------------------------------------------------------------------- #
# Finding the declaration
# --------------------------------------------------------------------------- #


def declarations(schema: "SchemaConfig") -> List[Declaration]:
    """Every declaration an answer key can be written from."""
    out = [Declaration("outcome_curve", c.table, c.column, c)
           for c in getattr(schema, "outcome_curves", None) or []]
    out += [Declaration("rate_curve", r.table, r.column, r)
            for r in getattr(schema, "rate_curves", None) or []]
    out += [Declaration("group_shares", g.table, g.group_column, g)
            for g in getattr(schema, "group_shares", None) or []]
    return out


def find_declaration(schema: "SchemaConfig", name: str) -> Declaration:
    """The declaration ``name`` (``table.column`` or ``kind:table.column``) names."""
    kind, _, bare = name.rpartition(":")
    kind = {"outcome_curves": "outcome_curve", "rate_curves": "rate_curve",
            "group_share": "group_shares"}.get(kind, kind)
    found = [d for d in declarations(schema)
             if d.name == bare and (not kind or d.kind == kind)]
    if len(found) == 1:
        return found[0]
    available = ", ".join(d.qualified for d in declarations(schema)) or "none"
    if not found:
        raise KnownAnswerError(f"No outcome curve, rate curve or group share writes {name}. "
                               f"Declarations: {available}.")
    raise KnownAnswerError(f"{name} names {len(found)} declarations; prefix the kind: "
                           f"{', '.join(d.qualified for d in found)}.")


# --------------------------------------------------------------------------- #
# Periods
# --------------------------------------------------------------------------- #


def grain_start(ts: Any, grain: str) -> "pd.Timestamp":
    """The first instant of the ``grain`` period containing ``ts`` (weeks start Monday)."""
    import pandas as pd

    day = pd.Timestamp(ts).normalize()
    if grain == "week":
        return day - pd.Timedelta(days=day.weekday())
    if grain == "month":
        return day.replace(day=1)
    if grain == "quarter":
        return day.replace(month=3 * ((day.month - 1) // 3) + 1, day=1)
    if grain == "year":
        return day.replace(month=1, day=1)
    return day


def grain_end(start: "pd.Timestamp", grain: str) -> "pd.Timestamp":
    import pandas as pd

    step = {"day": pd.DateOffset(days=1), "week": pd.DateOffset(days=7),
            "month": pd.DateOffset(months=1), "quarter": pd.DateOffset(months=3),
            "year": pd.DateOffset(years=1)}[grain]
    end: pd.Timestamp = start + step
    return end


Window = Tuple[Any, Any, Optional[str], float]


def _by_grain(windows: List[Window], grain: str) -> Dict[Tuple[Any, Optional[str]], float]:
    """Declared totals summed into whole ``grain`` periods.

    Refused when a declared period straddles two of them, or when one is only
    partly declared: the model's total for it would include undeclared rows.
    """
    import pandas as pd

    totals: Dict[Tuple[Any, Optional[str]], float] = {}
    covered: Dict[Tuple[Any, Optional[str]], Any] = {}
    for start, end, group, value in windows:
        period = grain_start(start, grain)
        if grain_start(pd.Timestamp(end) - pd.Timedelta(microseconds=1), grain) != period:
            raise KnownAnswerError(
                f"The declared period {pd.Timestamp(start).date()} to {pd.Timestamp(end).date()} "
                f"spans more than one {grain}; choose a coarser --grain.")
        totals[(period, group)] = totals.get((period, group), 0.0) + value
        covered[(period, group)] = covered.get((period, group), pd.Timedelta(0)) + (
            pd.Timestamp(end) - pd.Timestamp(start))
    for (period, group), length in covered.items():
        if length != grain_end(period, grain) - period:
            raise KnownAnswerError(
                f"The declaration covers only part of the {grain} starting {period.date()}; "
                f"the model's total for it would include undeclared rows. Choose a finer "
                f"--grain.")
    return totals


# --------------------------------------------------------------------------- #
# Answer keys per declaration kind
# --------------------------------------------------------------------------- #


def _resolved_curve(schema: "SchemaConfig", curve: Any) -> Any:
    from misata.engines import FactEngine

    engine = FactEngine()
    if not engine.curve_has_exact_targets(curve):
        raise KnownAnswerError(
            f"The outcome curve on {curve.table}.{curve.column} declares relative values, "
            f"so its totals are not known before generation. Declare absolute targets "
            f"(value_mode: absolute) to write an answer key from it.")
    return engine._resolve_curve(curve, schema.get_columns(curve.table))


def _curve_windows(schema: "SchemaConfig", decl: Declaration) -> Tuple[List[Window], int]:
    from misata.shares import measure_decimals

    resolved = _resolved_curve(schema, decl.spec)
    decimals = (0 if decl.spec.value_mode == "count"
                else measure_decimals(schema, decl.table, decl.column))
    windows: List[Window] = [(b.start, b.end, None, float(t))
                             for b, t in zip(resolved.buckets, resolved.targets, strict=True)]
    return windows, decimals


def _share_windows(schema: "SchemaConfig", decl: Declaration) -> Tuple[List[Window], int]:
    from misata.shares import declared_group_targets, measure_decimals

    per_bucket = declared_group_targets(decl.spec, schema)
    if not per_bucket:
        raise KnownAnswerError(
            f"The group shares on {decl.name} split a total that is not declared. Declare "
            f"an outcome curve with absolute targets on {decl.table}.{decl.spec.measure} "
            f"to write an answer key from them.")
    windows: List[Window] = [(start, end, str(label), float(value))
                             for start, end, targets in per_bucket
                             for label, value in targets.items()]
    return windows, measure_decimals(schema, decl.table, decl.spec.measure)


def _sum_rows(schema: "SchemaConfig", decl: Declaration, grain: str,
              tolerance: Optional[float]) -> Tuple[List[AnswerRow], int]:
    windows, decimals = (_share_windows if decl.kind == "group_shares"
                         else _curve_windows)(schema, decl)
    half_unit = 0.5 * 10 ** -decimals
    rows = [AnswerRow(period.date(), group, round(value, decimals),
                      tolerance if tolerance is not None else half_unit)
            for (period, group), value in sorted(_by_grain(windows, grain).items(),
                                                 key=lambda kv: (kv[0][0], str(kv[0][1])))]
    return rows, decimals


def _planned_counts(schema: "SchemaConfig", table: str) -> Dict[Tuple[Any, Any], int]:
    """Rows per declared period of ``table``, from the fact engine's exact plan."""
    from misata.engines import FactEngine

    engine = FactEngine()
    curves = [c for c in schema.outcome_curves
              if c.table == table and engine.curve_has_exact_targets(c)]
    table_cfg = schema.get_table(table)
    plan = (engine.build_plan(table_cfg, schema.get_columns(table), curves)
            if curves and table_cfg is not None else None)
    if plan is None:
        return {}
    return {(b.start, b.end): int(n) for b, n in zip(plan.buckets, plan.row_counts, strict=True)}


def _rate_rows(schema: "SchemaConfig", decl: Declaration, grain: str,
               tolerance: Optional[float]) -> List[AnswerRow]:
    from misata.evalpack import rate_anchors

    counts = _planned_counts(schema, decl.table)
    rows = []
    for anchor in rate_anchors(schema):
        if anchor.rate_curve is not decl.spec:
            continue
        period = grain_start(anchor.start, grain)
        if period != anchor.start or grain_end(period, grain) != anchor.end:
            raise KnownAnswerError(
                f"The rate on {decl.name} is declared per {anchor.period} window; a rate "
                f"cannot be summed into another grain, so use --grain month.")
        n = counts.get((anchor.start, anchor.end))
        if tolerance is None and not n:
            raise KnownAnswerError(
                f"The row count of {decl.table} in {anchor.period} is not declared, so how "
                f"close a rate can come to {anchor.rate} is unknown. Declare an outcome curve "
                f"with absolute targets on {decl.table}, or pass --tolerance.")
        rows.append(AnswerRow(period.date(), None, anchor.rate,
                              tolerance if tolerance is not None else 1.0 / float(n or 1)))
    if not rows:
        raise KnownAnswerError(f"The rate curve on {decl.name} has no anchor whose window "
                               f"can be resolved.")
    return rows


def answer_key(
    schema: "SchemaConfig",
    declaration: str,
    *,
    model: str,
    column: str,
    grain: Optional[str] = None,
    period_column: Optional[str] = None,
    group_column: Optional[str] = None,
    tolerance: Optional[float] = None,
) -> AnswerKey:
    """The answer key a declaration implies for one model column.

    Args:
        schema:        The schema the data is generated from.
        declaration:   ``table.column`` the declaration writes, or
                       ``kind:table.column``.
        model:         The dbt model whose output is checked.
        column:        The model column holding the measure (a sum, or a rate).
        grain:         Period of the key; defaults to the declaration's own.
                       Totals sum into a coarser grain made of whole periods.
        period_column: The model column holding the period; defaults to the grain.
        group_column:  The model column holding a group share's group; defaults
                       to the declaration's group column.
        tolerance:     Overrides each row's tolerance.

    Raises:
        KnownAnswerError: The declaration does not exist, or cannot give an
            exact answer at this grain.
    """
    decl = find_declaration(schema, declaration)
    grain = grain or str(getattr(decl.spec, "time_unit", "month"))
    if grain not in GRAINS:
        raise KnownAnswerError(f"--grain must be one of {', '.join(GRAINS)}, not {grain!r}.")
    if decl.kind == "rate_curve":
        rows, decimals, measure = _rate_rows(schema, decl, grain, tolerance), 6, "rate"
    else:
        (rows, decimals), measure = _sum_rows(schema, decl, grain, tolerance), "sum"
    return AnswerKey(
        declaration=decl, model=model, column=column,
        period_column=period_column or grain, grain=grain,
        group_column=(group_column or decl.column) if decl.kind == "group_shares" else None,
        rows=rows, decimals=decimals, measure=measure,
    )


# --------------------------------------------------------------------------- #
# Writing into a dbt project
# --------------------------------------------------------------------------- #


def _ours(path: Path) -> bool:
    try:
        return path.read_text(encoding="utf-8").startswith(TEST_HEADER)
    except OSError:
        return False


def answer_key_paths(project: "DbtProjectInfo", name: str) -> Tuple[Path, Path]:
    """Where the seed and the singular test named ``name`` go in the project."""
    tests_dir = project.project_root / (project.test_paths[0] if project.test_paths
                                        else Path("tests"))
    return project.seeds_dir_abs / f"{name}.csv", tests_dir / f"assert_{name}.sql"


def write_answer_key(key: AnswerKey, project: "DbtProjectInfo", *, name: str,
                     schema_file: str, force: bool = False) -> Tuple[Path, Path]:
    """Write the seed and the singular test; returns their paths.

    Files this command wrote before are rewritten. Any other file at either
    path is kept unless ``force`` is true.

    Raises:
        FileExistsError: A file Misata did not write is in the way.
    """
    seed, test = answer_key_paths(project, name)
    regenerating = _ours(test)
    in_the_way = [p for p in (seed, test) if p.exists() and not regenerating]
    if in_the_way and not force:
        raise FileExistsError(
            f"{', '.join(str(p) for p in in_the_way)} exists and was not written by "
            f"misata dbt-known-answer; pass --force to replace it, or --name to choose "
            f"another name.")
    seed.parent.mkdir(parents=True, exist_ok=True)
    test.parent.mkdir(parents=True, exist_ok=True)
    seed.write_text(key.seed_csv(), encoding="utf-8")
    test.write_text(key.test_sql(name, schema_file), encoding="utf-8")
    return seed, test
