"""What the simulator's mixins may rely on ``self`` to provide.

:class:`~misata.simulator.DataSimulator` is assembled from mixins, one per
responsibility. :class:`SimulatorHost` declares, for type checking, the
simulator state every mixin shares and the methods one mixin calls on
another. It holds annotations only: nothing here exists at runtime, so
every lookup resolves on the simulator itself.
"""

import re
from collections.abc import Callable
from typing import Any, Dict, Optional, Tuple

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


class SimulatorHost:
    """Declarations shared by the simulator's mixins."""

    # Class-level settings
    TEXT_POOL_SIZE: int
    _PERSON_TABLE_RE: re.Pattern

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

    # Methods one group calls on another
    _after_column_times: Callable[..., Any]
    _call_custom_generator: Callable[..., Any]
    _capsule_conditional_for_column: Callable[..., Any]
    _capsule_price_band_for_column: Callable[..., Any]
    _capsule_vocab_for_column: Callable[..., Any]
    _declared_columns: Callable[..., Any]
    _ensure_min_children: Callable[..., Any]
    _first_child_unplaced: Callable[..., Any]
    _fk_popularity_weights: Callable[..., Any]
    _generate_column_with_profiles: Callable[..., Any]
    _generate_dependent: Callable[..., Any]
    _generate_nested: Callable[..., Any]
    _generate_self_referential_fk: Callable[..., Any]
    _generate_template_text: Callable[..., Any]
    _generate_unique_text: Callable[..., Any]
    _get_parent_ids: Callable[..., Any]
    _get_smart_gen: Callable[..., Any]
    _parent_relative_times: Callable[..., Any]
    _parent_text_context: Callable[..., Any]
    _partitioned_fk: Callable[..., Any]
    _place_first_children: Callable[..., Any]
    _planned_row_count: Callable[..., Any]
    _quantize_numeric: Callable[..., Any]
    _random_uuids: Callable[..., Any]
    _sample_unique_ints: Callable[..., Any]
    _shape_activity_times: Callable[..., Any]
    _temporal_eligible_fk: Callable[..., Any]
    _text_strategy_for: Callable[..., Any]
    _unique_fk: Callable[..., Any]
