"""Vectorized synthetic data generation from a :class:`~misata.schema.SchemaConfig`.

:class:`DataSimulator` turns a schema into tables: it orders tables by their
dependencies, generates each in batches and enforces keys, constraints and
declared curves as it goes. The package splits the class by responsibility:

- ``_core``: the class itself, its state, table ordering and the batch
  pipeline;
- ``columns``: values for each column type;
- ``foreign_keys``: which parent each child row points at;
- ``curves``: exact outcome curves, rate curves and fact tables;
- ``temporal``: time order within rows, across tables and through the day;
- ``constraints``: declared row rules, ledgers, state machines and formulas;
- ``noise``: declared noise, correlations and missingness;
- ``tables``: passes that need whole tables (roll-ups, stock flows);
- ``text``: capsule vocabularies and template text;
- ``events``: scenario events;
- ``_host``: the state and cross-mixin methods each mixin may rely on;
- ``_helpers``: module-level functions and small records that read no
  simulator state.

Every name is importable from ``misata.simulator`` itself, and the classes
and functions defined here report ``misata.simulator`` as their module, so
imports, reprs and pickles do not depend on which file holds them.
"""

# Every import below is a re-export: the package namespace keeps every name
# ``misata.simulator`` has offered as a module, standard-library and
# dependency names included, so any of them imported from here resolves.
# ruff: noqa: F401

import math
import os
import re
import zlib
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from misata.assets import AssetStore
from misata.conditions import rows_matching
from misata.curve_inheritance import TemporalDensityMap, resolve_inherits_curve_from
from misata.domain_priors import apply_domain_priors
from misata.dynamics import NS_PER_DAY
from misata.engines import FactEngine
from misata.exceptions import ConformanceWarning, MisataError, warn
from misata.generators_legacy import TextGenerator
from misata.intervals import end_is_whole_day, gap_followers
from misata.noise import NoiseInjector
from misata.planning import GenerationPlanner
from misata.realism import EntityCoherenceEngine, RealisticTextGenerator, apply_realism_rules
from misata.reporting import ReservoirTableSampler, build_generation_report_bundle
from misata.schema import (Column, Relationship, ScenarioEvent, SchemaConfig, StockFlowFee,
                           StockFlowIdentity)
from misata.simulator._core import DataSimulator
from misata.simulator.foreign_keys import ForeignKeysMixin
from misata.simulator._helpers import (
    _BOOL_COMMON_TRUE,
    _BOOL_LOW_TRUE,
    _BOOL_RARE_TRUE,
    _COUNT_TOKENS,
    _MISSING,
    _MONETARY_TOKENS,
    _NAT,
    _PARENT_OWNED_ATTRS,
    _REFERENCE_TABLE_RE,
    _TEMPLATE_PLACEHOLDER_RE,
    _UNDATED,
    GenerationResult,
    _boolean_base_rate,
    _BufferPlan,
    _causal_start,
    _datetime_range_ns,
    _draw_right_skewed,
    _Eligibility,
    _end_map,
    _first_ns,
    _has_negative_zero,
    _in_force,
    _is_count_name,
    _is_monetary_name,
    _lognormal_mu_sigma,
    _ns_of,
    _null_column,
    _parent_match,
    _ParentSpans,
    _Pins,
    _prefix_draw,
    _reachable_first,
    _truncate_text,
    _warn_latest_misses,
    _with_rules_compiled,
    largest_remainder_split,
    round_half_up,
)
from misata.validation import StreamingDataValidator
from misata.vocabulary import SemanticVocabularyGenerator
from misata.workflows import WorkflowEngine

for _defined in (
    DataSimulator, GenerationResult, _BufferPlan, _ParentSpans, _Pins,
    _boolean_base_rate, _causal_start, _datetime_range_ns, _draw_right_skewed,
    _end_map, _first_ns, _has_negative_zero, _in_force, _is_count_name,
    _is_monetary_name, _lognormal_mu_sigma, _ns_of, _null_column, _prefix_draw,
    _reachable_first, _truncate_text, _warn_latest_misses, _with_rules_compiled,
    largest_remainder_split, round_half_up,
):
    _defined.__module__ = __name__
del _defined
