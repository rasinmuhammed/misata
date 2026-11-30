"""Categorical and boolean columns."""

import zlib
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from misata.schema import Column
from misata.simulator._helpers import _REFERENCE_TABLE_RE, _boolean_base_rate
from misata.simulator.columns._host import ColumnHost


def _normalised(probabilities: Any, choices: int) -> Optional[np.ndarray]:
    """Declared weights scaled to sum to one, or None when they do not fit the choices."""
    if len(probabilities) != choices:
        return None
    probabilities = np.array(probabilities, dtype=float)
    prob_sum = probabilities.sum()
    return probabilities / prob_sum if prob_sum > 0 else None


class CategoricalColumns(ColumnHost):
    """Draws from declared choices, and booleans."""

    def _generate_categorical(self, table_name: str, column: Column, size: int,
                              table_data: Optional[pd.DataFrame],
                              params: Dict[str, Any]) -> Any:
        """One of the declared ``choices`` per row.

        Undeclared weights follow a mild rank-frequency law; a lookup table
        with no more rows than choices gets distinct labels.
        """
        if column.name.lower() == "country" and self.locale != "en_US":
            country = self._locale_country(size)
            if country is not None:
                return country

        choices = params.get("choices", ["A", "B", "C"])
        # Accept "weights" as an alias for "probabilities" (matches dbldatagen
        # and user intuition; "probabilities" takes precedence if both given)
        user_declared_probs = bool(params.get("probabilities") or params.get("weights"))
        probabilities = params.get("probabilities") or params.get("weights") or None

        # Ensure choices is a list
        if not isinstance(choices, list):
            choices = list(choices)

        # Lookup/reference tables: when the table has ≤ len(choices) rows and
        # no explicit distribution was declared, sample without replacement so
        # every row carries a distinct label (e.g. a 4-row order_status table
        # gets four distinct statuses, not four draws that may repeat).
        sampling = params.get("sampling", "auto")
        # A lookup table enumerates its labels — weighted draws that
        # repeat ("cancelled" twice in a 5-row statuses table) are always
        # wrong there, so distinctness overrides declared probabilities.
        # When the declared choices are too FEW for the table (semantic
        # enrichment's generic 4-status list on a 5-row statuses table),
        # the head-noun reference pools supply proper distinct labels.
        _is_ref_table = bool(_REFERENCE_TABLE_RE.search(str(table_name or "")))
        if _is_ref_table and size > len(choices):
            ref_vals = self.realistic_text._reference_table_labels(
                column.name, table_name, size
            )
            if ref_vals is not None:
                return ref_vals
        if size <= len(choices) and (not user_declared_probs or _is_ref_table):
            values = self.rng.choice(choices, size=size, replace=False)
            return values

        if probabilities is None and len(choices) > 1:
            probabilities = self._default_category_weights(
                table_name, column, params, len(choices), sampling)

        if probabilities is not None:
            probabilities = _normalised(probabilities, len(choices))

        values = self.rng.choice(choices, size=size, p=probabilities)
        return values

    def _locale_country(self, size: int) -> Optional[np.ndarray]:
        """The locale's own country on every row, or None when no locale pack provides it."""
        try:
            from misata.locales.registry import LocaleRegistry
            pack = LocaleRegistry.global_instance().get_pack(self.locale)
            return np.array([pack.country_name] * size)
        except (ImportError, LookupError):
            return None

    def _default_category_weights(self, table_name: str, column: Column,
                                  params: Dict[str, Any], choices: int,
                                  sampling: Any) -> Optional[np.ndarray]:
        """Weights for choices declared without probabilities, or None for a uniform draw.

        Real categorical data is never uniform: statuses, categories,
        countries and payment methods all follow rank-frequency power laws
        (Zipf 1949), and uniform marginals are one of the strongest
        "this data is synthetic" tells. ``sampling="auto"`` uses a mild
        Zipf–Mandelbrot law ``w_k ∝ (k + q)^(−s)`` with the rank order shuffled
        deterministically per column, so the dominant category is not always
        the first one listed. ``sampling="zipf"`` keeps the listed order;
        ``sampling="uniform"`` opts out.
        """
        if sampling == "zipf":
            exponent = float(params.get("zipf_exponent", 1.2))
            ranks = np.arange(1, choices + 1, dtype=float)
            weights = 1.0 / np.power(ranks, exponent)
            return weights / weights.sum()
        if sampling == "auto":
            s = float(params.get("zipf_exponent", 0.85))
            q = float(params.get("zipf_offset", 2.0))
            ranks = np.arange(1, choices + 1, dtype=float)
            weights = np.power(ranks + q, -s)
            perm_seed = zlib.crc32(
                f"{table_name}.{column.name}".encode()
            ) ^ (self.config.seed or 0)
            perm = np.random.default_rng(perm_seed).permutation(choices)
            return weights[perm] / weights.sum()
        return None

    def _generate_boolean(self, table_name: str, column: Column, size: int,
                          table_data: Optional[pd.DataFrame],
                          params: Dict[str, Any]) -> np.ndarray:
        """True with the declared ``probability``, or a base rate read from the column name."""
        probability = params.get("probability")
        if probability is None:
            probability = _boolean_base_rate(column.name)
        values = self.rng.random(size) < probability
        return values
