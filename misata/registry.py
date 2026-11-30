"""What each declaration owes the reader, and whether it has paid.

Misata's stated rule is that a capability earns a place only if it can be
*declared* and *verified*. Every declaration keeps it, and the floor in the
contract test only moves up, so that cannot quietly stop being true.

Feasibility lives in one module and the audit in another, each a set of
hand-written functions. Without something relating the two to the list of
declarations they are supposed to cover, a new declaration could be added,
wired, documented and released without either half.

This module is the join. Every declaration is listed once, with the two
obligations named, and :mod:`tests.test_declaration_contract` fails when the
registry and the code disagree. Coverage becomes a number that can only go up.

Two obligations, and what they mean:

``refusal``
    Contradictory declarations are named *before* any data exists, with the
    arithmetic shown. A generator picks one and carries on; a declarative
    engine refuses. Without this a schema that cannot hold produces data that
    quietly does not hold it.

``audit``
    The declared property is recomputed from the emitted rows, by code that
    does not share the generator's belief about what it wrote. Without this the
    guarantee is an assertion in a docstring.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple


#: A refusal that happens in the model, before feasibility is ever reached.
#: ``__noise__`` with null_rate 10 raises "Input should be less than or equal
#: to 1" out of from_dict_schema; a feasibility check for the same thing could
#: never execute.
AT_PARSE = "parse"


@dataclass(frozen=True)
class Declaration:
    """One declaration and the two obligations it owes.

    Attributes:
        key: Schema-level name, as it appears in YAML. The dict form is this
            wrapped in dunders.
        summary: What the declaration states, in one line.
        refusal: Name of the feasibility check that refuses it early, the
            sentinel :data:`AT_PARSE` when the model's own field validation
            rejects it before a schema exists at all, or None while that is
            still owed. AT_PARSE is not a weaker answer: it refuses earlier
            than feasibility does. It is recorded rather than papered over with
            a duplicate check, because a check for something already refused is
            code that can never run, and this file has already caught one of
            those.
        audit: ``kind`` string the coherence audit reports when the property
            does not hold on the emitted rows, or None while that is owed.
        aliases: Other spellings ``from_dict_schema`` accepts for the same
            declaration. Recorded here so the accepted vocabulary lives in one
            place: "vocabulary" and "vocabularies" both reach the same key, and
            nothing outside compat.py knew that.
        linear: Whether the declaration reduces to linear constraints over
            sufficient statistics (period sums, group sums, cell counts). These
            are the ones a single joint solve can satisfy together; the rest are
            combinatorial and are satisfied by construction. Recorded because
            the boundary is the interesting question and guessing at it is how
            declarations end up not composing.
    """

    key: str
    summary: str
    refusal: Optional[str]
    audit: Optional[str]
    linear: bool
    aliases: Tuple[str, ...] = ()

    @property
    def certified(self) -> bool:
        """Both halves present, so the docs' claim is true of this one."""
        return self.refusal is not None and self.audit is not None


#: Every schema-level declaration, once.
#:
#: ``refusal`` and ``audit`` name real symbols. A None is a debt this file
#: records rather than hides, and the contract test prints the outstanding list
#: so it stays visible in CI instead of in somebody's memory.
DECLARATIONS: Tuple[Declaration, ...] = (
    # ── exact aggregates: linear in (row count, measure sum) per cell ──
    # Not _check_curve_bounds: that one is deliberately unregistered, because
    # an unreachable period target keeps the aggregate and reports the
    # sacrifice rather than refusing. See the note in feasibility.py.
    Declaration("outcome_curves", "An aggregate over time, hit exactly.",
                "_check_curve_point_shape", "rollup_mismatch", linear=True),
    Declaration("rate_curves", "A rate over time, hit exactly.",
                "_check_declared_fractions", "rate_curve_mismatch", linear=True),
    Declaration("group_shares", "Exact shares of a measure across a category.",
                "_check_group_shares", "group_share_mismatch", linear=True),
    Declaration("joint_distributions", "Several margins holding at once.",
                "_check_joint_margins", "joint_margin_mismatch", linear=True),
    Declaration("waterfalls", "Movements reconciling to declared balances.",
                "_check_identity_shares", "waterfall_mismatch", linear=True),
    Declaration("stock_flows", "closing = opening + received - shipped, per unit, "
                "simulated or posted from source tables.",
                "_check_identity_shares", "stock_flow_arithmetic", linear=True),
    Declaration("constraints", "Row-level bounds, inequalities and uniqueness.",
                "_check_numeric_ranges", "when_then_violation", linear=True),
    Declaration("missingness", "Why values are missing, conditionally.",
                "_check_declared_fractions", "missingness_mismatch", linear=True),
    Declaration("duplicates", "Exactly this many duplicate rows.",
                "_check_injected_counts", "duplicate_count", linear=True),
    Declaration("typos", "Exactly this many corrupted values.",
                "_check_injected_counts", "typo_count", linear=True),
    Declaration("outliers", "Declared outliers, at a stated count.",
                "_check_injected_counts", "outlier_count", linear=True),
    Declaration("retention", "A cohort curve the cohort table shows.",
                "_check_retention_budget", "retention_mismatch", linear=True),

    # ── structure and state: combinatorial, satisfied by construction ──
    Declaration("dag_edges", "An edge table with no cycles.",
                "_check_dag_capacity", "dag_cycle", linear=False),
    Declaration("closures", "A closure table equal to its edges' closure.",
                "_check_closure_source", "closure_mismatch", linear=False),
    Declaration("graph_motifs", "Declared subgraph patterns, at an exact mix.",
                "_check_graph_motifs", "motif_background_cycle", linear=False),
    Declaration("lifecycles", "A state machine, with legal transitions.",
                "_check_lifecycles", "lifecycle_illegal_state", linear=False),
    Declaration("event_logs", "A log agreeing with the status column.",
                "_check_event_log_capacity", "event_log", linear=False),
    Declaration("processes", "An event log from declared transitions and dwell times.",
                "_check_process_wiring", "process_violation", linear=False),
    Declaration("bitemporal", "Two independent time axes.",
                "_check_history_depth", "bitemporal", linear=False),
    Declaration("events", "Occurrences over a time axis.",
                "_check_temporal_eligibility", "temporal_causality", linear=False),
    Declaration("time_grids", "Timestamps on a declared grid, in declared hours.",
                "_check_grid_capacity", "time_grid", linear=False),
    Declaration("no_overlap", "An entity's intervals never overlap.",
                "_check_intervals", "no_overlap", linear=False),
    Declaration("capacity", "A resource never holds more intervals at once than it can.",
                "_check_intervals", "capacity_exceeded", linear=False),
    Declaration("late_arrivals", "Events landing after the fact.",
                "_check_declared_fractions", "late_arrival_mismatch", linear=False),
    Declaration("degradations", "Units wearing out, and when.",
                "_check_wear_envelope", "wear_reversed", linear=False),
    Declaration("window_labels", "A label set exactly from when an entity's next event falls.",
                "_check_window_labels", "window_label_mismatch", linear=False),
    Declaration("rules", "Named domain rules, held by construction and certified by name.",
                "_check_rule_bindings", "domain_rule_violation", linear=False),

    # ── realism: shapes values, declares no arithmetic anyone can check ──
    Declaration("vocabularies", "Value pools for a column.",
                "_check_lexicon_capacity", "vocabulary_leak", linear=False,
                aliases=("vocabulary",)),
    Declaration("noise", "Measurement noise on a numeric column.",
                AT_PARSE, "noise_rate_mismatch", linear=False),
)

BY_KEY: Dict[str, Declaration] = {d.key: d for d in DECLARATIONS}

#: Every spelling the engine accepts, including aliases.
ACCEPTED_KEYS = frozenset(
    [d.key for d in DECLARATIONS] + [a for d in DECLARATIONS for a in d.aliases]
)


def uncertified() -> Tuple[Declaration, ...]:
    """Declarations still owing a refusal, an audit, or both."""
    return tuple(d for d in DECLARATIONS if not d.certified)


def coverage() -> Tuple[int, int]:
    """(certified, total). The number the contract test holds a floor under."""
    return sum(1 for d in DECLARATIONS if d.certified), len(DECLARATIONS)


def linear_core() -> Tuple[Declaration, ...]:
    """The declarations one joint solve could satisfy together.

    Each of these is a linear constraint over the same vector: per (table,
    period, group) cell, a row count and a measure sum. An outcome curve fixes
    the sum over a period, a group share fixes the sum over a group, a rate
    curve fixes a ratio of counts, a stock flow chains counts across periods.
    Solving them separately, in passes, is why they can silently undo one
    another; solving them together is one linear program.
    """
    return tuple(d for d in DECLARATIONS if d.linear)
