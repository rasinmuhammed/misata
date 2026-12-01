"""Scenario events applied to generated rows.

:class:`EventsMixin` applies a :class:`~misata.schema.ScenarioEvent` to the
rows its condition selects and carries the change down to child tables.
"""

from typing import Dict

import pandas as pd

from misata.exceptions import ConformanceWarning, warn
from misata.schema import ScenarioEvent
from misata.simulator._host import SimulatorHost


class EventsMixin(SimulatorHost):
    """Scenario events for :class:`~misata.simulator.DataSimulator`."""

    def apply_event(self, df: pd.DataFrame, event: ScenarioEvent) -> pd.DataFrame:
        """Apply a scenario event to modify data based on conditions."""
        try:
            mask = df.eval(event.condition)
        except Exception as e:  # noqa: BLE001 - pandas eval of a user expression can raise anything
            warn(f"Failed to evaluate condition '{event.condition}' for event '{event.name}': {e}", ConformanceWarning)
            return df

        if event.modifier_type == "multiply":
            df.loc[mask, event.column] *= event.modifier_value
        elif event.modifier_type == "add":
            df.loc[mask, event.column] += event.modifier_value
        elif event.modifier_type == "set":
            df.loc[mask, event.column] = event.modifier_value
        elif event.modifier_type == "function":
            warn(f"Function modifiers not yet implemented for event '{event.name}'", ConformanceWarning)

        return df

    def propagate_event_cascade(
        self,
        all_tables: Dict[str, pd.DataFrame],
        event: ScenarioEvent,
    ) -> None:
        """Cascade an event's affected parent rows into child tables via FK relationships.

        After ``event`` is applied on ``event.table``, this method looks up the
        FK edges from that table to its children and applies the per-child column
        overrides declared in ``event.propagate_to``.

        ``all_tables`` is mutated in-place.

        Example
        -------
        A churn event sets ``users.churned = True`` for some rows.  With::

            propagate_to={"subscriptions": {"status": "cancelled"}}

        this method finds all ``subscriptions`` rows whose ``user_id`` is in the
        set of churned user IDs and sets their ``status`` to ``"cancelled"``.
        """
        if not event.propagate_to:
            return

        parent_df = all_tables.get(event.table)
        if parent_df is None:
            return

        # Identify affected parent rows
        try:
            affected_mask = parent_df.eval(event.condition)
        except Exception as e:  # noqa: BLE001 - pandas eval of a user expression can raise anything
            warn(
                f"Cascade failed: could not evaluate condition '{event.condition}' "
                f"on parent table '{event.table}': {e}",
                ConformanceWarning,
            )
            return

        for child_table_name, column_overrides in event.propagate_to.items():
            child_df = all_tables.get(child_table_name)
            if child_df is None:
                warn(
                    f"Cascade skipped: child table '{child_table_name}' not found "
                    f"(event '{event.name}'). Was it generated?",
                    ConformanceWarning,
                )
                continue

            # Find the FK relationship linking parent → child
            rel = next(
                (
                    r for r in self.config.relationships
                    if r.parent_table == event.table and r.child_table == child_table_name
                ),
                None,
            )
            if rel is None:
                warn(
                    f"Cascade skipped: no relationship from '{event.table}' to "
                    f"'{child_table_name}' found (event '{event.name}').",
                    ConformanceWarning,
                )
                continue

            affected_parent_ids = set(parent_df.loc[affected_mask, rel.parent_key].dropna())
            child_mask = child_df[rel.child_key].isin(affected_parent_ids)

            if not child_mask.any():
                continue

            for col, value in column_overrides.items():
                if col not in child_df.columns:
                    warn(
                        f"Cascade skipped column '{col}': not present in '{child_table_name}'.",
                        ConformanceWarning,
                    )
                    continue
                all_tables[child_table_name].loc[child_mask, col] = value
