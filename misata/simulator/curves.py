"""Exact outcome curves, rate curves and fact tables.

:class:`CurvesMixin` makes declared aggregates hold exactly: an outcome
curve's per-period totals, a rate curve's per-period share of positive
rows, a time-density curve's row counts and exact incidences. Fact tables
whose shape is the curve itself are generated period by period here.
"""

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from misata.curve_inheritance import TemporalDensityMap
from misata.exceptions import ConformanceWarning, warn
from misata.schema import Column
from misata.simulator._helpers import largest_remainder_split, round_half_up
from misata.simulator._host import SimulatorHost


class CurvesMixin(SimulatorHost):
    """Declared curves and rates for :class:`~misata.simulator.DataSimulator`."""

    def _get_exact_outcome_curves(self, table_name: str) -> List[Any]:
        """Return exact target curves that should be generated top-down."""
        if not getattr(self.config, "outcome_curves", None):
            return []

        exact_curves = []
        for curve in self.config.outcome_curves:
            if getattr(curve, "table", None) != table_name:
                continue
            if self.fact_engine.curve_has_exact_targets(curve):
                exact_curves.append(curve)
        return exact_curves

    def _generate_fact_table(
        self,
        table_name: str,
        table: Any,
        columns: List[Column],
        curves: List[Any],
    ) -> Optional[pd.DataFrame]:
        """Generate a constrained fact table from exact period targets."""
        planned_row_count = self._planned_row_count(table_name, table.row_count)
        plan_table = table.model_copy(update={"row_count": planned_row_count}) if hasattr(table, "model_copy") else table
        plan = self.fact_engine.build_plan(plan_table, columns, curves)
        if plan is None:
            warn(
                f"Exact outcome curves for table '{table_name}' are incompatible. "
                "Falling back to legacy row-wise generation.",
                ConformanceWarning,
            )
            return None
        plan.warn_if_clamped()

        column_map = {column.name: column for column in columns}

        # Precedence: an exact aggregate target always wins over the column's
        # declared min/max. When a period's target is infeasible under those
        # bounds (min·rows ≤ target ≤ max·rows fails), say so loudly instead
        # of violating the bound silently.
        for conflict in self.fact_engine.bound_conflicts(plan, column_map):
            bound_value = (
                conflict["declared_min"] if conflict["sacrificed"] == "min"
                else conflict["declared_max"]
            )
            feasible = bound_value * conflict["rows"]
            direction = "at least" if conflict["sacrificed"] == "min" else "at most"
            warn(
                f"Outcome curve on '{table_name}.{conflict['column']}', period "
                f"'{conflict['period']}': exact target {conflict['target']:,.2f} across "
                f"{conflict['rows']} rows is infeasible under the declared "
                f"{conflict['sacrificed']}={bound_value:g} (the target would need to be "
                f"{direction} {feasible:,.2f}). The aggregate target takes precedence: "
                f"per-row values will violate the declared {conflict['sacrificed']} bound. "
                f"Widen the bound, adjust the target, or tune "
                f"min/max_transactions_per_period.",
                ConformanceWarning,
            )

        df_batch = self.fact_engine.generate(plan, column_map)

        for column in self._dependency_order(self._prose_last(table_name, columns),
                                             self._eligibility_follows(table_name)):
            if column.name in df_batch.columns:
                continue
            values = self.generate_column(table_name, column, len(df_batch), df_batch)
            df_batch[column.name] = values

        df_batch = self._apply_formula_columns(df_batch, table_name)
        df_batch = self._apply_correlations(df_batch, table_name)
        df_batch = self._fix_correlated_columns(df_batch, table_name)

        constrained_columns = plan.constrained_columns
        table_events = [event for event in self.config.events if event.table == table_name]
        for event in table_events:
            if event.column in constrained_columns:
                warn(
                    f"Skipping event '{event.name}' on constrained column "
                    f"'{table_name}.{event.column}' to preserve exact targets.",
                    ConformanceWarning,
                )
                continue
            df_batch = self.apply_event(df_batch, event)

        df_batch = self.apply_constraints(df_batch, table)
        # Cross-table coherence for fact tables too: denormalized parent
        # attributes must match, and a child event cannot predate its parent.
        # The causality shift is bucket-capped above, and rebalance runs
        # after, so the declared per-period sums survive both fixes.
        df_batch = self._fix_denormalized_parent_columns(df_batch, table_name)
        df_batch = self._fix_cross_table_temporal(df_batch, table_name)
        df_batch = self._fix_self_referential_temporal(df_batch, table_name)
        df_batch = self.fact_engine.rebalance(df_batch, plan, column_map)
        df_batch = self.fact_engine.drop_internal_columns(df_batch)

        # Like the row-wise path (_generate_table_batches, below), the
        # exact-curve path applies declared null rates as its last pass, so a
        # `user_id` with null_rate=0.65 on a curve-carrying table is 65% null.
        # constrained_columns are excluded: nulling a curve-controlled column
        # would break the exact aggregate this code path exists to guarantee.
        df_batch = self._apply_null_rates(df_batch, table_name, extra_protected=set(constrained_columns))

        ordered_columns = [column.name for column in columns if column.name in df_batch.columns]
        remaining_columns = [col for col in df_batch.columns if col not in ordered_columns]
        return df_batch[ordered_columns + remaining_columns]

    def apply_outcome_curves(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """
        Apply temporal outcome curves to force data to match trends/seasonality.
        
        This overrides the base distribution with the high-level constraints
        defined in the prompt (e.g. "seasonal peaks", "upward trend").
        """
        if not hasattr(self.config, 'outcome_curves') or not self.config.outcome_curves:
            return df
        
        # Filter curves for this table - handle both dict and Pydantic object
        curves = []
        for c in self.config.outcome_curves:
            # Get table name from curve (handle both dict and object)
            c_table = c.table if hasattr(c, 'table') else c.get('table')
            if c_table == table_name:
                curves.append(c)

        for curve in curves:
            try:
                # Access attributes (Pydantic) or dict keys
                target_col = curve.column if hasattr(curve, 'column') else curve['column']
                time_col = curve.time_column if hasattr(curve, 'time_column') else curve['time_column']
                points = curve.curve_points if hasattr(curve, 'curve_points') else curve.get('curve_points', [])
                pattern_type = curve.pattern_type if hasattr(curve, 'pattern_type') else curve.get('pattern_type', 'seasonal')
                
                if target_col not in df.columns:
                    continue
                if time_col not in df.columns:
                    continue
                    
                if not points:
                    continue
                
                # Convert Pydantic CurvePoint objects to dicts if needed
                point_dicts = []
                for p in points:
                    p_dict = {}
                    if hasattr(p, 'month'):
                        p_dict = {'month': p.month, 'relative_value': p.relative_value}
                    elif isinstance(p, dict):
                        p_dict = p.copy()
                    
                    # Normalize X axis to 'month'
                    x_val = p_dict.get('month', p_dict.get('day', p_dict.get('x', 1)))
                    if isinstance(x_val, str) and '-' in x_val:
                        try:
                            x_val = pd.to_datetime(x_val).month
                        except (TypeError, ValueError, OverflowError):
                            x_val = 1
                    p_dict['month'] = pd.to_numeric(x_val, errors='coerce')
                    
                    # Normalize Y axis to 'relative_value'
                    y_val = p_dict.get('relative_value', p_dict.get('target_value', p_dict.get('value', 1.0)))
                    p_dict['relative_value'] = pd.to_numeric(y_val, errors='coerce')
                    
                    if not pd.isna(p_dict['month']) and not pd.isna(p_dict['relative_value']):
                        point_dicts.append(p_dict)
                        
                points = point_dicts
                
                # Sort points by order (month or progress)
                points.sort(key=lambda x: x.get('month', 1))

                # Extract time components
                if not pd.api.types.is_datetime64_any_dtype(df[time_col]):
                    timestamps = pd.to_datetime(df[time_col], errors='coerce')
                else:
                    timestamps = df[time_col]

                if target_col == time_col or pd.api.types.is_datetime64_any_dtype(df[target_col]):
                    df[target_col] = self._apply_time_density_curve(
                        timestamps=timestamps,
                        points=points,
                        pattern_type=pattern_type,
                        time_unit=getattr(curve, "time_unit", "month"),
                        params=self._get_column_params(table_name, time_col),
                    )
                    continue

                # Initialize factors
                row_factors = np.ones(len(df))

                # STRATEGY 1: SEASONAL (Cyclic 1-12)
                if pattern_type in ['seasonal', 'cyclic']:
                    months = timestamps.dt.month
                    scaling_factors = np.ones(13)  # Index 1-12

                    x_known = np.array([p['month'] for p in points])
                    y_known = np.array([p['relative_value'] for p in points])

                    # Cyclic interpolation: wrap months outside declared range
                    # around the 12-month cycle instead of clamping to endpoints.
                    x_cyclic = np.concatenate([x_known - 12, x_known, x_known + 12])
                    y_cyclic = np.concatenate([y_known, y_known, y_known])

                    for m in range(1, 13):
                        scaling_factors[m] = np.interp(m, x_cyclic, y_cyclic)

                    row_factors = scaling_factors[months.fillna(1).astype(int).values]

                # STRATEGY 2: GROWTH/TREND (Linear over absolute time)
                elif pattern_type in ['growth', 'trend', 'increase', 'decline']:
                    # Normalize time to 0.0 - 1.0 range
                    t_min = timestamps.min()
                    t_max = timestamps.max()
                    
                    if t_min == t_max:
                        row_factors = np.ones(len(df))
                    else:
                        # Convert to numeric (timestamps)
                        t_numerics = timestamps.astype(np.int64)
                        t_start = t_numerics.min()
                        t_range = t_numerics.max() - t_start
                        
                        # Normalize 0.0 to 1.0
                        t_norm = (t_numerics - t_start) / t_range
                        
                        # Map points (assume points are mapped 1-12 or 0.0-1.0?)
                        # The LLM outputs "month" 1-12 usually. Let's map 1=Start, 12=End?
                        # Or safer: interpolating 1-12 across the whole range.
                        
                        x_known = np.array([p['month'] for p in points])
                        y_known = np.array([p['relative_value'] for p in points])

                        # Normalize x_known to 0.0-1.0 relative to its own range so
                        # multi-year curves (e.g. month indices 1-36) work correctly.
                        x_range = max(x_known.max() - x_known.min(), 1.0)
                        x_known_norm = (x_known - x_known.min()) / x_range

                        row_factors = np.interp(t_norm, x_known_norm, y_known)

                # Apply!
                df[target_col] = df[target_col] * row_factors

                # Hold the period totals and the declared bounds together. Both
                # can be satisfied whenever the arithmetic allows; when it cannot,
                # the schema is contradictory and says so instead of choosing.
                df = self._fit_curve_within_bounds(
                    df, table_name, target_col, time_col,
                    getattr(curve, "time_unit", "month"),
                )
                self._warn_curve_bound_violations(df, table_name, target_col)

            except Exception as e:  # noqa: BLE001 - a curve that cannot be applied warns and leaves the table as generated
                warn(f"Failed to apply outcome curve for {table_name}: {e}", ConformanceWarning)
                continue
                
        return df

    def _batch_quota(self, key: tuple, table_name: str, rate: float, n_rows: int,
                     row_offset: Optional[int]) -> int:
        """Positives owed by the ``n_rows`` rows starting at ``row_offset``.

        A batch takes the share planned for its starting offset. A pass over a
        whole table (``row_offset`` is None) is exact on its own:
        ``round_half_up(rate * n_rows)``.
        """
        if row_offset is not None:
            share = self._batch_plan(key, table_name, rate).get(row_offset)
            if share is not None:
                return min(n_rows, share)
        return min(n_rows, round_half_up(rate * n_rows))

    def _cumulative_quota(self, key: tuple, rate: float, n_rows: int) -> int:
        """Positives owed by the next ``n_rows`` rows of a group of unknown size.

        Running totals per ``key`` keep the positives assigned so far equal to
        ``round_half_up(rate * rows_seen)``, so the group total is exact and
        each step stays within one of ``rate * n_rows``.
        """
        state = self._exact_rate_totals
        seen, assigned = state.get(key, (0, 0))
        seen += n_rows
        quota = max(0, min(n_rows, round_half_up(rate * seen) - assigned))
        state[key] = (seen, assigned + quota)
        return int(quota)

    def _reset_exact_rate_state(self, table_name: str) -> None:
        """Forget the running totals of ``table_name`` before a fresh generation."""
        for store in (self._exact_rate_state, self._exact_rate_totals):
            for key in [k for k in store if k[0] == table_name]:
                del store[key]

    def _apply_rate_curves(self, df: pd.DataFrame, table_name: str,
                           row_offset: Optional[int] = None) -> pd.DataFrame:
        """Enforce exact per-period rate targets for boolean/categorical columns.

        For each ``RateCurve`` attached to this table, the method:

        1. Groups rows by period using the declared ``time_column``.
        2. Resolves the target rate for each observed period via optional linear
           interpolation between anchor points (``RateCurve.interpolate=True``).
        3. Flips exactly ``round_half_up(n_period × rate)`` rows to ``true_value`` using
           the integer-rounding and remainder-correction step the FactEngine
           uses for aggregate targets, so each period's rate is exact to the
           nearest row.

        This is a **pure post-generation pass**: it changes *which* rows are
        classified as positive but never mutates any numeric aggregate column,
        so the FactEngine's exact totals are preserved.
        """
        rate_curves = getattr(self.config, "rate_curves", None)
        if not rate_curves:
            return df

        table_curves = [rc for rc in rate_curves if getattr(rc, "table", None) == table_name]
        if not table_curves:
            return df

        for rc in table_curves:
            if rc.column not in df.columns:
                warn(
                    f"RateCurve: column '{rc.column}' not found in '{table_name}'. "
                    "Skipping rate enforcement.",
                    ConformanceWarning,
                )
                continue
            if rc.time_column not in df.columns:
                warn(
                    f"RateCurve: time_column '{rc.time_column}' not found in "
                    f"'{table_name}'. Skipping rate enforcement.",
                    ConformanceWarning,
                )
                continue
            if not rc.rate_points:
                continue
            df = self._enforce_rate_curve(df, rc, row_offset)

        return df

    def _flat_month_counts(self, df: pd.DataFrame, rc: Any, row_month_idx: Any,
                           month_to_rate: Dict[int, float], rate: float,
                           row_offset: Optional[int]) -> Dict[int, int]:
        """Split a flat curve's batch share over the months present in ``df``.

        The batch owes its planned share of the table total; months receive it
        by largest remainder against ``rate * month_rows``.
        """
        months = [m for m in month_to_rate if (row_month_idx == m).any()]
        sizes = [int((row_month_idx == m).sum()) for m in months]
        table_name = str(rc.table)
        share = self._batch_quota((table_name, "rate_curve", rc.column),
                                  table_name, rate, len(df), row_offset)
        counts = largest_remainder_split([rate * n for n in sizes], min(share, sum(sizes)))
        return {m: min(c, n) for m, c, n in zip(months, counts, sizes, strict=True)}

    def _enforce_rate_curve(self, df: pd.DataFrame, rc: Any,
                            row_offset: Optional[int] = None) -> pd.DataFrame:
        """Enforce one ``RateCurve`` with remainder-corrected rounding.

        For each observed monthly period, the target rate is resolved (with
        optional interpolation), then exactly ``round_half_up(n_period × rate)`` rows
        are randomly selected to carry ``rc.true_value``; a month whose rows
        span several batches is counted cumulatively, so the whole month holds
        that many. A flat curve (the
        single anchor ``period: all``) is instead exact over the whole table,
        counting cumulatively across months and batches.

        Args:
            df: The table DataFrame to mutate (a copy is made internally).
            rc: A ``RateCurve`` Pydantic model instance.
            row_offset: Starting row of ``df`` within its table when ``df`` is
                one batch; None when ``df`` is the whole table.
        Returns:
            Modified copy of ``df`` with the rate constraint enforced.
        """
        timestamps = pd.to_datetime(df[rc.time_column], errors="coerce")
        if timestamps.isna().all():
            return df

        # ── Parse anchor points ──────────────────────────────────────────
        # rate_points: [{"period": "2024-01" | "01" | integer_month | "all", "rate": 0.03}]
        # Anchors are stored as (year, month) tuples for YYYY-MM formats, a
        # bare 1-based CALENDAR month (01-12) for the single-year shorthand,
        # or a bare running-period index for anything past 12.  We convert
        # everything to running-month indices AFTER we know the data's
        # start_year/start_month so that multi-year curves ("2025-01" → idx
        # 1, "2026-01" → idx 13) are handled correctly rather than silently
        # colliding on the bare month number.
        ym_anchors: Dict[tuple, float] = {}          # (year, month) → rate  (YYYY-MM form)
        calendar_month_anchors: Dict[int, float] = {}  # calendar month 1-12 → rate (bare shorthand, no year named)
        bare_anchors: Dict[int, float] = {}          # 1-based running index → rate (period > 12)
        all_period_rate: Optional[float] = None

        for point in rc.rate_points:
            period_str = str(point.get("period", "")).strip()
            rate = float(point.get("rate", 0.0))

            if period_str.lower() == "all":
                all_period_rate = rate
                continue
            # YYYY-MM — store with year so multi-year curves don't collide
            if len(period_str) == 7 and period_str[4] == "-":
                try:
                    y, m = int(period_str[:4]), int(period_str[5:])
                    ym_anchors[(y, m)] = rate
                    continue
                except ValueError:
                    pass
            # "01" … "12" — no year named. Ambiguous between "the Nth
            # period of the series" and "this calendar month" when the
            # series is exactly one year long, which is by far the most
            # common case (RateCurveBuilder's default is 12 periods, one
            # per calendar month); treated as calendar month below, applied
            # to EVERY year actually present in the data, since a
            # no-year-named anchor is a recurring seasonal pattern, not a
            # pin to a specific absent year. A story-extracted "Q1"/
            # "January" with no explicit year lands here for exactly this
            # reason — see _extract_rate_curves in story_parser.py.
            if period_str.isdigit() and 1 <= int(period_str) <= 12:
                calendar_month_anchors[int(period_str)] = rate
                continue
            # bare integer > 12 → period index (1-based running month)
            try:
                bare_anchors[int(period_str)] = rate
            except ValueError:
                warn(f"RateCurve: unrecognised period format '{period_str}'. Skipping anchor.", ConformanceWarning)

        if not ym_anchors and not calendar_month_anchors and not bare_anchors and all_period_rate is None:
            return df

        # ── Compute 1-based running month index for every row ────────────
        valid_ts = timestamps.dropna()
        if valid_ts.empty:
            return df
        start_year = int(valid_ts.dt.year.min())
        start_month = int(valid_ts.dt.month.min())

        row_month_idx = (
            (timestamps.dt.year - start_year) * 12
            + (timestamps.dt.month - start_month)
            + 1
        ).fillna(-1).astype(int)

        observed_indices = sorted(idx for idx in row_month_idx.unique() if idx > 0)
        if not observed_indices:
            return df
        max_idx = max(observed_indices)

        if calendar_month_anchors and not ym_anchors and not bare_anchors:
            # Pure calendar-month case (no year named anywhere): interpolate
            # ONCE across months 1-12 and reuse that single 12-month curve
            # for every year present. Converting these to running indices
            # and interpolating across the WHOLE multi-year axis instead
            # would blend December's high rate into next January's low one
            # linearly across the anchor gap between them (e.g. December at
            # idx 12 and the next February at idx 14 would leave January at
            # idx 13 roughly halfway between the two rates). Year boundaries
            # are therefore never treated as points on one continuous line.
            cal_months = np.array(sorted(calendar_month_anchors.keys()), dtype=float)
            cal_rates = np.array([calendar_month_anchors[int(m)] for m in cal_months], dtype=float)
            all_cal_months = np.arange(1, 13, dtype=float)
            if rc.interpolate and len(cal_months) >= 2:
                cal_curve = np.clip(np.interp(all_cal_months, cal_months, cal_rates), 0.0, 1.0)
                calendar_rate_by_month = {int(m): float(r) for m, r in zip(all_cal_months, cal_curve, strict=True)}
            else:
                calendar_rate_by_month = {int(m): float(r) for m, r in calendar_month_anchors.items()}

            month_to_rate: Dict[int, float] = {}
            for idx in observed_indices:
                calendar_month = ((start_month - 1 + idx - 1) % 12) + 1
                if calendar_month in calendar_rate_by_month:
                    month_to_rate[idx] = calendar_rate_by_month[calendar_month]
            if all_period_rate is not None:
                for obs_idx in observed_indices:
                    month_to_rate.setdefault(obs_idx, all_period_rate)
        else:
            # Mixed or explicit-year case: convert everything to running
            # indices and interpolate across the whole axis, since an
            # explicit year is a pin to one specific point in time, not a
            # recurring pattern to replicate.
            anchors: Dict[int, float] = dict(bare_anchors)
            for month, rate in calendar_month_anchors.items():
                anchors[month - start_month + 1] = rate
            for (y, m), rate in ym_anchors.items():
                running_idx = (y - start_year) * 12 + (m - start_month) + 1
                anchors[running_idx] = rate

            interp_months = np.arange(1, max_idx + 1, dtype=float)

            # "all" sentinel: flat rate across every period — fill anchors
            # for all observed indices if no explicit anchors were
            # provided, or if there are observed months not covered.
            if all_period_rate is not None:
                for obs_idx in observed_indices:
                    anchors.setdefault(obs_idx, all_period_rate)

            anchor_months = np.array(sorted(anchors.keys()), dtype=float)
            anchor_rates = np.array([anchors[int(m)] for m in anchor_months], dtype=float)

            if rc.interpolate and len(anchor_months) >= 2:
                interp_rates = np.clip(
                    np.interp(interp_months, anchor_months, anchor_rates), 0.0, 1.0
                )
            else:
                # Nearest-anchor (no interpolation): only declared periods are constrained
                interp_rates = np.full(len(interp_months), np.nan)
                for i, m in enumerate(interp_months):
                    if int(m) in anchors:
                        interp_rates[i] = anchors[int(m)]

            month_to_rate = {
                int(m): float(r)
                for m, r in zip(interp_months, interp_rates, strict=True)
                if not np.isnan(r)
            }

        # ── exact enforcement per period ──────────────────────────────────
        df = df.copy()
        true_val = rc.true_value

        # For a string categorical (true_value is one of several labels), the
        # negative class must be reassigned to a DIFFERENT label — otherwise the
        # base incidence of true_value leaks on top of the declared rate. Capture
        # the other labels from the originally-generated values, once.
        other_labels = None
        if not isinstance(true_val, bool) and isinstance(true_val, str):
            other_labels = [
                v for v in pd.unique(df[rc.column])
                if v != true_val and pd.notna(v)
            ]

        # A curve whose only anchor is "all" is one flat rate for the whole
        # table: its positives are counted cumulatively across months and
        # batches so the total is exactly round_half_up(N * rate). Per-period anchors
        # are each exact within their own period.
        is_flat = (all_period_rate is not None and not ym_anchors
                   and not calendar_month_anchors and not bare_anchors)
        flat_counts: Dict[int, int] = {}
        if is_flat and all_period_rate is not None:
            flat_counts = self._flat_month_counts(
                df, rc, row_month_idx, month_to_rate, all_period_rate, row_offset)

        for month_idx, target_rate in month_to_rate.items():
            period_mask = row_month_idx == month_idx
            if not period_mask.any():
                continue

            period_indices = df.index[period_mask].to_numpy()
            n_period = len(period_indices)

            if is_flat:
                target_count = flat_counts.get(month_idx, 0)
            else:
                calendar_period = start_year * 12 + start_month - 1 + month_idx - 1
                target_count = self._period_quota(rc, calendar_period, target_rate, n_period, row_offset)

            # Randomly choose which rows become the positive class
            chosen_pos = self.rng.choice(period_indices, size=target_count, replace=False)
            chosen_neg = period_indices[~np.isin(period_indices, chosen_pos)]

            df.loc[chosen_pos, rc.column] = true_val
            self._assign_rate_negatives(df, rc.column, true_val, chosen_neg, other_labels)

        return df

    def _period_quota(self, rc: Any, calendar_period: int, rate: float, n_rows: int,
                      row_offset: int | None) -> int:
        """Positives owed by the ``n_rows`` rows of one calendar month of a rate curve.

        A month's rows can arrive over several batches, so batches count
        cumulatively per month (``calendar_period`` is ``year * 12 + month - 1``)
        and the month as a whole holds exactly ``round_half_up(rate * rows)``.
        A pass over a whole table (``row_offset`` is None) is exact on its own.
        """
        if row_offset is None:
            return max(0, min(n_rows, round_half_up(n_rows * rate)))
        return self._cumulative_quota((str(rc.table), "rate_curve_period", rc.column, calendar_period),
                                      rate, n_rows)

    def _assign_rate_negatives(self, df: pd.DataFrame, column: str, true_val: Any,
                               chosen_neg: np.ndarray, other_labels: list[Any] | None) -> None:
        """Give the rows a rate curve did not choose a value other than ``true_val``, in place.

        A boolean flag takes its opposite and a numeric flag 0. On a string
        categorical only rows already holding ``true_val`` are reassigned, to
        another of the column's labels, so the realised rate equals the
        declared one; a column with no other label is left as it is.
        """
        if isinstance(true_val, bool):
            df.loc[chosen_neg, column] = not true_val
        elif isinstance(true_val, (int, float)):
            df.loc[chosen_neg, column] = 0
        elif other_labels:
            neg_vals = df.loc[chosen_neg, column].to_numpy()
            leak = chosen_neg[neg_vals == true_val]
            if len(leak) > 0:
                df.loc[leak, column] = self.rng.choice(other_labels, size=len(leak))

    def _rebalance_relative_batch(
        self,
        df: pd.DataFrame,
        table_name: str,
    ) -> pd.DataFrame:
        """Correct per-period sums so relative curves converge across batches.

        Context
        -------
        ``apply_outcome_curves`` applies relative multipliers independently per
        batch.  This is correct for shaping but doesn't guarantee any specific
        sum across the full table.  When the user supplies a relative curve with
        an avg_transaction_value and a row_count, we can derive an implied total
        target and correct toward it batch by batch.

        Algorithm (remainder correction for floating-point)
        ---------------------------------------------------
        For each period *p* with implied target *T_p*:
        1. Compute *B_p* = sum of the metric column for rows in this batch that
           fall in period *p*.
        2. Look up *R_p* = running total so far (before this batch).
        3. If *B_p* > 0 and *T_p* > *R_p*, apply a multiplicative correction:
               factor = (T_p - R_p) / B_p
           This scales the batch values so that after the batch the running total
           reaches exactly *T_p* (to floating-point precision).
        4. Update *R_p* += factor × *B_p*.

        Conservative guards
        -------------------
        * Only applies to relative-curve columns (NOT exact/absolute curves which
          go through FactEngine and need no correction).
        * Skips the batch if the implied target cannot be resolved.
        * Clamps the correction factor to [0.1, 10.0] to prevent extreme scaling.
        * The running total is per-simulator-instance so the correction is
          consistent across the streaming batch loop.
        """
        relative_curves = [
            c for c in getattr(self.config, "outcome_curves", [])
            if getattr(c, "table", None) == table_name
            and not self.fact_engine.curve_has_exact_targets(c)
        ]
        if not relative_curves:
            return df

        table = self.config.get_table(table_name)
        total_rows = self._planned_row_count(table_name, getattr(table, "row_count", len(df)))
        if total_rows <= 0:
            return df

        # Initialise the running-total dict for this table
        if table_name not in self._relative_curve_totals:
            self._relative_curve_totals[table_name] = {}

        df = df.copy()
        rt = self._relative_curve_totals[table_name]

        for curve in relative_curves:
            col = getattr(curve, "column", None)
            time_col = getattr(curve, "time_column", None)
            points = getattr(curve, "curve_points", []) or []
            avg_tx = getattr(curve, "avg_transaction_value", None)

            if not col or not time_col:
                continue
            if col not in df.columns or time_col not in df.columns:
                continue
            if not points or avg_tx is None or avg_tx <= 0:
                continue

            timestamps = pd.to_datetime(df[time_col], errors="coerce")

            # Build a per-month relative factor for all 12 months by linear
            # interpolation between control points, so interpolated months are
            # corrected too and the shape holds across streamed batches. Control
            # points outside [1, 12] are ignored.
            ctrl: Dict[int, float] = {}
            for point in points:
                if hasattr(point, "month"):
                    m = int(point.month)
                    rv = float(getattr(point, "relative_value", 1.0))
                elif isinstance(point, dict):
                    m = int(point.get("month", 0))
                    rv = float(point.get("relative_value", point.get("target_value", 1.0)))
                else:
                    continue
                if 1 <= m <= 12:
                    ctrl[m] = rv
            if not ctrl:
                continue
            ctrl_months = sorted(ctrl)
            month_factor: Dict[int, float] = {}
            for m in range(1, 13):
                if m in ctrl:
                    month_factor[m] = ctrl[m]
                elif m <= ctrl_months[0]:
                    month_factor[m] = ctrl[ctrl_months[0]]
                elif m >= ctrl_months[-1]:
                    month_factor[m] = ctrl[ctrl_months[-1]]
                else:
                    lo = max(c for c in ctrl_months if c <= m)
                    hi = min(c for c in ctrl_months if c >= m)
                    frac = (m - lo) / (hi - lo)
                    month_factor[m] = ctrl[lo] + frac * (ctrl[hi] - ctrl[lo])

            # Implied per-row mean for a month = avg_tx * (month_factor / mean_factor), so the
            # overall table mean stays ~avg_tx and only the SHAPE follows the curve. The
            # per-month target is that mean times the month's ACTUAL accumulated row count
            # (tracked across batches), not a uniform total_rows/12 assumption.
            mean_factor = sum(month_factor.values()) / 12.0
            if mean_factor <= 0:
                continue

            count_key_prefix = f"{col}:cnt_month_"
            sum_key_prefix = f"{col}:sum_month_"

            for month_idx in range(1, 13):
                batch_month_mask = timestamps.dt.month == month_idx
                n_batch = int(batch_month_mask.sum())
                if n_batch == 0:
                    continue
                batch_sum = float(df.loc[batch_month_mask, col].sum())
                if batch_sum <= 0:
                    continue

                ckey = count_key_prefix + str(month_idx)
                skey = sum_key_prefix + str(month_idx)
                prev_count = rt.get(ckey, 0.0)
                prev_sum = rt.get(skey, 0.0)

                new_count = prev_count + n_batch
                per_row_target = avg_tx * (month_factor[month_idx] / mean_factor)
                cumulative_target = per_row_target * new_count

                remaining = cumulative_target - prev_sum
                correction = np.clip(remaining / batch_sum, 0.1, 10.0) if remaining > 0 else 1.0
                if abs(correction - 1.0) > 1e-9:
                    df.loc[batch_month_mask, col] = df.loc[batch_month_mask, col] * correction

                rt[ckey] = new_count
                rt[skey] = prev_sum + float(df.loc[batch_month_mask, col].sum())

        return df

    def _propagate_density_map(self, table_name: str) -> None:
        """Transitively push temporal density from ancestors to ``table_name``.

        After every table is fully generated, this method checks whether any
        parent of ``table_name`` has a ``TemporalDensityMap``.  If so, and
        ``table_name`` doesn't already have its own map, we create a proxy
        map via ``TemporalDensityMap.from_parent_weights()`` so that
        *grandchild* tables can later do Level-1 FK weighting relative to
        ``table_name``'s density — which transitively reflects the grandparent's
        temporal curve.

        This enables full multi-level hierarchy temporal coherence without any
        user configuration::

            regions (curve) → stores (proxy) → sales (proxy)

        In this chain, ``sales.store_id`` will be weighted by ``stores``' proxy
        density, which reflects ``regions``' exact curve.
        """
        if table_name in self._parent_temporal_density:
            return  # Already has its own map (exact or previously propagated)

        # Find all parent tables of table_name via FK relationships
        for rel in self.config.relationships:
            if rel.child_table != table_name:
                continue
            parent_map = self._parent_temporal_density.get(rel.parent_table)
            if parent_map is None or not parent_map.buckets:
                continue

            # Resolve the best time column for this child table
            child_time_col = "date"
            child_cols = {c.name for c in self.config.get_columns(table_name)}
            for candidate in TemporalDensityMap._TIME_CANDIDATES:
                if candidate in child_cols:
                    child_time_col = candidate
                    break
            else:
                for col in self.config.get_columns(table_name):
                    if col.type == "date":
                        child_time_col = col.name
                        break

            self._parent_temporal_density[table_name] = TemporalDensityMap.from_parent_weights(
                child_table=table_name,
                child_time_column=child_time_col,
                parent_map=parent_map,
            )
            return  # Use the first parent that has a map

    def _fit_curve_within_bounds(self, df: pd.DataFrame, table_name: str,
                                 column_name: str, time_col: str,
                                 time_unit: str = "month") -> pd.DataFrame:
        """Hold the curve's period totals AND the column's declared min/max.

        Scaling values to hit each period's target can push rows outside the
        declared bounds, which would accept a declaration and then break it.

        Both can hold whenever the arithmetic allows it. For each period the
        target sum S is already encoded in the values the curve produced, so
        it is preserved exactly while the rows are pulled inside [lo, hi]:
        clip, then redistribute the residual across the rows that still have
        headroom, repeating until it closes. Sum is conserved at every step,
        so the period total never moves.

        It is impossible only when S falls outside [n·lo, n·hi]. There is no
        set of n values inside the bounds that adds to S, so the schema is
        genuinely contradictory and says so with the arithmetic that proves
        it, rather than quietly picking one declaration over the other.
        """
        params = self._get_column_params(table_name, column_name)
        lo, hi = params.get("min"), params.get("max")
        lo = float(lo) if isinstance(lo, (int, float)) and not isinstance(lo, bool) else None
        hi = float(hi) if isinstance(hi, (int, float)) and not isinstance(hi, bool) else None
        if lo is None and hi is None:
            return df
        if lo is not None and hi is not None and lo > hi:
            return df

        values = pd.to_numeric(df[column_name], errors="coerce")
        if values.dropna().empty:
            return df

        if time_col in df.columns:
            stamps = pd.to_datetime(df[time_col], errors="coerce")
            freq = {"day": "D", "week": "W", "month": "MS"}.get(str(time_unit), "MS")
            periods = stamps.dt.to_period({"D": "D", "W": "W", "MS": "M"}[freq])
        else:
            periods = pd.Series(0, index=df.index)

        from misata.feasibility import Conflict, InfeasibleSchema

        out = values.copy()
        conflicts: List[Conflict] = []
        for period, idx in df.groupby(periods.values, dropna=False).groups.items():
            block = values.loc[idx].dropna()
            n = len(block)
            if n == 0:
                continue
            target = float(block.sum())
            floor_total = n * lo if lo is not None else float("-inf")
            ceil_total = n * hi if hi is not None else float("inf")

            if target < floor_total - 1e-6 or target > ceil_total + 1e-6:
                bound = (f"min={lo:g}" if target < floor_total else f"max={hi:g}")
                needed = floor_total if target < floor_total else ceil_total
                where = f"{table_name}.{column_name}"
                conflicts.append(Conflict(
                    kind="curve_exceeds_column_bounds",
                    where=where,
                    declarations=[f"outcome_curve on {where}", f"{bound} on {column_name}"],
                    arithmetic=(f"period {period} needs a total of {target:,.2f} across "
                                f"{n} row(s), but {bound} allows {needed:,.2f}"),
                    remedy="widen the bound, change the target, or move rows into this period",
                ))
                continue

            fitted = block.clip(lower=lo, upper=hi).astype(float)
            for _ in range(64):
                residual = target - float(fitted.sum())
                if abs(residual) <= max(1e-9, abs(target) * 1e-12):
                    break
                if residual > 0:
                    headroom = (hi - fitted) if hi is not None else pd.Series(1.0, index=fitted.index)
                else:
                    headroom = (fitted - lo) if lo is not None else pd.Series(1.0, index=fitted.index)
                headroom = headroom.clip(lower=0.0)
                capacity = float(headroom.sum())
                if capacity <= 1e-12:
                    break
                fitted = (fitted + residual * headroom / capacity).clip(lower=lo, upper=hi)
            # Close any float dust on the row with the most room to absorb it.
            residual = target - float(fitted.sum())
            if abs(residual) > 1e-9:
                room = ((hi - fitted) if residual > 0 and hi is not None
                        else (fitted - lo) if residual < 0 and lo is not None
                        else pd.Series(1.0, index=fitted.index))
                if float(room.max()) > abs(residual):
                    fitted.loc[room.idxmax()] += residual
            out.loc[fitted.index] = fitted

        if conflicts:
            raise InfeasibleSchema(conflicts)

        df[column_name] = out
        return df

    def _warn_curve_bound_violations(self, df: pd.DataFrame, table_name: str, column_name: str) -> None:
        """Warn when an outcome curve pushed values past the declared min/max.

        Curve targets take precedence over marginal column bounds; this makes
        the sacrifice visible instead of silent.
        """
        params = self._get_column_params(table_name, column_name)
        lo = params.get("min")
        hi = params.get("max")
        lo = float(lo) if isinstance(lo, (int, float)) and not isinstance(lo, bool) else None
        hi = float(hi) if isinstance(hi, (int, float)) and not isinstance(hi, bool) else None
        if lo is None and hi is None:
            return

        values = pd.to_numeric(df[column_name], errors="coerce").dropna()
        if values.empty:
            return
        below = int((values < lo).sum()) if lo is not None else 0
        above = int((values > hi).sum()) if hi is not None else 0
        if not below and not above:
            return

        parts = []
        if below:
            parts.append(f"{below} row(s) below declared min={lo:g}")
        if above:
            parts.append(f"{above} row(s) above declared max={hi:g}")
        warn(
            f"Outcome curve on '{table_name}.{column_name}' pushed values past the "
            f"column's declared bounds: {'; '.join(parts)}. The curve takes "
            f"precedence over the declared min/max. Widen the bounds or soften "
            f"the curve to avoid this.",
            ConformanceWarning,
        )

    def _apply_time_density_curve(
        self,
        *,
        timestamps: pd.Series,
        points: List[Dict[str, Any]],
        pattern_type: str,
        time_unit: str,
        params: Dict[str, Any],
    ) -> pd.Series:
        """Resample timestamps by weighted time density instead of multiplying datetimes."""
        clean_timestamps = pd.to_datetime(timestamps, errors="coerce")
        if clean_timestamps.isna().all() or not points:
            return clean_timestamps

        start = pd.to_datetime(params.get("start"), errors="coerce")
        end = pd.to_datetime(params.get("end"), errors="coerce")
        if pd.isna(start):
            start = clean_timestamps.min()
        if pd.isna(end):
            end = clean_timestamps.max()
        if pd.isna(start) or pd.isna(end) or start >= end:
            return clean_timestamps

        if time_unit != "month":
            return clean_timestamps

        windows = list(pd.date_range(start.normalize().replace(day=1), end.normalize().replace(day=1), freq="MS"))
        if not windows:
            return clean_timestamps

        weights = self._resolve_time_density_weights(windows, points, pattern_type)
        if weights.sum() <= 0:
            return clean_timestamps
        probabilities = weights / weights.sum()

        counts = self.rng.multinomial(len(clean_timestamps), probabilities)
        sampled: List[pd.Timestamp] = []
        for window_start, count in zip(windows, counts, strict=True):
            if count <= 0:
                continue
            next_window = window_start + pd.offsets.MonthBegin(1)
            bucket_start = max(window_start, start)
            bucket_end = min(next_window, end + pd.Timedelta(days=1))
            if bucket_start >= bucket_end:
                continue
            start_ns = bucket_start.value
            end_ns = bucket_end.value
            random_ints = self.rng.integers(start_ns, end_ns, size=count)
            sampled.extend(pd.to_datetime(random_ints).tolist())

        if not sampled:
            return clean_timestamps

        sampled_series = pd.Series(pd.to_datetime(sampled))
        if len(sampled_series) < len(clean_timestamps):
            extra = clean_timestamps.sample(
                n=len(clean_timestamps) - len(sampled_series),
                replace=True,
                random_state=int(self.rng.integers(0, 2**31)),
            ).reset_index(drop=True)
            sampled_series = pd.concat([sampled_series, extra], ignore_index=True)
        elif len(sampled_series) > len(clean_timestamps):
            sampled_series = sampled_series.iloc[:len(clean_timestamps)].reset_index(drop=True)

        return sampled_series.sample(frac=1.0, random_state=int(self.rng.integers(0, 2**31))).reset_index(drop=True)

    def _resolve_time_density_weights(
        self,
        windows: List[pd.Timestamp],
        points: List[Dict[str, Any]],
        pattern_type: str,
    ) -> np.ndarray:
        """Convert relative curve points into per-window density weights."""
        if not windows:
            return np.array([], dtype=float)

        x_known = np.array([point["month"] for point in points], dtype=float)
        y_known = np.array([point["relative_value"] for point in points], dtype=float)
        y_known = np.maximum(y_known, 0.0)
        weights = np.ones(len(windows), dtype=float)

        if pattern_type in ["seasonal", "cyclic"]:
            for index, window in enumerate(windows):
                month_value = float(window.month)
                if month_value <= x_known.min():
                    weights[index] = y_known[0]
                elif month_value >= x_known.max():
                    weights[index] = y_known[-1]
                else:
                    weights[index] = np.interp(month_value, x_known, y_known)
        else:
            if len(windows) == 1:
                weights[0] = y_known[-1] if len(y_known) else 1.0
            else:
                x_norm = np.linspace(0.0, 1.0, len(windows))
                x_known_norm = (x_known - x_known.min()) / max(x_known.max() - x_known.min(), 1.0)
                weights = np.interp(x_norm, x_known_norm, y_known)

        return np.maximum(weights, 0.0)

    def _apply_exact_incidence(self, df: pd.DataFrame, table_name: str,
                               row_offset: Optional[int] = None) -> pd.DataFrame:
        """Replace probabilistic boolean/categorical incidence with exact counts.

        Column spec (boolean example):
            is_adverse_event:
              type: boolean
              exact_incidence:
                mode: exact
                rate: 0.22                     # 22% of rows become True
                group_by: arm                  # optional: apply per group
                rates:                         # optional: per-group rates
                  placebo: 0.15
                  low_dose: 0.22
                  high_dose: 0.08

        Under ``mode: exact`` the engine assigns True to exactly
        ``round_half_up(rows * rate)`` rows of the table (ties round up) and
        distributes them randomly.  The remaining rows are always False.
        The total is split over the batches by largest remainder, so each
        batch holds within one of ``rate * batch_rows`` and the table total
        does not depend on the batch size.  With ``group_by`` and ``rates``
        each group's total is ``round_half_up(group_rows * rate)``.  This eliminates
        Bernoulli sampling noise so the generated dataset is auditable
        against its own spec.
        """
        columns = self.config.columns.get(table_name, [])
        for col in columns:
            spec = col.distribution_params.get("exact_incidence")
            if not spec or spec.get("mode", "probabilistic") != "exact":
                continue
            if col.name not in df.columns:
                continue

            group_by = spec.get("group_by")
            global_rate = float(spec.get("rate", 0.5))
            per_group_rates: dict = spec.get("rates", {})

            if group_by and group_by in df.columns and per_group_rates:
                values = np.zeros(len(df), dtype=bool)
                for grp, rate in per_group_rates.items():
                    idx = np.where(df[group_by].astype(str) == str(grp))[0]
                    key = (table_name, "exact_incidence", col.name, str(grp))
                    n_true = self._cumulative_quota(key, float(rate), len(idx))
                    if n_true > 0:
                        chosen = self.rng.choice(len(idx), size=n_true, replace=False)
                        values[idx[chosen]] = True
                df[col.name] = values
            else:
                n = len(df)
                key_all = (table_name, "exact_incidence", col.name)
                n_true = self._batch_quota(key_all, table_name, global_rate, n, row_offset)
                values = np.zeros(n, dtype=bool)
                chosen = self.rng.choice(n, size=n_true, replace=False)
                values[chosen] = True
                df[col.name] = self.rng.permutation(values)

        return df

    def _apply_time_series_columns(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Generate within-entity autocorrelated sequences for longitudinal data.

        Column spec:
            hba1c:
              type: float
              time_series:
                entity_id: patient_id          # groups rows into per-entity series
                order_by: visit_number         # sort key within each entity
                model: AR1                     # AR1 | linear_trend | random_walk | mean_reversion
                phi: 0.72                      # AR(1) autocorrelation coefficient
                noise_std: 0.30               # per-step noise std-dev
                anchor_column: hba1c_baseline  # starting value column (same table or @parent.col)
                trend:
                  slope_mean: -0.08            # mean slope per step
                  slope_std: 0.02              # per-entity slope variability

        The column must already exist in ``df`` (seeded from its base
        distribution).  This pass re-writes its values to follow the declared
        autocorrelation structure within each entity group.
        """
        columns = self.config.columns.get(table_name, [])
        for col in columns:
            spec = col.distribution_params.get("time_series")
            if not spec or col.name not in df.columns:
                continue

            entity_id = spec.get("entity_id")
            order_by = spec.get("order_by")
            model = spec.get("model", "AR1").upper()
            phi = float(spec.get("phi", 0.7))
            noise_std = float(spec.get("noise_std", 0.3))
            anchor_col = spec.get("anchor_column")
            trend_spec = spec.get("trend", {})
            slope_mean = float(trend_spec.get("slope_mean", 0.0))
            slope_std = float(trend_spec.get("slope_std", 0.0))

            if not entity_id or entity_id not in df.columns:
                continue

            result = df[col.name].astype(float).copy()

            for entity, grp_idx in df.groupby(entity_id).groups.items():
                grp = df.loc[grp_idx].copy()
                if order_by and order_by in grp.columns:
                    grp = grp.sort_values(order_by)
                    grp_idx = grp.index

                n = len(grp)
                if n == 0:
                    continue

                # Starting value: anchor column if present, else first generated value
                if anchor_col and anchor_col in grp.columns:
                    x0 = float(grp[anchor_col].iloc[0])
                else:
                    x0 = float(result.loc[grp_idx[0]])

                # Per-entity slope (for trend models)
                slope = float(self.rng.normal(slope_mean, slope_std)) if slope_std > 0 else slope_mean

                series = np.empty(n)
                series[0] = x0
                noise = self.rng.normal(0, noise_std, size=n)

                if model in ("AR1", "AUTOREGRESSIVE"):
                    for i in range(1, n):
                        series[i] = phi * series[i - 1] + (1 - phi) * x0 + slope * i + noise[i]
                elif model == "LINEAR_TREND":
                    for i in range(n):
                        series[i] = x0 + slope * i + noise[i]
                elif model == "RANDOM_WALK":
                    for i in range(1, n):
                        series[i] = series[i - 1] + noise[i]
                elif model == "MEAN_REVERSION":
                    mean_level = float(spec.get("mean_level", x0))
                    for i in range(1, n):
                        series[i] = series[i - 1] + phi * (mean_level - series[i - 1]) + noise[i]
                else:
                    series = result.loc[grp_idx].values

                result.loc[grp_idx] = series

            df[col.name] = result

        return df
