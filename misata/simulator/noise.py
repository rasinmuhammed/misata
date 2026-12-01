"""Declared noise, anomalies, correlations and missingness.

:class:`NoiseMixin` applies the dirt and dependence a schema asks for:
configured noise and anomalies, cluster effects, correlations between
columns, null rates and informative missingness. Columns a declaration
owns are protected from all of it.
"""

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from misata.exceptions import ConformanceWarning, warn
from misata.realism import apply_realism_rules
from misata.simulator._helpers import _null_column
from misata.simulator._host import SimulatorHost


def _nudged(values: np.ndarray, rows: np.ndarray, params: Dict[str, Any],
            rng: np.random.Generator) -> np.ndarray:
    """``values`` with ``rows`` moved by about one percent, inside the column's declared range and decimals."""
    moved = values[rows] * (1 + rng.normal(0, 0.01, len(rows)))
    low, high = params.get("min"), params.get("max")
    if isinstance(low, (int, float)) or isinstance(high, (int, float)):
        moved = np.clip(moved, low if isinstance(low, (int, float)) else None,
                        high if isinstance(high, (int, float)) else None)
    if isinstance(params.get("decimals"), int):
        moved = np.round(moved, params["decimals"])
    values[rows] = moved
    return values


class NoiseMixin(SimulatorHost):
    """Noise, correlation and missingness for :class:`~misata.simulator.DataSimulator`."""

    def _get_protected_noise_columns(self, table_name: str, table: Any) -> set[str]:
        """Columns that should not be mutated in analytics-safe noise mode."""
        protected = self._get_protected_generation_columns(table_name, table)

        for column in self.config.get_columns(table_name):
            if column.name == "id" or column.type == "foreign_key" or column.unique:
                protected.add(column.name)

        return protected

    def _resolve_noise_column_list(
        self,
        df: pd.DataFrame,
        configured_columns: Optional[List[str]],
        *,
        protected_columns: set[str],
        kind: str,
        force_resolution: bool = False,
    ) -> Optional[List[str]]:
        """Resolve explicit or default noise columns while honoring protections."""
        if configured_columns is not None:
            return [col for col in configured_columns if col in df.columns and col not in protected_columns]
        if not protected_columns and not force_resolution:
            return None

        if kind == "outlier":
            candidate_columns = df.select_dtypes(include=[np.number]).columns.tolist()
        elif kind == "typo":
            candidate_columns = df.select_dtypes(include=["object", "string"]).columns.tolist()
            candidate_columns = [
                col for col in candidate_columns
                if "id" not in col.lower() and "email" not in col.lower()
            ]
        else:
            candidate_columns = list(df.columns)

        return [col for col in candidate_columns if col not in protected_columns]

    def _resolve_noise_config(
        self,
        table_name: str,
        table: Any,
        df: pd.DataFrame,
    ) -> Optional[Dict[str, Any]]:
        """Build a safe runtime noise config for a specific table batch."""
        if not self.config.noise_config:
            return None

        raw_config = (
            self.config.noise_config.model_dump()
            if hasattr(self.config.noise_config, "model_dump")
            else dict(self.config.noise_config)
        )
        mode = raw_config.get("mode", "custom")
        if mode == "off":
            return None

        protected_columns = set(raw_config.get("protected_columns", []))
        if mode == "analytics_safe":
            protected_columns.update(self._get_protected_noise_columns(table_name, table))
            duplicate_rate = 0.0
        else:
            duplicate_rate = raw_config.get("duplicate_rate", 0.0)

        resolved = {
            "null_rate": raw_config.get("null_rate", 0.0),
            "outlier_rate": raw_config.get("outlier_rate", 0.0),
            "typo_rate": raw_config.get("typo_rate", 0.0),
            "duplicate_rate": duplicate_rate,
            "exact_duplicates": raw_config.get("exact_duplicates", True),
            "null_columns": self._resolve_noise_column_list(
                df,
                raw_config.get("null_columns"),
                protected_columns=protected_columns,
                kind="null",
                force_resolution=(mode == "analytics_safe"),
            ),
            "outlier_columns": self._resolve_noise_column_list(
                df,
                raw_config.get("outlier_columns"),
                protected_columns=protected_columns,
                kind="outlier",
                force_resolution=(mode == "analytics_safe"),
            ),
            "typo_columns": self._resolve_noise_column_list(
                df,
                raw_config.get("typo_columns"),
                protected_columns=protected_columns,
                kind="typo",
                force_resolution=(mode == "analytics_safe"),
            ),
        }

        if not any(
            resolved.get(key, 0) > 0
            for key in ["null_rate", "outlier_rate", "typo_rate", "duplicate_rate"]
        ):
            return None
        return resolved

    def _apply_configured_noise(
        self,
        df: pd.DataFrame,
        table_name: str,
        table: Any,
        row_offset: Optional[int] = None,
    ) -> pd.DataFrame:
        """Apply optional post-generation noise without contaminating context.

        ``row_offset`` is the table row a chunk ``df`` starts at, which places
        it in the table-wide split of the duplicate count; None means ``df``
        is the whole table.
        """
        noise_config = self._resolve_noise_config(table_name, table, df)
        if not noise_config:
            return df
        from misata.dynamics import exact_count

        rate = noise_config.pop("duplicate_rate", 0.0)
        out = self.noise_injector.apply(df, noise_config)
        if rate > 0:
            if row_offset is None:
                need = exact_count(len(df), rate)
            else:
                plan = self._batch_plan((table_name, "noise:duplicate_rate"), table_name, rate)
                need = plan.get(row_offset, 0)
            out = self._duplicate_records(out, table_name, table, need,
                                          exact=noise_config.get("exact_duplicates", True))
        return out

    def _record_keys(self, table_name: str, table: Any, df: pd.DataFrame) -> set[str]:
        """Columns a duplicated record keeps as generated.

        The primary key, unique columns, keys children reference, the columns
        of a ``unique_combination``, the noise configuration's
        ``protected_columns``, the columns an exact aggregate totals and the
        columns other tables' rows were generated against, with those a row
        rule ties to them: a copy is the same record under a fresh key, so
        every key stays distinct, every child keeps its parent and its place
        in that parent's span, and every declared curve, rate, total and row
        rule still holds.
        """
        from misata.dynamics import held_columns, identity_columns

        keys = set(identity_columns(self.config, table_name, df))
        keys.update(held_columns(self.config, table_name))
        for constraint in getattr(table, "constraints", None) or []:
            if constraint.type == "unique_combination":
                keys.update(constraint.group_by)
        noise = self.config.noise_config
        keys.update(getattr(noise, "protected_columns", None) or [])
        return keys

    def _duplicate_records(self, df: pd.DataFrame, table_name: str, table: Any, need: int,
                           *, exact: bool) -> pd.DataFrame:
        """Overwrite ``need`` rows with copies of other rows, keys kept.

        The row count holds, as for the ``duplicates`` declaration. Donors
        and recipients are rows unique on the copied columns, so each copy
        adds one duplicate; when too few rows are unique on them the count
        is cut to what they allow, with a warning. With ``exact`` False, the copied float columns
        of each recipient move by about one percent, a near-duplicate; a
        float a row rule ties to another column (a formula, its inputs, a
        constraint's columns) is copied exactly, so every row rule still
        holds on the copy.
        """
        from misata.dynamics import copy_rows, row_rule_columns

        keys = self._record_keys(table_name, table, df)
        subset = [c for c in df.columns if c not in keys]
        eligible = np.flatnonzero(~df.duplicated(subset=subset, keep=False).to_numpy()) \
            if subset else np.array([], dtype=np.int64)
        if need > len(eligible) // 2:
            warn(f"noise duplicate_rate on {table_name}: {need} duplicate rows were asked of "
                 f"{len(df)}, but only {len(eligible)} are unique on the copied columns, so "
                 f"{len(eligible) // 2} are made; lower duplicate_rate to at most half the "
                 f"rows that can be copied", ConformanceWarning)
            need = len(eligible) // 2
        if need == 0:
            return df
        rng = self.noise_injector.rng
        out, recipients = copy_rows(df, subset, eligible, need, rng)
        if not exact:
            declared = {c.name: c.distribution_params or {} for c in self.config.get_columns(table_name)}
            tied = row_rule_columns(self.config, table_name)
            for col in subset:
                if col not in tied and pd.api.types.is_float_dtype(out[col]):
                    out[col] = _nudged(out[col].to_numpy(copy=True), recipients,
                                       declared.get(col, {}), rng)
        return out

    def _apply_anomalies(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Inject statistical outliers into columns that declare ``anomaly_rate``.

        For numeric columns: injects values 3–6 standard deviations from the
        column mean, randomly positive or negative direction.
        For categorical columns: replaces values with an ``"__anomaly__"``
        sentinel that downstream systems can detect and handle.

        Usage in schema::

            Column(name="price", type="float", distribution_params={
                "distribution": "lognormal", "mu": 4.0, "sigma": 0.8,
                "anomaly_rate": 0.02,   # 2 % of rows get outlier values
            })
        """
        columns = self.config.columns.get(table_name, [])
        for col in columns:
            rate = col.distribution_params.get("anomaly_rate", 0.0)
            if rate <= 0 or col.name not in df.columns:
                continue
            n = len(df)
            mask = self.rng.random(n) < rate
            if not mask.any():
                continue
            series = df[col.name]
            if pd.api.types.is_numeric_dtype(series):
                mean = float(series.mean())
                std  = float(series.std()) or 1.0
                magnitude = self.rng.uniform(3.0, 6.0, size=mask.sum())
                direction = self.rng.choice([-1, 1], size=mask.sum())
                df.loc[mask, col.name] = mean + direction * magnitude * std
            else:
                df.loc[mask, col.name] = "__anomaly__"
        return df

    def _apply_cluster_effects(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Apply per-parent-entity random intercepts (hierarchical ICC model).

        Defined on the PARENT table via ``__cluster_effect__``:

            __cluster_effect__:
              affects_table: visits
              affects_columns:
                hba1c:
                  icc: 0.12          # intraclass correlation coefficient
                  sd_total: 1.5      # optional; used to derive sd_between if not given
                  sd_between: 0.52   # std-dev of entity-level random intercepts
                systolic_bp:
                  icc: 0.18
                  sd_total: 18.0

        For each declared column the method:
          1. Looks up the FK from ``table_name`` → parent.
          2. Draws one random intercept per parent entity from N(0, sd_between).
          3. Adds that intercept to every child row belonging to that entity.

        ICC relationship: sd_between = sqrt(icc) * sd_total.
        Provide either sd_between directly or both icc + sd_total.
        """
        for parent_table in self.config.tables:
            spec = parent_table.cluster_effect
            if not spec or spec.get("affects_table") != table_name:
                continue
            col_specs = spec.get("affects_columns") or {}
            # Find FK from child → parent
            rel = next(
                (r for r in self.config.relationships
                 if r.child_table == table_name and r.parent_table == parent_table.name),
                None,
            )
            if rel is None or rel.child_key not in df.columns:
                continue
            parent_df = self.context.get(parent_table.name)
            if parent_df is None:
                continue
            entity_ids = df[rel.child_key].unique()

            for col_name, col_spec in col_specs.items():
                if col_name not in df.columns:
                    continue
                col_numeric = pd.to_numeric(df[col_name], errors="coerce")
                if col_numeric.isna().all():
                    continue
                if "sd_between" in col_spec:
                    sd_between = float(col_spec["sd_between"])
                else:
                    icc = float(col_spec.get("icc", 0.10))
                    sd_total = float(col_spec.get("sd_total", col_numeric.std() or 1.0))
                    sd_between = np.sqrt(icc) * sd_total

                # One random intercept per parent entity
                intercepts = {
                    eid: float(self.rng.normal(0, sd_between))
                    for eid in entity_ids
                }
                entity_intercept = df[rel.child_key].map(intercepts)
                original_dtype = df[col_name].dtype
                shifted = (col_numeric + entity_intercept).values
                if pd.api.types.is_integer_dtype(original_dtype):
                    shifted = np.round(shifted).astype(original_dtype)
                df[col_name] = shifted

        return df

    def _apply_correlations(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Re-rank numeric columns to achieve declared Pearson correlations.

        Uses the Iman-Conover method: generate a correlated normal copula,
        then re-order each column's *existing* values to match the target
        rank structure.  This preserves marginal distributions exactly while
        imposing the requested correlation structure.

        Declared via ``Table.correlations``:
            correlations=[{"col_a": "age", "col_b": "salary", "r": 0.65}]
        """
        table_obj = next((t for t in self.config.tables if t.name == table_name), None)
        if table_obj is None or not table_obj.correlations:
            return df

        # Collect all unique numeric columns involved in correlation specs
        involved: set[str] = set()
        for spec in table_obj.correlations:
            involved.add(spec["col_a"])
            involved.add(spec["col_b"])
        involved = {c for c in involved if c in df.columns and pd.api.types.is_numeric_dtype(df[c])}
        if len(involved) < 2:
            return df

        # A column that is BOTH correlated and an outcome-curve target gets
        # blockwise Iman-Conover: values are re-ranked only WITHIN each time
        # period bucket, a sum-preserving permutation, so the exact per-period
        # curve targets survive while the declared correlation is approximated
        # globally (slightly attenuated by the between-period structure).
        curve_col_meta: Dict[str, tuple] = {
            oc.column: (
                getattr(oc, "time_column", "date"),
                getattr(oc, "time_unit", "month"),
            )
            for oc in (getattr(self.config, "outcome_curves", None) or [])
            if getattr(oc, "table", None) == table_name
        }

        cols = sorted(involved)
        n = len(df)

        # Build target correlation matrix
        idx = {c: i for i, c in enumerate(cols)}
        k = len(cols)
        target_corr = np.eye(k)
        for spec in table_obj.correlations:
            a, b, r = spec["col_a"], spec["col_b"], float(spec["r"])
            if a in idx and b in idx:
                i, j = idx[a], idx[b]
                target_corr[i, j] = r
                target_corr[j, i] = r

        # Cholesky decomposition of target correlation matrix.
        # If the matrix is not positive-definite (over-specified or conflicting
        # pairwise entries), attempt nearest-PD repair via eigenvalue clipping
        # before giving up so the user still gets approximate correlations.
        try:
            L = np.linalg.cholesky(target_corr)
        except np.linalg.LinAlgError:
            try:
                vals, vecs = np.linalg.eigh(target_corr)
                vals = np.clip(vals, 1e-8, None)   # clip negative eigenvalues
                target_corr_pd = vecs @ np.diag(vals) @ vecs.T
                # Re-normalise to a true correlation matrix (diag = 1)
                d = np.sqrt(np.diag(target_corr_pd))
                target_corr_pd = target_corr_pd / np.outer(d, d)
                L = np.linalg.cholesky(target_corr_pd)
                warn(
                    f"Table '{table_name}': correlation matrix was not positive-definite "
                    "(conflicting or over-specified pairwise targets). Applied nearest-PD "
                    "repair — realized correlations will be close but not exact.",
                    ConformanceWarning,
                )
            except np.linalg.LinAlgError:
                warn(
                    f"Table '{table_name}': correlation matrix could not be repaired. "
                    "Correlations skipped for this table.",
                    ConformanceWarning,
                )
                return df

        # Generate correlated standard normals
        Z = self.rng.standard_normal((k, n))
        correlated = (L @ Z).T  # shape (n, k)

        # Iman-Conover: re-order each column's values to match the rank of the correlated normals
        for i, col in enumerate(cols):
            # Curve-governed column: sum-preserving blockwise re-rank.
            meta = curve_col_meta.get(col)
            if meta is not None:
                time_col, time_unit = meta
                if time_col in df.columns:
                    freq = {"day": "D", "week": "W", "month": "M",
                            "quarter": "Q", "year": "Y"}.get(str(time_unit), "M")
                    try:
                        buckets = pd.to_datetime(df[time_col], errors="coerce").dt.to_period(freq)
                    except Exception:  # noqa: BLE001 - a time column that cannot be bucketed is not re-ranked by period
                        buckets = None
                    if buckets is not None and buckets.notna().any():
                        col_vals = df[col].values.copy()
                        for _, bucket_idx in df.groupby(buckets, dropna=False).indices.items():
                            if len(bucket_idx) < 2:
                                continue
                            block_sorted = np.sort(col_vals[bucket_idx])
                            block_ranks = np.argsort(np.argsort(correlated[bucket_idx, i]))
                            col_vals[bucket_idx] = block_sorted[block_ranks]
                        df[col] = col_vals
                        continue
            original = df[col].values.copy()
            target_ranks = np.argsort(np.argsort(correlated[:, i]))
            sorted_original = np.sort(original)
            df[col] = sorted_original[target_ranks]

        return df

    def _apply_null_rates(
        self, df: pd.DataFrame, table_name: str, extra_protected: set[str] | None = None,
    ) -> pd.DataFrame:
        """Honour each column's explicit ``null_rate``.

        Nulls are only injected when a column declares an explicit ``null_rate``
        > 0. ``nullable: true`` alone never introduces nulls: it defaults to
        true for every dict-schema column, so treating it as "inject ~5%" would
        silently riddle every column with missing values. Set ``null_rate`` to
        control missingness explicitly (or use ``__noise__`` for table-wide
        rates).

        Primary-key and unique columns are always skipped. Foreign keys are
        skipped too, with one exception: a foreign key declared BOTH
        ``nullable`` and with an explicit ``null_rate`` is an *optional*
        reference, and a null there is an absent reference rather than a broken
        one. A self-referential hierarchy needs it: with no nulls possible, no
        row can be a root, so the hierarchy would be forced to contain a cycle.

        ``extra_protected`` covers columns a caller knows must stay exactly
        as generated regardless of any declared null_rate -- currently only
        an exact-outcome-curve fact table's own constrained columns (see
        ``_generate_fact_table``), where a null would silently break the
        aggregate target this whole code path exists to guarantee.
        """
        pk_cols = {
            c.name for c in self.config.get_columns(table_name)
            if c.name == "id" or getattr(c, "unique", False)
        }
        optional_fk = {
            c.name for c in self.config.get_columns(table_name)
            if c.nullable and (c.distribution_params or {}).get("null_rate")
        }
        fk_cols = {
            r.child_key for r in self.config.relationships
            if r.child_table == table_name and r.child_key not in optional_fk
        }
        protected = pk_cols | fk_cols | (extra_protected or set())

        # Rows a `when_then ... not_null` protects must survive this pass. It
        # runs after `apply_constraints`, so a null rate must not empty a
        # timestamp that a row's own status is declared to require. The two are
        # jointly satisfiable whenever the rate fits in the unprotected rows,
        # so the answer is to satisfy both rather than to refuse either.
        keep_filled = self._when_then_protected_rows(df, table_name)

        for col in self.config.get_columns(table_name):
            if col.name not in df.columns or col.name in protected:
                continue
            params = col.distribution_params
            null_rate = params.get("null_rate")
            # Only apply explicit null_rate — nullable=True is the default for
            # all columns and should not silently introduce nulls unless the
            # user explicitly declares a rate.
            if null_rate is None:
                continue
            null_rate = float(null_rate)
            if null_rate <= 0:
                continue
            mask = pd.Series(self.rng.random(len(df)) < null_rate, index=df.index)
            keep = keep_filled.get(col.name)
            if keep is not None and keep.any():
                room = int((~keep).sum())
                wanted = int(round(null_rate * len(df)))
                if wanted > room:
                    warn(
                        f"Column '{table_name}.{col.name}': null_rate="
                        f"{null_rate:g} asks for {wanted} nulls but a declared "
                        f"when_then requires {int(keep.sum())} rows to stay "
                        f"filled, leaving room for {room}. The when_then wins; "
                        f"lower null_rate to {room / max(len(df), 1):.2f} or "
                        f"below to make both hold.",
                        ConformanceWarning,
                    )
                mask = mask & ~keep
            _null_column(df, col.name, mask)
        return df

    def _when_then_protected_rows(
        self, df: pd.DataFrame, table_name: str
    ) -> Dict[str, pd.Series]:
        """Rows whose value a declared ``when_then ... not_null`` requires.

        Keyed by the governed column, so the nulling pass can exclude them.
        """
        out: Dict[str, pd.Series] = {}
        table = self.config.get_table(table_name)
        for c in (getattr(table, "constraints", None) or []):
            if c.type != "when_then" or getattr(c, "then", None) != "not_null":
                continue
            when_col = getattr(c, "when_column", None)
            then_col = getattr(c, "then_column", None)
            if not when_col or not then_col:
                continue
            if when_col not in df.columns or then_col not in df.columns:
                continue
            op = getattr(c, "when_op", "==")
            val = getattr(c, "when_value", None)
            series = df[when_col]
            if op == "==":
                m = series == val
            elif op == "!=":
                m = series != val
            elif op == "in":
                m = series.isin(val if isinstance(val, (list, tuple, set)) else [val])
            elif op == "not_in":
                m = ~series.isin(val if isinstance(val, (list, tuple, set)) else [val])
            else:
                continue
            m = m.fillna(False)
            out[then_col] = (out[then_col] | m) if then_col in out else m
        return out

    def _apply_informative_missingness(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Apply Missing-At-Random (MAR) and conditional null patterns.

        Column spec:
            missing_if:
              predictor: hba1c_baseline          # another column in the same row
              relationship: higher_increases_probability   # or lower_increases_probability
              base_rate: 0.05                    # null rate when predictor is at its median
              max_rate: 0.40                     # null rate at the extreme of the predictor
              mechanism: MAR                     # MAR (default) or MCAR

        The probability of a null scales linearly from ``base_rate`` at the
        predictor's 10th-percentile to ``max_rate`` at its 90th-percentile
        (or reversed for ``lower_increases_probability``).

        Also handles the simpler conditional form:
            null_when: "status == 'inactive'"   # pandas eval expression
        """
        columns = self.config.columns.get(table_name, [])
        for col in columns:
            params = col.distribution_params

            # --- null_when: simple boolean expression ---
            null_when = params.get("null_when")
            if null_when and col.name in df.columns:
                try:
                    mask = df.eval(null_when).values.astype(bool)
                    _null_column(df, col.name, pd.Series(mask, index=df.index))
                except Exception:  # noqa: BLE001 - pandas eval of a user expression can raise anything
                    pass

            # --- missing_if: MAR ---
            spec = params.get("missing_if")
            if not spec or col.name not in df.columns:
                continue
            predictor = spec.get("predictor")
            if not predictor or predictor not in df.columns:
                continue

            mechanism = spec.get("mechanism", "MAR").upper()
            base_rate = float(spec.get("base_rate", 0.05))
            max_rate = float(spec.get("max_rate", 0.30))
            rel = spec.get("relationship", "higher_increases_probability")

            if mechanism == "MNAR":
                # Missing Not At Random: null probability tied to the column's
                # own (unobserved) value. Generate the values, scale null prob
                # against the column itself, then null the selected rows.
                own_vals = pd.to_numeric(df[col.name], errors="coerce")
                p10 = float(own_vals.quantile(0.10))
                p90 = float(own_vals.quantile(0.90))
                rng_width = p90 - p10 if p90 > p10 else 1.0
                normed = ((own_vals - p10) / rng_width).clip(0, 1)
                if rel == "lower_increases_probability":
                    normed = 1.0 - normed
                null_probs = base_rate + (max_rate - base_rate) * normed
                draw = pd.Series(self.rng.random(len(df)), index=df.index)
                _null_column(df, col.name, draw < null_probs)
                continue

            # MAR: null probability tied to an observed predictor column
            pred_vals = pd.to_numeric(df[predictor], errors="coerce")
            nan_pred_mask = pred_vals.isna()

            p10 = float(pred_vals.quantile(0.10))
            p90 = float(pred_vals.quantile(0.90))
            rng_width = p90 - p10 if p90 > p10 else 1.0

            normed = ((pred_vals - p10) / rng_width).clip(0, 1)
            if rel == "lower_increases_probability":
                normed = 1.0 - normed

            null_probs = base_rate + (max_rate - base_rate) * normed
            # Rows where predictor is NaN have no information → use base_rate
            null_probs[nan_pred_mask] = base_rate
            draw = pd.Series(self.rng.random(len(df)), index=df.index)
            _null_column(df, col.name, draw < null_probs)

        return df

    def _fix_correlated_columns(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame:
        """Post-process to fix common semantically correlated columns."""
        table = self.config.get_table(table_name)
        protected_columns = self._get_protected_generation_columns(table_name, table) if table else set()

        # Runs here (the choke point every generation path passes through)
        # so denormalized parent copies agree regardless of code path.
        df = self._fix_denormalized_parent_columns(df, table_name)
        df = self._fix_amount_from_parent_price(df, table_name, protected_columns)

        df = apply_realism_rules(df, table_name, rng=self.rng, protected=protected_columns,
                                 declared=self._declared_value_columns(table_name))

        realism = self._get_realism_config()
        if realism and realism.coherence != "off":
            df = self.coherence_engine.apply(
                df,
                table_name,
                mode=realism.coherence,
                protected_columns=protected_columns,
            )

        workflow_name = self._workflow_for_table(table) if table else None
        if workflow_name:
            df = self.workflow_engine.apply_workflow(
                df,
                workflow_name,
                protected_columns=protected_columns,
            )

        # Last word on uniqueness, after every pass has had its turn.
        # `_fix_email_from_name` derives the address from the person's name,
        # which is right (a mismatched name and email is the loudest tell that
        # data is fake) and which reintroduces duplicates the generator had
        # already resolved: two rows drawn from the same name pool produce the
        # same address. generate_column alone cannot hold it, because a later
        # pass rewrites the column.
        for column in self.config.columns.get(table_name, []):
            if column.unique and column.name in df.columns:
                df[column.name] = self._enforce_unique_text(
                    table_name, column, df[column.name].to_numpy())

        return df
