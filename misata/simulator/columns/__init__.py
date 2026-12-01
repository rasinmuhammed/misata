"""Column generation, one module per column type.

:class:`ColumnsMixin` gives :class:`~misata.simulator.DataSimulator` its
``_generate_column_raw``: a custom generator, a ``depends_on`` mapping,
stratified ``profiles`` or sentence ``templates`` when the column declares
one, and otherwise the generator for the column's type.
"""

from typing import Any, Optional

import numpy as np
import pandas as pd

from misata.domain_priors import apply_domain_priors
from misata.schema import Column
from misata.simulator.columns.categorical import CategoricalColumns
from misata.simulator.columns.floats import FloatColumns
from misata.simulator.columns.ints import IntColumns
from misata.simulator.columns.references import ReferenceColumns
from misata.simulator.columns.shared import SharedColumns
from misata.simulator.columns.structured import StructuredColumns
from misata.simulator.columns.temporal import TemporalColumns
from misata.simulator.columns.text import TextColumns

# Column type -> the method that generates it.
_GENERATORS = {
    "categorical": "_generate_categorical",
    "int": "_generate_int",
    "float": "_generate_float",
    "date": "_generate_date",
    "foreign_key": "_generate_foreign_key",
    "uuid": "_generate_uuid",
    "json": "_generate_json",
    "array": "_generate_json",
    "text": "_generate_text",
    "boolean": "_generate_boolean",
    "time": "_generate_time",
    "datetime": "_generate_datetime",
}


class ColumnsMixin(SharedColumns, CategoricalColumns, IntColumns, FloatColumns,
                   TemporalColumns, ReferenceColumns, StructuredColumns, TextColumns):
    """Per-column value generation for :class:`~misata.simulator.DataSimulator`."""

    def _generate_column_raw(
        self,
        table_name: str,
        column: Column,
        size: int,
        table_data: Optional[pd.DataFrame] = None,
    ) -> np.ndarray:
        """
        Generate a single column using vectorized operations.

        Args:
            table_name: Name of the table being generated
            column: Column definition
            size: Number of values to generate
            table_data: Partially generated table (for columns that depend on other columns)

        Returns:
            Numpy array of generated values
        """
        # ========== CUSTOM CALLABLE GENERATOR ==========
        # Check before any other dispatch so user logic always wins.
        # Two calling conventions are accepted:
        #   vectorized: fn(partial_df, context_tables)  → array of length size
        #   per-row:    fn(row, col_name, context_tables) → scalar per row
        # The per-row form is detected by inspecting the callable's signature.
        _custom_fn = self.custom_generators.get(table_name, {}).get(column.name)
        _registered = (column.distribution_params or {}).get("generator")
        if _custom_fn is None and _registered:
            from misata.plugins import get_generator
            _custom_fn = get_generator(str(_registered))
        if callable(_custom_fn):
            return self._call_custom_generator(_custom_fn, table_name, column, size, table_data)

        params = self._column_params(column)

        # ========== CORRELATED COLUMN GENERATION ==========
        # If this column depends on another column's value, use conditional distribution
        if "depends_on" in params and table_data is not None:
            dependent = self._generate_dependent(table_name, column, size, table_data, params)
            if dependent is not None:
                return dependent

        # ========== STRATIFIED PROFILES ==========
        # ``profiles`` lets one column carry different distributions per subgroup:
        #   profiles:
        #     - when: "arm == 'placebo'"
        #       distribution: normal
        #       mean: -0.35
        #       std: 0.50
        #     - when: "arm == 'high_dose'"
        #       distribution: normal
        #       mean: -1.25
        #       std: 0.55
        # Rows that don't match any profile get the column's top-level distribution.
        if "profiles" in params and table_data is not None and not table_data.empty:
            return self._generate_column_with_profiles(
                column, params["profiles"], params, table_data, size
            )

        # TEMPLATE TEXT — user-declared sentence templates with {placeholder}
        # slots filled per row from declared variable pools. Two shapes:
        #   templates: ["Our {connector} sync fails with {error_code}.", ...]
        #   templates: {"Integration": [...], "Bug": [...]}   (grouped: each
        #     row draws from the group matching another column's value, via
        #     "depends_on"; an Integration sentence never lands on a Bug row)
        # with variables: {"connector": ["Salesforce", "Snowflake", ...], ...}
        # Placeholders without a pool are left intact and warned about once —
        # reported, never guessed at.
        if params.get("templates") or params.get("template"):
            return self._generate_template_text(column, params, table_data, size)

        method = _GENERATORS.get(column.type)
        if method is None:
            raise ValueError(f"Unknown column type: {column.type}")
        return getattr(self, method)(table_name, column, size, table_data, params)

    def _column_params(self, column: Column) -> Any:
        """The column's distribution parameters with domain and locale priors filled in.

        Priors only fill gaps: user-declared parameters always win, and a
        non-US locale's salary and age priors override the en_US domain
        defaults.
        """
        _domain = getattr(self.config, "domain", None) or getattr(
            getattr(self.config, "realism", None), "domain_hint", None
        )
        if _domain and column.type in ("int", "float"):
            params = apply_domain_priors(_domain, column.name, column.distribution_params)
        else:
            params = column.distribution_params

        if column.type in ("int", "float") and self.locale != "en_US":
            from misata.domain_priors import apply_locale_priors
            params = apply_locale_priors(column.name, params, self.locale)
        return params


__all__ = ["ColumnsMixin"]
