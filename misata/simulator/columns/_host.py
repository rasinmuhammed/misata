"""The simulator state and methods the column generators rely on.

Each column mixin inherits :class:`ColumnHost`, whose annotations name what
:class:`~misata.simulator.DataSimulator` provides: the state set in its
``__init__`` and the methods defined by its other mixins. Annotations only:
nothing here exists at runtime, so every lookup resolves on the simulator.
"""

from collections.abc import Callable
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from misata.curve_inheritance import TemporalDensityMap
from misata.generators_legacy import TextGenerator
from misata.realism import RealisticTextGenerator
from misata.schema import SchemaConfig


class ColumnHost:
    """Declarations shared by the column mixins."""

    TEXT_POOL_SIZE: int
    config: SchemaConfig
    rng: np.random.Generator
    context: Dict[str, pd.DataFrame]
    locale: str
    smart_mode: bool
    use_llm: bool
    custom_generators: Dict[str, Dict[str, Any]]
    realistic_text: RealisticTextGenerator
    text_gen: TextGenerator
    _locale_faker: Optional[Any]
    _sequence_counters: Dict[str, int]
    _unique_pools: Dict[str, np.ndarray]
    _unique_counters: Dict[str, int]
    _smart_pools: Dict[str, np.ndarray]
    _text_pools: Dict[str, np.ndarray]
    _parent_temporal_density: Dict[str, TemporalDensityMap]

    _call_custom_generator: Callable[..., Any]
    _generate_column_with_profiles: Callable[..., Any]
    _generate_template_text: Callable[..., Any]
    _generate_nested: Callable[..., Any]
    _generate_unique_text: Callable[..., Any]
    _random_uuids: Callable[..., np.ndarray]
    _sample_unique_ints: Callable[..., np.ndarray]
    _quantize_numeric: Callable[..., Any]
    _capsule_price_band_for_column: Callable[..., Any]
    _capsule_conditional_for_column: Callable[..., Any]
    _capsule_vocab_for_column: Callable[..., Any]
    _text_strategy_for: Callable[..., Optional[str]]
    _get_smart_gen: Callable[..., Any]
    _parent_text_context: Callable[..., Any]
    _after_column_times: Callable[..., Any]
    _parent_relative_times: Callable[..., Any]
    _shape_activity_times: Callable[..., Any]
    _first_child_unplaced: Callable[..., Any]
    _generate_self_referential_fk: Callable[..., Any]
    _get_parent_ids: Callable[..., np.ndarray]
    _unique_fk: Callable[..., Any]
    _partitioned_fk: Callable[..., Any]
    _ensure_min_children: Callable[..., Any]
    _place_first_children: Callable[..., Any]
    _fk_popularity_weights: Callable[..., Any]
    _temporal_eligible_fk: Callable[..., Any]
