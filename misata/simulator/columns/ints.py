"""Integer columns: primary-key sequences, unique pools and distribution draws."""

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from misata.exceptions import ConformanceWarning, warn
from misata.schema import Column
from misata.simulator._helpers import _is_count_name, _lognormal_mu_sigma
from misata.simulator.columns._host import ColumnHost

# Shape parameters that, when declared, switch off the statistical priors.
_SHAPE_KEYS = ("mean", "std", "mu", "sigma", "choices")


class IntColumns(ColumnHost):
    """Integer columns."""

    def _generate_int(self, table_name: str, column: Column, size: int,
                      table_data: Optional[pd.DataFrame], params: Dict[str, Any]) -> Any:
        """Integers: a stable sequence for ``id``, a unique pool, a semantic prior or a declared distribution."""
        # Treat primary-key style columns as stable unique sequences.
        if column.name == "id":
            pool_key = f"{table_name}.{column.name}"
            start = params.get("min", 1)
            current = self._sequence_counters.get(pool_key, start)
            values = np.arange(current, current + size)
            self._sequence_counters[pool_key] = current + size
            return values.astype(int)

        if column.unique:
            return self._unique_ints(table_name, column, size, params)

        # Statistical priors knowledge base for int columns (age pyramid,
        # mostly-1 order quantities, NPS promoter skew). Fires only when
        # the user declared no shape; declared bounds still clip.
        if (
            params.get("_distribution_is_default")
            and not any(k in params for k in _SHAPE_KEYS)
        ):
            from misata.profiles import sample_semantic
            _prior = sample_semantic(column.name, params, self.rng, size, locale=self.locale)
            if _prior is not None:
                return np.round(_prior).astype(int)

        distribution = params.get("distribution", "normal")
        # When no explicit distribution is specified but min/max are present
        # (and no mean/mu), default to uniform instead of normal so that
        # reference ID columns (parent_comment_id, followee_id, etc.) span
        # their full declared range rather than clustering around mean=100.
        if distribution == "normal" and "mean" not in params and "min" in params:
            distribution = "uniform"

        # Handle categorical distribution (fixed choices)
        if distribution == "categorical" or "choices" in params:
            choices = params.get("choices", [1, 2, 3, 4, 5])
            probabilities = params.get("probabilities", None)
            if probabilities is not None:
                probabilities = np.array(probabilities)
                probabilities = probabilities / probabilities.sum()
            values = self.rng.choice(choices, size=size, p=probabilities)
            return np.array(values).astype(int)

        draw = _INT_DRAWS.get(distribution) if isinstance(distribution, str) else None
        if draw is None:
            values = self._int_uniform(column, params, size)
        else:
            values = draw(self, column, params, size)

        if "min" in params:
            values = np.maximum(values, params["min"])
        if "max" in params:
            values = np.minimum(values, params["max"])

        return self._quantize_numeric(values, table_name, column, params)

    def _unique_ints(self, table_name: str, column: Column, size: int,
                     params: Dict[str, Any]) -> np.ndarray:
        """The next ``size`` values of the column's shuffled pool of distinct integers.

        The pool covers the declared ``[min, max]`` (widened to fit the table
        when it is too narrow) and grows by a fresh shuffled block when a run
        needs more values than it planned for.
        """
        pool_key = f"{table_name}.{column.name}"

        # Verify we aren't asking for more uniques than possible
        low = params.get("min", 0)
        high = params.get("max", 1000)
        total_needed_for_table = self.config.get_table(table_name).row_count

        if pool_key not in self._unique_pools:
            self._unique_pools[pool_key] = self._unique_int_pool(
                column, params, low, high, total_needed_for_table)
            self._unique_counters[pool_key] = 0

        # Fetch chunk — auto-extend pool if exhausted (e.g. multi-batch curves)
        current_idx = self._unique_counters[pool_key]
        if current_idx + size > len(self._unique_pools[pool_key]):
            # Grow by another block the same size as the original pool
            existing_max = self._unique_pools[pool_key].max()
            extension = np.arange(existing_max + 1, existing_max + 1 + size + 1000)
            self.rng.shuffle(extension)
            self._unique_pools[pool_key] = np.concatenate(
                [self._unique_pools[pool_key], extension]
            )

        values = self._unique_pools[pool_key][current_idx : current_idx + size]
        self._unique_counters[pool_key] += size
        return values.astype(int)

    def _unique_int_pool(self, column: Column, params: Dict[str, Any], low: Any, high: Any,
                         total_needed_for_table: int) -> np.ndarray:
        """A shuffled pool of distinct integers in ``[low, high]``, large enough for the whole table."""
        # Check range capacity. The inclusive range [low, high] holds
        # (high - low + 1) distinct integers.
        if (high - low + 1) < total_needed_for_table:
            # A default range is sized to the table silently; a
            # declared one only reaches here with strict=False.
            if "max" in params:
                warn(f"Range {high-low+1} too small for unique column "
                     f"{column.name} (needs {total_needed_for_table}). "
                     f"Extending max.", ConformanceWarning)
            high = low + total_needed_for_table + 100

        range_size = high - low + 1
        needed = total_needed_for_table + 1000
        if range_size > max(4 * needed, 1_000_000):
            # Sparse range: sample only what the table needs.
            # A full permutation of e.g. a 500M-wide id space
            # allocates ~4GB to draw a few thousand values.
            pool = self._sample_unique_ints(low, high, needed)
        else:
            # Dense range: full permutation over [low, high].
            pool = np.arange(low, high + 1)
            self.rng.shuffle(pool)
        return pool

    def _int_normal(self, column: Column, params: Dict[str, Any], size: int) -> np.ndarray:
        mean = params.get("mean", 100)
        # Std scales with the mean when unspecified: a fixed 20 makes
        # large-mean int columns visually constant, and for small means
        # drives counts deeply negative (mean=2 would give about 45%
        # negative rows). A count-scale std keeps the spread sane.
        if "std" in params:
            std = params["std"]
        elif isinstance(mean, (int, float)) and abs(float(mean)) > 80:
            std = abs(float(mean)) * 0.25
        elif isinstance(mean, (int, float)) and abs(float(mean)) <= 20:
            # Poisson-like: spread grows with sqrt of the mean, so a
            # small count stays a small count.
            std = max(1.0, abs(float(mean)) ** 0.5)
        else:
            std = 20
        values = self.rng.normal(mean, std, size=size).astype(int)
        # A column with no declared negative floor that reads as a
        # count/quantity must never go below zero.
        _declared_min = params.get("min")
        if _declared_min is not None:
            values = np.maximum(values, int(_declared_min))
        elif _is_count_name(column.name):
            values = np.maximum(values, 0)
        return values

    def _int_lognormal(self, column: Column, params: Dict[str, Any], size: int) -> np.ndarray:
        # mu/sigma are in log-space; alternatively accept mean/std and convert
        if "mu" in params or "sigma" in params:
            mu = params.get("mu", 4.5)
            sigma = params.get("sigma", 0.8)
        else:
            mean = float(params.get("mean", 100))
            std = float(params.get("std", 50))
            mu, sigma = _lognormal_mu_sigma(mean, std, params.get("min"))
        return self.rng.lognormal(mu, sigma, size=size).astype(int)

    def _int_pareto(self, column: Column, params: Dict[str, Any], size: int) -> np.ndarray:
        # "zipf" is accepted as an alias (its shape param is "a"); mapped
        # onto the same Pareto sampler so a heavy-tail request never
        # silently degrades to uniform noise.
        alpha = float(params.get("alpha", params.get("a", 1.5)))
        scale = float(params.get("scale", params.get("min", 1)))
        # Pareto: X = scale / U^(1/alpha), U ~ Uniform(0,1)
        u = self.rng.uniform(0, 1, size=size)
        return (scale / np.power(u, 1.0 / alpha)).astype(int)

    def _int_uniform(self, column: Column, params: Dict[str, Any], size: int) -> np.ndarray:
        low = params.get("min", 0)
        high = params.get("max", 1000)
        # endpoint=True: an integer column declared max=N must be able to
        # produce N (a 1..5 rating must reach 5; a 0..1 flag must reach 1).
        return self.rng.integers(low, high, size=size, endpoint=True)

    def _int_poisson(self, column: Column, params: Dict[str, Any], size: int) -> np.ndarray:
        lam = params.get("lambda", 10)
        return self.rng.poisson(lam, size=size)

    def _int_binomial(self, column: Column, params: Dict[str, Any], size: int) -> np.ndarray:
        n = int(params.get("n", 10))
        p = float(params.get("p", 0.5))
        return self.rng.binomial(n, p, size=size)

    def _int_exponential(self, column: Column, params: Dict[str, Any], size: int) -> np.ndarray:
        scale = float(params.get("scale", 1.0))
        return np.round(self.rng.exponential(scale, size=size)).astype(int)

    def _int_gamma(self, column: Column, params: Dict[str, Any], size: int) -> np.ndarray:
        return np.round(self.rng.gamma(float(params.get("shape", 2.0)),
                                       float(params.get("scale", 1.0)),
                                       size=size)).astype(int)

    def _int_beta(self, column: Column, params: Dict[str, Any], size: int) -> np.ndarray:
        a = float(params.get("a", 2.0))
        b = float(params.get("b", 5.0))
        low = float(params.get("min", 0.0))
        high = float(params.get("max", 1.0))
        return np.round(self.rng.beta(a, b, size=size) * (high - low) + low).astype(int)

    def _int_empirical(self, column: Column, params: Dict[str, Any], size: int) -> np.ndarray:
        # Inverse-CDF sampling from stored quantiles — reproduces any
        # marginal shape (used by mimic when no parametric fit is good).
        q = params.get("quantiles") or []
        if len(q) >= 2:
            qs = np.linspace(0.0, 1.0, len(q))
            u = self.rng.uniform(0, 1, size=size)
            return np.round(np.interp(u, qs, np.asarray(q, dtype=float))).astype(int)
        return self._int_uniform(column, params, size)


# Distribution name -> the draw for an int column. A name not listed draws
# uniformly over the declared range.
_INT_DRAWS = {
    "normal": IntColumns._int_normal,
    "lognormal": IntColumns._int_lognormal,
    "log_normal": IntColumns._int_lognormal,
    "power_law": IntColumns._int_pareto,
    "pareto": IntColumns._int_pareto,
    "zipf": IntColumns._int_pareto,
    "uniform": IntColumns._int_uniform,
    "poisson": IntColumns._int_poisson,
    "binomial": IntColumns._int_binomial,
    "exponential": IntColumns._int_exponential,
    "gamma": IntColumns._int_gamma,
    "beta": IntColumns._int_beta,
    "empirical": IntColumns._int_empirical,
}
