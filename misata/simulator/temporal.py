"""Time coherence within a row, across tables and through activity rhythms.

:class:`TemporalMixin` keeps timestamps in order: a column declared after
another or relative to its parent's time, children that postdate their
parents, self-referencing rows that follow their referent, hour-of-day and
weekday rhythms read from the domain, and columns copied down from the
parent row (its time, its price) staying equal to the parent's value.
"""

import re
from typing import Any, Optional

import numpy as np
import pandas as pd

from misata.clock import window_end
from misata.exceptions import ConformanceWarning, warn
from misata.intervals import gap_followers
from misata.schema import Column
from misata.simulator._helpers import _PARENT_OWNED_ATTRS, _causal_start, _warn_latest_misses
from misata.simulator._host import SimulatorHost


class TemporalMixin(SimulatorHost):
    """Time and parent-copy coherence for :class:`~misata.simulator.DataSimulator`."""

    def _lifecycle_timestamps(self, table_name: str) -> set:
        """Per-state timestamp columns a lifecycle on this table owns."""
        owned: set = set()
        for spec in (getattr(self.config, "lifecycles", None) or []):
            if spec.table == table_name:
                owned.update(spec.timestamp_columns())
        return owned

    def _derived_time_columns(self, table_name: str) -> set:
        """Timestamps that are consequences rather than causes.

        A causality pass asks "when did this parent come into existence" and
        answers with its earliest date. That is wrong for any timestamp the row
        acquires *later*: an ingest time written by a LateArrival declaration,
        or a per-state lifecycle timestamp. Including them makes the parent look
        older than it is and produces spurious "child precedes parent" findings.
        """
        derived: set = set()
        for spec in (getattr(self.config, "late_arrivals", None) or []):
            if spec.table == table_name:
                derived.add(spec.ingest_time)
        for spec in (getattr(self.config, "lifecycles", None) or []):
            if spec.table == table_name:
                derived.update(spec.timestamp_columns())
        return derived

    def _domain_hour_weights(self) -> list:
        """Hour-of-day rhythm for human actions, by domain.

        - ecommerce/food: peaks lunch + evening
        - fintech/hr: business hours 9-5
        - gaming/social: evening + night heavy
        - default: mild daytime bias
        """
        domain = (self.config.domain or "").lower()

        if domain in ("ecommerce", "fooddelivery", "marketplace"):
            # Peaks: 11am-2pm lunch, 7pm-10pm evening
            return [1,1,1,1,1,1,2,3,5,7,9,12,13,12,10,8,7,10,14,15,12,8,4,2]
        if domain in ("fintech", "hr", "healthcare", "realestate"):
            # Business hours 8am-6pm
            return [1,1,1,1,1,2,4,8,14,16,16,15,13,15,16,14,12,8,5,3,2,2,1,1]
        if domain in ("gaming", "social"):
            # Evening/night heavy: 6pm-2am
            return [8,6,4,3,2,1,1,1,2,3,4,5,6,6,6,6,8,10,14,16,18,18,16,12]
        if domain in ("transport", "mobility", "rideshare", "taxi", "nightlife"):
            # Ride demand: a morning commute, an evening peak, and a long tail
            # past midnight; the trough is 4-6am, not midnight. Real taxi trips
            # do not follow a daytime-only rhythm.
            return [7,5,4,3,2,2,3,5,7,7,7,7,7,7,7,7,8,9,10,10,10,10,10,9]
        if domain in ("saas", "edtech"):
            # Workday with morning/afternoon bias
            return [1,1,1,1,1,2,4,9,14,16,15,13,12,14,15,13,11,8,5,4,3,2,2,1]
        # Generic mild daytime bias
        return [1,1,1,1,1,2,4,7,10,12,12,11,11,12,12,11,10,9,7,6,4,3,2,1]

    def _domain_weekend_factor(self) -> float:
        """Share of weekend activity kept, by domain. Work happens on
        weekdays; consumer activity dips less."""
        domain = (self.config.domain or "").lower()
        if domain in ("fintech", "hr", "healthcare", "realestate", "saas", "edtech"):
            return 0.5
        if domain in ("gaming", "social", "transport", "mobility", "rideshare", "taxi",
                      "nightlife"):
            return 1.0
        return 0.8

    def _parent_relative_times(self, params: dict[str, Any], table_data: pd.DataFrame | None,
                               size: int, table_name: str, column: Column, *,
                               date_only: bool) -> np.ndarray | None:
        """Times that follow each row's parent's time by a declared gap in days.

        ``relative_to`` names the parent's column (``"encounters.discharged_at"``),
        reached through the relationship from ``table_name`` to that parent,
        and ``min_delta_days`` to ``max_delta_days``, both included, bound the
        gap, as they do for ``after_column``; ``delta_shape: "skewed"`` makes
        most gaps short. A ``date`` is its parent's calendar day plus the gap
        in days; a ``datetime`` takes the daily and weekly rhythm of its own
        mechanism within its gap, so it does not repeat its parent's time of
        day. ``latest`` bounds the result: a time the gap would carry past it
        lands at a uniform point before ``latest`` instead (see
        :meth:`_no_later_than`), so the data does not reach beyond its end and
        gathers no pile of rows there. Returns None when the column declares
        no parent time or is drawn without its row (``table_data`` is None).

        Raises:
            SchemaValidationError: when the parent time cannot be reached. The
                feasibility check refuses such a schema first; this guards a
                run that skipped it, since the column's own range could place
                a child before its parent.
        """
        if "relative_to" not in params or table_data is None:
            return None
        rel_table, _, rel_col = str(params["relative_to"]).partition(".")
        relationship = next((rel for rel in self.config.relationships
                             if rel.child_table == table_name
                             and rel.parent_table == rel_table), None)
        parent_df = self.context.get(rel_table)
        where = f"{table_name}.{column.name}"
        if (relationship is None or relationship.child_key not in table_data.columns
                or parent_df is None or rel_col not in parent_df.columns):
            from misata.errors import SchemaValidationError

            raise SchemaValidationError(
                f"{where}: relative_to {params['relative_to']!r} names no parent time "
                f"reachable through a relationship from {table_name}")
        parent_times = parent_df.set_index(relationship.parent_key)[rel_col]
        base = pd.DatetimeIndex(pd.to_datetime(
            parent_times.reindex(table_data[relationship.child_key].values).values))
        if date_only:
            base = base.normalize()
        min_delta = params.get("min_delta_days", 0)
        max_delta = params.get("max_delta_days", 365)
        shifted = base + pd.to_timedelta(self._gap_days(params, min_delta, max_delta + 1, size),
                                         unit="D")
        earliest = base + pd.Timedelta(days=min_delta)
        if date_only:
            return self._no_later_than(shifted, earliest, base,
                                       params.get("latest"), date_only=True,
                                       where=where, parent=params["relative_to"]).values
        latest = base + pd.Timedelta(days=max_delta)
        if earliest.notna().any():
            shaped = self._shape_activity_times(
                shifted, table_name, column, earliest.min(), latest.max(), date_only=False)
            shifted = shaped.where((shaped >= earliest) & (shaped <= latest), shifted)
        return self._no_later_than(shifted, earliest, base, params.get("latest"),
                                   date_only=False, where=where,
                                   parent=params["relative_to"]).values

    def _no_later_than(self, times: pd.DatetimeIndex, earliest: pd.DatetimeIndex,
                       base: pd.DatetimeIndex, latest: Any, *, date_only: bool,
                       where: str, parent: str) -> pd.DatetimeIndex:
        """``times`` with each one past ``latest`` moved to a uniform point before it.

        ``base`` is the time each row follows: its parent's (``relative_to``)
        or its own row's (``after_column``), named by ``parent``. A row lands
        between its earliest time and ``latest``; one whose earliest time is
        itself past ``latest`` (a base within the minimum gap of it) lands
        between its base and ``latest``, so only those rows have their gap
        shortened. A row whose base is past ``latest`` keeps its time, since
        no time after its base can hold. A ``ConformanceWarning`` counts the
        rows of each kind. Whole seconds, or whole days for a ``date``, which
        counts from its base's calendar day and compares that day with the
        bound's.
        """
        if latest is None:
            return times
        second = 1_000_000_000
        bound = pd.Timestamp(latest).as_unit("ns")
        bound = bound.normalize() if date_only else bound
        times, earliest, base = times.as_unit("ns"), earliest.as_unit("ns"), base.as_unit("ns")
        if date_only:
            base = base.normalize()
        over = np.asarray((times > bound) & (base <= bound), dtype=bool)
        _warn_latest_misses(times, earliest, base, bound, over, date_only=date_only,
                            where=where, parent=parent)
        if not over.any():
            return times
        start = np.where(earliest[over].asi8 <= bound.value, earliest[over].asi8,
                         base[over].asi8)
        room = bound.value - start
        landing = start + (np.floor(room * self.rng.random(int(over.sum())) / second)
                           .astype(np.int64) * second)
        values = times.asi8.copy()
        values[over] = landing
        moved = pd.DatetimeIndex(values.view("datetime64[ns]"))
        return moved.normalize() if date_only else moved

    def _gap_days(self, params: dict[str, Any], low: int, high: int, size: int) -> np.ndarray:
        """Whole-day gaps from ``low`` up to, not including, ``high``.

        Callers pass ``max_delta_days + 1`` as ``high``, so the declared
        maximum is a gap that occurs.

        Uniform by default; ``delta_shape: "skewed"`` makes most gaps short
        and a few long, as the wait for a claim's decision or a delivery is.
        """
        if params.get("delta_shape") == "skewed":
            span = max(high - 1 - low, 0)
            return low + np.minimum(np.floor(self.rng.exponential(span / 4.0, size)),
                                    span).astype(int)
        return self.rng.integers(low, high, size=size)

    def _after_column_times(self, params: dict[str, Any], table_data: Optional[pd.DataFrame],
                            size: int, table_name: str, column: Column, *,
                            date_only: bool) -> Optional[np.ndarray]:
        """Times that follow a same-row base column by a declared gap in days.

        ``after_column`` names the base (a claim is resolved after it was
        filed), ``min_delta_days`` and ``max_delta_days`` bound the gap, and
        ``delta_shape: "skewed"`` makes most gaps short and a few long. The
        derived moment takes the weekly and daily rhythm of its own mechanism
        wherever that keeps it within the gap; a row the rhythm would carry
        outside keeps the plain shifted moment. A ``date`` is its base's
        calendar day plus the gap in days, whatever time of day the base
        carried; a ``datetime`` keeps a time of day.
        ``latest`` bounds the result as it does a time ``relative_to`` its
        parent's (see :meth:`_no_later_than`).
        Returns None when the column declares no base or the base is not
        generated yet, so the column falls back to its declared range.
        """
        base_col = str(params.get("after_column") or "")
        if not base_col or table_data is None or base_col not in table_data.columns:
            return None
        min_delta = params.get("min_delta_days", 1)
        max_delta = params.get("max_delta_days", 30)
        deltas = self._gap_days(params, min_delta, max_delta + 1, size)
        base = pd.DatetimeIndex(pd.to_datetime(table_data[base_col], errors="coerce"))
        if date_only:
            base = base.normalize()
        shifted = base + pd.to_timedelta(deltas, unit="D")
        earliest = base + pd.Timedelta(days=min_delta)
        latest = base + pd.Timedelta(days=max_delta)
        if earliest.notna().any():
            shaped = self._shape_activity_times(
                shifted, table_name, column, earliest.min(), latest.max(), date_only=date_only)
            shifted = shaped.where((shaped >= earliest) & (shaped <= latest), shifted)
        shifted = self._no_later_than(pd.DatetimeIndex(shifted), pd.DatetimeIndex(earliest), base,
                                      params.get("latest"), date_only=date_only,
                                      where=f"{table_name}.{column.name}", parent=base_col)
        if params.get("max_date") == "today":
            # "Today" is the end of the table's declared time window.
            today = window_end(self.config.get_columns(table_name))
            shifted = shifted.where(~(shifted > today), today)
        if date_only:
            return pd.DatetimeIndex(shifted).normalize().values
        return pd.DatetimeIndex(shifted).values

    def _shape_activity_times(
        self,
        values: pd.DatetimeIndex,
        table_name: str,
        column: Column,
        start: pd.Timestamp,
        end: pd.Timestamp,
        *,
        date_only: bool,
    ) -> pd.DatetimeIndex:
        """Give generated timestamps the weekly and daily rhythm of their
        mechanism (see :mod:`misata.temporal_profiles`).

        Uniform draws make 3am as busy as noon and Sunday as busy as
        Tuesday, two of the fastest tells of generated data. Rows that the
        weekend shift would push outside the declared range keep their
        original day. Curve time columns are left alone, because moving a
        row across a period boundary would break the declared aggregate;
        ``time_profile: "uniform"`` opts out.
        """
        from dataclasses import replace

        from misata.temporal_profiles import (
            HUMAN_ACTION,
            apply_temporal_profile,
            classify_temporal,
            damp_weekends,
        )

        params = column.distribution_params or {}
        if params.get("time_profile") == "uniform" or len(values) == 0:
            return values
        curve_cols = {getattr(c, "time_column", None)
                      for c in list(getattr(self.config, "outcome_curves", None) or [])
                      + list(getattr(self.config, "rate_curves", None) or [])
                      if getattr(c, "table", None) == table_name}
        if column.name in curve_cols:
            return values
        profile = classify_temporal(column.name, table_name)
        if profile is HUMAN_ACTION:
            wf = self._domain_weekend_factor()
            # Support desks, B2B work and office tools are weekday businesses
            # whatever the store's own domain is: tickets thin out at weekends.
            if re.search(r"ticket|support|incident|helpdesk|case|timesheet|meeting",
                         table_name.lower()):
                wf = min(wf, 0.45)
            profile = replace(profile, weekend_factor=wf)
        # Learned rhythms (from mimic, or declared) replace the name-guessed ones.
        hour_w = params.get("hour_weights")
        weekday_w = params.get("weekday_weights")
        hour_w = hour_w if isinstance(hour_w, (list, tuple)) and len(hour_w) == 24 else None
        weekday_w = (weekday_w if isinstance(weekday_w, (list, tuple)) and len(weekday_w) == 7
                     else None)
        if hour_w is not None:
            profile = replace(profile, hour_weights=list(hour_w))
        if weekday_w is not None:
            profile = replace(profile, weekend_factor=1.0)
        values = pd.DatetimeIndex(values)
        if date_only:
            if profile.date_only:
                return values
            shaped = damp_weekends(values, profile.weekend_factor, self.rng)
        else:
            shaped = apply_temporal_profile(
                values, profile, self.rng,
                domain_hour_weights=self._domain_hour_weights())
        if weekday_w is not None:
            # Move each row to a weekday drawn from the declared shares,
            # within its own week, so the date range barely moves.
            w = np.asarray(weekday_w, dtype=float)
            if w.sum() > 0:
                target = self.rng.choice(7, size=len(shaped), p=w / w.sum())
                shift = target - np.asarray(shaped.day_of_week)
                shaped = shaped + pd.to_timedelta(shift, unit="D")
        lo = pd.Timestamp(start).normalize()
        hi = pd.Timestamp(end)
        if hi.normalize() == hi:
            hi = hi + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
        out_of_range = (shaped < lo) | (shaped > hi)
        if out_of_range.any():
            shaped = shaped.where(~out_of_range, values)
        return shaped

    def _add_realistic_time(
        self,
        dates: pd.DatetimeIndex,
        table_name: str,
        size: int,  # noqa: ARG002 — kept for call-site compatibility
        column_name: str = "",
    ) -> pd.DatetimeIndex:
        """Shape datetimes with the temporal profile their semantics demand."""
        from misata.temporal_profiles import apply_temporal_profile, classify_temporal

        profile = classify_temporal(column_name, table_name)
        return apply_temporal_profile(
            dates, profile, self.rng, domain_hour_weights=self._domain_hour_weights()
        )

    def _fix_self_referential_temporal(
        self, df: pd.DataFrame, table_name: str
    ) -> pd.DataFrame:
        """A row in a self-referential hierarchy cannot predate its own parent.

        :meth:`_fix_cross_table_temporal` deliberately skips self-references,
        because the parent is in the same frame and a naive pass could chase its
        own tail. That left an org created before the org it nests inside, which
        the Warren suite found 20 times.

        Safe here because :meth:`_generate_self_referential_fk` only ever points
        backwards in insertion order: one forward sweep in that order is a
        topological order, so a parent is already final by the time its children
        are read.
        """
        rels = [r for r in self.config.relationships
                if r.child_table == table_name and r.parent_table == table_name]
        if not rels:
            return df
        for rel in rels:
            if rel.child_key not in df.columns or rel.parent_key not in df.columns:
                continue
            dt_cols = [c for c in df.columns
                       if pd.api.types.is_datetime64_any_dtype(df[c])]
            if not dt_cols:
                continue
            anchor = dt_cols[0]
            pos = {k: i for i, k in enumerate(df[rel.parent_key].to_numpy())}
            stamps = df[anchor].to_numpy(dtype="datetime64[ns]").astype("int64")
            parents = df[rel.child_key].to_numpy()
            one_day = 86_400_000_000_000
            moved = 0
            for i in range(len(df)):
                p = parents[i]
                if p is None or (isinstance(p, float) and np.isnan(p)):
                    continue
                j = pos.get(p)
                if j is None or j == i:
                    continue
                if stamps[i] < stamps[j]:
                    stamps[i] = stamps[j] + one_day
                    moved += 1
            if moved:
                df[anchor] = stamps.astype("datetime64[ns]")
        return df

    def _fix_cross_table_temporal(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """A child row's events cannot predate the parent it belongs to.

        An order cannot be placed before the customer signed up; a review
        cannot be written before the order it reviews. Generated independently,
        a child's timestamps have no knowledge of the parent's, so ~40% of rows
        land before their parent exists and the first temporal JOIN exposes it.

        For each FK parent, the parent's earliest timestamp (its "birth", the
        row-wise minimum over the parent's datetime columns) is looked up per
        child row. Every child row whose earliest timestamp precedes that birth
        is shifted forward by a single per-row delta applied to ALL of its
        datetime columns, which enforces causality while preserving the row's
        internal ordering and gaps. Columns with an explicit parent-relative
        derivation (``relative_to``/``after_column``) are left untouched.
        """
        rels = [r for r in self.config.relationships if r.child_table == table_name]
        if not rels:
            return df

        def _dt_cols(frame, names):
            out = []
            for c in names:
                if c in frame.columns and pd.api.types.is_datetime64_any_dtype(frame[c]):
                    out.append(c)
            return out

        col_params = {
            c.name: (c.distribution_params or {})
            for c in self.config.columns.get(table_name, [])
        }
        # Child date columns eligible to be shifted (skip explicitly derived).
        child_dt = [
            c for c in _dt_cols(df, df.columns)
            if not any(k in col_params.get(c, {})
                       for k in ("relative_to", "after_column", "formula", "depends_on"))
        ]
        if not child_dt:
            return df

        # A row's birth is its earliest causal date. Lifecycle and ingest
        # timestamps are consequences of the row, so they move with the shift
        # but never define how far it must go.
        derived = self._derived_time_columns(table_name)
        causal_dt = [c for c in child_dt if c not in derived] or child_dt
        child_min = df[causal_dt].min(axis=1)
        # A strict-inequality nudge so the child starts after, not exactly on,
        # the parent's birth (lognormal hours, capped at ~30 days). Whole
        # seconds only, so the shift never leaks sub-second noise into dates.
        eps_secs = np.minimum(
            self.rng.lognormal(np.log(6 * 3600), 1.1, size=len(df)), 30 * 86400
        ).astype("int64")
        epsilon = pd.to_timedelta(eps_secs, unit="s")
        one_sec = pd.Timedelta(seconds=1)
        # A row dated by calendar days alone is not before a parent born at
        # the start of the same day, so its hard floor is that day itself.
        types = {c.name: c.type for c in self.config.columns.get(table_name, [])}
        days_only = all(types.get(c) == "date" for c in causal_dt)
        total_shift = pd.Series(pd.Timedelta(0), index=df.index)
        strict_shift = pd.Series(pd.Timedelta(0), index=df.index)

        for rel in rels:
            parent_df = self.context.get(rel.parent_table)
            if parent_df is None or rel.child_key not in df.columns:
                continue
            # An ingest timestamp records when a row was *recorded*, not when
            # anything happened, so it must never define a parent's birth. Left
            # in, it drags the parent's earliest date backwards and lets genuine
            # children appear to precede their parent. Same for lifecycle
            # timestamps, which are consequences of the row, not its origin.
            parent_dt = [c for c in _dt_cols(parent_df, parent_df.columns)
                         if c not in self._derived_time_columns(rel.parent_table)]
            if not parent_dt:
                continue
            if not parent_dt:
                continue
            parent_birth = parent_df.set_index(rel.parent_key)[parent_dt].min(axis=1)
            # Duplicate parent keys can occur in self-referential/looped data;
            # keep the first so reindex stays 1-to-1.
            parent_birth = parent_birth[~parent_birth.index.duplicated(keep="first")]
            mapped = parent_birth.reindex(df[rel.child_key].values)
            mapped.index = df.index
            start = _causal_start(df, rel, child_min)
            # A key drawn by temporal eligibility already names a parent alive
            # at the row's moment, so the row keeps its time: only the hard
            # floor below applies, never the comfortable margin.
            if not (rel.parent_time and rel.child_time):
                required = mapped + epsilon                  # earliest allowed child start
                deficit = (required - (start + total_shift))
                deficit = deficit.where(deficit > pd.Timedelta(0), pd.Timedelta(0))
                total_shift = total_shift + deficit.fillna(pd.Timedelta(0))
            # The hard causality floor: one second after the parent's birth,
            # or the birth itself for a day-dated row and a parent born at midnight.
            floor = mapped + (one_sec if not days_only else
                              pd.Series(np.where(mapped == mapped.dt.normalize(),
                                                 pd.Timedelta(0), one_sec), index=df.index))
            strict = floor - (start + strict_shift)
            strict = strict.where(strict > pd.Timedelta(0), pd.Timedelta(0))
            strict_shift = strict_shift + strict.fillna(pd.Timedelta(0))

        if (total_shift > pd.Timedelta(0)).any():
            # Whole days, not hours: shifting by the exact deficit plus a few
            # hours parked every moved row in the small hours after its
            # parent's (often midnight) birth, so a fifth of all orders
            # landed between 1am and 5am. A whole-day shift still clears the
            # deficit and keeps each row's own time of day.
            total_shift = total_shift.dt.ceil("D")
            strict_shift = strict_shift.dt.ceil("s")
            # The comfortable shift must not push any column past its declared
            # end: cap each row's shift at the tightest remaining headroom
            # across its shifted columns. When even the hard causality floor
            # exceeds the headroom (parent born at the window's edge),
            # causality wins over the bound, loudly.
            # Soft cap (declared column ends): causality may exceed it, with
            # a warning.
            cap_soft = pd.Series(pd.Timedelta.max, index=df.index)
            for c in child_dt:
                declared_end = col_params.get(c, {}).get("end")
                if declared_end is None:
                    continue
                try:
                    end_ts = pd.Timestamp(declared_end)
                except (TypeError, ValueError):
                    continue
                if end_ts.normalize() == end_ts:
                    end_ts = end_ts + pd.Timedelta(days=1) - one_sec  # within that day
                cap_soft = np.minimum(cap_soft, (end_ts - df[c]).dt.floor("s"))
            # Hard cap (exact-curve period buckets): a shifted row must stay
            # inside its bucket, or value would cross a period boundary and
            # break the declared aggregate. Declared aggregates outrank the
            # causality fix, so this cap is never exceeded.
            from misata.engines.fact_engine import PERIOD_INDEX_COLUMN
            cap_hard = pd.Series(pd.Timedelta.max, index=df.index)
            if PERIOD_INDEX_COLUMN in df.columns:
                for curve in self._get_exact_outcome_curves(table_name):
                    t_col = getattr(curve, "time_column", None)
                    if t_col not in df.columns:
                        continue
                    try:
                        resolved = self.fact_engine._resolve_curve(
                            curve, self.config.get_columns(table_name))
                        bucket_ends = pd.Series(
                            [b.end for b in resolved.buckets])
                        row_end = bucket_ends.reindex(
                            df[PERIOD_INDEX_COLUMN].values).values
                        row_end = pd.Series(pd.to_datetime(row_end),
                                            index=df.index)
                        cap_hard = np.minimum(
                            cap_hard,
                            (row_end - one_sec - df[t_col]).dt.floor("s"))
                    except Exception:  # noqa: BLE001 - a curve whose buckets cannot be resolved adds no hard cap
                        continue
            cap = np.minimum(cap_soft, cap_hard)
            capped = np.minimum(total_shift, cap.where(cap > pd.Timedelta(0), pd.Timedelta(0)))
            final_shift = np.maximum(capped, strict_shift)
            # Declared aggregates win over causality: never cross a bucket.
            cap_hard_nonneg = cap_hard.where(cap_hard > pd.Timedelta(0), pd.Timedelta(0))
            unresolved = int((final_shift > cap_hard_nonneg).sum())
            final_shift = np.minimum(final_shift, cap_hard_nonneg)
            soft_overruns = int((final_shift > cap_soft).sum())
            if soft_overruns:
                warn(
                    f"Table '{table_name}': {soft_overruns} row(s) must "
                    f"postdate a parent born at the edge of the declared date "
                    f"range; causality takes precedence over the declared max "
                    f"date. Widen the child's date range to avoid this.",
                    ConformanceWarning,
                )
            if unresolved:
                warn(
                    f"Table '{table_name}': {unresolved} row(s) cannot both "
                    f"postdate their parent and stay inside their declared "
                    f"aggregate period; the declared aggregate takes "
                    f"precedence and these rows keep their period with "
                    f"causality unresolved. The story audit will report "
                    f"them. Align the parent's date range with the curve "
                    f"window to avoid this.",
                    ConformanceWarning,
                )
            # A date rounds forward only while that keeps it inside its
            # declared end, unless causality already carried the row past it.
            room = cap_hard_nonneg.where(final_shift > cap_soft, np.minimum(cap_hard_nonneg, cap_soft))
            self._shift_times(df, table_name, child_dt, final_shift, room)
        return df

    def _shift_times(self, df: pd.DataFrame, table_name: str, columns: list[str],
                     shift: pd.Series, cap: pd.Series) -> None:
        """Move ``columns`` of ``df``, and the times that follow them, by each row's ``shift``.

        A ``date`` is a calendar day, so a shift of a few hours must not hand
        it a time of day: one counted from a moved base moves by the calendar
        days its base's day moved, keeping its declared gap in days; any other
        rounds forward to the next day (still after the parent), or back to
        the same day where rounding forward would cross a curve bucket or the
        column's declared end (``cap`` is each row's room before either).
        """
        params = {c.name: c.distribution_params or {}
                  for c in self.config.columns.get(table_name, [])}
        types = {c.name: c.type for c in self.config.columns.get(table_name, [])}
        before: dict[str, pd.Series] = {}
        for c in columns + gap_followers(self.config, table_name, df, columns):
            before[c] = df[c]
            shifted = df[c] + shift
            base = params.get(c, {}).get("after_column")
            if types.get(c) == "date" and base in before:
                shifted = df[c] + (pd.to_datetime(df[base]).dt.floor("D")
                                   - pd.to_datetime(before[base]).dt.floor("D"))
            elif types.get(c) == "date":
                ceiled = shifted.dt.ceil("D")
                over = (shift + (ceiled - shifted)) > cap
                shifted = ceiled.where(~over, shifted.dt.floor("D"))
            df[c] = self._moved_follower_by_latest(df, table_name, c, shifted,
                                                   types.get(c) == "date")

    def _moved_follower_by_latest(self, df: pd.DataFrame, table_name: str, column: str,
                                  moved: pd.Series, date_only: bool) -> pd.Series:
        """``moved`` kept no later than ``column``'s declared ``latest``.

        A time declared ``after_column`` moves with its base to keep its gap;
        a move that carries it past ``latest`` lands it before ``latest``
        instead, as its generation would have (see :meth:`_no_later_than`).
        """
        params = next((c.distribution_params or {} for c in self.config.get_columns(table_name)
                       if c.name == column), {})
        base_col = str(params.get("after_column") or "")
        if params.get("latest") is None or base_col not in df.columns:
            return moved
        base = pd.DatetimeIndex(pd.to_datetime(df[base_col], errors="coerce"))
        if date_only:
            base = base.normalize()
        earliest = base + pd.Timedelta(days=params.get("min_delta_days", 1))
        bounded = self._no_later_than(pd.DatetimeIndex(moved), earliest, base, params["latest"],
                                      date_only=date_only, where=f"{table_name}.{column}",
                                      parent=base_col)
        return pd.Series(bounded, index=moved.index)

    def _fix_denormalized_parent_columns(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """A denormalized copy of a parent attribute must equal the parent's.

        When a child table carries a column that ALSO exists on an FK parent
        AND the column name carries the parent's head noun (transactions.
        merchant_city ↔ merchants.merchant_city), the child value is the
        parent's value for that row. Generated independently, they would
        disagree on almost every row and the first JOIN would expose it.
        The head-noun requirement keeps generic names (status, created_at)
        from being overwritten wrongly. Columns with their own declared
        derivation (depends_on, formula, rollup) are left alone.
        """
        rels = [r for r in self.config.relationships if r.child_table == table_name]
        if not rels:
            return df
        col_params = {
            c.name: (c.distribution_params or {})
            for c in self.config.columns.get(table_name, [])
        }
        for rel in rels:
            parent_df = self.context.get(rel.parent_table)
            if parent_df is None or rel.child_key not in df.columns:
                continue
            head = rel.parent_table.lower().rstrip("s")
            shared = [
                c for c in df.columns
                if c in parent_df.columns
                and c != rel.child_key
                and not c.lower().endswith("_id")
                and (
                    c.lower().startswith(head + "_")
                    # A parent-owned attribute shared by exact name is the
                    # parent's value: an order_item's unit_price is the
                    # product's price, not an independent draw. Restricted to
                    # intrinsic attributes so generic columns (status, name,
                    # created_at) are never blindly copied across a join.
                    or c.lower() in _PARENT_OWNED_ATTRS
                )
                and not any(k in col_params.get(c, {}) for k in ("depends_on", "formula", "rollup"))
            ]
            if not shared:
                continue
            parent_idx = parent_df.set_index(rel.parent_key)
            for c in shared:
                mapped = df[rel.child_key].map(parent_idx[c])
                declared = col_params.get(c, {}).get("choices")
                if declared:
                    # The child declares its own vocabulary for this column.
                    # If the parent's values fall outside it, this is NOT a
                    # denormalized copy (a support ticket's category is not
                    # the product's category); the declaration wins.
                    allowed = {str(v) for v in declared}
                    seen = {str(v) for v in mapped.dropna().unique()}
                    if not seen.issubset(allowed):
                        continue
                df[c] = mapped.where(mapped.notna(), df[c])
        return df

    _AMOUNT_COLS = ("amount", "total", "total_amount", "order_total", "subtotal",
                    "line_total", "total_price")

    _QTY_COLS = ("quantity", "qty", "units")

    def _fix_amount_from_parent_price(self, df: pd.DataFrame, table_name: str,
                                      protected: set) -> pd.DataFrame:
        """An order line's amount is its product's price times its quantity.

        Drawn independently, an amount rarely equals ``price * quantity`` and
        is often below a single unit's price, which the first JOIN to products
        exposes. When a row has a quantity and references
        a parent with a price, the amount is derived. Columns that carry a
        declared outcome (curve, rollup, formula, dependency) or are otherwise
        protected keep their values: the declaration wins.
        """
        qty = next((c for c in self._QTY_COLS if c in df.columns), None)
        amt = next((c for c in self._AMOUNT_COLS if c in df.columns), None)
        if qty is None or amt is None or amt in protected:
            return df
        params = next((c.distribution_params or {} for c in self.config.columns.get(table_name, [])
                       if c.name == amt), {})
        if any(k in params for k in ("formula", "rollup", "depends_on", "after_column")):
            return df
        for curve in list(getattr(self.config, "outcome_curves", None) or []):
            if getattr(curve, "table", None) == table_name and \
                    getattr(curve, "column", None) == amt:
                return df
        for rel in self.config.relationships:
            if rel.child_table != table_name or rel.child_key not in df.columns:
                continue
            parent_df = self.context.get(rel.parent_table)
            if parent_df is None or rel.parent_key not in parent_df.columns:
                continue
            price_col = next((c for c in ("price", "unit_price", "list_price")
                              if c in parent_df.columns), None)
            if price_col is None:
                continue
            prices = df[rel.child_key].map(
                parent_df.drop_duplicates(rel.parent_key).set_index(rel.parent_key)[price_col])
            q = pd.to_numeric(df[qty], errors="coerce")
            derived = (pd.to_numeric(prices, errors="coerce") * q).round(2)
            ok = derived.notna()
            if ok.any():
                df.loc[ok, amt] = derived[ok]
            break
        return df
