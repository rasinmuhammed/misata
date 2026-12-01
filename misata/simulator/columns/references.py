"""Columns whose values come from another column: ``depends_on`` mappings and foreign keys."""

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from misata.exceptions import ConformanceWarning, warn
from misata.schema import Column, Relationship
from misata.simulator._host import SimulatorHost


def _coerce_key(key: Any, parent_values: Any) -> Any:
    """A mapping key in the type of the parent values.

    Mapping keys arrive as JSON strings while parent values may be ints (FK
    ids); comparing ``"1"`` with ``1`` matches nothing, so the key is converted
    to the parent's type when it can be.
    """
    if len(parent_values) > 0:
        try:
            return type(parent_values[0])(key)
        except (TypeError, ValueError):
            return key
    return key


def _mapping_keys(mapping: Dict[Any, Any], parent_values: Any) -> list:
    """Every mapping key in the parent's type, or all keys as declared when any fails to convert."""
    if len(parent_values) > 0:
        try:
            target_type = type(parent_values[0])
            return [target_type(k) for k in mapping.keys()]
        except (TypeError, ValueError):
            return list(mapping.keys())
    return list(mapping.keys())


def _bounded(raw: np.ndarray, dist: Dict[str, Any]) -> np.ndarray:
    """Clip a conditional draw to its declared ``min``/``max`` and round it to ``decimals``."""
    lo = dist.get("min")
    hi = dist.get("max")
    if lo is not None:
        raw = np.clip(raw, lo, None)
    if hi is not None:
        raw = np.clip(raw, None, hi)
    dec = dist.get("decimals")
    if dec is not None:
        raw = np.round(raw, dec)
    return raw


def _safe_str(v: Any) -> str:
    """An id as a string key, reading a float id such as ``1.0`` as ``"1"``."""
    return str(int(v)) if isinstance(v, (float, np.floating)) and not np.isnan(v) else str(v)


class ReferenceColumns(SimulatorHost):
    """``depends_on`` columns and foreign keys."""

    # ------------------------------------------------------------ depends_on

    def _generate_dependent(self, table_name: str, column: Column, size: int,
                            table_data: pd.DataFrame, params: Dict[str, Any]) -> Optional[Any]:
        """Draw a column conditioned on another column's value, or None when the mapping does not apply.

        ``depends_on`` names a column of this batch or, as ``fk_col.target``,
        a column of the parent row an FK points at. The ``mapping`` shape picks
        the draw: per-value distributions (numeric), per-value choice lists
        (categorical) or per-value probabilities (boolean).
        """
        parent_col = params["depends_on"]
        mapping = params.get("mapping", {})
        parent_values = self._dependency_values(table_name, parent_col, table_data)
        if parent_values is None or not mapping:
            return None

        first_key = next(iter(mapping.keys()))
        first_val = next(iter(mapping.values()))
        if isinstance(first_key, str):
            parent_values = self._reference_labels(mapping, parent_values)

        if isinstance(first_val, dict) and any(k in first_val for k in ("mean", "mu", "value")):
            return self._numeric_by_parent(mapping, parent_values, params, size)
        if isinstance(first_val, list):
            return self._choices_by_parent(mapping, parent_values, params, size)
        if isinstance(first_val, (int, float)):
            return self._probability_by_parent(mapping, parent_values, size)
        return None

    def _dependency_values(self, table_name: str, parent_col: str,
                           table_data: pd.DataFrame) -> Optional[Any]:
        """The values a ``depends_on`` column reads, row-aligned with the batch."""
        parent_values = None
        if parent_col in table_data.columns:
            parent_values = table_data[parent_col].values
        elif "." in parent_col:
            # Handle foreign-key path lookup (e.g., "tenant_id.plan_type_id")
            try:
                fk_col, target_col = parent_col.split(".", 1)
                if fk_col in table_data.columns:
                    fk_values = table_data[fk_col].values
                    rel = next((r for r in self.config.relationships if r.child_table == table_name and r.child_key == fk_col), None)
                    if rel and rel.parent_table in self.context:
                        parent_df = self.context[rel.parent_table]
                        if target_col in parent_df.columns:
                            parent_map = parent_df.set_index(rel.parent_key)[target_col]
                            parent_values = parent_map.reindex(fk_values).values
                else:
                    parent_values = None
            except Exception as e:  # noqa: BLE001 - an unresolved dependency warns and the column generates unmapped
                warn(f"Failed to resolve cross-table dependency {parent_col}: {e}", ConformanceWarning)
        return parent_values

    def _reference_labels(self, mapping: Dict[Any, Any], parent_values: Any) -> Any:
        """Parent ids replaced by their reference-table labels when the mapping is keyed by label.

        A mapping keyed ``{"pro": ...}`` against an FK column of ids reads the
        label of each id from the first reference table whose labels include
        a mapping key.
        """
        for r_name, r_df in self.context.items():
            r_table_config = self.config.get_table(r_name)
            if r_table_config and r_table_config.is_reference and 'id' in r_df.columns:
                str_cols = [c for c in r_df.columns if c != 'id']
                if str_cols:
                    ref_vals = r_df[str_cols[0]].values
                    if any(k in ref_vals for k in mapping.keys()):
                        id_to_name = {str(k): v for k, v in r_df.set_index('id')[str_cols[0]].to_dict().items()}
                        return np.array([id_to_name.get(_safe_str(val), val) for val in parent_values])
        return parent_values

    def _conditional_draw(self, dist: Dict[str, Any], count: int) -> Any:
        """One mapping entry's values: a constant, a lognormal or a normal draw of ``count``."""
        sub_dist = dist.get("distribution", "normal")
        if "value" in dist:
            return float(dist["value"])
        if sub_dist == "lognormal":
            mu    = float(dist.get("mu", 4.5))
            sigma = float(dist.get("sigma", 0.5))
            return _bounded(self.rng.lognormal(mu, sigma, count), dist)
        mean = float(dist.get("mean", 50000))
        std  = float(dist.get("std", mean * 0.1))
        return _bounded(self.rng.normal(mean, std, count), dist)

    def _numeric_by_parent(self, mapping: Dict[Any, Any], parent_values: Any,
                           params: Dict[str, Any], size: int) -> np.ndarray:
        """Numeric conditional distribution, one entry per parent value.

        Each entry is ``{"mean", "std"}`` (normal), ``{"distribution":
        "lognormal", "mu", "sigma"}`` or ``{"value"}`` (constant). Rows whose
        parent value has no entry draw from ``default``.
        """
        values = np.zeros(size, dtype=float)
        for key, dist in mapping.items():
            mask = parent_values == _coerce_key(key, parent_values)
            count = int(mask.sum())
            if count == 0:
                continue
            values[mask] = self._conditional_draw(dist, count)

        default = params.get("default", {"mean": 50000, "std": 10000})
        unmatched = ~np.isin(parent_values, _mapping_keys(mapping, parent_values))
        if unmatched.sum() > 0:
            if default.get("distribution") == "lognormal":
                values[unmatched] = self.rng.lognormal(
                    default.get("mu", 4.5), default.get("sigma", 0.5), int(unmatched.sum())
                )
            else:
                values[unmatched] = self.rng.normal(
                    default.get("mean", 50000), default.get("std", 10000), int(unmatched.sum())
                )
        return values

    def _choices_by_parent(self, mapping: Dict[Any, Any], parent_values: Any,
                           params: Dict[str, Any], size: int) -> np.ndarray:
        """Categorical conditional: each parent value draws from its own choice list."""
        values = np.empty(size, dtype=object)
        for key, choices in mapping.items():
            mask = parent_values == _coerce_key(key, parent_values)
            count = mask.sum()
            if count > 0:
                values[mask] = self.rng.choice(choices, count)

        default_choices = params.get("default", ["Unknown"])
        unmatched = values == None  # noqa
        if unmatched.sum() > 0:
            values[unmatched] = self.rng.choice(default_choices, unmatched.sum())
        return values

    def _probability_by_parent(self, mapping: Dict[Any, Any], parent_values: Any,
                               size: int) -> np.ndarray:
        """Boolean conditional: each parent value has its own probability of True."""
        values = np.zeros(size, dtype=bool)
        for key, prob in mapping.items():
            mask = parent_values == _coerce_key(key, parent_values)
            count = mask.sum()
            if count > 0:
                values[mask] = self.rng.random(count) < prob
        return values

    # ----------------------------------------------------------- foreign keys

    def _generate_foreign_key(self, table_name: str, column: Column, size: int,
                              table_data: Optional[pd.DataFrame],
                              params: Dict[str, Any]) -> Any:
        """Child keys drawn from the parent's generated keys.

        Checks run strongest first: self-references, unique keys (one child
        per parent), partitions, temporal eligibility, then popularity or
        temporal-density weighting; ``max_children``, ``min_children`` and
        ``first_child`` are settled on the result.
        """
        relationship = None
        for rel in self.config.relationships:
            if rel.child_table == table_name and rel.child_key == column.name:
                relationship = rel
                break

        if relationship is None:
            warn(
                f"No relationship defined for foreign key '{column.name}' "
                f"in table '{table_name}'. Generating sequential IDs instead.",
                ConformanceWarning,
            )
            values = self.rng.integers(1, max(size // 10, 100), size=size)
            return values

        # Self-referential FK (employees.manager_id → employees.id):
        # sample from rows that actually exist — earlier batches via
        # context plus PKs generated earlier in this batch — and never
        # let a row reference itself.
        if relationship.parent_table == table_name:
            if relationship.first_child:
                raise self._first_child_unplaced(relationship, table_name)
            return self._generate_self_referential_fk(relationship, table_data, size)

        # Check context instead of data
        if relationship.parent_table not in self.context:
            warn(
                f"Parent table '{relationship.parent_table}' not yet generated for "
                f"foreign key '{column.name}'. Generating sequential IDs instead.",
                ConformanceWarning,
            )
            values = self.rng.integers(1, max(size // 10, 100), size=size)
            return values

        parent_ids = self._get_parent_ids(relationship)

        if len(parent_ids) == 0:
            # The parent has no rows to reference (e.g. a 0-row parent). Emit
            # NULL foreign keys rather than fabricating orphan IDs — preserving
            # the engine's referential-integrity guarantee.
            warn(
                f"Parent table '{relationship.parent_table}' has no rows; foreign key "
                f"'{column.name}' in '{table_name}' will be null (nothing to reference).",
                ConformanceWarning,
            )
            return np.array([None] * size, dtype=object)

        # A unique foreign key is one-to-one with its parent, so it must be
        # drawn without replacement. This outranks every weighting strategy
        # below: a popularity weight that picks the same parent twice
        # violates the column's own uniqueness, and the database rejects the
        # insert. Supabase's `profiles.id -> auth.users.id` is the canonical
        # shape, where the FK column IS the primary key.
        if column.unique:
            if relationship.first_child:
                raise self._first_child_unplaced(relationship, table_name)
            return self._unique_fk(table_name, column.name, relationship, parent_ids, size)

        return self._weighted_fk(table_name, relationship, table_data, parent_ids, size, params)

    def _weighted_fk(self, table_name: str, relationship: Relationship,
                     table_data: Optional[pd.DataFrame], parent_ids: np.ndarray,
                     size: int, params: Dict[str, Any]) -> Any:
        """A many-to-one key: partitioned, temporally eligible, or weighted by popularity and density."""
        # Partition isolation outranks everything, including temporal
        # eligibility, which it composes with rather than replaces: a
        # parent that existed at the right time but belongs to another
        # tenant is a data leak, not a near miss.
        partitioned = self._partitioned_fk(
            relationship, table_data, parent_ids, size)
        if partitioned is not None:
            values, elig, part = partitioned
            values = self._settle_children(
                values, parent_ids, relationship,
                eligibility=elig, partition=part)
            return self._place_first_children(table_name, relationship, values, elig)

        # Fan-out is popularity-weighted unless the column opts out with
        # ``sampling="uniform"``; see _fk_popularity_weights.
        sampling = params.get("sampling", "auto")
        popularity = (None if sampling == "uniform" else
                      self._fk_popularity_weights(
                          relationship, parent_ids, sampling, params))
        # Temporal eligibility outranks every other sampling strategy,
        # because a popularity weight that picks a product which did not
        # exist yet is still wrong; popularity then weights the parents
        # that did. Declared, so it costs nothing when the schema does not
        # ask for it.
        eligible = self._temporal_eligible_fk(
            relationship, table_data, parent_ids, size, popularity)
        if eligible is not None:
            values, elig = eligible
            values = self._settle_children(
                values, parent_ids, relationship, popularity, eligibility=elig)
            return self._place_first_children(table_name, relationship, values, elig)
        if relationship.first_child:
            raise self._first_child_unplaced(relationship, table_name)
        if popularity is not None and relationship.parent_table not in \
                self._parent_temporal_density:
            probabilities = popularity / popularity.sum()
            values = self.rng.choice(parent_ids, size=size, p=probabilities)
        else:
            weighted = self._density_weighted_fk(relationship, parent_ids, size, popularity)
            if weighted is not None:
                return weighted
            if popularity is not None:
                values = self.rng.choice(parent_ids, size=size,
                                         p=popularity / popularity.sum())
            else:
                values = self.rng.choice(parent_ids, size=size)
        return self._settle_children(values, parent_ids, relationship, popularity)

    def _density_weighted_fk(self, relationship: Relationship, parent_ids: np.ndarray,
                             size: int, popularity: Optional[np.ndarray]) -> Optional[Any]:
        """Keys weighted by the parent's temporal density, or None when the parent has none.

        A parent generated with an exact OutcomeCurve is non-uniform in time;
        weighting FK selection by each parent row's density makes child rows
        cluster around the same periods as their parents.
        """
        density_map = self._parent_temporal_density.get(relationship.parent_table)
        if density_map is not None and relationship.parent_table in self.context:
            parent_ctx = self.context[relationship.parent_table]
            if density_map.time_column in parent_ctx.columns:
                # Compute per-row weights aligned with parent_ids
                pk_col = relationship.parent_key
                if pk_col in parent_ctx.columns:
                    try:
                        pk_to_idx = {pk: i for i, pk in enumerate(parent_ctx[pk_col].values)}
                        id_indices = np.array([pk_to_idx.get(pid, -1) for pid in parent_ids])
                        valid_mask = id_indices >= 0
                        if valid_mask.any():
                            all_weights = density_map.compute_fk_weights(parent_ctx)
                            row_weights = np.ones(len(parent_ids), dtype=float)
                            row_weights[valid_mask] = all_weights[id_indices[valid_mask]]
                            if popularity is not None:
                                row_weights = row_weights * popularity
                            probabilities = row_weights / row_weights.sum()
                            values = self.rng.choice(parent_ids, size=size, p=probabilities)
                            return self._settle_children(
                                values, parent_ids, relationship, popularity)
                    except Exception:  # noqa: BLE001 - falls through to popularity sampling
                        pass
        return None
