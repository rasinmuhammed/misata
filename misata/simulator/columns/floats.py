"""Float columns: name-based priors, ``@parent`` anchored parameters and distribution draws."""

from typing import Any, Dict, Optional, Tuple

import numpy as np
import pandas as pd

from misata.clock import window_end
from misata.schema import Column
from misata.simulator._helpers import _draw_right_skewed, _is_monetary_name, _lognormal_mu_sigma
from misata.simulator._host import SimulatorHost

# Shape parameters that, when declared, switch off the statistical priors.
_SHAPE_KEYS = ("mean", "std", "mu", "sigma", "choices")


def _suffix_bounds(cname: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Bounds implied by a column-name suffix, for a column declared with no shape or bounds.

    A ``*_multiplier`` defaults near 1.5, never the generic N(100, 20), which
    would read as a multiplier of 73 to 102; ``*_percent`` stays inside 0 to
    100, rates and shares inside 0 to 1, ratings inside 1 to 5.
    """
    if cname.endswith(("_multiplier", "_factor", "_coefficient")) or cname == "multiplier":
        return {**params, "min": 0.8, "max": 3.5}
    if (cname.endswith(("_percent", "_pct", "_percentage"))
            or cname in ("percent", "percentage")):
        return {**params, "min": 0.0, "max": 100.0}
    if cname.endswith(("_rate", "_ratio", "_share", "_fraction", "_probability")):
        return {**params, "min": 0.0, "max": 1.0}
    if cname.endswith("_rating") or cname == "rating":
        return {**params, "min": 1.0, "max": 5.0}
    return params


def _has_bounds(lo: Any, hi: Any) -> bool:
    return (
        isinstance(lo, (int, float))
        and isinstance(hi, (int, float))
        and float(hi) > float(lo)
    )


def _default_normal(distribution: Any, params: Dict[str, Any], lo: Any,
                    hi: Any) -> Tuple[float, float]:
    """Mean and std a normal column falls back to when it declares neither.

    Defaults respect declared bounds: a fixed N(100, 20) clipped to a narrow
    ``[min, max]`` collapses the column to a constant (min 0, max 5 gives every
    value 5.0) and the tied values break declared correlations. A declared
    mean without a std gets a std that scales with it: a fixed 20 would make
    a mean=80000 column visually constant and correlation-dead.
    """
    bounded = _has_bounds(lo, hi)
    raw_mean = params.get("mean")
    if (
        distribution == "normal"
        and raw_mean is None
        and "std" not in params
        and bounded
    ):
        return (float(lo) + float(hi)) / 2.0, (float(hi) - float(lo)) / 6.0
    if (
        distribution == "normal"
        and isinstance(raw_mean, (int, float))
        and "std" not in params
    ):
        default_mean = float(raw_mean)
        if bounded:
            return default_mean, (float(hi) - float(lo)) / 6.0
        return default_mean, max(abs(default_mean) * 0.25, 1e-9) or 20.0
    return 100.0, 20.0


class FloatColumns(SimulatorHost):
    """Float columns."""

    def _generate_float(self, table_name: str, column: Column, size: int,
                        table_data: Optional[pd.DataFrame], params: Dict[str, Any]) -> Any:
        """Floats: a date difference, a name-based prior or a declared distribution, clamped and rounded."""
        # Years from a date column to ``as_of`` (e.g. tenure_years). Without
        # one, to the end of that column's declared window, or the reference
        # date: never the clock, so a seed gives the same years on any day.
        if "date_diff_to" in params and table_data is not None:
            ref_col = params["date_diff_to"]
            if ref_col in table_data.columns:
                ref_dates = pd.to_datetime(table_data[ref_col], errors="coerce")
                as_of = params.get("as_of")
                today = (pd.Timestamp(as_of).normalize() if as_of else window_end(
                    c for c in self.config.get_columns(table_name) if c.name == ref_col))
                diff_years = (today - ref_dates).dt.days / 365.25
                decimals = params.get("decimals", 1)
                max_val = float(params.get("max", 50.0))
                return np.round(diff_years.clip(0, max_val).values, decimals)

        distribution = params.get("distribution", "normal")

        _cname = column.name.lower()
        if not any(k in params for k in ("mean", "std", "min", "max", "mu", "sigma", "choices")):
            params = _suffix_bounds(_cname, params)
        _lo, _hi = params.get("min"), params.get("max")

        prior = self._float_prior(column, size, table_data, params, _cname)
        if prior is not None:
            return prior

        _default_mean, _default_std = _default_normal(distribution, params, _lo, _hi)
        mean_param = self._parent_dist_param(table_name, table_data, params.get("mean"), _default_mean)
        std_param  = self._parent_dist_param(table_name, table_data, params.get("std"),  _default_std)

        if distribution == "categorical" or "choices" in params:
            choices = params.get("choices", [1.0, 2.0, 3.0])
            probabilities = params.get("probabilities", None)
            if probabilities is not None:
                probabilities = np.array(probabilities)
                probabilities = probabilities / probabilities.sum()
            values = self.rng.choice(choices, size=size, p=probabilities)
            return np.array(values).astype(float)
        if distribution == "normal":
            values = self._float_normal(mean_param, std_param, size)
        else:
            draw = _FLOAT_DRAWS.get(distribution) if isinstance(distribution, str) else None
            values = (draw or FloatColumns._float_uniform)(self, params, size)

        if "min" in params:
            values = np.maximum(values, params["min"])
        if "max" in params:
            values = np.minimum(values, params["max"])

        values = self._zero_inflated(values, params, size)

        if "decimals" in params:
            values = np.round(values, params["decimals"])

        return self._quantize_numeric(values, table_name, column, params)

    def _float_prior(self, column: Column, size: int, table_data: Optional[pd.DataFrame],
                     params: Dict[str, Any], cname: str) -> Optional[np.ndarray]:
        """A shape read from the column's name or category when the schema declared none.

        Tried in order: the capsule's price band for the row's category (so
        honey is never $500), the statistical priors knowledge base (J-shaped
        ratings, lognormal salaries, .99 retail prices), then a right-skewed
        draw for money-like names given only bounds. Explicit user shapes
        always win; declared bounds still clip.
        """
        if not (
            params.get("_distribution_is_default")
            and not any(k in params for k in _SHAPE_KEYS)
        ):
            return None
        _banded = self._capsule_price_band_for_column(
            column.name, table_data, size, params)
        if _banded is not None:
            return _banded

        from misata.profiles import sample_semantic
        _prior = sample_semantic(column.name, params, self.rng, size, locale=self.locale)
        if _prior is not None:
            return _prior.astype(float)

        _lo, _hi = params.get("min"), params.get("max")
        if (
            _is_monetary_name(cname)
            and isinstance(_lo, (int, float)) and isinstance(_hi, (int, float))
            and float(_hi) > float(_lo)
        ):
            vals = _draw_right_skewed(self.rng, float(_lo), float(_hi), size)
            decimals = params.get("decimals", 2)
            return np.round(vals, decimals)
        return None

    def _parent_dist_param(self, table_name: str, table_data: Optional[pd.DataFrame],
                           param_val: Any, default: Any) -> Any:
        """A scalar, or a per-row array read from the parent, for a ``mean`` or ``std`` parameter.

        ``{formula: "@patients.hba1c_baseline"}`` anchors each child row's
        parameter to its parent's value through the FK from this table to
        ``patients``; an unresolvable reference falls back to ``default``.
        """
        if not isinstance(param_val, dict) or "formula" not in param_val:
            return param_val if param_val is not None else default
        formula = str(param_val["formula"]).strip()
        if not formula.startswith("@") or table_data is None or table_data.empty:
            return default
        # Parse "@table.column"
        ref = formula[1:]
        if "." not in ref:
            return default
        ref_table, ref_col = ref.split(".", 1)
        # Find FK from this child table to ref_table
        rel = next(
            (r for r in self.config.relationships
             if r.child_table == table_name and r.parent_table == ref_table),
            None,
        )
        if rel is None or rel.child_key not in table_data.columns:
            return default
        parent_df = self.context.get(ref_table)
        if parent_df is None or ref_col not in parent_df.columns:
            return default
        pk = rel.parent_key
        fk_vals = table_data[rel.child_key].values
        parent_map = parent_df.set_index(pk)[ref_col]
        per_row = parent_map.reindex(fk_vals).values.astype(float)
        return per_row

    def _float_normal(self, mean_param: Any, std_param: Any, size: int) -> np.ndarray:
        mean = mean_param if not isinstance(mean_param, (int, float)) else float(mean_param)
        std  = std_param  if not isinstance(std_param,  (int, float)) else float(std_param)
        # Per-row mean/std: sample element-wise
        if isinstance(mean, np.ndarray) or isinstance(std, np.ndarray):
            mean_arr = np.broadcast_to(np.asarray(mean, dtype=float), (size,))
            std_arr  = np.broadcast_to(np.asarray(std,  dtype=float), (size,))
            std_arr  = np.abs(std_arr)
            return mean_arr + std_arr * self.rng.standard_normal(size)
        return self.rng.normal(mean, std, size=size)

    def _float_lognormal(self, params: Dict[str, Any], size: int) -> np.ndarray:
        if "mu" in params or "sigma" in params:
            mu = float(params.get("mu", 4.5))
            sigma = float(params.get("sigma", 0.8))
        else:
            mean = float(params.get("mean", 100.0))
            std = float(params.get("std", 50.0))
            mu, sigma = _lognormal_mu_sigma(mean, std, params.get("min"))
        return self.rng.lognormal(mu, sigma, size=size)

    def _float_pareto(self, params: Dict[str, Any], size: int) -> np.ndarray:
        alpha = float(params.get("alpha", params.get("a", 1.5)))
        scale = float(params.get("scale", params.get("min", 1.0)))
        u = self.rng.uniform(0, 1, size=size)
        return scale / np.power(u, 1.0 / alpha)

    def _float_uniform(self, params: Dict[str, Any], size: int) -> np.ndarray:
        low = params.get("min", 0.0)
        high = params.get("max", 1000.0)
        return self.rng.uniform(low, high, size=size)

    def _float_exponential(self, params: Dict[str, Any], size: int) -> np.ndarray:
        scale = params.get("scale", 1.0)
        return self.rng.exponential(scale, size=size)

    def _float_gamma(self, params: Dict[str, Any], size: int) -> np.ndarray:
        return self.rng.gamma(float(params.get("shape", 2.0)),
                              float(params.get("scale", 1.0)), size=size)

    def _float_beta(self, params: Dict[str, Any], size: int) -> np.ndarray:
        a = float(params.get("a", 2.0))
        b = float(params.get("b", 5.0))
        low = float(params.get("min", 0.0))
        high = float(params.get("max", 1.0))
        return self.rng.beta(a, b, size=size) * (high - low) + low

    def _float_empirical(self, params: Dict[str, Any], size: int) -> np.ndarray:
        # Inverse-CDF sampling from stored quantiles — reproduces any
        # marginal shape (used by mimic when no parametric fit is good).
        q = params.get("quantiles") or []
        if len(q) >= 2:
            qs = np.linspace(0.0, 1.0, len(q))
            u = self.rng.uniform(0, 1, size=size)
            return np.interp(u, qs, np.asarray(q, dtype=float))
        return self._float_uniform(params, size)

    def _zero_inflated(self, values: Any, params: Dict[str, Any], size: int) -> Any:
        """Values with a declared fraction of structural zeros.

        Applied after the ``min`` clamp so a structural 0 is not lifted to
        ``min``. Real monetary and usage columns often spike at 0 (free-tier
        MRR, no-spend months, dormant accounts) on top of a positive tail.
        """
        zi = params.get("zero_inflate")
        if zi:
            p_zero = float(zi if isinstance(zi, (int, float)) else zi.get("p", 0.0))
            if 0.0 < p_zero < 1.0:
                zero_mask = self.rng.random(size) < p_zero
                values = np.where(zero_mask, 0.0, values)
        return values


# Distribution name -> the draw for a float column, other than "normal",
# which reads the resolved mean and std. A name not listed draws uniformly
# over the declared range.
_FLOAT_DRAWS = {
    "lognormal": FloatColumns._float_lognormal,
    "log_normal": FloatColumns._float_lognormal,
    "power_law": FloatColumns._float_pareto,
    "pareto": FloatColumns._float_pareto,
    "zipf": FloatColumns._float_pareto,
    "uniform": FloatColumns._float_uniform,
    "exponential": FloatColumns._float_exponential,
    "gamma": FloatColumns._float_gamma,
    "beta": FloatColumns._float_beta,
    "empirical": FloatColumns._float_empirical,
}
