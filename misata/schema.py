"""
Pydantic models for Misata configuration.

These models define the blueprint for synthetic data generation,
including tables, columns, relationships, and scenario events.
"""

import math
import re
from collections import deque
from datetime import datetime
from typing import Any, Dict, Iterable, List, Literal, Optional, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from misata.exceptions import warn

def _check_nested_types(name: str, col_type: str, params: Dict[str, Any]) -> None:
    """Resolve every field and item type under a json or array column.

    Raises ValueError naming the field, so a misspelt nested type is refused
    with the schema instead of partway through generation.
    """
    from misata.compat import resolve_column_type

    if col_type == "json":
        specs = list((params.get("fields") or {}).items())
    else:
        specs = [("items", params["items"])] if "items" in params else []
    for field, spec in specs:
        raw = spec if isinstance(spec, str) else (spec or {}).get("type", "text")
        resolved = resolve_column_type(str(raw), where=f"{name}.{field}")
        if resolved in ("json", "array") and isinstance(spec, dict):
            _check_nested_types(f"{name}.{field}", resolved, spec)


#: Column names that hold a date of birth.
_BIRTH_DATE = re.compile(r"(^|_)(dob|birth_?date|birthday|date_of_birth|born_on)($|_)", re.I)


def _check_latest(params: dict[str, Any], column_name: str | None) -> None:
    """``latest`` bounds a time derived by a gap, so it needs ``relative_to`` or ``after_column`` and an instant."""
    where = f"column {column_name!r}" if column_name else "a column"
    if "relative_to" not in params and "after_column" not in params:
        raise ValueError(f"{where}: 'latest' bounds a time declared relative_to its parent's "
                         f"time or after_column, and the column declares no relative_to "
                         f"or after_column")
    try:
        datetime.fromisoformat(str(params["latest"]))
    except ValueError as exc:
        raise ValueError(f"{where}: latest {params['latest']!r} is not a date or "
                         f"timestamp") from exc


#: Column parameters under which a column's values come from other values (a
#: formula, a roll-up, another column, a parent, a curve, the database) or
#: from bounds the engine chose, not from the column's own declared draw. A
#: column carrying any of them holds its declared range or choices only as far
#: as that derivation does.
DERIVED_VALUE_KEYS = frozenset({
    "formula", "rollup", "depends_on", "mapping", "after_column", "relative_to",
    "inherits_curve_from", "time_series", "computed", "_semantic_default_bounds",
})


class Column(BaseModel):
    """
    Defines a single column in a table.

    Attributes:
        name: Column name
        type: Data type (int, float, date, categorical, foreign_key, text)
        distribution_params: Parameters for data generation (mean, std, choices, etc.)
        nullable: Whether the column can contain NULL values
        unique: Whether values must be unique
    """

    name: str
    type: Literal["int", "float", "date", "time", "datetime", "categorical", "foreign_key", "text",
                  "boolean", "json", "array"]
    distribution_params: Dict[str, Any] = Field(default_factory=dict, validate_default=True)
    nullable: bool = False
    unique: bool = False
    # Declared semantic type, resolved against misata.lexicon. Inference stays
    # as the convenience default, but a column whose meaning is INFERRED at
    # generation time is how thirteen distinct column names (full_name,
    # ceo_name, vessel_name, chemical_name among them) all ended up drawing
    # from one three-word pool of plan tiers. A declared type cannot collide,
    # and it is what the certificate checks against.
    semantic: Optional[str] = None
    description: Optional[str] = None  # Human-readable context; used by LLM enrichment

    @staticmethod
    def _normalize_distribution_params(
        col_type: Optional[str],
        params: Optional[Dict[str, Any]],
        column_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Normalize common missing params so schema parsing stays forgiving."""
        normalized = dict(params or {})

        if col_type == "categorical":
            choices = normalized.get("choices")
            if not choices:
                warn(
                    "Categorical column missing 'choices'; using ['Unknown'] as a safe fallback.",
                )
                normalized["choices"] = ["Unknown"]
                normalized.setdefault("probabilities", [1.0])

        if "latest" in normalized:
            _check_latest(normalized, column_name)

        if col_type == "date" and "relative_to" not in normalized:
            # Fixed defaults guarantee reproducible generation regardless of run
            # date. A birth date spans living adults rather than recent years.
            if column_name and _BIRTH_DATE.search(column_name):
                normalized.setdefault("start", "1940-01-01")
                normalized.setdefault("end", "2007-12-31")
            normalized.setdefault("start", "2020-01-01")
            normalized.setdefault("end", "2024-12-31")

        if col_type in ["int", "float"] and "distribution" not in normalized:
            normalized["distribution"] = "normal"
            normalized["_distribution_is_default"] = True  # sentinel: not user-set

        if col_type in ["int", "float"]:
            # Unknown distribution names and misspelled parameters are errors,
            # never a silent fallback (see misata.param_check).
            from misata.param_check import check_distribution_params
            normalized = check_distribution_params(col_type, normalized, column_name)

        return normalized

    @field_validator("distribution_params", mode="before")
    @classmethod
    def validate_params(cls, v: Any, info: Any) -> Dict[str, Any]:
        """Validate distribution parameters based on column type."""
        col_type = info.data.get("type")
        return cls._normalize_distribution_params(col_type, v or {}, info.data.get("name"))

    @property
    def computed(self) -> Optional[str]:
        """``"identity"`` or ``"generated"`` when the database computes the value.

        A computed column is never inserted: the database assigns an identity
        key and evaluates a generated expression itself.
        """
        value = (self.distribution_params or {}).get("computed")
        return str(value) if value else None

    @model_validator(mode="after")
    def _nested_types_resolve(self) -> "Column":
        """A json or array column's field and item types are checked when declared."""
        if self.type in ("json", "array"):
            _check_nested_types(self.name, self.type, self.distribution_params)
        return self

    def validate_generation_ready(self) -> None:
        """Raise if the column still lacks required information for generation."""
        if self.type == "categorical" and not self.distribution_params.get("choices"):
            raise ValueError(
                f"Column '{self.name}' is categorical but has no choices configured"
            )


class Table(BaseModel):
    """
    Defines a table to be generated.

    Tables can be either:
    - Reference tables: Small lookup tables with LLM-generated actual data (exercises, plans)
    - Transactional tables: Mass-generated tables using foreign keys to reference tables

    Attributes:
        name: Table name
        row_count: Number of rows to generate (ignored if inline_data is provided)
        description: Optional description of the table's purpose
        is_reference: If True, this is a lookup/reference table
        inline_data: Actual data rows for reference tables (list of dicts)
    """

    name: str
    # ge=0: 0 is a valid (empty) table; only negative counts are rejected.
    row_count: int = Field(default=100, ge=0)
    description: Optional[str] = None
    is_reference: bool = False
    inline_data: Optional[List[Dict[str, Any]]] = None
    columns: List[str] = Field(default_factory=list)
    constraints: List["Constraint"] = Field(default_factory=list)
    workflow_preset: Optional[str] = None
    workflow_config: Optional[Dict[str, Any]] = None
    # Set when this table lives in another schema and is owned by something
    # else: Supabase's `auth.users` is the motivating case. Such a table is
    # read so its children can reference real rows, and never written to.
    external_schema: Optional[str] = None
    correlations: List[Dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "Pairwise Pearson correlations to enforce between numeric columns after generation. "
            "Each entry: {col_a: str, col_b: str, r: float}  where r ∈ [-1, 1]."
        ),
    )
    state_machine: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Markov state machine that assigns a terminal status to every row. "
            "Keys: state_column, initial_state, transitions (dict of state → {next_state: prob})."
        ),
    )
    scd2: Optional["SCD2Config"] = Field(
        default=None,
        description=(
            "Slowly-changing-dimension (type 2) declaration: per entity, "
            "valid_from/valid_to tile without gaps or overlaps and exactly "
            "one version is current."
        ),
    )
    cluster_effect: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Hierarchical random intercepts (ICC) applied to child table columns. "
            "Keys: affects_table (str), affects_columns (dict of col_name → {icc: float, sd_between: float})."
        ),
    )


class Relationship(BaseModel):
    """
    Defines a parent-child relationship between tables.

    Ensures referential integrity by constraining child foreign keys
    to existing parent primary keys.

    Attributes:
        parent_table: Name of the parent table
        child_table: Name of the child table
        parent_key: Column name in parent table (usually primary key)
        child_key: Column name in child table (foreign key)
        temporal_constraint: If True, child events must occur after parent events
    """

    parent_table: str
    child_table: str
    parent_key: str
    child_key: str
    temporal_constraint: bool = False
    filters: Optional[Dict[str, Any]] = None  # e.g., {"status": "active"} — a
    # list value means membership: {"status": ["shipped", "completed"]}
    # Temporal eligibility: a child may only reference a parent that already
    # existed. An order line cannot contain a product created after the order
    # was placed, which is the Gauntlet's longest-standing known-red.
    # `parent_time` is the parent's creation timestamp. The child's effective
    # time is `child_time`, read from the child itself, or from
    # `child_time_table` when the moment that matters belongs to another parent
    # (an order line inherits its order's date, not one of its own).
    parent_time: Optional[str] = None
    child_time: Optional[str] = None
    child_time_table: Optional[str] = None
    # Containment: with `parent_end` as well, the child's moment lies inside
    # the parent's span, parent_time <= child_time <= parent_end. An order is
    # placed during its restaurant visit; a charge falls inside its billing
    # period. Requires `parent_time`, and `child_time` on the child itself.
    parent_end: Optional[str] = None
    # Partition isolation: the key must resolve to a parent that agrees with the
    # child on every one of these columns. Multi-tenancy is the usual reason
    # (`partition_by=["tenant_id"]`), and it is the same idea as the `partition
    # by` a window function needs: a value that crosses the boundary is not
    # merely unrealistic, it is a leak. Named after the SQL clause on purpose,
    # because it prevents the same mistake a missing `partition by` causes.
    # The columns must exist on BOTH tables, and the child's copy must be
    # generated before this key, which column order already guarantees.
    partition_by: List[str] = Field(default_factory=list)
    min_children: int = 0  # every (eligible) parent gets at least this many
    # child rows. An order with zero line items does not exist in real data;
    # min_children=1 on orders→order_items guarantees coverage. Only honoured
    # when the child row_count can actually cover the parents; the shortfall
    # warns rather than silently inventing extra rows.
    max_children: Optional[int] = Field(default=None, ge=1)
    # No parent holds more than this many child rows. With `min_children` it
    # bounds every parent's children to a range: "each customer has 3-5
    # orders" is min_children=3, max_children=5. Surplus rows of a parent over
    # the bound move to parents with room, weighted by popularity, so the
    # child table keeps its row count and its skew below the cap.
    min_children_when: dict[str, Any] | None = None
    # Narrows `min_children` to the parents whose columns match these values,
    # in the same form as `filters` (a list means membership): with
    # {"encounter_type": "inpatient"} every inpatient encounter has a claim and
    # the others may have none. `filters` answers a different question, which
    # parents a child may point at at all; the two compose, so a parent must
    # match both to be owed children. The columns are read as the parent is
    # generated, so a column a later pass rewrites is refused.
    first_child: dict[str, Any] | None = None
    # The values each parent's first child holds: {"kind": "opening_deposit"}
    # makes an account's first posting its opening deposit. That child is
    # placed at the parent's own time (`parent_time`, a date child taking its
    # day), so with temporal eligibility no other child precedes it, and the
    # columns drawn after the key read its values, so an amount drawn by kind
    # is an opening deposit's amount. Give the values no weight in the
    # columns' own draw so the first child alone holds them.

    @model_validator(mode="after")
    def _check_children_range(self) -> "Relationship":
        if self.max_children is not None and self.max_children < self.min_children:
            raise ValueError(f"max_children={self.max_children} on {self.parent_table} -> "
                             f"{self.child_table} is below min_children={self.min_children}")
        return self

    @model_validator(mode="after")
    def _check_first_child(self) -> "Relationship":
        if self.first_child is None:
            return self
        if not self.first_child:
            raise ValueError(f"first_child on {self.parent_table} -> {self.child_table} "
                             f"names no column")
        if not (self.parent_time and self.child_time) or self.child_time_table:
            raise ValueError(f"first_child places {self.child_table}'s first child at "
                             f"{self.parent_table}'s time: declare parent_time, and "
                             f"child_time on {self.child_table} itself")
        if self.child_key in self.first_child or self.child_time in self.first_child:
            raise ValueError(f"first_child sets columns other than the key and the time "
                             f"it places, {self.child_key} and {self.child_time}")
        return self


class Constraint(BaseModel):
    """
    Defines a business rule constraint to enforce during generation.

    Constraints are applied after generating a batch to ensure data
    adheres to real-world business rules.

    Attributes:
        name: Descriptive name of the constraint
        type: Type of constraint (max_per_group, min_per_group, unique_combination, sum_limit)
        group_by: List of columns to group by (e.g., ["employee_id", "date"])
        column: The column to constrain
        value: The constraint value (e.g., 8 for max 8 hours)
        action: What to do when constraint is violated (cap, redistribute, error)

    Examples:
        # Max 8 hours per employee per day
        Constraint(
            name="max_daily_hours",
            type="max_per_group",
            group_by=["employee_id", "date"],
            column="hours",
            value=8,
            action="cap"
        )

        # Each employee-project-date combination must be unique
        Constraint(
            name="unique_timesheet_entry",
            type="unique_combination",
            group_by=["employee_id", "project_id", "date"],
            action="drop"
        )
    """

    name: str
    type: Literal[
        "max_per_group",
        "min_per_group",
        "sum_limit",
        "unique_combination",
        "inequality",     # col_a OP col_b  (e.g. price > cost)
        "col_range",      # low_col <= col <= high_col
        "balanced_ledger",  # per group: sum(debit) == sum(credit), exactly
        "when_then",      # if when_column OP when_value then a rule on then_column
        "lte_parent",     # child column <= a column on its FK parent, row by row
        "sum_lte_parent",  # per parent: sum of child column <= parent column
    ]
    group_by: List[str] = Field(default_factory=list)
    column: Optional[str] = None
    value: Optional[float] = None
    action: Literal["cap", "redistribute", "drop", "error"] = "cap"
    # inequality fields
    column_a: Optional[str] = None
    operator: Optional[Literal[">", ">=", "<", "<="]] = None
    column_b: Optional[str] = None
    # col_range fields
    low_column: Optional[str] = None
    high_column: Optional[str] = None
    # balanced_ledger fields: double-entry accounting invariant. Each group
    # (a journal entry) is forced to sum(debit_column) == sum(credit_column)
    # exactly. Lines are first made one-sided (a ledger line is a debit OR a
    # credit, never both), then each side is scaled to a shared per-entry
    # total and the rounding residual is absorbed by the largest line so the
    # equality holds to the cent.
    debit_column: Optional[str] = None
    credit_column: Optional[str] = None
    decimals: int = 2
    # when_then fields: a status gates its dependent columns. The single most
    # common realism failure in relational data — an "active" subscription with
    # a cancellation date, an "open" ticket with a resolved_at — is a violated
    # implication nobody declared. Declaring it:
    #   Constraint(type="when_then", when_column="status", when_op="in",
    #              when_value=["active", "past_due"],
    #              then_column="cancelled_at", then="null")
    # `then` semantics: "null" forces then_column to NULL where the condition
    # holds; "not_null" fills missing values there (from then_value when given,
    # else by sampling the column's own non-null values so the fill matches the
    # column's real distribution); "set" writes then_value outright.
    when_column: Optional[str] = None
    when_op: Literal["==", "!=", "in", "not_in", ">", ">=", "<", "<="] = "=="
    when_value: Optional[Any] = None
    then_column: Optional[str] = None
    then: Optional[Literal["null", "not_null", "set"]] = None
    then_value: Optional[Any] = None
    # lte_parent / sum_lte_parent fields: declared on the CHILD table. The fk
    # is resolved from the declared relationship between the two tables.
    #   returns.refund_amount <= its order's total_amount:
    #     Constraint(type="lte_parent", column="refund_amount",
    #                parent_table="orders", parent_column="total_amount")
    #   payments for one order never exceed the order's total:
    #     Constraint(type="sum_lte_parent", column="amount",
    #                parent_table="orders", parent_column="total_amount")
    # Enforced with action="cap": lte_parent clamps each row; sum_lte_parent
    # rescales a parent's child rows proportionally when their sum overshoots.
    parent_table: Optional[str] = None
    parent_column: Optional[str] = None


class ScenarioEvent(BaseModel):
    """
    Defines a time-based or conditional modifier to apply to data.

    This is the "story" layer - events that force data to follow
    specific patterns (growth, crashes, seasonality, etc.).

    Attributes:
        name: Descriptive name of the event
        table: Table to apply the event to
        column: Column to modify
        condition: Python expression evaluated on the DataFrame (e.g., "date > '2023-11-01'")
        modifier_type: Type of modification (multiply, add, set, function)
        modifier_value: Value or function to apply
        description: Optional description of what this event represents

    Examples:
        # Revenue crash
        ScenarioEvent(
            name="Q3_Revenue_Crash",
            table="sales",
            column="revenue",
            condition="date >= '2023-07-01' and date < '2023-10-01'",
            modifier_type="multiply",
            modifier_value=0.5
        )

        # Set all churned users
        ScenarioEvent(
            name="Churn_Flag",
            table="users",
            column="churned",
            condition="signup_date < '2023-06-01'",
            modifier_type="set",
            modifier_value=True
        )
    """

    name: str
    table: str
    column: str
    condition: str
    modifier_type: Literal["multiply", "add", "set", "function"]
    modifier_value: Union[int, float, str, bool]
    description: Optional[str] = None
    # Cascade: propagate the affected parent-row IDs into child tables.
    # Each entry maps child_table -> {column: value} to apply on matched children.
    # Example: propagate_to={"subscriptions": {"status": "cancelled"}}
    propagate_to: Optional[Dict[str, Dict[str, Any]]] = None


class OutcomeCurve(BaseModel):
    """
    Defines a temporal/seasonal pattern for a numeric column.
    
    This is extracted from natural language descriptions like:
    "Revenue with a dip in September and peak in December"
    
    Attributes:
        table: Table containing the column to constrain
        column: Numeric column to apply the curve to
        time_column: Date/time column for grouping
        pattern_type: Type of pattern (seasonal, growth, decline, etc.)
        description: Human-readable description of the pattern
        time_unit: Bucket size for the constraint
        value_mode: Whether points are relative multipliers or exact targets
        avg_transaction_value: Optional average amount used to derive row counts
        curve_points: Relative or exact per-period values
    """
    table: str
    column: str
    time_column: str = "date"
    time_unit: Literal["day", "week", "month"] = "month"
    pattern_type: str = "seasonal"
    intra_period_pattern: Literal["uniform", "weekday_heavy", "weekend_heavy", "start_heavy", "end_heavy"] = "uniform"
    # "count": each point is how many rows the period has, exactly (orders a month), and no column's values are set
    value_mode: Literal["auto", "relative", "absolute", "count"] = "auto"
    description: Optional[str] = None
    avg_transaction_value: Optional[float] = None
    min_transactions_per_period: int = 1
    max_transactions_per_period: int = 10000
    concentration: float = 2.0
    start_date: Optional[str] = None
    curve_points: List[Dict[str, Any]] = Field(default_factory=list)


class RateCurve(BaseModel):
    """Declares an exact rate target for a boolean or categorical column per period.

    Where ``OutcomeCurve`` fixes how much a measure sums to per period, this
    fixes what fraction of rows is positive per period.

    Example — exactly 3% fraud in Q1 rising to 5% by Q4::

        RateCurve(
            table="transactions",
            column="is_fraud",
            time_column="transaction_date",
            time_unit="month",
            rate_points=[
                {"period": "2024-01", "rate": 0.03},
                {"period": "2024-06", "rate": 0.04},
                {"period": "2024-12", "rate": 0.05},
            ],
        )

    Attributes:
        table:        Table containing the column to constrain.
        column:       Boolean or categorical column to set the rate on.
        time_column:  Date/time column used to bucket rows into periods.
        time_unit:    Granularity of each period bucket.
        true_value:   The value counted as the "positive" class (default ``True``).
        interpolate:  When True, rates between declared anchor points are
                      linearly interpolated. When False, only declared periods
                      are constrained and the rest are left at their generated
                      distribution.
        description:  Human-readable description of what this rate curve models.
        rate_points:  List of ``{"period": "YYYY-MM", "rate": 0.03}`` dicts.
                      ``period`` accepts ``"YYYY-MM"`` (month), ``"YYYY-Qn"``
                      (quarter), or an integer month index.
    """

    table: str
    column: str
    time_column: str = "date"
    time_unit: Literal["day", "week", "month", "quarter"] = "month"
    true_value: Any = True
    interpolate: bool = True
    description: Optional[str] = None
    rate_points: List[Dict[str, Any]] = Field(default_factory=list)


class CohortRetention(BaseModel):
    """Declare a retention curve, and have the cohort table actually show it.

    "Of the customers who signed up in month M, 55% place an order in M+1 and
    40% in M+2" is the most-quoted invariant in SaaS and ecommerce analytics.
    Event counts and totals alone do not fix *which* entities produced the
    events over time, so without this the cohort query every analyst runs first
    would return a shape nobody chose.

    Declaring it makes the cohort table exact. For every cohort period and
    every declared offset k, exactly ``round(fraction × cohort_size)`` distinct
    entities have at least one event in period ``cohort + k``.

    This governs the event table's entity key and its timestamp, because those
    are what a retention query reads. Every other column is left alone.

    Example, a cohort that halves then flattens::

        CohortRetention(
            table="orders", event_time="order_date", cohort_key="customer_id",
            cohort_table="customers", cohort_time="signup_date",
            unit="month",
            curve={0: 1.0, 1: 0.55, 2: 0.40, 3: 0.34},
        )

    Attributes:
        table:        Event table whose rows are the activity.
        event_time:   Timestamp column on the event table.
        cohort_key:   Entity key present on both tables.
        cohort_table: Entity table that defines cohort membership.
        cohort_time:  Timestamp on the entity table that assigns its cohort.
        unit:         Period granularity for both cohort and offset.
        curve:        Offset (0 = the cohort's own period) to fraction of the
                      cohort active in that period. Offset 0 is normally 1.0.
                      Fractions must each be between 0 and 1.
    """

    table: str
    event_time: str
    cohort_key: str
    cohort_table: str
    cohort_time: str
    unit: Literal["day", "week", "month"] = "month"
    curve: Dict[int, float]
    description: Optional[str] = None

    @field_validator("curve")
    @classmethod
    def _fractions_in_range(cls, v: Dict[int, float]) -> Dict[int, float]:
        if not v:
            raise ValueError("CohortRetention.curve needs at least one offset")
        for k, frac in v.items():
            if int(k) < 0:
                raise ValueError(f"retention offset {k} cannot be negative")
            if not 0.0 <= float(frac) <= 1.0:
                raise ValueError(
                    f"retention fraction for offset {k} is {frac}; a share of a "
                    f"cohort must be between 0 and 1"
                )
        return v


class Missingness(BaseModel):
    """Declare *why* values are missing, not just how often.

    Real data is missing for a reason. Income is absent more often for younger
    users; a satisfaction score is absent when nobody replied. That is MNAR
    (missing not at random), and it is what breaks models and pipelines in
    production. A flat ``null_rate`` produces MCAR, which is the one pattern
    real data almost never has.

    Declaring the mechanism makes the pattern exact: of the rows matching the
    condition, exactly ``rate`` are null; of the rest, exactly ``else_rate``.
    Counts use largest-remainder rounding, so a declared 40% is 40% of rows
    rather than 40% in expectation.

    Example, income missing far more often for the youngest band::

        Missingness(
            table="customers", column="income", rate=0.40, else_rate=0.05,
            when_column="age_band", when_op="in", when_value=["18-24"],
        )

    Omit the condition for a plain unconditional rate.

    Attributes:
        table, column: What goes missing.
        rate:          Fraction of matching rows set to NULL.
        else_rate:     Fraction of non-matching rows set to NULL.
        when_column, when_op, when_value: The condition selecting rows. When
                       ``when_column`` is omitted, ``rate`` applies to the whole
                       column and ``else_rate`` is ignored.
    """

    table: str
    column: str
    rate: float = Field(ge=0.0, le=1.0)
    else_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    when_column: Optional[str] = None
    when_op: Literal["==", "!=", "in", "not_in", ">", ">=", "<", "<="] = "=="
    when_value: Optional[Any] = None
    description: Optional[str] = None


class LateArrival(BaseModel):
    """Declare that some events land after the fact.

    Every incremental model and every watermark assumes events arrive roughly
    in order, and production quietly violates it: a mobile client syncs three
    days later, a webhook retries, a batch job backfills. No generator produces
    that, so the code path that handles it is never exercised until it fails on
    real data.

    Declaring it gives an ingest timestamp that is always at or after the event
    timestamp, where exactly ``late_fraction`` of rows arrive in a *later*
    period than the event, with delays bounded by ``max_delay_days``.

    Example, 5% of events landing up to three days late::

        LateArrival(
            table="events", event_time="occurred_at",
            ingest_time="ingested_at",
            late_fraction=0.05, max_delay_days=3,
        )

    Attributes:
        table:          Event table.
        event_time:     When it happened. Never modified.
        ingest_time:    When it was recorded. Written by this declaration.
        late_fraction:  Fraction of rows whose ingest lands a full day or more
                        after the event.
        max_delay_days: Upper bound on the delay for those rows.
        on_time_max_minutes: Upper bound on the delay for everything else, so
                        punctual rows still are not simultaneous.
    """

    table: str
    event_time: str
    ingest_time: str
    late_fraction: float = Field(default=0.05, ge=0.0, le=1.0)
    max_delay_days: int = Field(default=3, ge=1)
    on_time_max_minutes: int = Field(default=120, ge=1)
    description: Optional[str] = None


class GroupShares(BaseModel):
    """Declare exact shares of a measure across the values of a categorical
    column: "Electronics is 40% of revenue, Home 25%".

    Paired with an :class:`OutcomeCurve` on the same table and measure, the
    shares hold exactly within every declared period (the period target is
    split by the shares, so the group totals are fully declared, not
    measured). Without a curve, the shares hold exactly over the table's
    total.

    Attributes:
        table:        Fact table carrying the measure.
        measure:      Numeric column whose total is split.
        group_column: Categorical column defining the groups. Its values are
                      overwritten so the declared shares hold.
        shares:       Mapping of group label to fraction. Must sum to ~1;
                      a small deviation is normalised with a warning.
    """

    table: str
    measure: str
    group_column: str
    shares: Dict[str, float]
    description: Optional[str] = None


#: Units a lifecycle state's ``duration`` may be declared in, as seconds each.
DURATION_UNITS = {"seconds": 1, "minutes": 60, "hours": 3_600, "days": 86_400}


class LifecycleState(BaseModel):
    """One state an entity can occupy, and the column that records entering it.

    Attributes:
        name:      The value that appears in the lifecycle's ``state_column``.
        timestamp: Optional column recording when the entity entered this
                   state. When given, the column is NOT NULL for entities whose
                   path reached this state and NULL for every entity that did
                   not. Omit for states you do not timestamp.
        terminal:  True when no transition leaves this state.
        duration:  Optional distribution of the time an entity stays in this
                   state before its next transition, declared as a numeric
                   column's parameters (``distribution``, its shape, ``min``,
                   ``max`` and ``profiles`` keyed on the row's columns) plus a
                   ``unit``: seconds, minutes, hours or days (the default).
                   A hospital stay lasts hours for an outpatient visit and
                   days for an inpatient one. Without it, each step's gap is
                   drawn uniformly up to the lifecycle's ``max_days_per_step``.
    """

    name: str
    timestamp: Optional[str] = None
    terminal: bool = False
    duration: dict[str, Any] | None = None

    @field_validator("duration")
    @classmethod
    def _duration_is_a_numeric_draw(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        """A known unit, and parameters a float column accepts, checked when the schema loads."""
        if v is None:
            return v
        if v.get("unit", "days") not in DURATION_UNITS:
            raise ValueError(f"duration unit {v.get('unit')!r} is not one of "
                             f"{', '.join(DURATION_UNITS)}")
        params = {k: value for k, value in v.items() if k != "unit"}
        Column(name="lifecycle_gap", type="float", distribution_params=params)
        for profile in params.get("profiles") or []:
            overrides = {k: value for k, value in profile.items() if k != "when"}
            Column(name="lifecycle_gap", type="float",
                   distribution_params={**{k: value for k, value in params.items()
                                           if k != "profiles"}, **overrides})
        return v


class Lifecycle(BaseModel):
    """Declare the state machine an entity moves through, and prove it held.

    A status column plus a scatter of per-state timestamps is the most common
    shape in real operational data, and the most commonly wrong: an "active"
    subscription carrying a cancellation date, a "cancelled" order with a
    delivery time, a "shipped" row whose ship date precedes its order date.
    Those are all the same defect — a row whose columns describe a history
    that could not have happened.

    Declaring the machine makes the whole class impossible. Each row in state
    S takes one route from ``initial`` to S (see :meth:`routes_to`), and the
    engine guarantees:

    1. ``state_column`` only ever holds a declared state name.
    2. Every state on the route has its timestamp populated, in route order.
    3. Every state off the route has its timestamp NULL.
    4. The whole chain postdates ``start_column`` when one is given.

    This subsumes hand-written ``when_then`` rules and status gating: instead
    of enumerating "if cancelled then cancelled_at is not null" for every pair,
    you declare the machine once and every implication follows from it.

    Example, an order that ships then completes, or is cancelled outright::

        Lifecycle(
            name="order_lifecycle",
            table="orders",
            state_column="status",
            start_column="order_date",
            initial="placed",
            states=[
                LifecycleState(name="placed",    timestamp="placed_at"),
                LifecycleState(name="shipped",   timestamp="shipped_at"),
                LifecycleState(name="completed", timestamp="completed_at", terminal=True),
                LifecycleState(name="cancelled", timestamp="cancelled_at", terminal=True),
            ],
            transitions=[
                ("placed", "shipped"),
                ("shipped", "completed"),
                ("placed", "cancelled"),
            ],
            weights={"placed": 0.10, "shipped": 0.15,
                     "completed": 0.60, "cancelled": 0.15},
        )

    Attributes:
        name:         Identifier used in warnings and audit findings.
        table:        Table whose rows are the entities.
        state_column: Column holding the entity's current state.
        states:       Every reachable state. Names must be unique.
        transitions:  Legal (from_state, to_state) pairs.
        initial:      The state every entity starts in.
        weights:      Optional share of rows to place in each state. Normalised
                      with a warning if the values do not sum to 1. States
                      omitted get zero rows. Defaults to uniform over states
                      that are reachable.
        start_column: Optional existing timestamp the whole chain must postdate
                      (an order's ``order_date``, a customer's ``signup_date``).
        max_days_per_step: Upper bound on the gap between consecutive state
                      timestamps, so a shipped-to-completed hop stays plausible.
        end:          Optional latest instant a state is entered (the end of
                      the data). A route whose gaps would run past it is
                      compressed to end by it, keeping its order; a route
                      starting after it stays at its start.
        overrun:      What a route that would run past ``end`` does:
                      ``compress`` (the default) scales its gaps to finish by
                      ``end``; ``stop`` leaves the entity in the last state it
                      entered by ``end``, its later timestamps NULL. With
                      ``stop`` the weights are the shares of the states routes
                      head for, and only routes still under way when the data
                      ends stay short of them: a patient admitted the day
                      before the end is still admitted, not discharged early.
    """

    name: str
    table: str
    state_column: str
    states: List[LifecycleState]
    transitions: List[Tuple[str, str]] = Field(default_factory=list)
    initial: Optional[str] = None
    weights: Optional[Dict[str, float]] = None
    start_column: Optional[str] = None
    max_days_per_step: int = 30
    end: Optional[str] = None
    overrun: Literal["compress", "stop"] = "compress"
    description: Optional[str] = None

    @model_validator(mode="after")
    def _durations_hold_as_declared(self) -> "Lifecycle":
        """Refuse declarations under which a state's duration could not hold.

        Routes stop at ``end`` only with ``overrun: "stop"``, so it needs an
        end. A terminal state is never left, so a duration on it says
        nothing. And compressing routes into ``end`` would shorten declared
        durations, so a lifecycle declaring both has its routes stop there.
        """
        if self.overrun == "stop" and self.end is None:
            raise ValueError(f"Lifecycle '{self.name}': overrun 'stop' needs an end, the "
                             f"instant at which unfinished routes stop")
        leaving = {a for a, _ in self.transitions}
        timed = [s.name for s in self.states if s.duration]
        endless = [name for name in timed
                   if name not in leaving or any(s.terminal for s in self.states
                                                 if s.name == name)]
        if endless:
            raise ValueError(f"Lifecycle '{self.name}': state(s) {endless} declare a duration "
                             f"but no transition leaves them; a duration is the time spent "
                             f"in a state before leaving it")
        if timed and self.end is not None and self.overrun == "compress":
            raise ValueError(f"Lifecycle '{self.name}': state(s) {timed} declare a duration "
                             f"and routes are compressed to finish by end {self.end}, which "
                             f"would shorten them; set overrun: \"stop\" so a route still "
                             f"under way at the end stops there")
        return self

    @field_validator("end")
    @classmethod
    def _end_is_a_time(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            try:
                datetime.fromisoformat(v)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Lifecycle end {v!r} is not a date or timestamp") from exc
        return v

    @field_validator("states")
    @classmethod
    def _unique_state_names(cls, v: List["LifecycleState"]) -> List["LifecycleState"]:
        names = [s.name for s in v]
        if len(names) != len(set(names)):
            raise ValueError("Lifecycle state names must be unique")
        if not names:
            raise ValueError("Lifecycle needs at least one state")
        return v

    def state_names(self) -> List[str]:
        return [s.name for s in self.states]

    def timestamp_of(self, state: str) -> Optional[str]:
        for s in self.states:
            if s.name == state:
                return s.timestamp
        return None

    def timestamp_columns(self) -> List[str]:
        return [s.timestamp for s in self.states if s.timestamp]

    def path_to(self, target: str) -> Optional[List[str]]:
        """Shortest legal path from ``initial`` to ``target``.

        Returns None when the target is unreachable. Breadth-first, so of
        several routes the one returned is the shortest; :meth:`routes_to`
        gives them all.
        """
        start = self.initial or (self.states[0].name if self.states else None)
        if start is None:
            return None
        if target == start:
            return [start]
        adjacency: Dict[str, List[str]] = {}
        for a, b in self.transitions:
            adjacency.setdefault(a, []).append(b)
        queue: List[List[str]] = [[start]]
        seen = {start}
        while queue:
            path = queue.pop(0)
            for nxt in adjacency.get(path[-1], []):
                if nxt in seen:
                    continue
                if nxt == target:
                    return path + [nxt]
                seen.add(nxt)
                queue.append(path + [nxt])
        return None

    def routes_to(self, target: str, limit: int = 64) -> List[Tuple[List[str], float]]:
        """Every distinct route from ``initial`` to ``target``, with its share.

        A cancelled order may have been cancelled before or after it shipped,
        and the two leave different histories. Routes are the simple paths to
        ``target``, shortest first; two routes that timestamp the same states
        cannot be told apart in a row, so only the shorter is kept. Each
        route's share is the probability that a walk taking every transition
        out of a state equally often follows it, normalised over the routes
        to ``target``. Empty when ``target`` is unreachable.
        """
        start = self.initial or (self.states[0].name if self.states else None)
        if start is None or target not in self.state_names():
            return []
        adjacency: Dict[str, List[str]] = {}
        for a, b in self.transitions:
            if b not in adjacency.setdefault(a, []):
                adjacency[a].append(b)
        routes: List[Tuple[List[str], float]] = []
        signatures = set()
        queue: deque = deque([([start], 1.0)])
        while queue and len(routes) < limit:
            path, p = queue.popleft()
            if path[-1] == target:
                signature = self.signature(path)
                if signature not in signatures:
                    signatures.add(signature)
                    routes.append((path, p))
                continue
            nexts = adjacency.get(path[-1], [])
            for nxt in nexts:
                if nxt not in path:
                    queue.append((path + [nxt], p / len(nexts)))
        total = sum(p for _, p in routes)
        return [(path, p / total) for path, p in routes]

    def signature(self, route: List[str]) -> frozenset:
        """The states on ``route`` whose entry a row records."""
        return frozenset(s for s in route if self.timestamp_of(s))

    def route_taken(self, state: str, stamped: Iterable[str],
                    columns: Optional[Iterable[str]] = None) -> Optional[List[str]]:
        """The route a row in ``state`` took, from the states it timestamps.

        ``columns`` restricts the comparison to the timestamp columns a table
        actually holds; a route whose signature matches nothing falls back to
        the shortest, so a caller always gets a legal history to work from.
        """
        routes = [path for path, _ in self.routes_to(state)]
        if not routes:
            return None
        held = None if columns is None else set(columns)

        def seen(states: Iterable[str]) -> frozenset:
            return frozenset(s for s in states if held is None
                             or self.timestamp_of(s) in held)

        observed = seen(stamped)
        return next((r for r in routes if seen(self.signature(r)) == observed), routes[0])


class EventLog(BaseModel):
    """An entity's state implies exactly which events its log contains.

    ``lifecycles`` made a status column trustworthy: a row in state S carries
    the timestamps of every state on the path to S, and nulls elsewhere. In an
    event-sourced system the same fact lives in a child table instead, and
    nothing tied the two together. The Warren suite measured the result: 602
    done tasks with no completion event, 332 open tasks that had somehow been
    completed, and 667 completion events that happened before work started.

    This is the same guarantee, projected onto the log. For each entity, the
    lifecycle already knows the ordered path its state implies. ``state_events``
    names the event type that records arriving at each state, and afterwards:

    * every state on the entity's path with a mapped event type has exactly one
      such event,
    * no event names a state the entity never reached,
    * those events ascend in path order, and agree with the entity's own
      timestamps where the lifecycle wrote them.

    Rows left over after the required events are filler, drawn only from event
    types that are legal for that entity. Costs: the whole event table is
    rewritten, so it needs at least one row per required event, and refuses
    with the arithmetic when it does not have them.
    """

    name: str
    table: str                      # the event table
    entity_table: str               # whose lifecycle the log explains
    entity_key: str                 # FK on the event table
    event_type_column: str
    event_time_column: str
    # state name -> the event type that records entering it
    state_events: Dict[str, str]
    # event types that may appear any number of times, in any order, as long as
    # the entity actually reached the state they belong to
    filler_events: List[str] = Field(default_factory=list)


class SensorResponse(BaseModel):
    """How one measurement responds as a unit accumulates damage.

    Damage runs 0 at commissioning to 1 at failure. `baseline` is the healthy
    reading and `at_failure` the reading the instant before it fails; what
    happens between them is the `shape`.

    Attributes:
        column: The measurement column.
        baseline: Reading at damage 0.
        at_failure: Reading at damage 1.
        shape: "linear" tracks damage directly. "exponential" stays flat and
            then climbs late, which is what a vibration RMS does as a spall
            opens up. "sqrt" moves early and then flattens. "kurtosis" rises
            fast in early damage and then falls back most of the way to
            baseline: published bearing studies report vibration kurtosis
            increasing quickly at the onset of defect growth and then
            decreasing, the opposite of every other shape here, which is why
            kurtosis is the feature used for *early*-stage detection rather
            than end-of-life. `at_failure` for this shape means the peak
            value reached, not the value at the final cycle.
        noise: Standard deviation of the measurement noise on top.
        decimals: Rounding, so a column reads like an instrument rather than
            like a float.
        floor / ceiling: Physical bounds on the reading, unset by default. A
            reading the noise carries past a bound is reflected back inside
            it before rounding (clipped for a monotonic response), so the
            bound holds in every row. Set one only
            for a quantity that cannot cross it (a wear depth or an energy
            cannot be negative); a signed sensor such as a temperature delta
            is left unbounded.
    """

    column: str
    baseline: float
    at_failure: float
    shape: Literal["linear", "exponential", "sqrt", "kurtosis"] = "linear"
    noise: float = 0.0
    decimals: int = 3
    # Some measurements physically cannot fall. Accumulated tool wear is the
    # obvious one: material does not come back. Measurement noise alone made
    # wear decrease on a third of consecutive readings, which is the exact
    # criticism levelled at AI4I, so a cumulative quantity has to say it is one.
    monotonic: bool = False
    floor: float | None = Field(None, allow_inf_nan=False)
    ceiling: float | None = Field(None, allow_inf_nan=False)

    def rounded_bounds(self) -> tuple[float | None, float | None]:
        """The floor and ceiling moved inward onto the ``decimals`` grid.

        A reading is rounded to ``decimals`` places, so the bounds it is held
        to are the nearest rounded values on the inside of each bound: a
        floor of 0.001 at 0 decimals holds readings at 1, since 0 would
        cross it. Either is ``None`` when that bound is unset.
        """
        step = 10.0 ** -self.decimals
        low = high = None
        if self.floor is not None:
            low = round(self.floor, self.decimals)
            if low < self.floor:
                low = round(low + step, self.decimals)
        if self.ceiling is not None:
            high = round(self.ceiling, self.decimals)
            if high > self.ceiling:
                high = round(high - step, self.decimals)
        return low, high

    def readings_outside_bounds(self) -> list[str]:
        """The declared readings, ``baseline`` and ``at_failure``, that the bounds exclude.

        Each is described with the bound it crosses; the list is empty when
        both lie within the floor and ceiling or no bound is set.
        """
        out: list[str] = []
        for name in ("baseline", "at_failure"):
            value = float(getattr(self, name))
            if self.floor is not None and value < self.floor:
                out.append(f"{name} {value:g} lies below the floor {self.floor:g}")
            if self.ceiling is not None and value > self.ceiling:
                out.append(f"{name} {value:g} lies above the ceiling {self.ceiling:g}")
        return out

    @model_validator(mode="after")
    def _bounds_admit_a_reading(self) -> "SensorResponse":
        if self.floor is None or self.ceiling is None:
            return self
        if self.floor > self.ceiling:
            raise ValueError(f"{self.column}: floor {self.floor:g} is above ceiling "
                             f"{self.ceiling:g}, so no reading is admissible")
        low, high = self.rounded_bounds()
        if low is not None and high is not None and low > high:
            raise ValueError(f"{self.column}: no reading rounded to {self.decimals} decimals "
                             f"lies between floor {self.floor:g} and ceiling {self.ceiling:g}")
        return self


class FailureMode(BaseModel):
    """A named way a unit fails, and what it does to the measurements.

    A mode that only labels the last row is decorative: a heat-dissipation
    failure that runs no hotter than a power failure tells a reader nothing and
    tells a model less. `accentuates` scales how far a named measurement travels
    for units failing this way, so the mode has a signature you can actually
    diagnose.

    Attributes:
        weight: Relative share of units failing this way.
        accentuates: column name -> multiplier on that column's damage response.
            1.0 leaves it alone; 2.0 sends it twice as far by failure.
    """

    weight: float = 1.0
    accentuates: Dict[str, float] = Field(default_factory=dict)


class Degradation(BaseModel):
    """Declare that units wear out, and when.

    Every other primitive here draws each row independently, which is correct
    for orders and payments and wrong for equipment: a machine has a history.
    Its wear accumulates, its measurements drift, and it eventually fails. A
    dataset without that has nothing to predict, which is the standing
    criticism of the public predictive-maintenance datasets, where tool wear is
    as likely to fall as to rise between consecutive readings.

    The declaration is the **failure time**. Each unit draws a life from
    `life_mean`/`life_std`, damage accumulates toward it, and the sensors follow
    the damage. Remaining useful life is therefore exact by construction rather
    than annotated afterwards, which is the property that makes the label worth
    training on.

    One row per (unit, cycle) is generated, replacing the table's row_count:
    the number of rows is the sum of the drawn lives, because a unit that lives
    300 cycles has 300 readings.

    Attributes:
        table: Table receiving one row per unit per cycle.
        unit_column / cycle_column: Identity and the cycle index within a unit.
        units: How many units in the fleet.
        life_mean / life_std / life_min / life_max: The life distribution.
            Unit-to-unit spread is what makes remaining life learnable rather
            than a constant.
        damage_exponent: Damage is (cycle/life) ** exponent. Above 1 the last
            stretch degrades fastest, which is how wear behaves.
        rul_column / damage_column: Where the exact labels are written.
        failure_column: 1 on a unit's final cycle, 0 elsewhere.
        failure_mode_column / failure_modes: Optional named modes with weights.
        responses: Measurements that follow the damage.
    """

    table: str
    unit_column: str = "unit_id"
    cycle_column: str = "cycle"
    units: int = 100
    life_mean: float = 220.0
    life_std: float = 45.0
    life_min: int = 20
    life_max: int = 1000
    damage_exponent: float = 1.3
    rul_column: str = "rul_cycles"
    damage_column: Optional[str] = "damage"
    failure_column: str = "machine_failure"
    failure_mode_column: Optional[str] = None
    # Either {"name": weight} or {"name": {"weight": w, "accentuates": {...}}}.
    # The plain form stays valid; the second gives the mode a signature.
    failure_modes: Dict[str, Union[float, FailureMode]] = Field(default_factory=dict)
    # Units are not identical. Each draws its own multiplier per response, so
    # the fleet is a population rather than one machine repeated: without it
    # every sensor is the same deterministic function of damage and they come
    # out near-collinear, which makes the data far easier than any real fleet.
    unit_variation: float = 0.10
    responses: List[SensorResponse] = Field(default_factory=list)
    description: Optional[str] = None

    # ── Bearing fault frequencies, wired to the real geometry ──────────────
    #
    # `defect_frequencies` in misata/degradation.py has always computed
    # correct, checkable BPFO/BPFI/BSF/FTF values from bearing geometry and
    # shaft speed. It sat disconnected from generation: the physics existed,
    # nothing ever wrote it into a row. Setting `bearing_rpm` wires it in.
    bearing_rpm: Optional[float] = None
    bearing_n_elements: int = 9
    bearing_ball_diameter: float = 0.3126
    bearing_pitch_diameter: float = 1.537
    bearing_contact_angle_deg: float = 0.0

    # ── Motor current signature analysis (MCSA) and acoustic emission ──────
    #
    # Both derive from the SAME bearing defect frequencies as the vibration
    # columns above -- not invented separately. Bearing damage modulates the
    # stator's magnetic field, producing current sidebands offset from the
    # line frequency by each defect frequency; a damaged rolling element
    # strikes a defect once per pass, so acoustic emission bursts arrive at a
    # rate equal to the outer-race defect frequency (BPFO) itself, not a
    # shape anyone chose. Requires `bearing_rpm` to also be set -- there is
    # no defect frequency to derive a sideband or burst rate from otherwise.
    #
    # What is NOT emitted automatically: sideband AMPLITUDE and AE ENERGY,
    # both of which grow with damage severity the same way a vibration RMS
    # does. Those are declared as ordinary `responses` entries (shape=
    # "exponential" or "kurtosis"), because that mechanism is already
    # tested and correct; duplicating it here for two more column names
    # would be new surface area for no new guarantee.
    line_frequency_hz: Optional[float] = None

    # ── Maintenance ──────────────────────────────────────────────────────
    #
    # A fleet that only ever runs to failure, never repaired, has no
    # maintenance history to speak of, and every real fleet is repaired. `maintenance_policy` makes an intervention
    # possible mid-life, which both extends the trajectory and produces a
    # second table: the log of when it happened and how much it helped.
    #
    # "scheduled": a repair every `maintenance_interval_cycles`, regardless
    # of condition. "condition_based": a repair the first time damage would
    # cross `maintenance_trigger_damage`.
    #
    # `maintenance_restoration` is the fraction of accumulated damage the
    # repair removes: 1.0 is a perfect repair (as-good-as-new, the textbook
    # case), below 1.0 is an imperfect one. Following the documented finding
    # that repeated imperfect repairs leave a system more susceptible to
    # future deterioration, each imperfect repair also shortens the unit's
    # *subsequent* nominal life by `maintenance_wear_penalty` -- a perfect
    # repair does not, matching the as-good-as-new definition.
    maintenance_policy: Optional[Literal["scheduled", "condition_based"]] = None
    maintenance_interval_cycles: Optional[int] = None
    maintenance_trigger_damage: Optional[float] = None
    maintenance_restoration: float = 1.0
    maintenance_wear_penalty: float = 0.08
    maintenance_events_table: str = "maintenance_events"
    # No real maintenance crew repairs the same unit every few cycles.
    # Without a floor, a wear penalty compounding on repeated imperfect
    # repairs can shrink effective life fast enough to trigger a "repair
    # storm": one unit repaired dozens of times in its last few dozen
    # cycles, which is not a maintenance history any real fleet would
    # produce. None resolves to 5% of that unit's own nominal life at
    # generation time, which is itself declared, not hidden -- the default
    # exists so realism does not depend on a caller knowing to set it.
    maintenance_min_cooldown_cycles: Optional[int] = None

    def written_columns(self) -> set[str]:
        """The columns this degradation writes on its table under names it declares.

        Its labels and sensor responses. The bearing and sideband frequency
        columns are named by the engine rather than declared, so they are
        not listed.
        """
        named = {self.unit_column, self.cycle_column, self.rul_column, self.failure_column,
                 self.damage_column, self.failure_mode_column}
        return {name for name in named if name} | {r.column for r in self.responses}


class StockFlowSource(BaseModel):
    """A table whose rows post into a stock-flow ledger.

    Each row matching ``where`` posts its ``amount_column`` to the entity
    named by ``key``, in the period holding its ``time_column``. ``in`` posts
    to the ledger's received column, ``out`` to its shipped column, and
    ``signed`` posts a positive amount as received and the absolute value of
    a negative one as shipped.

    Attributes:
        table: The posting table.
        key: Column holding the entity the row posts to.
        time_column: Date or timestamp placing the row in a period.
        amount_column: The posted amount.
        direction: ``in``, ``out`` or ``signed``.
        where: Only rows holding these values post; a list means any of them.
    """

    table: str
    key: str
    time_column: str
    amount_column: str
    direction: Literal["in", "out", "signed"]
    where: dict[str, Any] | None = None


class StockFlowEntity(BaseModel):
    """The table of entities a sourced ledger tracks, one row per entity.

    Attributes:
        table: The entity table (``accounts``).
        key: Its column the sources' ``key`` refers to.
        opening_column: The entity's balance before any posting; the first
            ledger row opens at it. Absent, every entity opens at zero.
        balance_column: Written with the entity's final balance: its last
            closing, or its opening when nothing posted to it.
    """

    table: str
    key: str
    opening_column: str | None = None
    balance_column: str | None = None


class StockFlowFee(BaseModel):
    """A fee posted when a debit takes an entity's running balance below its floor.

    The ledger's postings are replayed per entity in time order from the
    entity's opening balance. An eligible debit from ``trigger`` that leaves
    the running balance below the floor posts one fee row into ``table`` at
    the debit's own time, and the fee lowers the balance from there on. With
    ``charge: crossing`` only a debit that crosses the floor (the balance
    before it was at or above the floor) is charged; with ``each`` every
    eligible debit that leaves the balance below the floor is.

    Postings sharing a timestamp are replayed credits first, then debits in
    ``order`` (``low_to_high``: smallest first; ``high_to_low``: largest
    first), then in ``sources`` order, then by ``trigger_id``; a fee follows
    the debit that triggered it. High-to-low posting maximises the fees an
    account is charged and has been the subject of litigation against
    banks; it is offered to reproduce such programmes, not as a default.
    ``max_per_day`` caps the fees one entity is charged per UTC day; a debit
    beyond the cap posts no fee.

    Attributes:
        table: The fee table. It is one of the ledger's ``sources`` with
            direction ``out``, and its rows are exactly the fees posted.
        trigger: The source whose debits can trigger a fee.
        trigger_id: Unique column of ``trigger`` identifying each row.
        reference_column: Column of ``table`` written with the triggering
            row's ``trigger_id``.
        amount: The fee charged, at least zero.
        floor: The balance below which a debit triggers a fee.
        floor_column: Entity column holding each entity's own floor (an
            overdraft limit); a missing value falls back to ``floor``.
        where: Only trigger rows holding these values are eligible.
        entity_where: Only entities holding these values are charged.
        charge: ``crossing`` or ``each``.
        order: ``low_to_high`` or ``high_to_low``, for debits sharing a timestamp.
        max_per_day: At most this many fees per entity per UTC day.
    """

    table: str
    trigger: str
    trigger_id: str
    reference_column: str
    amount: float = Field(ge=0)
    floor: float = 0.0
    floor_column: str | None = None
    where: dict[str, Any] | None = None
    entity_where: dict[str, Any] | None = None
    charge: Literal["crossing", "each"] = "crossing"
    order: Literal["low_to_high", "high_to_low"] = "low_to_high"
    max_per_day: int | None = Field(default=None, ge=1)


#: StockFlowIdentity fields describing a ledger posted from source tables. Left
#: out of the canonical schema JSON while they hold their defaults, so a
#: ledger declared with ``periods`` digests as it did before they existed.
SOURCED_STOCK_FLOW_FIELDS = ("sources", "period_unit", "rows", "entity", "allow_negative",
                             "decimals", "fee")


class StockFlowIdentity(BaseModel):
    """Declare an inventory table whose stock ledger reconciles to the unit.

    One row per (SKU, period). Two identities hold on every row and every
    consecutive pair, by construction:

        closing = opening + received - shipped        (within the row)
        opening of period t+1 = closing of period t   (across the chain)

    Shipments never exceed available stock, so no level ever goes negative.
    The trajectories themselves are generated, not declared, so evalpacks
    ship no questions from this identity (their answers would be measured,
    which the answer-key-first construction forbids); the story audit
    recomputes both identities instead.

    Attributes:
        table: Inventory movements table (one row per SKU per period).
        sku_column: Column identifying the SKU.
        period_column: Column carrying the period label.
        open_column / received_column / shipped_column / close_column:
            The four quantity columns of the ledger.
        periods: Ordered period labels (e.g. ["2025-01", ..., "2025-06"]).
        starting_min / starting_max: Range for each SKU's initial stock.
        opening: Declared stock before the first period, keyed by SKU. When
            given, these are the ledger's SKUs, in this order, each opens at
            exactly its value, and the table must hold one row per SKU per
            period. This is how one run continues another: the closing levels
            of the last period become the next run's ``opening``.
    """

    table: str
    sku_column: str = "sku"
    period_column: str = "period"
    open_column: str = "opening_stock"
    received_column: str = "received"
    shipped_column: str = "shipped"
    close_column: str = "closing_stock"
    periods: list[str] = Field(default_factory=list)
    starting_min: int = 50
    starting_max: int = 500
    opening: Optional[Dict[str, int]] = None
    description: Optional[str] = None
    sources: list[StockFlowSource] = Field(default_factory=list)
    period_unit: Literal["day", "month"] | None = None
    rows: Literal["span", "active"] = "span"
    entity: StockFlowEntity | None = None
    allow_negative: bool = False
    decimals: int = Field(default=2, ge=0, le=9)
    fee: StockFlowFee | None = None

    @property
    def sourced(self) -> bool:
        """Whether the ledger is posted from source tables rather than simulated."""
        return bool(self.sources)

    @property
    def fee_source(self) -> StockFlowSource | None:
        """The source the fee table posts through, when a fee is declared."""
        if self.fee is None:
            return None
        return next((s for s in self.sources if s.table == self.fee.table), None)

    @model_validator(mode="after")
    def check_sourced(self) -> "StockFlowIdentity":
        if not self.sources:
            if not self.periods:
                raise ValueError("a stock flow declares its periods, or the sources its "
                                 "rows are posted from")
            given = [name for name in ("period_unit", "entity", "fee")
                     if getattr(self, name) is not None]
            if self.rows != "span":
                given.append("rows")
            if given:
                raise ValueError(f"{', '.join(given)} apply only to a ledger posted from "
                                 f"sources; declare sources")
            return self
        if self.periods:
            raise ValueError("a ledger posted from sources takes its periods from the "
                             "postings; declare periods or sources, not both")
        if self.period_unit is None:
            raise ValueError("sources require period_unit (day or month)")
        if self.opening is not None:
            raise ValueError("a ledger posted from sources opens at entity.opening_column, "
                             "not at a declared opening")
        if self.fee is not None:
            self._check_fee(self.fee)
        return self

    def _check_fee(self, fee: StockFlowFee) -> None:
        listed = [source.table for source in self.sources]
        repeated = sorted({name for name in (fee.table, fee.trigger) if listed.count(name) > 1})
        if repeated:
            raise ValueError(f"fee table and trigger are each one source; {repeated} is "
                             f"listed more than once")
        by_table = {source.table: source for source in self.sources}
        posted = by_table.get(fee.table)
        if posted is None or posted.direction != "out" or posted.where:
            raise ValueError(f"fee table {fee.table!r} must be one of the sources, with "
                             f"direction out and no where, so every fee posts")
        trigger = by_table.get(fee.trigger)
        if trigger is None or trigger.direction == "in" or fee.trigger == fee.table:
            raise ValueError(f"fee trigger {fee.trigger!r} must be another source posting "
                             f"debits (direction out or signed)")
        if (fee.floor_column or fee.entity_where) and self.entity is None:
            raise ValueError("fee floor_column and entity_where read the entity table; "
                             "declare entity")

    @field_validator("opening")
    @classmethod
    def validate_opening(cls, v: Optional[Dict[str, int]]) -> Optional[Dict[str, int]]:
        if v is None:
            return v
        if not v:
            raise ValueError("opening must declare at least one SKU")
        negative = sorted(str(k) for k, q in v.items() if int(q) < 0)
        if negative:
            raise ValueError(f"opening stock cannot be negative (SKUs {negative})")
        return {str(k): int(q) for k, q in v.items()}


class SCD2Config(BaseModel):
    """Declare a table as a slowly-changing-dimension (type 2) history.

    Every entity's versions tile time without gaps or overlaps: each row's
    ``valid_to`` equals the next version's ``valid_from``, exactly one row per
    entity is current, and the last version is open-ended (or closes at the
    window end). Data warehouses live on this shape; generated naively it is
    always wrong.

    Attributes:
        entity_column: Column identifying the entity whose history this is.
        valid_from: Timestamp column opening each version.
        valid_to: Timestamp column closing each version (empty on the open
            last version when ``open_ended``).
        current_flag: Optional boolean column, true only on the last version.
        avg_versions: Average versions per entity (the table's rows are
            distributed over ``row_count / avg_versions`` entities).
        start: History window start (defaults to the valid_from column's
            declared start, else 2020-01-01).
        end: History window end (defaults to the valid_from column's declared
            end, else 2024-12-31).
        open_ended: Last version's valid_to stays empty when true; closes at
            the window end when false.
    """

    entity_column: str
    valid_from: str = "valid_from"
    valid_to: str = "valid_to"
    current_flag: Optional[str] = None
    avg_versions: float = 3.0
    start: Optional[str] = None
    end: Optional[str] = None
    open_ended: bool = True


class WaterfallIdentity(BaseModel):
    """Declare a movements table whose rows reconcile to per-period balances.

    "MRR starts at 100k, ends January at 112k, February at 118k" becomes rows
    of new/expansion/contraction/churn whose signed sum per period equals the
    period's declared delta exactly, so the running balance recomputed from
    the raw rows hits every declared ending value.

    Attributes:
        table: Movements table the identity applies to.
        period_column: Column carrying the period label (e.g. "2025-01").
        type_column: Column carrying the movement type.
        amount_column: Numeric column carrying the (positive) movement amount.
        starting_value: Balance before the first declared period.
        points: Ordered per-period declarations:
            ``[{"period": "2025-01", "ending_value": 112000.0}, ...]``.
        inflow_shares: How gross inflow splits across inflow types.
        outflow_shares: How gross outflow splits across outflow types.
        outflow_rate: Gross outflow per period as a fraction of the previous
            balance (real books always churn something, even in a growth
            month). Raised automatically when a declared decline needs more.
    """

    table: str
    period_column: str = "period"
    type_column: str = "movement_type"
    amount_column: str = "amount"
    starting_value: float
    points: List[Dict[str, Any]]
    inflow_shares: Dict[str, float] = Field(
        default_factory=lambda: {"new": 0.65, "expansion": 0.35})
    outflow_shares: Dict[str, float] = Field(
        default_factory=lambda: {"churn": 0.7, "contraction": 0.3})
    outflow_rate: float = 0.03
    # Segment scoping: one movements table can carry several waterfalls, one
    # per segment value ("each tenant has its own declared MRR trajectory").
    # All specs sharing a table must use the same segment_column with
    # distinct segment_values; the pass writes the segment column too.
    segment_column: Optional[str] = None
    segment_value: Optional[str] = None
    description: Optional[str] = None


class NoiseConfig(BaseModel):
    """
    Configuration for optional realism noise injection.

    Modes:
    - off: disable all noise
    - ml_training: allow broad imperfections for ML robustness
    - analytics_safe: only mutate non-protected columns and never duplicate rows
    - custom: user-directed noise with optional protected columns
    """

    mode: Literal["off", "ml_training", "analytics_safe", "custom"] = "custom"
    null_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    outlier_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    typo_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    duplicate_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    null_columns: Optional[List[str]] = None
    outlier_columns: Optional[List[str]] = None
    typo_columns: Optional[List[str]] = None
    protected_columns: List[str] = Field(default_factory=list)
    exact_duplicates: bool = True


class TimeGrid(BaseModel):
    """A timestamp column lands on a declared grid, in declared hours.

    Misata shapes timestamps by name: a column called ``appointment_time`` is
    snapped to quarter hours inside business hours because that is what
    appointments do. The guess is usually right and it is the single biggest
    tell that separates plausible timestamps from
    ``2022-08-29 06:36:12.995319155``. But a guess is not a guarantee: it is
    not declarable, not overridable, and not checked.

    ``TimeGrid`` is the declared form. The inference stays as a default; this
    is what you write when the grid matters and you want it proven. A value
    only ever moves forward, to its next slot, so no causal ordering between
    tables can be disturbed by asking for tidier clocks. A value past the
    day's last slot moves to the next day's first slot, which is why a grid
    on a curve's time column is refused unless that column is a ``date``.

    Attributes:
        minute_grid: every value falls on a multiple of this many minutes.
        seconds: ``"zero"`` for a clean grid, ``"uniform"`` to keep seconds.
        hours: inclusive-exclusive local hour window, e.g. ``(9, 17)``.
    """

    table: str
    column: str
    minute_grid: int = Field(default=15, ge=1, le=1440)
    seconds: Literal["zero", "uniform"] = "zero"
    hours: Optional[Tuple[int, int]] = None

    @field_validator("hours")
    @classmethod
    def validate_hours(cls, v: Optional[Tuple[int, int]]) -> Optional[Tuple[int, int]]:
        if v is None:
            return v
        lo, hi = int(v[0]), int(v[1])
        if not (0 <= lo < hi <= 24):
            raise ValueError(
                f"hours must be a window 0 <= start < end <= 24, got ({lo}, {hi})")
        return (lo, hi)


class NoOverlap(BaseModel):
    """An entity's intervals never overlap: it is in one place at a time.

    For every value of ``key``, the half-open intervals ``[start, end)`` of
    its rows, taken in start order, never overlap: each begins at or after
    the previous one ends. A resident is not at the café and on the bus at
    once; an employee does not work two shifts in the same hour.

    An overlap is resolved by moving the later interval forward to where the
    earlier one ends, keeping its duration. Values only move forward, so no
    causal lower bound can be undone, and intervals already on a time grid
    stay on it.

    Attributes:
        table: Table whose rows are intervals.
        key: Column identifying the entity whose timeline must not overlap.
        start / end: Timestamp columns bounding each interval.
    """

    table: str
    key: str
    start: str
    end: str
    description: Optional[str] = None


class Capacity(BaseModel):
    """A shared resource never holds more concurrent intervals than it can.

    At every instant, the rows sharing a ``resource`` whose half-open interval
    ``[start, end)`` covers that instant number at most the resource's
    capacity: a café's seats, a ward's beds, a classroom, a bus. The capacity
    is a constant (``capacity``) or a column on the resource's own table
    (``capacity_column``), read through the declared relationship.

    Overflow is resolved by moving a row to another resource with room for it
    that the relationship allows: the same ``partition_by`` values, passing
    its ``filters``, and already existing when the interval starts if it
    declares ``parent_time``. Times never change, so curves and grids on them
    are untouched.

    Attributes:
        table: Table whose rows are intervals.
        resource: Foreign-key column naming the resource each row occupies.
        start / end: Timestamp columns bounding each interval.
        capacity: The same capacity for every resource.
        capacity_column: Column on the resource's table holding its capacity.
    """

    table: str
    resource: str
    start: str
    end: str
    capacity: Optional[int] = Field(default=None, ge=0)
    capacity_column: Optional[str] = None
    description: Optional[str] = None

    @model_validator(mode="after")
    def _one_capacity(self) -> "Capacity":
        if (self.capacity is None) == (self.capacity_column is None):
            raise ValueError("declare exactly one of capacity or capacity_column")
        return self


class Duplicates(BaseModel):
    """Exactly this many rows are duplicates of another row.

    Deduplication is the most-written and least-tested logic in any pipeline,
    and it cannot be tested against data with no duplicates in it. The old
    ``noise_config.duplicate_rate`` sprayed copies at a probability and told you
    nothing afterwards, so a test written against it could not assert a number.

    The declared form is a count. Rows are not appended, they are overwritten:
    ``keys`` stay distinct and the row count never moves, which is what a real
    re-ingest looks like — the same record arriving twice under two surrogate
    keys. After generation, ``len(table) - len(table[subset].drop_duplicates())``
    equals exactly what you declared.

    Costs: duplicates are real rows, so any aggregate over ``table`` counts them.
    Declare this on a table that no roll-up or curve reconciles against, or
    expect those totals to include the copies, because they genuinely do.
    """

    table: str
    count: Optional[int] = None
    fraction: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    subset: Optional[List[str]] = None   # columns compared; default: all but keys
    keys: List[str] = Field(default_factory=list)  # stay distinct (surrogate PKs)

    @model_validator(mode="after")
    def validate_one_of(self) -> "Duplicates":
        # A field validator on `fraction` never fires when the field is simply
        # absent, which is exactly the case this needs to catch.
        if self.count is None and self.fraction is None:
            raise ValueError("Duplicates needs either 'count' or 'fraction'")
        return self


class Outliers(BaseModel):
    """Exactly this many rows are outliers, at a declared distance.

    ``noise_config.outlier_rate`` sprayed extreme values at a probability and
    told you nothing afterwards, so a test written against it could assert
    nothing. An anomaly detector evaluated on that data has no answer key.

    The declared form is a count and a distance, both measured with median and
    MAD rather than mean and standard deviation. That matters: outliers inflate
    the standard deviation they are measured against, so a mean-based threshold
    moves as you add them and the guarantee stops being checkable. Median and
    MAD do not move, so ``coherence_audit`` recomputes the same number from the
    emitted rows that the generator used to write them.
    """

    table: str
    column: str
    count: Optional[int] = None
    fraction: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    sigma: float = Field(default=6.0, gt=0.0)   # robust deviations from median
    direction: Literal["both", "high", "low"] = "both"

    @model_validator(mode="after")
    def validate_one_of(self) -> "Outliers":
        if self.count is None and self.fraction is None:
            raise ValueError("Outliers needs either 'count' or 'fraction'")
        return self


class Typos(BaseModel):
    """Exactly this many values are corrupted versions of a legal value.

    Fuzzy matching, deduplication and validation logic all need dirty input to
    be tested, and all of it is untestable against data whose every value is
    clean. ``noise_config.typo_rate`` produced dirt at a probability; this
    produces a known number of it.

    Restricted to columns with a declared ``choices`` set, because that is what
    makes the result verifiable: afterwards, exactly ``count`` values are NOT
    members of the declared vocabulary, and the audit checks precisely that. A
    typo in a free-text column is unfalsifiable, so the declaration refuses it
    rather than pretending.
    """

    table: str
    column: str
    count: Optional[int] = None
    fraction: Optional[float] = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_one_of(self) -> "Typos":
        if self.count is None and self.fraction is None:
            raise ValueError("Typos needs either 'count' or 'fraction'")
        return self


class Bitemporal(BaseModel):
    """A fact with two independent time axes: when it was true, and when we knew.

    ``scd2`` tiles ONE axis. Bitemporal data has two, and they are genuinely
    independent: a correction recorded today can change what was true last
    March, without destroying the record of what we believed in between. That is
    the whole point of the shape, and "as of last Tuesday, what did we think the
    position was?" is the query it exists to answer.

    After generation, per entity:

    * exactly one row is current in system time (``superseded_at`` is null), and
      that row leaves valid time open,
    * system time tiles: every ``superseded_at`` equals the ``recorded_at`` of
      the version that replaced it, with no gap and no overlap,
    * an as-of query at any instant returns exactly one row per entity,
    * ``valid_to > valid_from`` and ``superseded_at > recorded_at`` everywhere.
    """

    name: str
    table: str
    entity_columns: List[str]
    valid_from: str
    valid_to: str
    recorded_at: str
    superseded_at: str
    avg_versions: float = Field(default=3.0, ge=1.0)


MOTIF_KINDS = ("cycle", "fan_out", "fan_in", "scatter_gather", "chain")


class DagEdges(BaseModel):
    """An edge table that is a directed acyclic graph.

    The forest rule keeps a self-referential *column* acyclic. It
    says nothing about a join table, where the same guarantee needs a different
    construction: edges are drawn between nodes ordered by a topological rank, so
    an edge always points from lower rank to higher and a cycle cannot close.

    Guarantees no self-edges, no duplicate pairs, and no cycle at any depth.
    """

    name: str
    table: str
    node_table: str
    node_key: str
    from_column: str
    to_column: str


class TransitiveClosure(BaseModel):
    """A closure table that actually equals the closure of its edges.

    Warehouses materialise reachability so queries do not need a recursive CTE.
    Generated naively the closure and the edges are two unrelated random tables,
    and every question asked through the closure gets a different answer from the
    same question asked through the edges. Nothing row-level catches that.

    Afterwards the table contains exactly the reachable pairs of ``edge_table``,
    each once, with ``depth_column`` equal to the true shortest path length.
    Costs: the row count is whatever the closure actually is, so the declared
    ``row_count`` is advisory and the table is resized to fit the graph.
    """

    name: str
    table: str
    edge_table: str
    edge_from: str
    edge_to: str
    ancestor_column: str
    descendant_column: str
    depth_column: Optional[str] = None


class JointDistribution(BaseModel):
    """Several margins over the same rows, holding together and exactly.

    Declaring "40% enterprise" and "15% APAC" separately gets both margins and
    whatever relationship between them the sampler happens to produce, which is
    a specification nobody wrote. This declares the relationship too.

    Solved by Iterative Proportional Fitting, which converges to the unique
    MAXIMUM-ENTROPY distribution consistent with the declared margins: the
    provably least-assuming answer to everything left unstated. The real-valued
    result is then rounded so the emitted rows match every margin exactly, not
    approximately, which for two dimensions is always possible because the
    rounding is a transportation problem with a totally unimodular constraint
    matrix.

    Margins that cannot hold together are refused with the arithmetic before
    generation rather than quietly averaged during it.

    Attributes:
        name: Identifier used in warnings and conflict messages.
        table: Table whose rows these margins describe.
        margins: Column -> {value: share}. Each margin must sum to 1.0,
            because every margin is a view of the same rows and so must
            account for all of them.
        emphasis: Cell weights keyed by the joined category values, e.g.
            ``{"enterprise|apac": 4.0}``. Above 1 pulls mass toward that
            combination while the margins still hold. This is how a dependency
            is declared without writing out a whole joint distribution.
        forbidden: Combinations declared impossible, as structural zeros.
    """

    name: str
    table: str
    margins: Dict[str, Dict[str, float]]
    emphasis: Dict[str, float] = Field(default_factory=dict)
    forbidden: List[Dict[str, str]] = Field(default_factory=list)
    description: Optional[str] = None

    @field_validator("margins")
    @classmethod
    def _each_margin_accounts_for_all_rows(cls, v):
        for col, m in v.items():
            if not m:
                raise ValueError(f"margin for '{col}' is empty")
            total = sum(float(x) for x in m.values())
            if abs(total - 1.0) > 1e-6:
                raise ValueError(
                    f"margin for '{col}' sums to {total:.6f}, not 1.0. Every "
                    f"margin describes the same rows, so each must account for "
                    f"all of them.")
        if len(v) < 2:
            raise ValueError(
                "a joint distribution needs at least two margins; one margin "
                "on its own is an ordinary categorical declaration")
        return v


class GraphMotifs(BaseModel):
    """Declared subgraph patterns injected into an otherwise-acyclic edge table.

    :class:`DagEdges` guarantees a graph with no cycles. That is the right
    default and the wrong dataset for anyone building a detector, because the
    patterns worth detecting are exactly the ones a DAG forbids: a ring that
    returns money to its origin, a hub that fans value out to many accounts and
    gathers it back through another.

    This declares those patterns instead of hoping they emerge. A stated
    fraction of the edge table is rewritten into motifs of stated shapes in
    stated proportions, each one labeled and given a case id. Every other edge
    is left as the DAG put it.

    The property that follows is the useful one, and it is exact rather than
    statistical:

        **the subgraph of edges with no case id is acyclic**

    So every cycle in the emitted table belongs to a motif somebody declared.
    A detector run against it cannot produce an unexplained hit, because an
    accidental pattern is not merely unlikely, it cannot exist. Simulators
    that grow a graph and measure what appears cannot offer that, which is why
    their false-positive rates are uninterpretable: nobody can separate the
    detector's error from the data's own noise.

    Set ``benign_shares`` to declare hard negatives, motifs of the same shapes
    labeled as legitimate. A detector is then measured on whether it tells a
    real ring from an innocent loop rather than merely on finding loops.

    Attributes:
        name: Identifier used in warnings and conflict messages.
        table: Edge table to rewrite. Usually also carried by a DagEdges spec.
        node_table: Table holding the nodes.
        node_key: Node identifier column in ``node_table``.
        from_column: Source endpoint column in ``table``.
        to_column: Destination endpoint column in ``table``.
        rate: Fraction of the edge table that becomes flagged motif edges.
            Hit exactly, subject to integer rounding on the row count.
        shares: Motif mix for flagged motifs, summing to 1.0. Keys must be
            drawn from ``cycle``, ``fan_out``, ``fan_in``, ``scatter_gather``
            and ``chain``.
        benign_shares: Optional second mix generating declared hard negatives,
            labeled but not flagged.
        benign_rate: Fraction of the edge table given over to hard negatives.
        label_column: Column written with the motif name, or the empty string
            for ordinary DAG edges.
        case_column: Column written with the case id. Empty means "not part of
            any declared motif", which is what makes the acyclicity claim
            checkable by a reader who does not trust the generator.
        flag_column: Optional boolean column set True for motif edges and
            False for hard negatives and background.
        node_pool_fraction: Share of nodes eligible to carry motifs. A small
            pool concentrates motifs the way real networks reuse the same
            intermediaries.
    """

    name: str
    table: str
    node_table: str
    node_key: str
    from_column: str
    to_column: str
    rate: float = Field(default=0.01, ge=0.0, le=0.5)
    shares: Dict[str, float] = Field(
        default_factory=lambda: {"cycle": 0.4, "fan_out": 0.2, "fan_in": 0.2,
                                 "scatter_gather": 0.1, "chain": 0.1})
    benign_shares: Dict[str, float] = Field(default_factory=dict)
    benign_rate: float = Field(default=0.0, ge=0.0, le=0.5)
    label_column: str = "motif"
    case_column: str = "motif_case"
    flag_column: Optional[str] = None
    node_pool_fraction: float = Field(default=0.08, gt=0.0, le=1.0)
    description: Optional[str] = None

    @field_validator("shares", "benign_shares")
    @classmethod
    def _known_and_normalised(cls, v: Dict[str, float]) -> Dict[str, float]:
        if not v:
            return v
        unknown = set(v) - set(MOTIF_KINDS)
        if unknown:
            raise ValueError(
                f"unknown motif kind(s) {sorted(unknown)}; "
                f"choose from {sorted(MOTIF_KINDS)}")
        total = sum(v.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(
                f"motif shares must sum to 1.0, got {total:.6f}. A share that "
                f"does not sum to one is a specification nobody wrote.")
        return v


class RealismConfig(BaseModel):
    """
    Configuration for advanced realism features.

    All options are explicit and opt-in to preserve deterministic defaults.
    """

    row_planning: Literal["off", "heuristic", "custom"] = "off"
    row_planning_base_rows: Optional[int] = Field(default=None, gt=0)
    row_count_overrides: Dict[str, int] = Field(default_factory=dict)
    relationship_multipliers: Dict[str, float] = Field(default_factory=dict)
    coherence: Literal["off", "standard", "strict"] = "off"
    workflow_mode: Literal["off", "preset", "custom"] = "off"
    reports: List[Literal["privacy", "fidelity", "data_card"]] = Field(default_factory=list)
    text_mode: Literal["default", "realistic_catalog"] = "default"
    domain_hint: Optional[str] = None
    locale: Optional[str] = None
    era: Optional[str] = None
    asset_store_dir: Optional[str] = None
    # Path to a shareable capsule JSON (see misata.capsules). Its
    # vocabularies override built-in pools for matching semantic names.
    capsule_file: Optional[str] = None

    @field_validator("row_count_overrides")
    @classmethod
    def validate_row_count_overrides(cls, v: Dict[str, int]) -> Dict[str, int]:
        """Row count overrides must stay positive."""
        for table_name, row_count in v.items():
            if row_count <= 0:
                raise ValueError(f"Row count override for '{table_name}' must be > 0")
        return v

    @field_validator("relationship_multipliers")
    @classmethod
    def validate_relationship_multipliers(cls, v: Dict[str, float]) -> Dict[str, float]:
        """Relationship multipliers must stay positive."""
        for relationship, multiplier in v.items():
            if multiplier <= 0:
                raise ValueError(f"Relationship multiplier for '{relationship}' must be > 0")
        return v


class Process(BaseModel):
    """A process each case moves through, written out as an event log.

    Where a :class:`Lifecycle` says which states a row's history contains,
    a process says how the history unfolds: which step follows which, how
    often a case loops back (rework, retries, reopened tickets), and how long
    each step takes. It produces one row per event, the shape process-mining
    tools read (export with :func:`misata.experimental.to_xes`).

    It is a semi-Markov chain, simulated for every case at once with numpy,
    not a discrete-event engine: no queues or shared resources, so wait
    times do not depend on how busy the system is. What holds exactly:
    every case starts in ``initial``, only declared transitions occur, steps
    are numbered 1..n, timestamps never go backwards, the first event is at
    or after the case's ``start_column``, and every case ends in a terminal
    state or at ``max_steps``. Path frequencies and durations are drawn from
    the declared probabilities and dwell distributions (emergent, not exact).

    Example, support tickets with a reopen loop::

        Process(
            name="ticket_flow", cases_table="tickets", case_key="ticket_id",
            start_column="opened_at", initial="opened",
            transitions={
                "opened":   {"triaged": 1.0},
                "triaged":  {"resolved": 0.85, "escalated": 0.15},
                "escalated": {"resolved": 1.0},
                "resolved": {"closed": 0.9, "reopened": 0.1},
                "reopened": {"triaged": 1.0},
            },
            dwell={"opened": {"distribution": "lognormal", "mu": 0, "sigma": 0.8,
                              "unit": "hours"},
                   "escalated->resolved": {"distribution": "exponential",
                                           "scale": 2, "unit": "days"}},
            final_state_column="status",
        )

    Attributes:
        transitions: ``{state: {next_state: probability}}``. A state with no
            entry (``closed`` above) is terminal. Each row must sum to 1.
        dwell: time spent in a state before leaving it, keyed by ``state`` or,
            for one transition only, ``"state->next"`` (which wins). Each is
            ``{distribution: lognormal|exponential|gamma|uniform|fixed, ...,
            unit: seconds|minutes|hours|days}``; unspecified steps take
            lognormal(0, 1) hours.
        final_state_column: optional column on the cases table to overwrite
            with each case's last state, so the entity agrees with its log.
    """

    name: str
    cases_table: str
    case_key: str
    initial: str
    transitions: Dict[str, Dict[str, float]]
    dwell: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    start_column: Optional[str] = None
    start: str = "2024-01-01"
    end: str = "2024-12-31"
    max_steps: int = Field(default=25, ge=1)
    event_table: Optional[str] = None
    activity_column: str = "activity"
    time_column: str = "timestamp"
    step_column: str = "step"
    final_state_column: Optional[str] = None

    @model_validator(mode="after")
    def _check_machine(self) -> "Process":
        states = set(self.transitions) | {n for nxt in self.transitions.values() for n in nxt}
        if self.initial not in states:
            raise ValueError(f"process {self.name!r}: initial state {self.initial!r} "
                             f"is not in its transitions")
        for state, nxt in self.transitions.items():
            if not nxt:
                raise ValueError(f"process {self.name!r}: {state!r} has an empty "
                                 f"transition row; omit it to make it terminal")
            total = sum(float(p) for p in nxt.values())
            if any(float(p) < 0 for p in nxt.values()) or abs(total - 1.0) > 1e-6:
                raise ValueError(f"process {self.name!r}: probabilities out of "
                                 f"{state!r} sum to {total:g}, not 1")
        for key in self.dwell:
            src = key.split("->")[0].strip()
            if src not in states:
                raise ValueError(f"process {self.name!r}: dwell for unknown state {src!r}")
        if not any(s not in self.transitions for s in states):
            raise ValueError(f"process {self.name!r} has no terminal state; every case "
                             f"would run to max_steps")
        if self.event_table is None:
            self.event_table = f"{self.name}_events"
        return self


#: A window written as a duration: whole minutes, hours or days, in ASCII digits.
WINDOW_DURATION = re.compile(r"([0-9]+)(m|h|d)")


class WindowEvent(BaseModel):
    """The events a window label looks ahead to.

    Rows of ``table`` whose columns match ``where`` (equality for a scalar,
    membership for a list, as in a relationship's ``filters``) are events of
    the entity named in ``entity_key`` at the time in ``time_column``. With
    no ``where`` every row is an event.
    """

    model_config = ConfigDict(extra="forbid")

    table: str
    time_column: str
    entity_key: str
    where: Optional[Dict[str, Any]] = None


class WindowLabel(BaseModel):
    """A label that is 1 exactly when an event for the row's entity falls in a window ahead.

    For each row of ``table`` at time ``t``, ``label_column`` is 1 when some
    event of the same entity (``entity_key`` on the row, ``event.entity_key``
    on the event) falls in the closed interval ``[t, t + window]``, and 0
    otherwise; the event row itself is labelled. Churn within 30 days, fraud
    within a week and failure within 24 cycles are all this shape.

    The label is computed from the final timestamps, after every other pass,
    so it is exact by construction and certified by recomputing it in SQL.

    Attributes:
        table: Table receiving the label.
        time_column: The row's time: a number (a cycle, a step) or a date or
            datetime.
        entity_key: Column naming the row's entity.
        event: Where the events are and which rows count as one.
        window: How far ahead to look: a number in the time column's units,
            or a duration such as ``30m``, ``24h`` or ``7d`` for a date or
            datetime column.
        label_column: Column written with 1 or 0.
    """

    model_config = ConfigDict(extra="forbid")

    table: str
    time_column: str
    entity_key: str
    event: WindowEvent
    window: Union[int, float, str]
    label_column: str
    description: Optional[str] = None

    @field_validator("window", mode="before")
    @classmethod
    def validate_window(cls, v: Any) -> Any:
        """A window is a finite number or a duration of whole minutes, hours or days."""
        if isinstance(v, bool):
            raise ValueError("window is a number or a duration such as 24h, not a boolean")
        if isinstance(v, str) and not WINDOW_DURATION.fullmatch(v):
            raise ValueError(f"window {v!r} is neither a number nor a duration such as "
                             f"30m, 24h or 7d")
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError(f"window {v!r} is not a finite number")
        return v


class JoinBinding(BaseModel):
    """The column pairs that join two tables bound to a rule's join role.

    Each pair in ``keys`` is ``(from column, to column)``: a column of the
    table bound to the role's ``from`` table role and the matching column of
    the table bound to its ``to`` table role. Several pairs join on a
    composite key. The field is not called ``on`` because YAML 1.1 parsers
    read a bare ``on`` key as the boolean true.
    """

    model_config = ConfigDict(extra="forbid")

    keys: List[Tuple[str, str]] = Field(min_length=1)


class RuleBinding(BaseModel):
    """A domain rule bound to a dataset by role.

    ``roles`` maps each of the rule's roles to a table name, a column name or,
    for a join role, a ``JoinBinding``. ``params`` overrides the rule's
    parameter defaults. ``version``, when set, pins the rule version the
    binding was written against, so a rule whose meaning has since changed is
    refused rather than silently certified under its new meaning. ``source``
    records how the binding arose: written in the schema, contributed by a
    template, or implied by a declaration that already enforces the rule.
    """

    model_config = ConfigDict(extra="forbid")

    rule: str
    version: Optional[int] = None
    roles: Dict[str, Union[str, JoinBinding]] = Field(default_factory=dict)
    params: Dict[str, Any] = Field(default_factory=dict)
    source: Literal["declared", "template", "implied"] = "declared"


def authored_rule_binding(raw: Any) -> RuleBinding:
    """A rule binding as written in a schema document, from a mapping or a built binding.

    ``implied`` marks a binding Misata derives from a declaration that already
    enforces the rule, so a document that declares one is refused: it would
    record as computed a binding nobody computed.
    """
    binding = raw if isinstance(raw, RuleBinding) else RuleBinding(**raw)
    if binding.source == "implied":
        raise ValueError(f"rule binding {binding.rule!r} has source 'implied': implied "
                         f"bindings are computed, not declared; write 'declared' or "
                         f"'template', or leave source out")
    return binding


def _unset_sensor_bounds(degradation: Degradation) -> dict[int, set[str]]:
    """Each response's unset ``floor`` and ``ceiling``, in pydantic ``exclude`` form.

    Left out of :meth:`SchemaConfig.spec_json`, so a degradation declaring
    neither digests as it did before they existed.
    """
    unset = {index: {name for name in ("floor", "ceiling") if getattr(response, name) is None}
             for index, response in enumerate(degradation.responses)}
    return {index: names for index, names in unset.items() if names}


def _unset_lifecycle_fields(lifecycle: Lifecycle) -> dict[str, Any]:
    """The fields of ``lifecycle`` holding their defaults, in pydantic ``exclude`` form.

    Left out of :meth:`SchemaConfig.spec_json`, so a lifecycle declaring
    none of them digests as it did before they existed.
    """
    unset: dict[str, Any] = {}
    if lifecycle.end is None:
        unset["end"] = True
    if lifecycle.overrun == "compress":
        unset["overrun"] = True
    plain = {index: {"duration": True} for index, state in enumerate(lifecycle.states)
             if state.duration is None}
    if plain:
        unset["states"] = plain
    return unset


#: Versions of the ``misata.yaml`` format this release reads. A document
#: states its version with ``spec_version``; one that states none is version 1.
SUPPORTED_SPEC_VERSIONS: Tuple[int, ...] = (1,)


def check_spec_version(value: Any) -> int:
    """``value`` as a supported format version.

    Raises:
        SchemaValidationError: ``value`` is not the integer of a supported version.
    """
    from misata.errors import SchemaValidationError

    if isinstance(value, int) and not isinstance(value, bool) and value in SUPPORTED_SPEC_VERSIONS:
        return value
    supported = ", ".join(str(v) for v in SUPPORTED_SPEC_VERSIONS)
    raise SchemaValidationError(
        f"spec_version {value!r} is not supported; this release of Misata reads "
        f"spec_version {supported}.",
        field="spec_version", value=value,
        suggestion="upgrade Misata, or write the file in a supported version")


class SchemaConfig(BaseModel):
    """
    Complete configuration for synthetic data generation.

    This is the root configuration object that defines all tables,
    columns, relationships, and scenario events.

    Attributes:
        name: Name of the dataset/scenario
        description: Description of what this data represents
        tables: List of tables to generate
        columns: Mapping of table names to their column definitions
        relationships: List of inter-table relationships
        events: List of scenario events to apply
        outcome_curves: List of temporal patterns for constrained generation
        noise_config: Optional noise injection rules
        realism: Optional advanced realism planning and reporting rules
        seed: Random seed for reproducibility
        spec_version: Version of the misata.yaml format the schema is written in
    """

    name: str
    description: Optional[str] = None
    domain: Optional[str] = None  # e.g. "saas", "ecommerce", "fintech" — drives domain priors
    tables: List[Table]
    columns: Dict[str, List[Column]]
    relationships: List[Relationship] = Field(default_factory=list)
    events: List[ScenarioEvent] = Field(default_factory=list)
    outcome_curves: List[OutcomeCurve] = Field(default_factory=list)
    rate_curves: List[RateCurve] = Field(default_factory=list)
    group_shares: List[GroupShares] = Field(default_factory=list)
    waterfalls: List[WaterfallIdentity] = Field(default_factory=list)
    stock_flows: List[StockFlowIdentity] = Field(default_factory=list)
    degradations: List[Degradation] = Field(default_factory=list)
    lifecycles: List[Lifecycle] = Field(default_factory=list)
    retention: List[CohortRetention] = Field(default_factory=list)
    missingness: List[Missingness] = Field(default_factory=list)
    late_arrivals: List[LateArrival] = Field(default_factory=list)
    time_grids: List[TimeGrid] = Field(default_factory=list)
    no_overlap: List[NoOverlap] = Field(default_factory=list)
    capacity: List[Capacity] = Field(default_factory=list)
    duplicates: List[Duplicates] = Field(default_factory=list)
    event_logs: List[EventLog] = Field(default_factory=list)
    processes: List[Process] = Field(default_factory=list)
    outliers: List[Outliers] = Field(default_factory=list)
    typos: List[Typos] = Field(default_factory=list)
    bitemporal: List[Bitemporal] = Field(default_factory=list)
    dag_edges: List[DagEdges] = Field(default_factory=list)
    closures: List[TransitiveClosure] = Field(default_factory=list)
    graph_motifs: List[GraphMotifs] = Field(default_factory=list)
    joint_distributions: List[JointDistribution] = Field(default_factory=list)
    window_labels: List[WindowLabel] = Field(default_factory=list)
    rules: List[RuleBinding] = Field(
        default_factory=list,
        description=(
            "Named domain rules bound to this schema's tables and columns by "
            "role. Each is refused before generation when it does not fit the "
            "schema, audited on the generated rows and certified by name."
        ),
    )
    generation_mode: Literal["legacy", "anchored"] = Field(
        default="anchored",
        description=(
            "\"anchored\" (default) derives an independent RNG stream per "
            "column and per pass, so schema edits change only what they touch "
            "(adding a column leaves every other column byte-identical). "
            "\"legacy\" is the old sequential stream; bytes differ between "
            "modes for the same seed."
        ),
    )
    noise_config: Optional[NoiseConfig] = None
    # A use-case preset (demo, test, load, ml, eval) applied when generation
    # starts; see misata.presets.
    preset: Optional[str] = None
    realism: Optional[RealismConfig] = None
    seed: Optional[int] = None
    spec_version: int = Field(
        default=1,
        description="The version of the misata.yaml format the schema is written in.",
    )
    vocabularies: Optional[Dict[str, List[str]]] = Field(
        default=None,
        description=(
            "Mini-capsule: column-name → list of real domain values, spent once "
            "at schema design time (typically by the LLM for niche domains). "
            "Merged into the generation capsule so open-ended text columns draw "
            "from real vocabulary instead of structural filler."
        ),
    )
    ddl: Optional[str] = Field(
        default=None,
        description=(
            "The SQL DDL the schema was read from. Seeding with create=True "
            "runs it verbatim, so the database gets the author's keys, CHECKs "
            "and types rather than a reconstruction."
        ),
    )
    _report: Any = PrivateAttr(default=None)

    @property
    def report(self) -> Any:
        """What could not be translated from the DDL or database this schema was read from.

        A :class:`misata.sqlcheck.SchemaReport`. A schema carrying ``ddl``
        reads it from that DDL; one declared directly has nothing to translate.
        """
        if self._report is None:
            if self.ddl:
                from misata.ddl import ddl_report

                self._report = ddl_report(self.ddl)
            else:
                from misata.sqlcheck import SchemaReport

                self._report = SchemaReport()
        return self._report

    @report.setter
    def report(self, value: Any) -> None:
        self._report = value

    @field_validator("spec_version", mode="before")
    @classmethod
    def _supported_spec_version(cls, v: Any) -> int:
        return check_spec_version(v)

    @field_validator("columns")
    @classmethod
    def validate_columns(cls, v: Dict[str, List[Column]], info: Any) -> Dict[str, List[Column]]:
        """Ensure all tables have column definitions, inferring reference-table columns when needed."""
        tables = info.data.get("tables", [])
        normalized = dict(v)

        for table in tables:
            if table.name in normalized and normalized[table.name]:
                continue

            if table.is_reference and table.inline_data:
                first_row = table.inline_data[0]
                inferred_columns = []
                for column_name, value in first_row.items():
                    if isinstance(value, bool):
                        column_type = "boolean"
                    elif isinstance(value, int):
                        column_type = "int"
                    elif isinstance(value, float):
                        column_type = "float"
                    else:
                        column_type = "text"
                    inferred_columns.append(
                        Column(
                            name=column_name,
                            type=column_type,
                            distribution_params={},
                        )
                    )
                normalized[table.name] = inferred_columns
                continue

            raise ValueError(f"Table '{table.name}' has no column definitions")

        return normalized

    @field_validator("relationships")
    @classmethod
    def validate_relationships(cls, v: List[Relationship], info: Any) -> List[Relationship]:
        """Ensure relationship references exist."""
        tables = info.data.get("tables", [])
        table_names = {t.name for t in tables}

        for rel in v:
            if rel.parent_table not in table_names:
                raise ValueError(f"Parent table '{rel.parent_table}' not found in schema")
            if rel.child_table not in table_names:
                raise ValueError(f"Child table '{rel.child_table}' not found in schema")

        return v

    @field_validator("rules")
    @classmethod
    def validate_rules(cls, v: List[RuleBinding]) -> List[RuleBinding]:
        """Hold every binding to what a schema may declare, however the schema was built.

        Implied bindings are computed from declarations on demand and never
        stored, so one built through the Python API is refused as it is in a
        schema document. One placed past validation, through
        ``model_copy(update=...)`` or by appending to ``rules``, is refused
        when the rules compile, before any row is generated.
        """
        return [authored_rule_binding(binding) for binding in v]

    @model_validator(mode="after")
    def _child_keys_are_foreign_keys(self) -> "SchemaConfig":
        """A relationship's child column holds its parent's keys.

        Declared as a plain ``int`` or ``text`` column, it would otherwise be
        generated from that type's own distribution and point at no parent,
        so the relationship would be ignored without a word. A column that
        computes its keys with a ``formula`` (a deal's company read off its
        contact, ``@contacts.company_id``) keeps it.
        """
        for rel in self.relationships:
            columns = self.columns.get(rel.child_table) or []
            for i, col in enumerate(columns):
                if (col.name == rel.child_key and col.type in ("int", "text")
                        and "formula" not in (col.distribution_params or {})):
                    columns[i] = Column(name=col.name, type="foreign_key",
                                        nullable=col.nullable, unique=col.unique,
                                        semantic=col.semantic, description=col.description)
        return self

    @model_validator(mode="after")
    def _clock_words_name_a_day(self) -> "SchemaConfig":
        """A window declared to end "today" or "now" ends on the table's declared day.

        pandas reads those words from the wall clock, which would give the
        same schema and seed different rows on different days; they are
        resolved once here, so generation, feasibility and the certificate
        read the same day (:func:`misata.clock.resolve_clock_words`).
        """
        from misata.clock import resolve_clock_words

        resolve_clock_words(self.columns)
        return self

    def spec_json(self) -> str:
        """The schema as JSON, the text its spec digests are computed over.

        ``spec_version`` is left out at version 1; ``rules``,
        ``window_labels`` and ``ddl`` while empty; a relationship's ``max_children``,
        ``min_children_when`` and ``first_child``, a lifecycle's ``end``,
        ``overrun`` and state ``duration``, and a sensor response's ``floor``
        and ``ceiling`` while unset; and a stock flow's sourced-ledger fields
        while they hold their defaults. A schema that declares none of them
        digests exactly as it did before they existed.
        """
        exclude: dict[str, Any] = {name: True for name in ("rules", "window_labels", "ddl")
                                   if not getattr(self, name)}
        if self.spec_version == SUPPORTED_SPEC_VERSIONS[0]:
            exclude["spec_version"] = True
        unconditional = {index: unset_fields for index, rel in enumerate(self.relationships)
                         if (unset_fields := {name for name in ("max_children",
                                                                "min_children_when",
                                                                "first_child")
                                              if getattr(rel, name) is None})}
        if unconditional:
            exclude["relationships"] = unconditional
        unset = {index: fields for index, lifecycle in enumerate(self.lifecycles)
                 if (fields := _unset_lifecycle_fields(lifecycle))}
        if unset:
            exclude["lifecycles"] = unset
        defaults = {name: StockFlowIdentity.model_fields[name].get_default(
            call_default_factory=True) for name in SOURCED_STOCK_FLOW_FIELDS}
        simulated = {index: {name for name, value in defaults.items()
                             if getattr(flow, name) == value}
                     for index, flow in enumerate(self.stock_flows) if not flow.sourced}
        simulated = {index: names for index, names in simulated.items() if names}
        if simulated:
            exclude["stock_flows"] = simulated
        unbounded = {index: {"responses": responses}
                     for index, degradation in enumerate(self.degradations)
                     if (responses := _unset_sensor_bounds(degradation))}
        if unbounded:
            exclude["degradations"] = unbounded
        text: str = self.model_dump_json(exclude=exclude or None)
        return text

    def get_table(self, name: str) -> Optional[Table]:
        """Get a table by name."""
        for table in self.tables:
            if table.name == name:
                return table
        return None

    def get_columns(self, table_name: str) -> List[Column]:
        """Get columns for a specific table."""
        return self.columns.get(table_name, [])

    def summary(self) -> str:
        """Return a concise human-readable overview of this schema.

        Useful for quick inspection in notebooks and REPLs::

            >>> schema = parser.parse("A SaaS with 5k users")
            >>> print(schema.summary())
        """
        lines = [
            f"Schema: {self.name}",
            f"Domain: {self.domain or 'unspecified'}",
            f"Tables: {len(self.tables)}",
        ]
        total_rows = sum(t.row_count or 0 for t in self.tables)
        lines.append(f"Total rows: {total_rows:,}")
        lines.append("")

        col_w = max((len(t.name) for t in self.tables), default=5) + 2
        lines.append(f"  {'Table':<{col_w}} {'Rows':>8}  Columns")
        lines.append(f"  {'-' * col_w} {'-' * 8}  -------")
        for table in self.tables:
            cols = self.get_columns(table.name)
            col_names = ", ".join(c.name for c in cols[:5])
            if len(cols) > 5:
                col_names += f" … (+{len(cols) - 5} more)"
            rows_str = f"{table.row_count:,}" if table.row_count else "ref"
            lines.append(f"  {table.name:<{col_w}} {rows_str:>8}  {col_names}")

        if self.relationships:
            lines.append("")
            lines.append(f"  Relationships ({len(self.relationships)}):")
            for r in self.relationships:
                lines.append(f"    {r.parent_table}.{r.parent_key} → {r.child_table}.{r.child_key}")

        if self.outcome_curves:
            lines.append("")
            lines.append(f"  Outcome curves ({len(self.outcome_curves)}):")
            for c in self.outcome_curves:
                lines.append(f"    {c.table}.{c.column} over {c.time_column}")

        return "\n".join(lines)
