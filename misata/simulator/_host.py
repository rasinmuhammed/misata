"""What the simulator's mixins may rely on ``self`` to provide.

:class:`~misata.simulator.DataSimulator` is assembled from mixins, one per
responsibility. :class:`SimulatorHost` declares, for type checking, the
simulator state every mixin shares and the methods one mixin calls on
another. It holds annotations only: nothing here exists at runtime, so
every lookup resolves on the simulator itself.
"""

from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

import numpy as np
import pandas as pd

from misata.curve_inheritance import TemporalDensityMap
from misata.engines import FactEngine
from misata.generators_legacy import TextGenerator
from misata.noise import NoiseInjector
from misata.planning import GenerationPlan
from misata.realism import EntityCoherenceEngine, RealisticTextGenerator
from misata.schema import SchemaConfig
from misata.simulator._helpers import _ParentSpans, _Pins
from misata.workflows import WorkflowEngine

if TYPE_CHECKING:
    from typing import List

    from misata.exceptions import MisataError
    from misata.schema import Column, Relationship, ScenarioEvent
    from misata.simulator._helpers import _Eligibility


class SimulatorHost:
    """Declarations shared by the simulator's mixins."""

    # Class-level settings
    TEXT_POOL_SIZE: int
    CHUNK_ROWS: int

    # Instance state, set by DataSimulator.__init__
    config: SchemaConfig
    strict: bool
    context: Dict[str, pd.DataFrame]
    _pk_store: Dict[str, np.ndarray]
    _row_count_overrides: dict[str, int]
    _first_child_parents: dict[tuple[str, str, str, str], set]
    _span_cache: dict[tuple[str, str, str, str], _ParentSpans]
    _owed_cache: dict[tuple[str, str, str, str], tuple]
    _batch_pins: dict[str, _Pins]
    _key_store: Dict[Tuple[str, str], np.ndarray]
    _coverage_store: dict[tuple[str, str, str, str], np.ndarray]
    _unique_text_seen: Dict[tuple, set]
    _unique_fk_used: Dict[Tuple[str, str], np.ndarray]
    _exact_rate_state: Dict[tuple, Dict[int, int]]
    _exact_rate_totals: Dict[tuple, Tuple[int, int]]
    text_gen: TextGenerator
    batch_size: int
    smart_mode: bool
    use_llm: bool
    custom_generators: Dict[str, Dict[str, Any]]
    _smart_gen: Any
    _unique_pools: Dict[str, np.ndarray]
    _unique_counters: Dict[str, int]
    _sequence_counters: Dict[str, int]
    _smart_pools: Dict[str, np.ndarray]
    _text_pools: Dict[str, np.ndarray]
    _parent_temporal_density: Dict[str, TemporalDensityMap]
    _relative_curve_totals: Dict[str, Dict[str, float]]
    rng: np.random.Generator
    fact_engine: FactEngine
    noise_injector: NoiseInjector
    generation_plan: GenerationPlan
    domain_capsule: Any
    locale: str
    realistic_text: RealisticTextGenerator
    coherence_engine: EntityCoherenceEngine
    _locale_faker: Optional[Any]
    workflow_engine: WorkflowEngine
    _skip_tables: set

    # Methods one group calls on another, with the signatures their owners define
    if TYPE_CHECKING:

        def _after_column_times(
            self,
            params: dict[str, Any],
            table_data: Optional[pd.DataFrame],
            size: int,
            table_name: str,
            column: Column,
            *,
            date_only: bool,
        ) -> Optional[np.ndarray]: ...
        def _anchor(self, *parts): ...
        def _apply_correlations(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame: ...
        def _apply_formula_columns(self, df: pd.DataFrame, table_name: str,
                                   only: Optional[set[str]] = None,
                                   tables: Optional[Dict[str, pd.DataFrame]] = None,
                                   row_offset: int = 0) -> pd.DataFrame: ...
        def _apply_null_rates(
            self, df: pd.DataFrame, table_name: str, extra_protected: set[str] | None = None
        ) -> pd.DataFrame: ...
        def _batch_plan(self, key: tuple, table_name: str, rate: float) -> Dict[int, int]: ...
        def _call_custom_generator(
            self, fn, table_name: str, column: Column, size: int, table_data: Optional[pd.DataFrame]
        ) -> np.ndarray: ...
        def _capsule_conditional_for_column(self, column_name: str, table_data, size: int): ...
        def _capsule_price_band_for_column(
            self, column_name: str, table_data, size: int, params: Dict[str, Any]
        ): ...
        def _capsule_vocab_for_column(self, column_name: str): ...
        def _declared_columns(self, table_name: str) -> dict[str, Any]: ...
        def _declared_value_columns(self, table_name: str) -> set[str]: ...
        @staticmethod
        def _dependency_order(columns, follows: dict[str, str] | None = None): ...
        def _eligibility_follows(self, table_name: str) -> dict[str, str]: ...
        def _enforce_unique_text(
            self, table_name: str, column: Column, values: np.ndarray
        ) -> np.ndarray: ...
        def _settle_children(
            self,
            values: np.ndarray,
            parent_ids: np.ndarray,
            relationship: Any,
            popularity: Optional[np.ndarray] = None,
            eligibility: Optional["_Eligibility"] = None,
            partition: Optional[Tuple[Dict[Any, Any], np.ndarray]] = None,
        ) -> np.ndarray: ...
        def _ensure_min_children(
            self,
            values: np.ndarray,
            parent_ids: np.ndarray,
            relationship: Any,
            eligibility: Optional["_Eligibility"] = None,
            partition: Optional[Tuple[Dict[Any, Any], np.ndarray]] = None,
        ) -> np.ndarray: ...
        @staticmethod
        def _first_child_unplaced(relationship: Any, table_name: str) -> MisataError: ...
        def _fix_amount_from_parent_price(
            self, df: pd.DataFrame, table_name: str, protected: set
        ) -> pd.DataFrame: ...
        def _fix_correlated_columns(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame: ...
        def _fix_cross_table_temporal(self, df: pd.DataFrame, table_name: str) -> pd.DataFrame: ...
        def _fix_denormalized_parent_columns(
            self, df: pd.DataFrame, table_name: str
        ) -> pd.DataFrame: ...
        def _fix_self_referential_temporal(
            self, df: pd.DataFrame, table_name: str
        ) -> pd.DataFrame: ...
        def _fk_popularity_weights(
            self,
            relationship: Relationship,
            parent_ids: np.ndarray,
            sampling: str,
            params: Dict[str, Any],
        ) -> np.ndarray: ...
        def _generate_column_raw(
            self,
            table_name: str,
            column: Column,
            size: int,
            table_data: Optional[pd.DataFrame] = None,
        ) -> np.ndarray: ...
        def _generate_column_with_profiles(
            self,
            column: Column,
            profiles: list,
            base_params: dict,
            table_data: pd.DataFrame,
            size: int,
        ) -> np.ndarray: ...
        def _generate_dependent(
            self,
            table_name: str,
            column: Column,
            size: int,
            table_data: pd.DataFrame,
            params: Dict[str, Any],
        ) -> Optional[Any]: ...
        def _generate_nested(
            self, table_name: str, column: Column, size: int, table_data: Optional[pd.DataFrame]
        ) -> list: ...
        def _generate_self_referential_fk(
            self, relationship: Relationship, table_data: Optional[pd.DataFrame], size: int
        ) -> np.ndarray: ...
        def _generate_template_text(self, column, params, table_data, size: int) -> np.ndarray: ...
        def _generate_unique_text(self, text_type: str, size: int) -> np.ndarray: ...
        def _get_column_params(self, table_name: str, column_name: str) -> Dict[str, Any]: ...
        def _get_exact_outcome_curves(self, table_name: str) -> List[Any]: ...
        def _get_parent_ids(self, relationship: Relationship) -> np.ndarray: ...
        def _get_protected_generation_columns(self, table_name: str, table: Any) -> set[str]: ...
        def _get_realism_config(self) -> Any: ...
        def _get_smart_gen(self): ...
        def _lifecycle_timestamps(self, table_name: str) -> set: ...
        def _parent_relative_times(
            self,
            params: dict[str, Any],
            table_data: pd.DataFrame | None,
            size: int,
            table_name: str,
            column: Column,
            *,
            date_only: bool,
        ) -> np.ndarray | None: ...
        def _parent_text_context(self, table_name: str, table_data, size: int): ...
        def _partitioned_fk(
            self,
            relationship: Any,
            table_data: Optional[pd.DataFrame],
            parent_ids: np.ndarray,
            size: int,
        ) -> Optional[
            Tuple[np.ndarray, Optional[_Eligibility], Tuple[Dict[Any, Any], np.ndarray]]
        ]: ...
        def _place_first_children(
            self,
            table_name: str,
            relationship: Any,
            values: np.ndarray,
            eligibility: Optional["_Eligibility"],
        ) -> np.ndarray: ...
        def _planned_row_count(self, table_name: str, fallback: int) -> int: ...
        def _prose_last(self, table_name: str, columns): ...
        def _quantize_numeric(
            self, values: np.ndarray, table_name: str, column: Column, params: Dict[str, Any]
        ) -> np.ndarray: ...
        def _random_uuids(self, column: Column, size: int) -> np.ndarray: ...
        def _refresh_context(self, table_name: str, df: pd.DataFrame) -> None: ...
        def _sample_unique_ints(self, low: int, high: int, count: int) -> np.ndarray: ...
        def _shape_activity_times(
            self,
            values: pd.DatetimeIndex,
            table_name: str,
            column: Column,
            start: pd.Timestamp,
            end: pd.Timestamp,
            *,
            date_only: bool,
        ) -> pd.DatetimeIndex: ...
        def _temporal_eligible_fk(
            self,
            relationship: Any,
            table_data: Optional[pd.DataFrame],
            parent_ids: np.ndarray,
            size: int,
            popularity: Optional[np.ndarray] = None,
        ) -> Optional[Tuple[np.ndarray, "_Eligibility"]]: ...
        def _text_strategy_for(self, table_name: str, column_name: str) -> Optional[str]: ...
        def _unique_fk(
            self,
            table_name: str,
            column_name: str,
            relationship: Any,
            parent_ids: np.ndarray,
            size: int,
        ) -> np.ndarray: ...
        def _whole_table_rules(self, table_name: str, df: pd.DataFrame) -> pd.DataFrame: ...
        def _workflow_for_table(self, table: Any) -> Optional[str]: ...
        def apply_constraints(self, df: pd.DataFrame, table: Any) -> pd.DataFrame: ...
        def apply_event(self, df: pd.DataFrame, event: ScenarioEvent) -> pd.DataFrame: ...
        def generate_batches(self, table_name: str) -> Any: ...
        def generate_column(
            self,
            table_name: str,
            column: Column,
            size: int,
            table_data: Optional[pd.DataFrame] = None,
        ) -> np.ndarray: ...
