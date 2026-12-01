"""Passes that need a whole table, or several, in memory.

:class:`TablesMixin` decides which tables a run buffers whole and runs the
passes that need them: roll-ups and clamps between parents and children,
table identities, stock flows and the fees they post, structure passes,
window labels and lifecycle durations.
"""

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from misata.exceptions import ConformanceWarning, MisataError, warn
from misata.schema import Column, StockFlowFee, StockFlowIdentity
from misata.simulator._helpers import _BufferPlan, _has_negative_zero, _null_column
from misata.simulator._host import SimulatorHost


class TablesMixin(SimulatorHost):
    """Whole-table passes for :class:`~misata.simulator.DataSimulator`."""

    def _rollup_specs(self) -> list:
        """Declared and inferred roll-ups, minus those onto a column another declaration owns.

        Roll-ups run after generation, so an *inferred* roll-up could overwrite
        a declared outcome curve (in the canonical orders/order_items schema,
        order_total would become the sum of its line items and the declared
        monthly revenue would stop adding up), a ledger's posted amounts or a
        first child's pinned values. The declaration wins; the roll-up on that
        column is dropped with a warning.
        """
        from misata.rollups import collect_declared_rollups, governed_columns, infer_rollups

        rollup_specs = collect_declared_rollups(self.config)
        try:
            rollup_specs = rollup_specs + infer_rollups(self.config)
        except Exception:  # noqa: BLE001 - inference is best-effort and never blocks generation
            pass

        governed = governed_columns(self.config)
        if not (governed and rollup_specs):
            return rollup_specs
        kept = []
        for spec in rollup_specs:
            owner = governed.get((spec.parent_table, spec.target_column))
            if owner:
                warn(
                    f"{spec.parent_table}.{spec.target_column} is governed by {owner}, "
                    f"so the roll-up from {spec.from_table} was not applied to it (the "
                    f"declared aggregate takes precedence). To have both hold, let the "
                    f"roll-up write a different column.",
                    ConformanceWarning,
                )
                continue
            kept.append(spec)
        return kept

    def _plan_buffers(self, sorted_tables: List[str], cascade_events: list,
                      bounded_memory: bool) -> "_BufferPlan":
        """Decide which tables a post-generation pass needs whole.

        Every pass that rewrites a table from all of its rows (cascades,
        roll-ups, identities, lifecycles, structure and dynamics passes,
        composite keys) needs that table materialised; everything else streams.
        """
        from misata.bitemporal import bitemporal_tables
        from misata.crosstable import collect_cross_table_constraints
        from misata.dynamics import dynamics_tables
        from misata.eventlog import event_log_tables
        from misata.graphs import graph_tables
        from misata.rollups import RollupAccumulator, is_streamable
        from misata.windowlabels import window_label_tables

        config = self.config
        present = set(sorted_tables)

        # Cross-table roll-ups compute parent summary columns from child facts
        # so the data reconciles under a JOIN; parent and child buffer together.
        # Under bounded memory a one-hop roll-up is built from per-batch
        # partials while its child streams, so only the parent is held.
        rollup_specs = self._rollup_specs()
        stream_specs = [s for s in rollup_specs if bounded_memory and is_streamable(s)]
        rollup_acc = RollupAccumulator(stream_specs) if stream_specs else None
        rollup_specs = [s for s in rollup_specs if s not in stream_specs]
        rollup_tables: set = {s.parent_table for s in stream_specs}
        # A formula reading a roll-up target, at any depth, is computed again
        # once the roll-ups are final, so its table is held until then.
        rollup_tables |= set(self._stale_formulas(
            {(s.parent_table, s.target_column) for s in [*stream_specs, *rollup_specs]},
            sorted_tables))
        for s in rollup_specs:
            rollup_tables.add(s.parent_table)
            rollup_tables.add(s.from_table)
            # A multi-hop roll-up needs every intermediate table materialised
            # to walk the fk chain (payments -> orders -> customers).
            for hop in (s.via or []):
                rollup_tables.add(hop)

        # Retention rewrites entity keys and event timestamps; missingness and
        # late arrival rewrite whole columns. An event log rewrites the child
        # table from its entities' states; graph and bitemporal passes rewrite
        # whole tables from a structure; joint satisfaction rewrites whole
        # columns from a solved cell table; a degraded table carries the
        # declarations written against it (missingness, outliers, typos, time
        # grids); a process reads its whole cases table. All need every row.
        dyn_tables = dynamics_tables(config)
        dyn_tables |= {t for t in event_log_tables(config) if t in present}
        dyn_tables |= {t for t in graph_tables(config) if t in present}
        dyn_tables |= {t for t in bitemporal_tables(config) if t in present}
        dyn_tables |= {spec.table
                       for spec in (getattr(config, "joint_distributions", None) or [])
                       if spec.table in present}
        dyn_tables |= {s.table for s in (getattr(config, "degradations", None) or [])
                       if s.table in present}
        # Interval guarantees rewrite timelines, resources and child moments
        # over whole tables, reading parents and children together.
        from misata.intervals import interval_tables
        dyn_tables |= {t for t in interval_tables(config) if t in present}

        # A lifecycle rewrites its table's state column and per-state
        # timestamps over the whole table, so that table buffers.
        lifecycle_tables = {
            s.table for s in (getattr(config, "lifecycles", None) or [])
            if s.table in present
        }
        dyn_tables |= {p.cases_table for p in (getattr(config, "processes", None) or [])
                       if p.cases_table in present}

        # Cross-table clamps (refund <= its order's total; payments per order
        # never exceed the order) need both sides materialised too.
        xt_constraints = collect_cross_table_constraints(config)
        for child_name, c in xt_constraints:
            rollup_tables.add(child_name)
            if getattr(c, "parent_table", None):
                rollup_tables.add(c.parent_table)

        # Group shares, waterfalls, stock flows and SCD2 histories rewrite
        # their columns over the whole table at once.
        group_share_specs = [s for s in (getattr(config, "group_shares", None) or [])
                             if s.table in present]
        waterfall_specs = [s for s in (getattr(config, "waterfalls", None) or [])
                           if s.table in present]
        stock_flow_specs = [s for s in (getattr(config, "stock_flows", None) or [])
                            if s.table in present]
        # A posted ledger reads its sources and entity whole and writes its
        # ledger and fee tables outright, so those are built by the pass
        # rather than generated.
        from misata.stockflow import posted_tables, sourced_tables
        stock_flow_tables = {t for s in stock_flow_specs for t in sourced_tables(s)} & present
        posted = {t for s in stock_flow_specs for t in posted_tables(s)} & present
        scd2_tables = {
            t.name for t in config.tables
            if getattr(t, "scd2", None) is not None and t.name in present
        }

        cascade_tables: set = set()
        for event in cascade_events:
            cascade_tables.add(event.table)
            cascade_tables.update(event.propagate_to.keys())
        # A composite key, a column-to-column rule or a balanced ledger has to
        # hold across the whole table, not one batch at a time, so those
        # tables are buffered.
        whole_table_rules = {
            t.name for t in config.tables
            if any(c.type in ("unique_combination", "inequality", "balanced_ledger")
                   for c in (t.constraints or []))
        }
        # A window label reads every event of an entity, wherever it falls in
        # generation, so its table and its events' table are held whole.
        tables = (window_label_tables(config, present) | cascade_tables | rollup_tables
                  | {s.table for s in group_share_specs}
                  | {s.table for s in waterfall_specs}
                  | scd2_tables
                  | {s.table for s in stock_flow_specs} | stock_flow_tables
                  | lifecycle_tables | dyn_tables | whole_table_rules)
        return _BufferPlan(
            tables=tables, whole_table_rules=whole_table_rules,
            lifecycle_tables=lifecycle_tables, dyn_tables=dyn_tables,
            rollup_specs=rollup_specs, rollup_acc=rollup_acc,
            xt_constraints=xt_constraints, group_share_specs=group_share_specs,
            waterfall_specs=waterfall_specs, stock_flow_specs=stock_flow_specs,
            scd2_tables=scd2_tables, posted_tables=posted,
        )

    def _degraded_table(self, table_name: str, trajectory: pd.DataFrame) -> pd.DataFrame:
        """A degradation trajectory with the table's other declared columns.

        The trajectory owns the rows; any other columns the table declares are
        generated onto it, so ``quality`` and ``control_type`` still come from
        the schema.
        """
        traj = trajectory.reset_index(drop=True)
        extra_cols = [c for c in self.config.columns.get(table_name, [])
                      if c.name not in traj.columns]
        for col in extra_cols:
            traj[col.name] = self.generate_column(table_name, col, len(traj), traj)
        return traj

    def _buffer_table(self, table_name: str, plan: "_BufferPlan") -> Optional[pd.DataFrame]:
        """Generate a table whole and apply the passes that must precede its children."""
        batches = list(self.generate_batches(table_name))
        if not batches:
            return None
        df = pd.concat(batches, ignore_index=True)
        if table_name in plan.whole_table_rules:
            df = self._whole_table_rules(table_name, df)
            self._refresh_context(table_name, df)
        # Lifecycles run before the children are generated: rewriting the
        # state column changes which parents a filtered relationship considers
        # eligible (shipments only attach to shipped orders), so children must
        # see the final states through the refreshed context.
        if plan.lifecycle_tables and table_name in plan.lifecycle_tables:
            from misata.lifecycle import apply_lifecycles, lifecycles_for_table
            for spec in lifecycles_for_table(self.config, table_name):
                with self._anchor("identity", "lifecycle", table_name, spec.state_column):
                    apply_lifecycles(
                        {table_name: df},
                        type("_One", (), {"lifecycles": [spec]})(),
                        self.rng,
                        date_columns=[c.name for c in self.config.get_columns(table_name)
                                      if c.type == "date"],
                        durations={spec.name: self._lifecycle_durations(table_name, spec, df)},
                    )
            self._refresh_context(table_name, df)
        return df

    def _lifecycle_durations(self, table_name: str, spec: Any,
                             df: pd.DataFrame) -> dict[str, np.ndarray]:
        """How long each row stays in each state that declares a ``duration``, in nanoseconds.

        A duration is drawn as a float column with the state's parameters,
        so its distribution, bounds and ``profiles`` on the row's own
        columns (a stay by encounter type) mean what they mean on a column.
        The column carries a neutral name and no quantization, so no prior
        or value grid keyed on column and table names reshapes the draw.
        """
        from misata.lifecycle import duration_ns

        out: dict[str, np.ndarray] = {}
        for state in spec.states:
            if not state.duration:
                continue
            params = {k: v for k, v in state.duration.items() if k != "unit"}
            column = Column(name="lifecycle_gap", type="float",
                            distribution_params={**params, "quantize": False})
            values = self.generate_column(table_name, column, len(df), df)
            out[state.name] = duration_ns(values, state.duration.get("unit", "days"))
        return out

    def _apply_table_identities(self, buffered: Dict[str, pd.DataFrame],
                                plan: "_BufferPlan") -> None:
        """Group shares, waterfalls, posted containment, stock flows and SCD2 histories, in order.

        Each is applied per table; one that cannot be applied warns and
        leaves its table as generated.
        """
        if plan.group_share_specs:
            from misata.shares import apply_group_shares
            for spec in plan.group_share_specs:
                if spec.table in buffered:
                    try:
                        with self._anchor("identity", "group_shares",
                                          spec.table, spec.measure):
                            buffered[spec.table] = apply_group_shares(
                                buffered[spec.table], spec, self.config, self.rng
                            )
                    except Exception:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
                        warn(
                            f"group_shares on {spec.table}.{spec.measure} "
                            "could not be applied; leaving the table as generated",
                            ConformanceWarning,
                        )
        if plan.waterfall_specs:
            from misata.waterfall import apply_waterfalls
            by_table: Dict[str, list] = {}
            for spec in plan.waterfall_specs:
                by_table.setdefault(spec.table, []).append(spec)
            for w_table, table_specs in by_table.items():
                if w_table in buffered:
                    try:
                        with self._anchor("identity", "waterfall", w_table):
                            buffered[w_table] = apply_waterfalls(
                                buffered[w_table], table_specs, self.rng
                            )
                    except Exception:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
                        warn(
                            f"waterfall on {w_table} could not be applied; "
                            "leaving the table as generated",
                            ConformanceWarning,
                        )
        if plan.stock_flow_specs:
            self._apply_stock_flows(buffered, plan.stock_flow_specs)
        if plan.scd2_tables:
            from misata.scd2 import apply_scd2
            for t_name in plan.scd2_tables:
                table_cfg = self.config.get_table(t_name)
                if t_name in buffered and table_cfg is not None and table_cfg.scd2 is not None:
                    scd2 = table_cfg.scd2
                    try:
                        vf_params = next(
                            (c.distribution_params for c in
                             self.config.get_columns(t_name)
                             if c.name == scd2.valid_from), {})
                        with self._anchor("identity", "scd2", t_name):
                            buffered[t_name] = apply_scd2(
                                buffered[t_name], scd2, self.rng,
                                col_params=vf_params, table_name=t_name)
                    except Exception:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
                        warn(
                            f"scd2 on {t_name} could not be applied; "
                            "leaving the table as generated",
                            ConformanceWarning,)

    def _apply_stock_flows(self, buffered: dict[str, pd.DataFrame],
                           specs: list[StockFlowIdentity]) -> None:
        """Post each stock flow: sourced ledgers from their sources, others in place.

        An in-place stock flow that cannot be applied warns and leaves its
        table as generated.
        """
        from misata.intervals import apply_containment, posted_contained_relationships
        from misata.stockflow import apply_stock_flow
        if posted_contained_relationships(self.config):
            # A posted ledger reads its sources' times, so a contained
            # moment is settled before the ledger is posted from it.
            with self._anchor("identity", "posted_containment"):
                apply_containment(buffered, self.config, self.rng, posted=True)
        for spec in specs:
            if spec.sourced:
                self._post_stock_flow(buffered, spec)
            elif spec.table in buffered:
                try:
                    with self._anchor("identity", "stock_flow", spec.table):
                        buffered[spec.table] = apply_stock_flow(
                            buffered[spec.table], spec, self.rng)
                except Exception:  # noqa: BLE001 - a failed pass warns and leaves the table as generated
                    warn(
                        f"stock_flow on {spec.table} could not be applied; "
                        "leaving the table as generated",
                        ConformanceWarning,)

    def _post_stock_flow(self, buffered: dict[str, pd.DataFrame],
                         spec: StockFlowIdentity) -> None:
        """Post a sourced ledger: its fees, then its rows, then each entity's balance.

        Runs once every source is complete, so the fees and the ledger are
        the same whatever the batch size. A ledger the target already holds
        is left alone; one whose sources or entity the target holds is
        refused, since those rows are not in this run.
        """
        from misata.stockflow import (
            derive_stock_flow,
            post_fees,
            sourced_tables,
            write_entity_balance,
        )

        if spec.table in self._skip_tables:
            return
        preloaded = sorted(t for t in sourced_tables(spec) if t in self._skip_tables)
        if preloaded:
            raise MisataError(f"the stock flow on {spec.table} posts from "
                              f"{', '.join(preloaded)}, which the target already holds and "
                              f"this run does not generate; generate those tables in this "
                              f"run to post from them")
        declared = {t: {c.name: c for c in self.config.get_columns(t)}
                    for t in sourced_tables(spec)}
        entity_name = spec.entity.table if spec.entity is not None else None
        with self._anchor("identity", "stock_flow", spec.table):
            if spec.fee is not None:
                fees = post_fees(spec, buffered, buffered.get(entity_name or ""),
                                 declared=declared)
                buffered[spec.fee.table] = self._fee_table(spec.fee, spec.fee_source, fees)
                self._refresh_context(spec.fee.table, buffered[spec.fee.table])
            ledger = derive_stock_flow(spec, buffered, buffered.get(entity_name or ""),
                                       declared=declared)
            buffered[spec.table] = ledger
            if entity_name in buffered:
                buffered[entity_name] = write_entity_balance(buffered[entity_name], ledger, spec)
                self._refresh_context(entity_name, buffered[entity_name])

    def _fee_table(self, fee: StockFlowFee, posting: Any, fees: pd.DataFrame) -> pd.DataFrame:
        """The fee table: one generated row per fee, carrying the fee's posting.

        Its other declared columns (an id, a fee type) are generated as for
        any table of that many rows; the entity, time, amount and reference
        columns are the fee's own.
        """
        self._row_count_overrides[fee.table] = len(fees)
        try:
            batches = list(self.generate_batches(fee.table))
        finally:
            del self._row_count_overrides[fee.table]
        frame = (pd.concat(batches, ignore_index=True) if batches
                 else pd.DataFrame(index=range(len(fees))))
        frame = frame.reset_index(drop=True)
        for column, values in ((posting.key, fees["key"]), (posting.time_column, fees["time"]),
                               (posting.amount_column, fees["amount"]),
                               (fee.reference_column, fees["reference"])):
            frame[column] = values.to_numpy()
        return frame

    def _apply_rollups_and_clamps(self, buffered: Dict[str, pd.DataFrame],
                                  plan: "_BufferPlan") -> None:
        """Roll-ups and cross-table clamps, interleaved in dependency order.

        1. roll-ups that produce a column some clamp reads (orders.total_amount
           from line items) run first,
        2. then the clamps (payments rescaled to never exceed that total),
        3. then the remaining roll-ups, so an aggregate of clamped values
           (customers.lifetime_value from payments) sums the final numbers.

        A roll-up failure leaves the tables as generated rather than failing
        an otherwise valid run.
        """
        from misata.rollups import apply_rollups

        rollup_acc = plan.rollup_acc
        if rollup_acc is not None:
            try:
                # A child buffered for another reason never streamed past the
                # accumulator; it is complete now, so it is fed in whole.
                for child in rollup_acc.tables():
                    if child in buffered:
                        rollup_acc.update(child, buffered[child])
                rollup_acc.apply(buffered)
            except Exception:  # noqa: BLE001 - a roll-up failure never fails an otherwise valid run
                pass
        rollup_specs, xt_constraints = plan.rollup_specs, plan.xt_constraints
        try:
            if xt_constraints:
                from misata.crosstable import apply_cross_table_constraints
                clamp_parents = {c.parent_table for _, c in xt_constraints}
                first = [s for s in rollup_specs if s.parent_table in clamp_parents]
                rest = [s for s in rollup_specs if s.parent_table not in clamp_parents]
                apply_rollups(buffered, first, self.config.relationships)
                apply_cross_table_constraints(buffered, xt_constraints, self.config)
                apply_rollups(buffered, rest, self.config.relationships)
            elif rollup_specs:
                apply_rollups(buffered, rollup_specs, self.config.relationships)
        except Exception:  # noqa: BLE001 - a roll-up failure never fails an otherwise valid run
            pass
        streamed = rollup_acc.specs if rollup_acc is not None else []
        self._refresh_rolled_up_formulas(buffered, [*streamed, *rollup_specs])

    def _refresh_rolled_up_formulas(self, buffered: Dict[str, pd.DataFrame],
                                    specs: list) -> None:
        """Recompute the formulas that read a roll-up, then the roll-ups that sum them.

        Roll-ups run after the per-batch formula passes, so a formula over a
        rolled-up total (a tip from an order's subtotal) is computed again
        from the final total, and a roll-up summing or filtering on such a
        formula (a customer's lifetime value from order totals) is applied
        again from the result, until no recomputed column feeds a roll-up.
        """
        from misata.rollups import apply_rollups

        changed = {(s.parent_table, s.target_column) for s in specs}
        for _ in range(len(specs) + 1):
            recomputed: set[tuple[str, str]] = set()
            for table, stale in self._stale_formulas(changed, list(buffered)).items():
                buffered[table] = self._recompute_formulas(buffered, table, stale)
                recomputed.update((table, column) for column in stale)
            again = [s for s in specs if s.from_table in buffered and recomputed & {
                (s.from_table, c) for c in [s.column, *(s.where or {})] if c}]
            if not again:
                return
            apply_rollups(buffered, again, self.config.relationships)
            changed = {(s.parent_table, s.target_column) for s in again}

    def _stale_formulas(self, changed: set[tuple[str, str]],
                        tables: list[str]) -> dict[str, list[str]]:
        """The formula columns of ``tables`` that read a column in ``changed``, at any depth.

        A formula is stale when it reads a changed column of its own table,
        another stale formula, or either through an ``@table.column`` lookup.
        The result keeps the order of ``tables`` and, within a table, the
        declared column order, which is the order to recompute them in.
        """
        closure = set(changed)
        stale: dict[str, list[str]] = {}
        grew = bool(closure)
        while grew:
            grew = False
            for table in tables:
                columns = self._formulas_reading(table, closure)
                if columns and columns != stale.get(table):
                    stale[table] = columns
                    closure.update((table, column) for column in columns)
                    grew = True
        return {table: stale[table] for table in tables if table in stale}

    def _formulas_reading(self, table: str, changed: set[tuple[str, str]]) -> list[str]:
        """Formula columns of ``table`` that read a column in ``changed``, directly or through another formula."""
        from misata.formulas import formula_references

        refs = {c.name: formula_references(str(c.distribution_params["formula"]))
                for c in self.config.get_columns(table)
                if (c.distribution_params or {}).get("formula")}
        dirty = {column for name, column in changed if name == table}
        stale: set[str] = set()
        grew = bool(refs) and bool(changed)
        while grew:
            grew = False
            for name, (local, cross) in refs.items():
                if name not in stale and (local & (dirty | stale) or cross & changed):
                    stale.add(name)
                    grew = True
        return [name for name in refs if name in stale]

    def _recompute_formulas(self, buffered: Dict[str, pd.DataFrame], table: str,
                            stale: list[str]) -> pd.DataFrame:
        """``buffered[table]`` with the ``stale`` formulas recomputed from the buffered tables.

        A row the null pass blanked for a column declaring ``null_rate``,
        ``null_when`` or ``missing_if`` stays blank.
        """
        df = buffered[table]
        drawn = {c.name for c in self.config.get_columns(table) if c.name in stale
                 and any(k in (c.distribution_params or {})
                         for k in ("null_rate", "null_when", "missing_if"))}
        blank = {name: df[name].isna() for name in drawn if name in df.columns}
        df = self._apply_formula_columns(df.copy(), table, only=set(stale), tables=buffered)
        for name, mask in blank.items():
            _null_column(df, name, mask)
        return df

    def _apply_structure_passes(self, buffered: Dict[str, pd.DataFrame],
                                dyn_tables: set) -> List[str]:
        """Graphs, joint distributions, bitemporal histories, event logs,
        processes and dynamics, in that order.

        Structure passes rewrite whole tables and come first; the later passes
        only adjust clocks and values on rows that already exist. Dynamics run
        last: retention reassigns event ownership, and missingness has to be
        the final word on which values are null.

        Returns the tables the process pass created, in creation order.
        """
        config = self.config
        # Motifs and closures are graph structure on their own, without
        # dag_edges, so any of the three runs the graph pass.
        if (getattr(config, "dag_edges", None)
                or getattr(config, "closures", None)
                or getattr(config, "graph_motifs", None)):
            from misata.graphs import apply_graphs
            with self._anchor("identity", "graphs"):
                apply_graphs(buffered, config, self.rng)

        if getattr(config, "joint_distributions", None):
            from misata.joint import apply_joint_distributions
            with self._anchor("identity", "joint"):
                apply_joint_distributions(buffered, config, self.rng)

        if getattr(config, "bitemporal", None):
            from misata.bitemporal import apply_bitemporals
            with self._anchor("identity", "bitemporal"):
                apply_bitemporals(buffered, config, self.rng)

        # Event logs rewrite event types and times from the entity's
        # lifecycle; a grid or a late-arrival pass gets the last word on the
        # clock.
        if getattr(config, "event_logs", None):
            from misata.eventlog import apply_event_logs
            with self._anchor("identity", "event_logs"):
                apply_event_logs(buffered, config, self.rng)

        # Processes simulate event logs from the finished cases, before the
        # dynamics pass so missingness or time grids can still apply to them.
        process_tables: List[str] = []
        if getattr(config, "processes", None):
            from misata.process import apply_processes
            with self._anchor("identity", "processes"):
                process_tables = apply_processes(buffered, config, self.rng)

        if dyn_tables:
            from misata.dynamics import apply_dynamics
            with self._anchor("identity", "dynamics"):
                apply_dynamics(buffered, config, self.rng)
        return process_tables

    def _apply_window_labels(self, buffered: Dict[str, pd.DataFrame]) -> None:
        """Write each declared window label from the final rows of its two tables.

        Every other pass has run, so the timestamps the label reads are the
        ones written out and the label is exact. A label whose events come
        from a table preloaded in the target is refused: those rows are not
        in this run, so the label could not see them.
        """
        specs = getattr(self.config, "window_labels", None) or []
        if not specs:
            return
        preloaded = sorted({s.event.table for s in specs
                            if s.event.table in self._skip_tables and s.table in buffered})
        if preloaded:
            raise MisataError(f"window labels read events from {', '.join(preloaded)}, which "
                              f"the target already holds and this run does not generate; "
                              f"generate those tables in this run to label from them")
        from misata.windowlabels import apply_all_window_labels
        apply_all_window_labels(buffered, self.config)

    @staticmethod
    def _normalise_float_zeros(df: pd.DataFrame) -> pd.DataFrame:
        """``df`` with every negative zero in a float column written as zero.

        ``-0.0`` equals ``0.0`` in every comparison, but prints and exports
        with its sign and splits any grouping of the column by its text.
        Adding ``0.0`` clears the sign and changes no other value: NaN stays
        NaN and every non-float column is left as it is. A frame with no
        negative zero is returned as it is; otherwise a copy is.
        """
        signed = [name for name, column in df.items()
                  if pd.api.types.is_float_dtype(column.dtype) and _has_negative_zero(column)]
        if not signed:
            return df
        out = df.copy(deep=False)
        for name in signed:
            out[name] = out[name] + 0.0
        return out
