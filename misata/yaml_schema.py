"""
First-class YAML schema format for Misata.

Define your dataset as a plain YAML file, commit it to git, and regenerate
data with a single command.  More readable than Synth's JSON schemas, more
powerful than syda's YAML (no LLM required).

Quickstart::

    # 1. Scaffold a schema file
    misata init

    # 2. Edit misata.yaml to match your domain

    # 3. Generate data
    misata generate
    # → generates data/  with one CSV per table

Python API::

    import misata

    schema = misata.load_schema("misata.yaml")
    tables = misata.generate_from_schema(schema)

    # Round-trip: save any SchemaConfig back to YAML
    misata.experimental.save_yaml_schema(schema, "misata.yaml")
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Type, TypeVar, Union, get_args


import yaml

from misata.compat import _table_correlations, resolve_column_type
from misata.schema import (
    Column,
    Constraint,
    Degradation,
    SensorResponse,
    GroupShares,
    SCD2Config,
    StockFlowIdentity,
    NoiseConfig,
    OutcomeCurve,
    RateCurve,
    RealismConfig,
    Relationship,
    SUPPORTED_SPEC_VERSIONS,
    RuleBinding,
    ScenarioEvent,
    SchemaConfig,
    Table,
    WaterfallIdentity,
    authored_rule_binding,
    check_spec_version,
)
from misata.errors import SchemaValidationError
from misata.exceptions import ConformanceWarning, warn
from misata.format_keys import (
    check_document,
    column_keys,
    model_problems,
    refuse,
    relationship_keys,
    unknown_key_message,
)


# ---------------------------------------------------------------------------
# Template — written by `misata init` with no flags
# ---------------------------------------------------------------------------

MISATA_YAML_TEMPLATE = """\
# yaml-language-server: $schema=https://raw.githubusercontent.com/rasinmuhammed/misata/main/schema/misata.schema.json
# misata.yaml — synthetic data schema
# Run `misata generate` to produce data from this file.
# Commit this file to git so your whole team can regenerate the same dataset.
#
# Docs: https://github.com/rasinmuhammed/misata

name: My Dataset
domain: generic       # saas | ecommerce | fintech | healthcare | logistics | marketplace
seed: 42
rows: 1000            # default row count for every table (override per table)

# ── Tables ────────────────────────────────────────────────────────────────────
tables:
  users:
    rows: 1000
    description: "Registered users"
    columns:
      user_id:
        type: int
        unique: true
        min: 1
        max: 9999999
      email:
        type: text
        text_type: email    # email | name | company | phone | url | address | uuid
        unique: true
      full_name:
        type: text
        text_type: name
      country:
        type: categorical
        choices: [United States, United Kingdom, Canada, Germany, France]
        probabilities: [0.45, 0.20, 0.15, 0.12, 0.08]
      plan:
        type: categorical
        choices: [free, pro, enterprise]
        probabilities: [0.60, 0.30, 0.10]
      signup_date:
        type: date
        start: "2022-01-01"
        end: "2024-12-31"
      churned:
        type: boolean

  orders:
    rows: 5000
    description: "Purchase orders"
    columns:
      order_id:
        type: int
        unique: true
      user_id:
        type: foreign_key     # resolved via relationships below
      amount:
        type: float
        min: 5.0
        max: 500.0
        distribution: lognormal
      status:
        type: categorical
        choices: [pending, completed, cancelled, refunded]
        probabilities: [0.10, 0.75, 0.10, 0.05]
      placed_at:
        type: datetime
        start: "2022-01-01"
        end: "2024-12-31"

# ── Relationships (FK integrity) ──────────────────────────────────────────────
relationships:
  - "users.user_id → orders.user_id"

# ── Business-rule constraints ─────────────────────────────────────────────────
# constraints:
#   - name: unique_order_per_user_per_day
#     type: unique_combination
#     group_by: [user_id, placed_at]
#
#   - name: price_above_cost
#     type: inequality
#     column_a: price
#     operator: ">"
#     column_b: cost
#
#   - name: discount_in_bounds
#     type: col_range
#     column: discount
#     low_column: min_discount
#     high_column: max_discount

# ── Scenario events ───────────────────────────────────────────────────────────
# events:
#   - name: holiday_revenue_boost
#     table: orders
#     column: amount
#     condition: "placed_at >= '2024-11-01' and placed_at <= '2024-12-31'"
#     modifier_type: multiply
#     modifier_value: 1.5

# ── Outcome curves (hit exact aggregate targets) ────────────────────────────
# outcome_curves:
#   - table: orders
#     column: amount
#     time_column: order_date
#     time_unit: month           # day | week | month | quarter
#     pattern_type: growth       # growth | seasonal | decline | flat
#     avg_transaction_value: 75  # used to plan row counts (paper §3.1)
#     concentration: 2.0         # Dirichlet α — controls per-row dispersion (§3.2)
#     start_date: "2024-01-01"   # override start date inferred from time_column
#     intra_period_pattern: uniform   # uniform | weekday_heavy | weekend_heavy
#     curve_points:
#       - {period: "2024-01", value: 10000}   # exact monthly aggregate target
#       - {period: "2024-06", value: 45000}
#       - {period: "2024-12", value: 120000}
#
# ── Rate curves (hit exact per-period rate targets) ──────────────────────────
# rate_curves:
#   - table: transactions
#     column: is_fraud
#     time_column: transaction_date
#     time_unit: quarter         # day | week | month | quarter
#     true_value: true           # value counted as the positive class
#     interpolate: true          # linearly interpolate rates between anchors
#     rate_points:
#       - {period: "2024-01", rate: 0.02}   # 2% fraud rate in January
#       - {period: "2024-06", rate: 0.04}   # 4% by June
#       - {period: "2024-12", rate: 0.05}   # 5% by December
"""


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

# Keys the column parser consumes itself. Everything else a user writes on a
# column is carried into `distribution_params` for the engine to read.
_STRUCTURAL_COLUMN_KEYS = frozenset({
    "type", "unique", "nullable", "description", "primary_key",
    "choices", "probabilities", "start", "end", "text_type", "distribution",
})


def _parse_relationship(raw: Union[str, Dict[str, Any]]) -> Relationship:
    """Accept both shorthand string and dict form."""
    if isinstance(raw, str):
        # "parent_table.parent_col → child_table.child_col"
        # also handle ASCII arrow "->"
        arrow = "→" if "→" in raw else "->"
        parts = raw.split(arrow)
        if len(parts) != 2:
            raise ValueError(
                f"Relationship string must be 'parent.col → child.col', got: {raw!r}"
            )
        lhs, rhs = parts[0].strip(), parts[1].strip()
        p_table, p_col = lhs.rsplit(".", 1)
        c_table, c_col = rhs.rsplit(".", 1)
        return Relationship(
            parent_table=p_table.strip(),
            parent_key=p_col.strip(),
            child_table=c_table.strip(),
            child_key=c_col.strip(),
        )
    # Dict form, in either spelling: the short `parent`/`child_col` names or
    # the model's own `parent_table`/`child_key`.
    parent = raw.get("parent") or raw.get("parent_table")
    child = raw.get("child") or raw.get("child_table")
    if not parent or not child:
        raise ValueError(
            "Relationship needs a parent and a child table. Use "
            "{parent_table: orders, child_table: order_items, "
            "parent_key: order_id, child_key: order_id}; got: "
            f"{sorted(raw)}"
        )
    fields = {k: v for k, v in raw.items()
              if k in Relationship.model_fields and v is not None}
    unknown = sorted(set(raw) - relationship_keys())
    if unknown:
        raise ValueError(f"relationship {parent} -> {child} has unknown field(s) {unknown}")
    # `parent: orders.order_id` names the key the way the arrow shorthand does.
    parent, _, parent_col = str(parent).partition(".")
    child, _, child_col = str(child).partition(".")
    fields.update(
        parent_table=parent,
        parent_key=raw.get("parent_col") or raw.get("parent_key") or parent_col or "id",
        child_table=child,
        child_key=(raw.get("child_col") or raw.get("child_key") or child_col
                   or f"{parent}_id"),
    )
    if "temporal" in raw:
        fields["temporal_constraint"] = bool(raw["temporal"])
    return Relationship(**fields)


def _parse_column(col_name: str, col_def: Dict[str, Any],
                  row_count: Optional[int] = None) -> Column:
    """Map a YAML column definition to a Misata Column."""
    raw_type = str(col_def.get("type", "text")).lower()
    misata_type = resolve_column_type(raw_type, where=f"column {col_name!r}")

    # FK declared via relationships — column just needs type="foreign_key"
    if raw_type == "foreign_key" or misata_type == "foreign_key":
        # Keep everything written next to the foreign key, not just its name.
        # `unique: true` matters most: it says the relationship is one-to-one,
        # so the key is drawn without replacement and the database's own unique
        # index accepts the insert. `references` and `nullable` carry through
        # the same way.
        fk_params = {k: v for k, v in col_def.items()
                     if k not in _STRUCTURAL_COLUMN_KEYS and v is not None}
        return Column(
            name=col_name,
            type="foreign_key",
            distribution_params=fk_params,
            nullable=bool(col_def.get("nullable", True)),
            unique=bool(col_def.get("unique", False)),
            description=col_def.get("description") or None,
        )

    # Categorical from choices
    choices = col_def.get("choices")
    if choices and isinstance(choices, list) and misata_type in ("text", "int", "float"):
        misata_type = "categorical"

    params: Dict[str, Any] = {}

    if misata_type == "categorical":
        params["choices"] = [str(c) for c in (choices or ["Unknown"])]
        probs = col_def.get("probabilities")
        if probs:
            params["probabilities"] = list(probs)

    elif misata_type in ("int", "float"):
        for k in ("min", "max", "decimals"):
            if col_def.get(k) is not None:
                params[k] = col_def[k]
        if col_def.get("distribution"):
            params["distribution"] = col_def["distribution"]

    elif misata_type == "text":
        if col_def.get("text_type"):
            params["text_type"] = col_def["text_type"]

    elif misata_type in ("date", "datetime"):
        params["start"] = col_def.get("start", "2020-01-01")
        params["end"] = col_def.get("end", "2024-12-31")

    # Every other column key is a parameter the engine reads from
    # `distribution_params` (`null_rate`, `pattern`, `templates`, `quantiles`
    # and the rest). The document check has already refused any key the
    # published schema does not list, so each one is carried through as written.
    for k, v in col_def.items():
        if k not in _STRUCTURAL_COLUMN_KEYS and v is not None:
            params.setdefault(k, v)

    # A primary key is unique, never null, and drawn from a range wide enough
    # to stay unique; the dict loader reads `primary_key` the same way.
    is_pk = bool(col_def.get("primary_key", False))
    if is_pk:
        params.pop("primary_key", None)
        # Unless the author asked for a specific shape, a key is drawn
        # uniformly from a range wide enough that uniqueness is not a fight.
        # The default normal distribution over a narrow range made the engine
        # widen it and warn on every run.
        if "distribution" not in col_def:
            params.pop("_distribution_is_default", None)
            params["distribution"] = "uniform"
            params.setdefault("min", 1)
            # Bounded by the table, so a twenty row dimension gets keys 1..20
            # rather than a surrogate key of 1,660,996. The dict path does the
            # same, and a parity test holds the two doors together.
            upper = int(row_count) if isinstance(row_count, int) and row_count > 0 else 2_000_000
            params.setdefault("max", max(upper, 1))

    return Column(
        name=col_name,
        type=misata_type,  # type: ignore[arg-type]
        distribution_params=params,
        nullable=False if is_pk else bool(col_def.get("nullable", True)),
        unique=is_pk or bool(col_def.get("unique", False)),
        description=col_def.get("description") or None,
    )


def _parse_constraint(raw: Dict[str, Any]) -> Constraint:
    """A constraint with every field its model defines.

    ``table`` is accepted as routing for top-level constraints. Any other key
    the model does not define is refused, so a misspelt field fails loudly
    instead of loading as None.
    """
    known = set(Constraint.model_fields)
    # `table` is routing, consumed by the caller to decide which table the
    # constraint attaches to, and is not a field of the constraint itself.
    routing = {"table"}
    unknown = sorted(set(raw) - known - routing)
    if unknown:
        raise ValueError(
            f"constraint {raw.get('name', '<unnamed>')!r} has unknown field(s) "
            f"{unknown}. Valid fields: {sorted(known)}")

    fields = {k: v for k, v in raw.items() if k in known}
    fields.setdefault("name", "unnamed")
    fields.setdefault("action", "cap")
    if "group_by" in fields:
        fields["group_by"] = list(fields["group_by"] or [])
    return Constraint(**fields)


_Model = TypeVar("_Model")


def _model_from(model: Type[_Model], raw: Dict[str, Any], what: str) -> _Model:
    """``model(**raw)``, refusing keys the model does not define.

    Every field the model has is read, so a declaration written to YAML loads
    back whole; an unknown key is a typo the author needs to hear about.
    """
    fields = set(getattr(model, "model_fields"))
    unknown = sorted(set(raw) - fields)
    if unknown:
        raise ValueError(f"{what} has unknown field(s) {unknown}. "
                         f"Valid fields: {sorted(fields)}")
    return model(**raw)


def _parse_event(raw: Dict[str, Any]) -> ScenarioEvent:
    return _model_from(ScenarioEvent, raw, f"event {raw.get('name', '<unnamed>')!r}")


def _parse_curve(raw: Dict[str, Any]) -> OutcomeCurve:
    return _model_from(OutcomeCurve, raw,
                       f"outcome curve on {raw.get('table')}.{raw.get('column')}")


def _parse_rate_curve(raw: Dict[str, Any]) -> RateCurve:
    return _model_from(RateCurve, raw,
                       f"rate curve on {raw.get('table')}.{raw.get('column')}")


def _parse_rule_binding(raw: Any) -> RuleBinding:
    if not isinstance(raw, dict):
        raise ValueError(f"a rule binding is a mapping with 'rule' and 'roles', got {raw!r}")
    return authored_rule_binding(
        _model_from(RuleBinding, raw, f"rule binding {raw.get('rule', '<unnamed>')!r}"))


def _parse_table(table_name: str, tdef: Dict[str, Any],
                 default_rows: int) -> Tuple[Table, List[Column]]:
    """A table block as its :class:`Table` and columns.

    Rows given under ``inline_data`` are the table's rows as written, so they
    set its row count unless ``rows`` states one, and mark it a reference table.
    """
    inline = tdef.get("inline_data") or None
    t_rows = int(tdef.get("rows", len(inline) if inline else default_rows))
    scd2 = SCD2Config(**tdef["scd2"]) if isinstance(tdef.get("scd2"), dict) else None
    table = Table(name=table_name, row_count=t_rows, description=tdef.get("description"),
                  scd2=scd2, is_reference=bool(tdef.get("is_reference") or inline),
                  inline_data=inline,
                  correlations=_table_correlations({"__correlations__": tdef.get("correlations")}))
    if "rows" not in tdef and not inline:
        # The schema-wide default, not a count this table declares.
        table.model_fields_set.discard("row_count")
    col_defs: Dict[str, Any] = tdef.get("columns", {})
    columns = [_parse_column(col_name, (cdef or {}), row_count=t_rows)
               for col_name, cdef in col_defs.items()]
    return table, columns


def _table_scoped_declarations() -> Tuple[str, ...]:
    """The declaration keys a table block may carry: those whose entries name a table."""
    scoped = []
    for key in _DECLARATION_KEYS:
        (model,) = get_args(SchemaConfig.model_fields[key].annotation)
        if "table" in model.model_fields:
            scoped.append(key)
    return tuple(scoped)


def _hoist_table_declarations(raw: Dict[str, Any]) -> Dict[str, Any]:
    """``raw`` with every declaration written inside a table block moved to the top level.

    A nested entry that does not name its table takes the enclosing one, so a
    declaration reads the same wherever it is written. ``raw`` is returned
    unchanged when no table nests a declaration.
    """
    tables = raw.get("tables")
    if not isinstance(tables, dict):
        return raw
    nested: Dict[str, List[Any]] = {}
    blocks: Dict[str, Any] = {}
    for table_name, tdef in tables.items():
        keys = [k for k in _TABLE_SCOPED_DECLARATIONS
                if isinstance(tdef, dict) and k in tdef]
        if not keys:
            blocks[table_name] = tdef
            continue
        blocks[table_name] = {k: v for k, v in tdef.items() if k not in keys}
        for key in keys:
            nested.setdefault(key, []).extend(
                {"table": table_name, **entry} if isinstance(entry, dict) else entry
                for entry in tdef[key] or [])
    if not nested:
        return raw
    hoisted = {**raw, "tables": blocks}
    for key, entries in nested.items():
        hoisted[key] = [*(raw.get(key) or []), *entries]
    return hoisted


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def load_yaml_schema(
    path: Union[str, Path],
    rows: int = 1000,
    seed: Optional[int] = 42,
) -> SchemaConfig:
    """Load a ``misata.yaml`` schema file into a :class:`~misata.schema.SchemaConfig`.

    Args:
        path: Path to the YAML file.
        rows: Default row count when the file omits it.
        seed: Default seed when the file omits it.

    Returns:
        :class:`~misata.schema.SchemaConfig` ready for
        :func:`~misata.generate_from_schema`.

    Example::

        schema = load_yaml_schema("misata.yaml")
        tables = misata.generate_from_schema(schema)
    """
    path = Path(path).expanduser()
    raw: Dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return _schema_from_yaml(raw, name=path.stem, source=path.name, rows=rows, seed=seed)


def _schema_from_yaml(
    raw: Dict[str, Any],
    *,
    name: str,
    source: str,
    rows: int = 1000,
    seed: Optional[int] = 42,
) -> SchemaConfig:
    """A :class:`SchemaConfig` from the ``misata.yaml`` mapping (``tables`` keyed by name).

    ``name`` is used when the mapping has none; ``source`` names where the
    mapping came from in warnings about declarations that were skipped.
    """
    spec_version = check_spec_version(raw.get("spec_version", SUPPORTED_SPEC_VERSIONS[0]))
    raw = check_document(raw, source=source)
    name = raw.get("name", name)
    generation_mode = raw.get("generation_mode", "anchored")
    domain = raw.get("domain")
    file_seed = raw.get("seed", seed)
    default_rows = int(raw.get("rows", rows))

    # Tables + columns
    raw = _hoist_table_declarations(raw)
    tables_raw: Dict[str, Any] = raw.get("tables", {})
    tables: List[Table] = []
    columns_map: Dict[str, List[Column]] = {}

    # Collect per-table constraints from inline table blocks
    _table_constraints: Dict[str, List[Constraint]] = {}

    for table_name, tdef in tables_raw.items():
        tdef = tdef or {}
        table, columns_map[table_name] = _parse_table(table_name, tdef, default_rows)
        tables.append(table)

        # Per-table constraints declared inside the table block
        for c_raw in (tdef.get("constraints") or []):
            _table_constraints.setdefault(table_name, []).append(_parse_constraint(c_raw))

    # Relationships
    relationships = [
        _parse_relationship(r) for r in (raw.get("relationships") or [])
    ]
    # A foreign key column that names what it references
    # (`references: customers.customer_id`) declares its relationship.
    declared = {(r.child_table, r.child_key) for r in relationships}
    for t_name, cols in columns_map.items():
        for col in cols:
            ref = (col.distribution_params or {}).get("references") \
                if col.type == "foreign_key" else None
            if (isinstance(ref, str) and "." in ref
                    and (t_name, col.name) not in declared):
                parent, key = ref.split(".", 1)
                relationships.append(Relationship(
                    parent_table=parent, child_table=t_name,
                    parent_key=key, child_key=col.name))

    # Top-level constraints — must have an explicit `table:` field, or we attach
    # to the first table as a last-resort fallback.
    for c_raw in (raw.get("constraints") or []):
        c_obj = _parse_constraint(c_raw)
        target = c_raw.get("table") or (tables[0].name if tables else "unknown")
        _table_constraints.setdefault(target, []).append(c_obj)

    # Apply accumulated constraints to Table objects
    for table in tables:
        if table.name in _table_constraints:
            table.constraints = _table_constraints[table.name]

    # Events
    events = [_parse_event(e) for e in (raw.get("events") or [])]

    # Outcome curves
    outcome_curves = [_parse_curve(c) for c in (raw.get("outcome_curves") or [])]

    # Rate curves
    rate_curves = [_parse_rate_curve(c) for c in (raw.get("rate_curves") or [])]

    # Units that wear out. The failure time is declared; damage and remaining
    # useful life follow from it, so the label is exact rather than annotated.
    degradations = []
    for spec_raw in (raw.get("degradations") or []):
        spec_raw = dict(spec_raw)
        spec_raw["responses"] = [
            SensorResponse(**r) for r in (spec_raw.get("responses") or [])
        ]
        degradations.append(Degradation(**spec_raw))

    # Exact group shares ("Electronics is 40% of revenue")
    group_shares = [GroupShares(**g) for g in (raw.get("group_shares") or [])]

    # Waterfall identities (declared per-period balances)
    waterfalls = [WaterfallIdentity(**w) for w in (raw.get("waterfalls") or [])]

    # Stock-flow identities
    stock_flows = [StockFlowIdentity(**s) for s in (raw.get("stock_flows") or [])]

    # The schema-level declarations. This loader handles the documented
    # `tables: {name: {...}}` YAML form and is a separate path from
    # `compat.from_dict_schema`, so both must read every declaration. One table,
    # so the next declaration is one line rather than another branch.
    from misata.schema import (Bitemporal, CohortRetention, DagEdges,
                               Duplicates, EventLog, GraphMotifs,
                               JointDistribution, LateArrival, Lifecycle,
                               Missingness, NoOverlap, Capacity, Outliers,
                               Process, TimeGrid, TransitiveClosure, Typos,
                               WindowLabel)
    _declared: Dict[str, List[Any]] = {}
    for key, model in (("lifecycles", Lifecycle),
                       ("retention", CohortRetention),
                       ("missingness", Missingness),
                       ("late_arrivals", LateArrival),
                       ("time_grids", TimeGrid),
                       ("no_overlap", NoOverlap),
                       ("capacity", Capacity),
                       ("duplicates", Duplicates),
                       ("event_logs", EventLog),
                       ("outliers", Outliers),
                       ("typos", Typos),
                       ("bitemporal", Bitemporal),
                       ("dag_edges", DagEdges),
                       ("closures", TransitiveClosure),
                       ("processes", Process),
                       ("graph_motifs", GraphMotifs),
                       ("joint_distributions", JointDistribution),
                       ("window_labels", WindowLabel)):
        parsed: List[Any] = []
        for i, item in enumerate(raw.get(key) or []):
            try:
                parsed.append(model(**item))
            except Exception as e:
                warn(f"Skipping invalid {key}[{i}] in {source}: {e}", ConformanceWarning)
        _declared[key] = parsed

    # Rule bindings are read strictly: a binding skipped with a warning would
    # leave the dataset uncertified for a rule its author believes is bound.
    rules = [_parse_rule_binding(item) for item in (raw.get("rules") or [])]

    # Declared data-quality defects
    noise_raw = raw.get("noise")
    noise_config = NoiseConfig(**noise_raw) if noise_raw else None

    # Schema-embedded vocabularies (column name -> real values)
    vocab_raw = raw.get("vocabularies")
    vocabularies = (
        {str(k): [str(v) for v in vals] for k, vals in vocab_raw.items() if vals}
        if isinstance(vocab_raw, dict) else None
    ) or None

    # Realism settings (locale, capsule file). The documented top-level
    # `locale:` shorthand folds into the realism block.
    realism_raw = dict(raw.get("realism") or {})
    if raw.get("locale") and "locale" not in realism_raw:
        realism_raw["locale"] = raw["locale"]
    realism = RealismConfig(**realism_raw) if realism_raw else None

    return SchemaConfig(
        name=name,
        description=raw.get("description"),
        domain=domain,
        generation_mode=generation_mode,
        tables=tables,
        columns=columns_map,
        relationships=relationships,
        events=events,
        outcome_curves=outcome_curves,
        rate_curves=rate_curves,
        group_shares=group_shares,
        degradations=degradations,
        waterfalls=waterfalls,
        stock_flows=stock_flows,
        lifecycles=_declared["lifecycles"],
        retention=_declared["retention"],
        missingness=_declared["missingness"],
        late_arrivals=_declared["late_arrivals"],
        time_grids=_declared["time_grids"],
        no_overlap=_declared["no_overlap"],
        capacity=_declared["capacity"],
        duplicates=_declared["duplicates"],
        event_logs=_declared["event_logs"],
        outliers=_declared["outliers"],
        typos=_declared["typos"],
        bitemporal=_declared["bitemporal"],
        dag_edges=_declared["dag_edges"],
        closures=_declared["closures"],
        processes=_declared["processes"],
        graph_motifs=_declared["graph_motifs"],
        joint_distributions=_declared["joint_distributions"],
        window_labels=_declared["window_labels"],
        rules=rules,
        preset=raw.get("preset"),
        noise_config=noise_config,
        vocabularies=vocabularies,
        realism=realism,
        seed=file_seed,
        spec_version=spec_version,
        ddl=raw.get("ddl") or None,
    )



def load_schema_file(
    path: Union[str, Path],
    *,
    seed: Optional[int] = None,
    rows: Optional[int] = None,
) -> SchemaConfig:
    """A schema from any file form Misata writes or reads.

    Accepts ``misata.yaml`` (tables as a mapping), a ``SchemaConfig`` dump
    such as ``schema.solved.json`` (tables as a list), the dict schema form,
    and SQL DDL in a ``.sql`` file. JSON is read as YAML, which it is a
    subset of.

    Args:
        path: The schema file.
        seed: Overrides the file's seed.
        rows: Row count for tables that do not state one.

    Raises:
        ValueError: the file does not hold a mapping or CREATE TABLE statements.
    """
    path = Path(path).expanduser()
    if path.suffix.lower() == ".sql":
        from misata.ddl import from_ddl

        schema = from_ddl(path.read_text(encoding="utf-8"), default_rows=rows or 1000)
        if not schema.tables:
            raise ValueError(f"no CREATE TABLE statements in {path}")
        schema.name = path.stem
        if seed is not None:
            schema.seed = seed
        return schema
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected a mapping in {path}")
    return _schema_from_mapping(raw, name=path.stem, source=path.name, seed=seed, rows=rows)


def schema_from_dump(raw: Dict[str, Any], *, source: Optional[str] = None) -> SchemaConfig:
    """A :class:`SchemaConfig` from its own JSON form, such as ``schema.solved.json``.

    Raises:
        SchemaValidationError: a key no model of the schema defines, at any level.
    """
    refuse(model_problems(raw, SchemaConfig), source)
    return SchemaConfig(**raw)


def _seed_spelled_plainly(raw: Dict[str, Any], source: str) -> Dict[str, Any]:
    """``raw`` with a ``__seed__`` key read as ``seed``; both, disagreeing, are refused."""
    if "__seed__" not in raw:
        return raw
    plain = {k: v for k, v in raw.items() if k != "__seed__"}
    if "seed" in raw and raw["seed"] != raw["__seed__"]:
        raise SchemaValidationError([f"{source}: seed {raw['seed']!r} and __seed__ "
                                     f"{raw['__seed__']!r} disagree; keep one"])
    plain["seed"] = raw["__seed__"]
    return plain


def _schema_from_mapping(
    raw: Dict[str, Any],
    *,
    name: str,
    source: str,
    seed: Optional[int],
    rows: Optional[int],
) -> SchemaConfig:
    """A schema from any mapping form: ``misata.yaml``, a ``SchemaConfig`` dump or a dict schema.

    ``seed``, when given, overrides the document's. A ``misata.yaml`` mapping
    may spell its seed ``__seed__``, as a dict schema does.
    """
    tables = raw.get("tables")
    if isinstance(tables, dict):
        schema = _schema_from_yaml(_seed_spelled_plainly(raw, source), name=name, source=source,
                                   seed=None, rows=1000 if rows is None else rows)
    elif isinstance(tables, list):
        schema = schema_from_dump(raw, source=source)
    else:
        from misata.compat import from_dict_schema

        schema = from_dict_schema(raw, row_count=rows, source=source)
    if seed is not None:
        schema.seed = seed
    return schema


def load_schema(
    source: Union[str, os.PathLike[str], Dict[str, Any], SchemaConfig],
    *,
    seed: Optional[int] = None,
    rows: Optional[int] = None,
) -> SchemaConfig:
    """A :class:`~misata.schema.SchemaConfig` from a schema file, a mapping or a schema.

    The one loader for every form a schema takes, and the one the CLI uses:

    - a path to ``misata.yaml``, a JSON or YAML dict schema, a
      ``SchemaConfig`` dump such as ``schema.solved.json``, or SQL DDL in a
      ``.sql`` file (see :func:`load_schema_file`);
    - a mapping in any of those forms, read exactly as its file would be;
    - a ``SchemaConfig``, returned as it is, or as a copy carrying ``seed``
      when one is given.

    Args:
        source: The schema, or the path to it. A string is always a path.
        seed:   Overrides the schema's own seed.
        rows:   Row count for tables that do not state one. A
                ``SchemaConfig`` already states every count and ignores it.

    Example::

        schema = misata.load_schema("misata.yaml", seed=42)
        tables = misata.generate_from_schema(schema)

    Raises:
        TypeError: ``source`` is none of the forms above.
        ValueError: the file does not hold a mapping or CREATE TABLE statements.
    """
    if isinstance(source, SchemaConfig):
        return source if seed is None else source.model_copy(deep=True, update={"seed": seed})
    if isinstance(source, dict):
        return _schema_from_mapping(source, name="Imported schema", source="the schema mapping",
                                    seed=seed, rows=rows)
    if isinstance(source, (str, os.PathLike)):
        return load_schema_file(source, seed=seed, rows=rows)
    raise TypeError(
        "load_schema takes a path, a mapping or a SchemaConfig, "
        f"not {type(source).__name__}")


def save_yaml_schema(
    schema: SchemaConfig,
    path: Union[str, Path],
) -> Path:
    """Serialize a :class:`~misata.schema.SchemaConfig` to a ``misata.yaml`` file.

    The output is human-readable and can be edited, committed to git, and
    reloaded with :func:`load_yaml_schema`.

    Args:
        schema: The schema to serialize.
        path:   Destination file path.

    Returns:
        ``Path`` of the written file.

    Raises:
        SchemaValidationError: a column carries a parameter misata.yaml does
            not define, so the file would not load back. Nothing is written.

    Example::

        schema = misata.parse("A SaaS company with 5k users")
        misata.experimental.save_yaml_schema(schema, "misata.yaml")
    """
    path = Path(path).expanduser()

    doc = _document_header(schema)

    # Tables
    tables_doc: Dict[str, Any] = {}
    problems: List[str] = []
    for table in schema.tables:
        cols = schema.get_columns(table.name)
        col_doc: Dict[str, Any] = {}
        for col in cols:
            col_doc[col.name] = _column_to_dict(col)
            problems.extend(_unwritable_keys(f"tables.{table.name}.columns.{col.name}",
                                             col_doc[col.name]))
        entry: Dict[str, Any] = {"rows": table.row_count, "columns": col_doc}
        if table.description:
            entry["description"] = table.description
        if table.scd2 is not None:
            entry["scd2"] = table.scd2.model_dump(exclude_none=True)
        if table.constraints:
            entry["constraints"] = [_dump(c) for c in table.constraints]
        tables_doc[table.name] = entry
    doc["tables"] = tables_doc
    # A parameter misata.yaml does not define would make a file that does not
    # load back, so the schema is refused before anything is written.
    refuse(problems, path.name)

    if schema.relationships:
        doc["relationships"] = [_relationship_to_yaml(r) for r in schema.relationships]

    # Every other declaration is written through its own model, so a field the
    # model gains is written and read back without this function changing.
    for key in _DECLARATION_KEYS:
        items = getattr(schema, key, None) or []
        if items:
            doc[key] = [_dump(item) for item in items]

    if schema.preset:
        doc["preset"] = schema.preset

    # Declared data-quality defects
    if schema.noise_config is not None:
        doc["noise"] = schema.noise_config.model_dump(exclude_none=True)

    # Schema-embedded vocabularies
    if schema.vocabularies:
        doc["vocabularies"] = schema.vocabularies

    # The DDL the schema was read from, which seeding with create runs verbatim
    if schema.ddl:
        doc["ddl"] = schema.ddl

    # Realism settings
    if schema.realism is not None:
        realism_doc = schema.realism.model_dump(exclude_none=True)
        if realism_doc:
            doc["realism"] = realism_doc

    # The header line gives yaml-language-server users (VS Code and friends)
    # autocomplete and inline validation against the published JSON Schema.
    header = (
        "# yaml-language-server: $schema="
        "https://raw.githubusercontent.com/rasinmuhammed/misata/"
        "main/schema/misata.schema.json\n"
    )
    path.write_text(
        header + yaml.dump(doc, allow_unicode=True, default_flow_style=False,
                           sort_keys=False),
        encoding="utf-8",
    )
    return path


def _document_header(schema: SchemaConfig) -> Dict[str, Any]:
    """The top-level scalars a ``misata.yaml`` opens with.

    ``spec_version`` and ``generation_mode`` are written only when they differ
    from their defaults, so a legacy-mode schema records its mode explicitly
    and a version 1 schema reads as it always has.
    """
    header: Dict[str, Any] = {}
    if schema.spec_version != SUPPORTED_SPEC_VERSIONS[0]:
        header["spec_version"] = schema.spec_version
    header["name"] = schema.name
    optional = {"description": schema.description, "domain": schema.domain, "seed": schema.seed}
    header.update({key: value for key, value in optional.items()
                   if value is not None and value != ""})
    if schema.generation_mode != "anchored":
        header["generation_mode"] = schema.generation_mode
    return header


#: Schema-level declarations, each a list of models under its own YAML key.
_DECLARATION_KEYS = (
    "events", "outcome_curves", "rate_curves", "group_shares", "waterfalls",
    "stock_flows", "degradations", "lifecycles", "retention", "missingness",
    "late_arrivals", "time_grids", "no_overlap", "capacity", "duplicates", "event_logs", "outliers", "typos",
    "bitemporal", "dag_edges", "closures", "processes", "graph_motifs",
    "joint_distributions", "window_labels", "rules",
)

#: Declarations a table block may nest, each entry taking that table by default.
_TABLE_SCOPED_DECLARATIONS = _table_scoped_declarations()

#: The four fields the ``parent.key -> child.key`` shorthand carries.
_SHORTHAND_FIELDS = {"parent_table", "parent_key", "child_table", "child_key"}


def _dump(model: Any) -> Dict[str, Any]:
    """A declaration as YAML-ready data, leaving out every field at its default."""
    return dict(model.model_dump(mode="json", exclude_defaults=True))


def _relationship_to_yaml(r: Relationship) -> Union[str, Dict[str, Any]]:
    """The arrow shorthand, or the full form when the relationship says more."""
    fields = _dump(r)
    if set(fields) <= _SHORTHAND_FIELDS:
        return f"{r.parent_table}.{r.parent_key} \u2192 {r.child_table}.{r.child_key}"
    return {"parent_table": r.parent_table, "parent_key": r.parent_key,
            "child_table": r.child_table, "child_key": r.child_key, **fields}


#: Markers the engine sets on parameters it chose itself, with the parameters
#: each one marks.
_DEFAULT_MARKERS: Dict[str, Tuple[str, ...]] = {
    "_distribution_is_default": ("distribution",),
    "_text_type_is_default": ("text_type",),
    "_semantic_default_bounds": ("min", "max"),
}


def _unwritable_keys(where: str, column: Dict[str, Any]) -> List[str]:
    """One problem per key of a written column that misata.yaml does not define."""
    known = column_keys()
    return [unknown_key_message(where, key, sorted(known)) for key in column if key not in known]


def _column_to_dict(col: Column) -> Dict[str, Any]:
    """A column as ``misata.yaml`` writes it: its type, flags and every declared parameter.

    A parameter the engine chose itself (a default distribution, a text type
    guessed from the name, bounds inferred from the meaning) is left out with
    its marker, so the loader treats it as undeclared again. Other internal
    parameters, whose names start with an underscore, are not part of the
    format and are not written.
    """
    d: Dict[str, Any] = {"type": col.type}
    if col.unique:
        d["unique"] = True
    if not col.nullable and "nullable" in col.model_fields_set:
        d["nullable"] = False
    if col.description:
        d["description"] = col.description
    params = dict(col.distribution_params or {})
    for marker, chosen in _DEFAULT_MARKERS.items():
        if params.get(marker):
            for key in chosen:
                params.pop(key, None)
    d.update({key: value for key, value in params.items() if not key.startswith("_")})
    return d


# ---------------------------------------------------------------------------
# JSON Schema (for IDE autocomplete + inline validation of misata.yaml)
# ---------------------------------------------------------------------------

JSON_SCHEMA_URL = (
    "https://raw.githubusercontent.com/rasinmuhammed/misata/"
    "main/schema/misata.schema.json"
)


def json_schema() -> Dict[str, Any]:
    """Return the JSON Schema for ``misata.yaml`` as a Python dict.

    Use this to wire IDE autocomplete in editors that don't read the
    inline ``# yaml-language-server`` comment, or to embed the schema in
    custom tooling.

    Example::

        import json, misata
        print(json.dumps(misata.experimental.json_schema(), indent=2))
    """
    from misata import _schemas

    return _schemas.load("misata.schema.json")
