"""Declared constraints, row rules, formulas, ledgers and state machines.

:class:`ConstraintsMixin` makes a batch satisfy what the schema declares
about its rows: unique combinations, ``when``/``then`` rules, inequalities
and ranges between columns, balanced ledgers, state machines, ``null_if``
and formula columns. It also names the columns a declaration owns, which
noise and other passes must leave alone.
"""

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from misata.exceptions import ConformanceWarning, warn
from misata.schema import Column
from misata.simulator._helpers import _null_column
from misata.simulator._host import SimulatorHost


def _as_declared_integer(values: Any) -> Any:
    """A formula's whole-number result as integers, for a column declared ``int``.

    ``floor(seats * share)`` computes in floating point; a column declared
    ``int`` holds the integers it stands for. A result with a fractional or
    non-finite value is left as computed.
    """
    array = np.asarray(values)
    if array.dtype.kind != "f" or not len(array) or not np.isfinite(array).all():
        return values
    if not np.array_equal(array, np.floor(array)):
        return values
    return array.astype("int64")


class ConstraintsMixin(SimulatorHost):
    """Row-level declarations for :class:`~misata.simulator.DataSimulator`."""

    def _get_formula_columns(self, table_name: str) -> set[str]:
        """Return derived formula columns that should stay protected."""
        return {
            column.name
            for column in self.config.get_columns(table_name)
            if column.distribution_params.get("formula")
        }

    def _declared_value_columns(self, table_name: str) -> set[str]:
        """Columns whose values or ordering the schema states: declared
        choices or shares, and correlation targets. Realism passes may read
        these but must not change which values they hold."""
        out = set()
        for c in self.config.get_columns(table_name):
            p = c.distribution_params or {}
            if p.get("choices") or p.get("probabilities") or p.get("values"):
                out.add(c.name)
        table = self.config.get_table(table_name)
        for spec in (getattr(table, "correlations", None) or []):
            out.update(str(spec.get(k)) for k in ("col_a", "col_b") if spec.get(k))
        return out

    def _get_protected_generation_columns(self, table_name: str, table: Any) -> set[str]:
        """Columns that coherence/workflows should avoid mutating."""
        protected = set()
        for relationship in self.config.relationships:
            if relationship.parent_table == table_name:
                protected.add(relationship.parent_key)
            if relationship.child_table == table_name:
                protected.add(relationship.child_key)

        for curve in getattr(self.config, "outcome_curves", []):
            if getattr(curve, "table", None) != table_name:
                continue
            protected.add(curve.column)
            protected.add(curve.time_column)

        for constraint in getattr(table, "constraints", []):
            protected.update(constraint.group_by)
            if constraint.column:
                protected.add(constraint.column)

        protected.update(self._get_formula_columns(table_name))

        # A column with user-declared templates or an explicit coupling is a
        # declaration, not a draw — realism passes must not regenerate it.
        for column in self.config.get_columns(table_name):
            params = column.distribution_params or {}
            if params.get("templates") or params.get("template"):
                protected.add(column.name)
            if params.get("depends_on") and params.get("mapping"):
                protected.add(column.name)
        return protected

    def apply_constraints(self, df: pd.DataFrame, table: Any) -> pd.DataFrame:
        """
        Apply business rule constraints to generated data.

        Args:
            df: DataFrame batch to constrain
            table: Table definition containing constraints

        Returns:
            Constrained DataFrame
        """
        if not hasattr(table, 'constraints') or not table.constraints:
            return df

        for constraint in table.constraints:
            df = self._apply_single_constraint(df, constraint)

        return df

    def _apply_single_constraint(self, df: pd.DataFrame, constraint: Any) -> pd.DataFrame:
        """Apply a single constraint to the DataFrame."""

        # Validate required columns exist
        for col in constraint.group_by:
            if col not in df.columns:
                warn(f"Constraint '{constraint.name}': Column '{col}' not found. Skipping.", ConformanceWarning)
                return df

        if constraint.column and constraint.column not in df.columns:
            warn(f"Constraint '{constraint.name}': Target column '{constraint.column}' not found. Skipping.", ConformanceWarning)
            return df

        if constraint.type == "max_per_group":
            # Cap values per group (e.g., max 8 hours per employee per day)
            if constraint.action == "cap":
                # Simple cap: clip the value column
                df[constraint.column] = df.groupby(constraint.group_by)[constraint.column].transform(
                    lambda x: x.clip(upper=constraint.value)
                )
            elif constraint.action == "redistribute":
                # More complex: redistribute excess across the group
                # For now, just cap
                df[constraint.column] = df.groupby(constraint.group_by)[constraint.column].transform(
                    lambda x: x.clip(upper=constraint.value)
                )

        elif constraint.type == "sum_limit":
            # Limit sum per group (e.g., max 8 total hours per employee per day across projects)
            df = self._apply_sum_limit(df, constraint)

        elif constraint.type == "unique_combination":
            # Ensure unique combinations (e.g., one timesheet per employee-project-date)
            if constraint.action == "drop":
                df = self._unique_combination(df, list(constraint.group_by))

        elif constraint.type == "min_per_group":
            # Floor values per group
            if constraint.action == "cap":
                df[constraint.column] = df.groupby(constraint.group_by)[constraint.column].transform(
                    lambda x: x.clip(lower=constraint.value)
                )

        elif constraint.type == "inequality":
            # Row-level ordering rule: column_a OP column_b (e.g. end_date >= start_date).
            df = self._apply_inequality_constraint(df, constraint)

        elif constraint.type == "col_range":
            # Row-level bound: low_column <= column <= high_column (e.g. bid <= sale <= list).
            df = self._apply_col_range_constraint(df, constraint)

        elif constraint.type == "when_then":
            # Conditional implication: a status gates its dependent columns.
            df = self._apply_when_then(df, constraint)

        # lte_parent / sum_lte_parent are cross-table: they need the parent
        # materialised and run in the post-generation pass (generate_all),
        # not here where only one table's batch is visible. balanced_ledger
        # balances whole entries, whose lines can fall in different batches,
        # so it runs in _whole_table_rules.

        return df

    @staticmethod
    def _apply_sum_limit(df: pd.DataFrame, constraint: Any) -> pd.DataFrame:
        """Scale each group over ``constraint.value`` down to it, never a rounding error above.

        Scaling by ``value / total`` can leave the scaled sum a last bit over
        the limit, so a group still over is scaled again by the next float
        below its ratio until none is.
        """
        column, limit = constraint.column, constraint.value
        for _ in range(8):
            totals = df.groupby(constraint.group_by)[column].transform("sum")
            over = totals > limit
            if not over.any():
                break
            scale = np.nextafter((limit / totals[over]).to_numpy(dtype=float), 0.0)
            df.loc[over, column] = df.loc[over, column] * scale
        return df

    def _whole_table_rules(self, table_name: str, df: pd.DataFrame) -> pd.DataFrame:
        """Re-assert composite keys and column-to-column rules over the
        concatenated table, and balance ledgers: batches are each valid, the
        union may not be, and a journal entry's lines can span batches."""
        table = self.config.get_table(table_name)
        for c in (table.constraints or []):
            if c.type == "unique_combination":
                df = self._renumber_whole_table(df, list(c.group_by), table_name)
            elif c.type == "inequality":
                df = self._apply_inequality_constraint(df, c)
            elif c.type == "balanced_ledger":
                df = self._apply_balanced_ledger(df, c)
        return df.reset_index(drop=True)

    def _renumber_whole_table(self, df: pd.DataFrame, cols: list[str],
                              table_name: str) -> pd.DataFrame:
        """:meth:`_unique_combination` over the whole table, formulas following the numbers.

        A group whose rows fell in different batches is numbered again here,
        after each batch's formulas ran, so a formula reading the number (a
        journal line's side from its line number) is evaluated again on the
        rows whose combination changed. A formula value a later pass blanked
        stays blank.
        """
        position = "__misata_row__"
        numbered = self._unique_combination(df.assign(**{position: np.arange(len(df))}),
                                            cols, table_name)
        rows = numbered.pop(position).to_numpy()
        kept = [c for c in cols if c in df.columns]
        changed = ~(numbered[kept].reset_index(drop=True)
                    .eq(df[kept].iloc[rows].reset_index(drop=True))).all(axis=1).to_numpy()
        formulas = [c.name for c in self.config.get_columns(table_name)
                    if c.distribution_params.get("formula") and c.name in numbered.columns]
        if not changed.any() or not formulas:
            return numbered
        derived = self._apply_formula_columns(numbered.copy(), table_name)
        for name in formulas:
            redo = changed & numbered[name].notna().to_numpy()
            numbered.loc[redo, name] = derived.loc[redo, name]
        return numbered

    def _unique_combination(self, df: pd.DataFrame, cols: List[str],
                            table_name: Optional[str] = None) -> pd.DataFrame:
        """Make ``cols`` unique together. When one of them is a plain integer
        sequence (``line_no``, ``seq``, ``version``), number it within its
        group instead, the way real line numbers work, so no row is lost;
        otherwise drop the repeats."""
        cols = [c for c in cols if c in df.columns]
        if not cols or not df.duplicated(cols).any():
            return df
        seq = [c for c in cols if pd.api.types.is_integer_dtype(df[c])
               and not (c == "id" or c.endswith("_id") or c.endswith("id"))]
        if len(seq) == 1 and len(cols) > 1:
            c = seq[0]
            others = [x for x in cols if x != c]
            params = {}
            if table_name:
                params = next((col.distribution_params or {} for col in self.config.get_columns(table_name)
                               if col.name == c), {})
            lo = params.get("min", 1)
            start = int(lo) if lo is not None and lo >= 0 else 1
            df[c] = (df.groupby(others, sort=False).cumcount() + max(start, 1)).astype(df[c].dtype)
            hi = params.get("max")
            if hi is not None:
                # a group longer than the sequence allows loses its tail rows
                df = df[df[c] <= hi]
            return df.drop_duplicates(subset=cols, keep="first").reset_index(drop=True)
        return df.drop_duplicates(subset=cols, keep="first").reset_index(drop=True)

    def _apply_when_then(self, df: pd.DataFrame, constraint: Any) -> pd.DataFrame:
        """Enforce ``when <condition> then <rule on another column>``.

        The audit side (_detect_status_gating) has always been able to SEE an
        active subscription carrying a cancellation date; this is the
        generation side actually preventing it. Semantics:

        - then="null":      force then_column to NULL where the condition holds.
        - then="not_null":  fill missing values there — with then_value when
          given, else by sampling the column's own non-null values, so fills
          follow the column's real distribution instead of a constant.
        - then="set":       write then_value outright where the condition holds.
        """
        wc, tc = constraint.when_column, constraint.then_column
        if not wc or not tc or constraint.then is None:
            warn(f"Constraint '{constraint.name}': when_then needs "
                          "when_column, then_column and then. Skipping.",
            ConformanceWarning,)
            return df
        if wc not in df.columns or tc not in df.columns:
            warn(f"Constraint '{constraint.name}': column '{wc}' or "
                          f"'{tc}' not found. Skipping.",
            ConformanceWarning,)
            return df

        col = df[wc]
        wv = constraint.when_value
        op = constraint.when_op
        if op == "==":
            mask = col == wv
        elif op == "!=":
            mask = col != wv
        elif op == "in":
            mask = col.isin(wv if isinstance(wv, (list, tuple, set)) else [wv])
        elif op == "not_in":
            mask = ~col.isin(wv if isinstance(wv, (list, tuple, set)) else [wv])
        elif op in (">", ">=", "<", "<="):
            import operator as _op
            ops = {">": _op.gt, ">=": _op.ge, "<": _op.lt, "<=": _op.le}
            mask = ops[op](col, wv)
        else:  # unreachable given the Literal, kept for dict-schema laxity
            return df
        mask = mask.fillna(False)
        if not mask.any():
            return df

        if constraint.then == "null":
            # Object/dtype-safe null: datetimes get NaT, everything else NaN.
            if pd.api.types.is_datetime64_any_dtype(df[tc]):
                df.loc[mask, tc] = pd.NaT
            else:
                if pd.api.types.is_integer_dtype(df[tc]):
                    df[tc] = df[tc].astype("float64")
                df.loc[mask, tc] = np.nan
        elif constraint.then == "not_null":
            need = mask & df[tc].isna()
            if need.any():
                if constraint.then_value is not None:
                    df.loc[need, tc] = constraint.then_value
                else:
                    pool = df.loc[~df[tc].isna(), tc]
                    if len(pool):
                        df.loc[need, tc] = self.rng.choice(
                            pool.to_numpy(), size=int(need.sum()))
                    else:
                        warn(
                            f"Constraint '{constraint.name}': then=not_null has no "
                            f"non-null values in '{tc}' to sample and no then_value; "
                            "those rows stay null.",
                            ConformanceWarning,)
        elif constraint.then == "set":
            df.loc[mask, tc] = constraint.then_value
        return df

    def _apply_balanced_ledger(self, df: pd.DataFrame, constraint: Any) -> pd.DataFrame:
        """Force every journal entry to balance: sum(debit) == sum(credit).

        Real ledgers obey this to the cent; independently drawn debit/credit
        columns never do. Approach, per group:

        1. Make each line one-sided. Whichever of (debit, credit) is larger is
           kept; the other is zeroed. A ledger line is a debit or a credit,
           not both.
        2. Pick a shared entry total T (the max of the two side-sums, so no
           line has to grow past the data's own scale by much) and rescale the
           debit lines to sum to T and the credit lines to sum to T.
        3. Rounding to ``decimals`` leaves a residual on each side; absorb it
           into that side's largest line so both sides equal T exactly.

        An entry whose lines are all on one side has half of them moved to
        the other. An entry with a single line cannot balance, so that line
        is moved into an entry with two or more; declaring ``min_children: 2``
        on the entry relationship means no entry is left with fewer than two.
        Runs over the whole table, so an entry's lines are never split.
        """
        debit_col = getattr(constraint, "debit_column", None)
        credit_col = getattr(constraint, "credit_column", None)
        group_by = constraint.group_by
        decimals = int(getattr(constraint, "decimals", 2) or 2)

        for col in (debit_col, credit_col):
            if not col or col not in df.columns:
                warn(
                    f"Constraint '{constraint.name}': balanced_ledger needs "
                    f"debit_column and credit_column present. Skipping.",
                    ConformanceWarning,
                )
                return df
        if not group_by:
            warn(
                f"Constraint '{constraint.name}': balanced_ledger needs group_by "
                f"(the journal-entry key). Skipping.",
                ConformanceWarning,
            )
            return df

        d = df[debit_col].fillna(0.0).to_numpy(dtype=float).copy()
        c = df[credit_col].fillna(0.0).to_numpy(dtype=float).copy()

        # Step 1: one-sided lines. Ties (equal or both zero) become debits.
        is_credit = c > d
        d[is_credit] = 0.0
        c[~is_credit] = 0.0
        # A line with nothing on it would make an entry unbalanceable on that
        # side; give it a nominal debit so every line carries a value.
        empty = (d == 0.0) & (c == 0.0)
        d[empty] = 1.0

        single = len(group_by) == 1
        gseries = df[group_by[0]] if single else pd.MultiIndex.from_frame(df[group_by])
        gcodes, guniques = pd.factorize(gseries)

        # A double-entry transaction needs at least two lines. Reassign any
        # single-line group into a group that has room, rewriting the entry
        # key in-place so referential integrity survives and no line ever ends
        # up carrying both a debit and a credit.
        counts = np.bincount(gcodes, minlength=len(guniques)) if len(gcodes) else np.array([])
        lone = [g for g in range(len(counts)) if counts[g] == 1]
        hosts = [g for g in range(len(counts)) if counts[g] >= 2]
        if lone and hosts:
            key_col = group_by[0] if single else None
            for i, g in enumerate(lone):
                host = hosts[i % len(hosts)]
                row = int(np.where(gcodes == g)[0][0])
                gcodes[row] = host
                if single:
                    df.iloc[row, df.columns.get_loc(key_col)] = guniques[host]
                else:
                    for j, col in enumerate(group_by):
                        df.iloc[row, df.columns.get_loc(col)] = guniques[host][j]

        for g in range(gcodes.max() + 1 if len(gcodes) else 0):
            idx = np.where(gcodes == g)[0]
            if idx.size == 0:
                continue
            di = idx[d[idx] > 0]
            ci = idx[c[idx] > 0]
            # If a side is empty, split the present side into two sides. With
            # the lone-line repair above, every group here has >= 2 lines.
            if di.size == 0 or ci.size == 0:
                present = di if di.size else ci
                half = present[: max(1, present.size // 2)]
                if di.size == 0:
                    d[half], c[half] = c[half], 0.0
                else:
                    c[half], d[half] = d[half], 0.0
                di = idx[d[idx] > 0]
                ci = idx[c[idx] > 0]

            sd, sc = d[di].sum(), c[ci].sum()
            t = max(sd, sc)
            if sd > 0:
                d[di] = d[di] * (t / sd)
            if sc > 0:
                c[ci] = c[ci] * (t / sc)
            d[di] = np.round(d[di], decimals)
            c[ci] = np.round(c[ci], decimals)
            t_round = round(float(t), decimals)
            # Absorb rounding residual into the largest line on each side.
            d[di[np.argmax(d[di])]] += round(t_round - d[di].sum(), decimals)
            c[ci[np.argmax(c[ci])]] += round(t_round - c[ci].sum(), decimals)

        df[debit_col] = np.round(d, decimals)
        df[credit_col] = np.round(c, decimals)
        return df

    # Comparison operators reachable from inequality/col_range constraints.
    _OPS = {
        ">":  lambda a, b: a > b,
        ">=": lambda a, b: a >= b,
        "<":  lambda a, b: a < b,
        "<=": lambda a, b: a <= b,
    }

    def _apply_inequality_constraint(self, df: pd.DataFrame, constraint: Any) -> pd.DataFrame:
        """Enforce ``column_a <op> column_b`` on every row.

        action="drop" removes violating rows; action="cap" snaps column_a onto
        column_b so the inequality holds (works for numeric and datetime columns).
        Rows where either side is null are left untouched — the rule only governs
        fully-populated pairs.
        """
        a, b, op = constraint.column_a, constraint.column_b, constraint.operator
        if not a or not b or op not in self._OPS:
            warn(f"Constraint '{constraint.name}': needs column_a, column_b and a valid operator. Skipping.", ConformanceWarning)
            return df
        if a not in df.columns or b not in df.columns:
            warn(f"Constraint '{constraint.name}': column '{a}' or '{b}' not found. Skipping.", ConformanceWarning)
            return df

        col_a, col_b = df[a], df[b]
        both_present = col_a.notna() & col_b.notna()
        satisfied = self._OPS[op](col_a, col_b)
        violating = both_present & ~satisfied
        if not violating.any():
            return df

        if constraint.action == "drop":
            return df.loc[~violating].reset_index(drop=True)
        # A formula owns its column: the rule checks the formula's values
        # (_check_formula_inequalities) and never rewrites them.
        if a in self._get_formula_columns(self._table_of(df, constraint)):
            return df

        # cap (default): move column_a to the right side of column_b by a gap
        # drawn from the rows that already satisfy the rule, so the repaired
        # rows keep the column's real spread (a stay of a few nights, not a
        # pile of zero-length stays). A strict operator never lands on the
        # edge: the gap is at least one step (a day, a unit, a cent).
        df.loc[violating, a] = self._repair_inequality(col_a, col_b, satisfied & both_present,
                                                       violating, op)
        return df

    def _table_of(self, df: pd.DataFrame, constraint: Any) -> str:
        """The table that declares ``constraint``."""
        return next((t.name for t in self.config.tables
                     if any(c is constraint for c in (t.constraints or []))), "")

    def _check_formula_inequalities(self, df: pd.DataFrame, table: Any) -> pd.DataFrame:
        """Refuse the schema where a formula's values break an inequality on its column.

        A formula column is computed on every row and the inequality never
        rewrites it, so a row the formula puts on the wrong side means the two
        declarations cannot both hold.
        """
        from misata.errors import InfeasibleSchema
        from misata.feasibility import Conflict

        formulas = {c.name: c.distribution_params["formula"]
                    for c in self.config.get_columns(table.name)
                    if c.distribution_params.get("formula")}
        conflicts = []
        for rule in table.constraints or []:
            a, b, op = rule.column_a, rule.column_b, rule.operator
            if (rule.type != "inequality" or rule.action == "drop" or op not in self._OPS
                    or a not in formulas or b not in df.columns):
                continue
            pair = df[a].notna() & df[b].notna()
            broken = int((pair & ~self._OPS[op](df[a], df[b])).sum())
            if not broken:
                continue
            where = f"{table.name}.{a}"
            conflicts.append(Conflict(
                kind="inequality_on_formula", where=where,
                declarations=[f"constraint '{rule.name}' ({a} {op} {b})",
                              f"{where} formula: {formulas[a]}"],
                arithmetic=(f"the formula gives {broken} of {int(pair.sum())} rows a {a} "
                            f"that breaks {a} {op} {b}, and the formula's value is final"),
                remedy=(f"change the formula so it satisfies {a} {op} {b} (for example with "
                        f"min(...) or where(...)), or drop the constraint")))
        if conflicts:
            raise InfeasibleSchema(conflicts)
        return df

    def _repair_inequality(self, col_a: pd.Series, col_b: pd.Series, ok: pd.Series,
                           bad: pd.Series, op: str) -> np.ndarray:
        is_time = pd.api.types.is_datetime64_any_dtype(col_b)
        is_int = pd.api.types.is_integer_dtype(col_b) and pd.api.types.is_integer_dtype(col_a)
        b_bad = col_b[bad]
        if is_time:
            gaps = (col_a[ok] - col_b[ok]).abs().dt.total_seconds().to_numpy()
            dates_only = bool((col_b.dropna().dt.normalize() == col_b.dropna()).all())
            step = 86400.0 if dates_only else 1.0
        else:
            gaps = (pd.to_numeric(col_a[ok]) - pd.to_numeric(col_b[ok])).abs().to_numpy(dtype=float)
            step = 1.0 if is_int else 0.01
        gaps = gaps[gaps > 0] if op in (">", "<") else gaps
        n = int(bad.sum())
        if len(gaps):
            g = self.rng.choice(gaps, n)
        else:
            g = np.zeros(n)
        if op in (">", "<"):
            g = np.maximum(g, step)
        sign = 1.0 if op in (">", ">=") else -1.0
        if is_time:
            if step == 86400.0:
                g = np.ceil(g / 86400.0) * 86400.0
            return (b_bad + pd.to_timedelta(sign * g, unit="s")).to_numpy()
        out = pd.to_numeric(b_bad).to_numpy(dtype=float) + sign * g
        # Stay inside the range column_a was generated in (a sale price never
        # goes negative to sit below its list price); where that range leaves
        # no room, fall back to the boundary itself.
        a_vals = pd.to_numeric(col_a, errors="coerce").dropna()
        if len(a_vals):
            lo, hi = float(a_vals.min()), float(a_vals.max())
            clipped = np.clip(out, lo, hi)
            bb = pd.to_numeric(b_bad).to_numpy(dtype=float)
            ok_after = {">": clipped > bb, ">=": clipped >= bb, "<": clipped < bb, "<=": clipped <= bb}[op]
            edge = bb + sign * (step if op in (">", "<") else 0.0)
            out = np.where(ok_after, clipped, edge)
        return np.round(out).astype(col_a.dtype) if is_int else out

    def _apply_col_range_constraint(self, df: pd.DataFrame, constraint: Any) -> pd.DataFrame:
        """Enforce ``low_column <= column <= high_column`` on every row.

        action="cap" (default) clips the middle column into the row's bounds;
        action="drop" removes rows that fall outside. Null bounds or values are
        left untouched.
        """
        col = constraint.column
        low, high = constraint.low_column, constraint.high_column
        if not col or not low or not high:
            warn(f"Constraint '{constraint.name}': needs column, low_column and high_column. Skipping.", ConformanceWarning)
            return df
        for c in (col, low, high):
            if c not in df.columns:
                warn(f"Constraint '{constraint.name}': column '{c}' not found. Skipping.", ConformanceWarning)
                return df

        mid, lo, hi = df[col], df[low], df[high]
        present = mid.notna() & lo.notna() & hi.notna()
        out_of_range = present & ((mid < lo) | (mid > hi))
        if not out_of_range.any():
            return df

        if constraint.action == "drop":
            return df.loc[~out_of_range].reset_index(drop=True)

        # cap (default): clip into [lo, hi] row-wise.
        df.loc[present, col] = mid[present].clip(lower=lo[present], upper=hi[present])
        return df

    def _apply_state_machine(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Assign entity states via a Markov transition model.

        Table-level spec (via ``Table.state_machine`` or ``__state_machine__``
        in the dict schema, passed through as ``_state_machine`` in
        distribution_params of a sentinel column):

            __state_machine__:
              state_column: patient_status
              initial_state: enrolled
              transitions:
                enrolled:
                  on_treatment: 0.97
                  screen_failure: 0.03
                on_treatment:
                  completed: 0.77
                  dropout: 0.23

        The state machine assigns one terminal state to every row based on
        the declared transition probabilities. Chained transitions are
        followed until a terminal state (no outgoing transitions) is reached
        or the chain exceeds 20 hops.
        """
        table_obj = self.config.get_table(table_name)
        sm_spec = getattr(table_obj, "state_machine", None) or {}
        if not sm_spec:
            return df

        if isinstance(sm_spec, dict):
            state_col = sm_spec.get("state_column")
            initial = sm_spec.get("initial_state")
            transitions = sm_spec.get("transitions", {})
        else:
            return df

        if not state_col or not initial or not transitions:
            return df

        def _traverse(start: str) -> str:
            state = start
            for _ in range(20):
                nexts = transitions.get(state, {})
                if not nexts:
                    return state
                states = list(nexts.keys())
                probs = np.array([float(nexts[s]) for s in states], dtype=float)
                probs /= probs.sum()
                state = str(self.rng.choice(states, p=probs))
            return state

        states = [str(_traverse(initial)) for _ in range(len(df))]

        # LLMs regularly point a state machine at the FK column (state_column:
        # "status_id") while the transitions speak in LABELS. Writing labels
        # into an FK breaks referential integrity, so translate label → parent
        # id via the statuses lookup table.
        rel = next(
            (r for r in self.config.relationships
             if r.child_table == table_name and r.child_key == state_col),
            None,
        )
        if rel is not None and rel.parent_table in self.context:
            parent_df = self.context[rel.parent_table]
            label_col = next(
                (c for c in parent_df.columns if c != rel.parent_key
                 and (pd.api.types.is_object_dtype(parent_df[c])
                      or pd.api.types.is_string_dtype(parent_df[c]))),
                None,
            )
            if label_col is not None:
                label_to_id = {
                    str(lbl).strip().lower(): pid
                    for pid, lbl in zip(parent_df[rel.parent_key], parent_df[label_col], strict=True)
                }
                hits = sum(1 for s in states if s.strip().lower() in label_to_id)
                if hits >= len(states) * 0.5:
                    _fallback = next(iter(label_to_id.values()))
                    unmatched = {s for s in states if s.strip().lower() not in label_to_id}
                    if unmatched:
                        warn(
                            f"state_machine on {table_name}.{state_col}: states "
                            f"{sorted(unmatched)} missing from {rel.parent_table}; "
                            f"mapped to an existing id.",
                            ConformanceWarning,
                        )
                    states = [label_to_id.get(s.strip().lower(), _fallback) for s in states]

        df[state_col] = states
        return df

    def _apply_null_if(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Set column to NaN/NaT where a sibling column matches a trigger value.

        Reads ``null_if`` from each column's distribution_params:
            null_if: {"column": "status", "values": ["cancelled", "refunded"]}
        or the shorthand single-value form:
            null_if: {"column": "status", "value": "cancelled"}
        """
        for col in self.config.columns.get(table_name, []):
            self._null_where_declared(df, col)
        return df

    @staticmethod
    def _null_where_declared(df: pd.DataFrame, col: Column) -> None:
        """Blank ``col`` on the rows its ``null_if`` names, in place."""
        spec = col.distribution_params.get("null_if")
        if not spec:
            return
        ref_col = spec.get("column")
        trigger_values = spec.get("values") or ([spec["value"]] if "value" in spec else [])
        if not ref_col or not trigger_values or ref_col not in df.columns or col.name not in df.columns:
            return
        _null_column(df, col.name, df[ref_col].isin(trigger_values))

    def _apply_formula_columns(self, df: pd.DataFrame, table_name: str,
                               only: Optional[set[str]] = None,
                               tables: Optional[Dict[str, pd.DataFrame]] = None,
                               row_offset: int = 0) -> pd.DataFrame:
        """Apply formula-based derived columns using context for lookups.

        ``only`` limits the pass to those formula columns, and ``tables``
        adds whole tables the cross-table lookups read ahead of the context.
        ``row_offset`` is the table row ``df`` starts at: ``random()`` and
        ``randint()`` draw each row's value from a stream anchored to the
        column and the row's chunk (:class:`~misata.anchor.RowDraws`), so
        every run of a formula over the same rows, chunk by chunk or over the
        whole table, draws the same values.
        """
        try:
            from misata.formulas import FormulaEngine
        except ImportError:
            return df
        from misata.anchor import RowDraws

        columns = self.config.get_columns(table_name)
        formula_cols = [c for c in columns if c.distribution_params.get("formula")
                        and (only is None or c.name in only)]

        if not formula_cols:
            return df

        # Cross-table formula lookups resolve against ``self.context``, which
        # holds only earlier tables' key, relationship and date-anchor columns.
        # Merge context with the live local df so same-table column references
        # in formulas (e.g. profit = revenue - cost) resolve correctly.
        tables_for_engine = {**self.context, **(tables or {}), table_name: df}
        engine = FormulaEngine(tables_for_engine)

        # Authoritative FK mapping from the declared relationships: parent table →
        # the exact child FK column. This lets a cross-table formula
        # (@employees.hourly_rate) join on the real FK instead of guessing from
        # column names, which mis-joins when the parent PK is "id" and the child
        # FK is "employee_id".
        fk_mappings = {
            rel.parent_table: rel.child_key
            for rel in self.config.relationships
            if rel.child_table == table_name
        }

        for col in formula_cols:
            formula = col.distribution_params["formula"]
            engine.rng = RowDraws(self.config.seed, ("formula", table_name, col.name),
                                  row_offset, len(df), self.CHUNK_ROWS)
            try:
                result = engine.evaluate_with_lookups(df, formula, fk_mappings=fk_mappings)
                df[col.name] = _as_declared_integer(result) if col.type in ("int", "integer") else result
                # A derived value is still blank where the row says it has none.
                self._null_where_declared(df, col)
            except (ValueError, ImportError) as e:
                warn(f"Formula column '{col.name}' skipped: {e}", ConformanceWarning)

        return df
