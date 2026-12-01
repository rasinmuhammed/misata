"""The template choices behind a sentence's dataset that the sentence did not state.

Each is listed as a :class:`~misata.interpretation.Default`: row counts,
choice and boolean shares, numeric distributions and date windows. A
description says what the generator actually does with the column: the
domain prior it draws from, or the derivation that rewrites it after the
draw (a roll-up of child rows, a formula, a line amount from its product's
price, a route distance from its cities).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from misata.composer import singularize
from misata.interpretation import Claim, Default
from misata.schema import Column, ScenarioEvent, SchemaConfig

Target = tuple[str, str]

# Parameters that describe a distribution's bounds, shape or derivation rather
# than its named parameters.
_NON_PARAMETERS = frozenset({
    "distribution", "min", "max", "decimals", "_distribution_is_default", "null_if",
    "depends_on", "mapping", "default", "sampling", "choices", "probabilities",
})
_STRUCTURAL_TYPES = frozenset({"foreign_key", "text", "json", "array"})
# The parameters each common family reads; a prior laid under a declaration
# can leave another family's parameters behind, which the draw ignores.
_FAMILY_PARAMETERS: dict[str, tuple[str, ...]] = {
    "normal": ("mean", "std"), "lognormal": ("mu", "sigma"), "beta": ("a", "b"), "uniform": (),
}
# Parameters that give a numeric column a shape of its own.
_SHAPE_PARAMETERS = ("mean", "std", "mu", "sigma", "choices")


def _number(value: Any) -> str:
    return f"{value:g}" if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)


def _percent(share: Any) -> str:
    return f"{round(float(share) * 100, 2):g}%"


def _describe_choices(params: dict[str, Any]) -> str:
    choices = params.get("choices") or []
    weights = params.get("probabilities")
    if weights and len(weights) == len(choices):
        return " / ".join(f"{c} {_percent(w)}" for c, w in zip(choices, weights, strict=True)
                          if w)
    how = params.get("sampling") or "uniform"
    return f"{how} over " + ", ".join(str(c) for c in choices)


def _describe_distribution(params: dict[str, Any]) -> str | None:
    """``lognormal mu=4.6 sigma=0.9, min 0``, or a bare constant for ``{"value": x}``."""
    if "value" in params and "distribution" not in params:
        return _number(params["value"])
    name = params.get("distribution")
    if not name:
        return None
    named = _FAMILY_PARAMETERS.get(str(name))
    shape = " ".join(f"{k}={_number(v)}" for k, v in params.items()
                     if (k in named if named is not None else k not in _NON_PARAMETERS)
                     and isinstance(v, (int, float)) and not isinstance(v, bool))
    text = f"{name} {shape}".rstrip()
    bounds = [f"{k} {_number(params[k])}" for k in ("min", "max") if k in params]
    return ", ".join([text, *bounds])


def _describe_mapping(params: dict[str, Any]) -> str:
    mapping = params["mapping"]
    if all(isinstance(spec, list) and spec == [key] for key, spec in mapping.items()):
        return f"same as {params['depends_on']}"
    parts = [f"{key} {_describe_distribution(spec) or spec}" if isinstance(spec, dict)
             else f"{key} one of {', '.join(str(v) for v in spec)}"
             for key, spec in mapping.items() if isinstance(spec, (dict, list))]
    if isinstance(params.get("default"), dict):
        parts.append(f"otherwise {_describe_distribution(params['default'])}")
    text = f"by {params['depends_on']}: " + "; ".join(parts)
    return text + (f"; min {_number(params['min'])}" if "min" in params else "")


def _describe_date(params: dict[str, Any]) -> str | None:
    """The window a date is drawn from, or the gap that derives it from its anchor.

    A derived date follows its anchor by the declared gap wherever the anchor
    lands, so a window it also carries does not bound it and is not claimed.
    The gap runs from ``min_delta_days`` to ``max_delta_days``, both
    included, whether it follows a same-row column (``after_column``) or the
    parent (``relative_to``).
    """
    if "after_column" in params:
        anchor, low, high = params["after_column"], params.get("min_delta_days", 1), \
            params.get("max_delta_days", 30)
    elif "relative_to" in params:
        anchor, low, high = params["relative_to"], params.get("min_delta_days", 0), \
            params.get("max_delta_days", 365)
    else:
        if "start" not in params or "end" not in params:
            return None
        return f"{params['start']} to {params['end']}{_rhythm(params)}"
    shape = ", most of them short" if params.get("delta_shape") == "skewed" else ""
    latest = f", by {params['latest']}" if params.get("latest") else ""
    return f"{low} to {high} days after {anchor}{shape}{latest}"


def _rhythm(params: dict[str, Any]) -> str:
    """The declared hour-of-day and day-of-week weights, as their peak hour and weekend share."""
    parts = []
    hours = params.get("hour_weights")
    if isinstance(hours, (list, tuple)) and len(hours) == 24 and sum(hours) > 0:
        parts.append(f"busiest at {max(range(24), key=lambda h: hours[h]):02d}:00")
    days = params.get("weekday_weights")
    if isinstance(days, (list, tuple)) and len(days) == 7 and sum(days) > 0:
        parts.append(f"{_percent((days[5] + days[6]) / sum(days))} at weekends")
    return "".join(f", {part}" for part in parts)


def _structural(col: Column) -> bool:
    name = col.name.lower()
    return col.unique or col.type in _STRUCTURAL_TYPES or name == "id" or name.endswith("_id")


def _describe_numeric(col: Column, params: dict[str, Any], domain: str | None,
                      locale: str | None) -> str | None:
    """The distribution the generator draws a numeric column from.

    The generator lays the domain's prior for the column's name under the
    declared parameters, and a column declaring no shape of its own takes
    that prior's shape. Without a domain prior, such a column draws from the
    semantic profile its name matches.
    """
    from misata.domain_priors import apply_domain_priors, apply_locale_priors, get_column_prior

    resolved = apply_domain_priors(domain, col.name, params) if domain else params
    if locale and locale != "en_US":
        resolved = apply_locale_priors(col.name, resolved, locale)
    if not params.get("_distribution_is_default"):
        return _describe_distribution(resolved)
    if domain and get_column_prior(domain, col.name) is not None:
        return f"domain prior for {col.name!r}: {_describe_distribution(resolved)}"
    if any(k in params for k in _SHAPE_PARAMETERS):
        return _describe_distribution(params)
    from misata.profiles import match_profile

    profile = match_profile(col.name)
    source = f"domain prior for {col.name!r} ({profile})" if profile else \
        f"generator default for {col.name!r}"
    bounds = [f"{k} {_number(params[k])}" for k in ("min", "max") if k in params]
    return ", ".join([source, *bounds])


def describe_default(col: Column, domain: str | None = None, locale: str | None = None,
                     derivation: str | None = None) -> str | None:
    """How the generator fills ``col``, or ``None`` for a structural column.

    ``domain`` and ``locale`` select the priors the generator applies to
    numeric columns; ``derivation`` is how a later pass rewrites the column,
    as :func:`derived_columns` reports it.
    """
    params = col.distribution_params or {}
    if _structural(col):
        return None
    if derivation is not None:
        return derivation
    if "depends_on" in params and isinstance(params.get("mapping"), dict):
        return _describe_mapping(params)
    if params.get("profiles"):
        return _describe_profiles(col, params, domain, locale)
    if col.type in ("date", "datetime", "time"):
        return _describe_date(params)
    if col.type == "boolean":
        return f"true {_percent(params['probability'])}" if "probability" in params else None
    if params.get("choices"):
        return _describe_choices(params)
    if col.type in ("int", "float"):
        return _describe_numeric(col, params, domain, locale)
    return _describe_distribution(params)


def _describe_profiles(col: Column, params: dict[str, Any], domain: str | None,
                       locale: str | None) -> str | None:
    """Each profile's condition and draw, then the draw every other row takes."""
    base = {k: v for k, v in params.items() if k != "profiles"}

    def draw(overrides: dict[str, Any]) -> str | None:
        merged = {**base, **{k: v for k, v in overrides.items() if k != "when"}}
        if "distribution" in overrides:
            merged.pop("_distribution_is_default", None)
        return describe_default(Column(name=col.name, type=col.type,
                                       distribution_params=merged), domain, locale)

    parts = [f"{profile.get('when')}: {draw(profile)}" for profile in params["profiles"]]
    return "by " + "; ".join([*parts, f"otherwise {draw({})}"])


def collect_defaults(schema: SchemaConfig, claims: Iterable[Claim]) -> tuple[Default, ...]:
    """Every template choice no claim set, in table order then column order.

    A table's row count is a default unless a stated count set it; a
    column is a default unless a claim that took effect names it. A column a
    later pass derives from other columns is described by that derivation,
    not by the distribution it was first drawn from.
    """
    claims = list(claims)
    derived = derived_columns(schema)
    conditional = conditional_rules(schema)
    cascaded = cascade_rules(schema)
    realism = schema.realism
    domain = schema.domain or getattr(realism, "domain_hint", None)
    locale = getattr(realism, "locale", None)
    counted = {c.table for c in claims if c.kind == "count" and c.status != "not_honored"}
    claimed = {(c.table, c.column) for c in claims if c.column and c.status != "not_honored"}
    posted = posted_rows(schema)
    defaults: list[Default] = []
    for table in schema.tables:
        if table.name in posted:
            defaults.append(Default(table.name, None, posted[table.name]))
        elif table.name not in counted:
            defaults.append(Default(table.name, None, f"rows = {table.row_count}"))
        for col in schema.get_columns(table.name):
            if (table.name, col.name) in claimed:
                if (table.name, col.name) in cascaded:
                    defaults.append(Default(table.name, col.name, cascaded[(table.name, col.name)]))
                continue
            value = describe_default(col, domain, locale, derived.get((table.name, col.name)))
            value = "; ".join(filter(None, [value, *conditional.get((table.name, col.name), [])]))
            if value:
                defaults.append(Default(table.name, col.name, value))
    return tuple(defaults)


def _condition_value(value: Any) -> str:
    if isinstance(value, (list, tuple, set)):
        return "[" + ", ".join(_number(v) for v in value) + "]"
    return _number(value)


def conditional_rules(schema: SchemaConfig) -> dict[Target, list[str]]:
    """What each declared ``when_then`` writes on rows matching its condition, per column.

    The rules run after a column is drawn, in declaration order, so each
    one is described after the draw: ``empty where outcome == pending``.
    """
    out: dict[Target, list[str]] = {}
    for table in schema.tables:
        for rule in table.constraints:
            if rule.type != "when_then" or not rule.then_column or rule.then is None:
                continue
            where = f"where {rule.when_column} {rule.when_op} {_condition_value(rule.when_value)}"
            what = {"null": "empty", "not_null": "filled",
                    "set": _condition_value(rule.then_value)}[rule.then]
            out.setdefault((table.name, rule.then_column), []).append(f"{what} {where}")
    return out


# ── derivations ───────────────────────────────────────────────────────────

def _rollup_text(spec: Any) -> str:
    what = f"count of {spec.from_table}" if spec.agg == "count" else \
        f"{spec.agg} of {spec.from_table}.{spec.column}"
    text = f"derived: {what} per {spec.fk}"
    if spec.via:
        text += f" via {', '.join(spec.via)}"
    if spec.where:
        text += " where " + ", ".join(f"{k} = {v}" for k, v in spec.where.items())
    return text


def _rollups(schema: SchemaConfig, derived: dict[Target, str]) -> None:
    """Roll-ups, declared or inferred from column names, which run after every table.

    The generator drops a roll-up onto a column another declaration governs,
    and an inference it cannot complete adds nothing.
    """
    from misata.rollups import collect_declared_rollups, governed_columns, infer_rollups

    curves = governed_columns(schema)
    try:
        inferred = infer_rollups(schema)
    except Exception:  # noqa: BLE001 - mirrors the generator, which skips a failed inference
        inferred = []
    for spec in collect_declared_rollups(schema) + inferred:
        if (spec.parent_table, spec.target_column) not in curves:
            derived[(spec.parent_table, spec.target_column)] = _rollup_text(spec)


def _declared_derivation(params: dict[str, Any]) -> str | None:
    if "formula" in params:
        blank = params.get("null_if") or {}
        values = blank.get("values") or ([blank["value"]] if "value" in blank else [])
        empty = f"; empty where {blank.get('column')} in {_condition_value(values)}" \
            if blank.get("column") and values else ""
        return f"derived: {params['formula']}{empty}"
    if "date_diff_to" in params:
        until = params.get("as_of") or f"the end of {params['date_diff_to']}'s window"
        return (f"derived: years from {params['date_diff_to']} to {until}, "
                f"at most {_number(params.get('max', 50.0))}")
    return None


def _price_parent(schema: SchemaConfig, table: str) -> str | None:
    """The first parent of ``table`` carrying a price column, as ``parent.price``."""
    for rel in schema.relationships:
        if rel.child_table != table:
            continue
        names = {c.name for c in schema.get_columns(rel.parent_table)}
        price = next((p for p in ("price", "unit_price", "list_price") if p in names), None)
        if price is not None:
            return f"{rel.parent_table}.{price}"
    return None


def _amount_from_price(schema: SchemaConfig, table: str, derived: dict[Target, str]) -> None:
    """A row's amount is its quantity times its parent's price, unless declared otherwise.

    Mirrors the generator's line-amount pass: it leaves a column with a
    formula, roll-up, dependency or date anchor, a curve's column, and a
    relationship key alone.
    """
    from misata.simulator import DataSimulator

    names = [c.name for c in schema.get_columns(table)]
    qty = next((c for c in DataSimulator._QTY_COLS if c in names), None)
    amount = next((c for c in DataSimulator._AMOUNT_COLS if c in names), None)
    if qty is None or amount is None:
        return
    params = next(c.distribution_params or {} for c in schema.get_columns(table) if c.name == amount)
    keys = {r.child_key for r in schema.relationships if r.child_table == table}
    keys |= {r.parent_key for r in schema.relationships if r.parent_table == table}
    curves = {(c.table, c.column) for c in schema.outcome_curves or []}
    if (any(k in params for k in ("formula", "rollup", "depends_on", "after_column"))
            or amount in keys or (table, amount) in curves):
        return
    price = _price_parent(schema, table)
    if price is not None:
        derived[(table, amount)] = f"derived: {qty} * {price}"


def _route_geo(schema: SchemaConfig, table: str, base: dict[str, str | None],
               derived: dict[Target, str]) -> None:
    """Route distance and travel time follow from the named cities when both are known."""
    from misata.geo import EFFECTIVE_SPEED_KMH, HANDLING_OVERHEAD_H, ROAD_CIRCUITY
    from misata.realism import _DEST_COLS, _DISTANCE_COLS, _ORIGIN_COLS, _TRAVEL_COLS

    names = [c.name for c in schema.get_columns(table)]
    origin = next((c for c in _ORIGIN_COLS if c in names), None)
    dest = next((c for c in _DEST_COLS if c in names), None)
    if origin is None or dest is None:
        return
    known = f"where {origin} and {dest} are both known cities"
    distance = next((c for c in _DISTANCE_COLS if c in names), None)
    if distance is not None:
        derived[(table, distance)] = (
            f"derived: great-circle distance between {origin} and {dest} x {ROAD_CIRCUITY:g} "
            f"{known}; otherwise {base.get(distance)}")
    travel = next((c for c in _TRAVEL_COLS if c in names), None)
    if travel is not None:
        derived[(table, travel)] = (
            f"derived: road distance / {EFFECTIVE_SPEED_KMH:g} km/h + {HANDLING_OVERHEAD_H:g} h "
            f"{known}; otherwise {base.get(travel)}")


def _without(params: dict[str, Any], value: Any) -> dict[str, Any]:
    """``params`` with the choice ``value`` and its weight removed."""
    choices = list(params["choices"])
    weights = params.get("probabilities")
    keep = [i for i, c in enumerate(choices) if c != value]
    trimmed = {**params, "choices": [choices[i] for i in keep]}
    if weights and len(weights) == len(choices):
        trimmed["probabilities"] = [weights[i] for i in keep]
    return trimmed


def _stay(state: Any) -> str:
    """How long a lifecycle state lasts: its declared duration, in its unit."""
    params = {k: v for k, v in state.duration.items() if k != "unit"}
    drawn = describe_default(Column(name=f"{state.name}_duration", type="float",
                                    distribution_params=params))
    return f"{drawn} ({state.duration.get('unit', 'days')})"


def _steps(spec: Any, state: Any) -> str:
    """The gap before ``state`` is entered: each preceding state's duration, or the drawn cap."""
    timed = {s.name: s for s in spec.states if s.duration}
    before = [a for a, b in spec.transitions if b == state.name]
    parts = [f"once {a} lasted {_stay(timed[a])}" for a in before if a in timed]
    if not parts or len(parts) < len(before):
        parts.append(f"at most {spec.max_days_per_step} days per step")
    return "; ".join(parts)


def _lifecycles(schema: SchemaConfig, derived: dict[Target, str]) -> None:
    """A lifecycle writes its state column by its weights and stamps each state on a row's route.

    Routes that stop at the lifecycle's end leave some rows short of the
    state they head for, so the weights are described as where routes head.
    """
    for spec in schema.lifecycles:
        name = f"lifecycle {spec.name}"
        stops = spec.overrun == "stop" and spec.end is not None
        weights = spec.weights or {}
        if weights:
            total = sum(weights.values()) or 1.0
            shares = {"choices": list(weights),
                      "probabilities": [w / total for w in weights.values()]}
            mix = _describe_choices(shares)
        else:
            mix = "uniform over its states"
        derived[(spec.table, spec.state_column)] = (
            f"{name}: routes head for {mix}; a route unfinished by {spec.end} stays in the "
            f"state it reached" if stops else f"{name}: {mix}")
        after = f" after {spec.start_column}" if spec.start_column else ""
        by = f"; routes unfinished by {spec.end} stop there" if stops else \
            (f", by {spec.end}" if spec.end else "")
        for state in spec.states:
            if state.timestamp:
                derived[(spec.table, state.timestamp)] = (
                    f"{name}: when the row entered {state.name}{after}, {_steps(spec, state)}"
                    f"{by}; empty off its route")


def _posting(source: Any, prefix: str = "") -> str:
    where = "".join(f" where {k} = {v}" for k, v in (source.where or {}).items())
    return f"{prefix}{source.table}.{source.amount_column}{where}"


def _ledger_flow(spec: Any) -> str:
    """Everything a ledger posts, as ``plus a.x less b.y``."""
    return " ".join(f"{'less' if s.direction == 'out' else 'plus'} {_posting(s)}"
                    for s in spec.sources)


def _ledger_side(spec: Any, inflow: bool) -> str:
    """What a ledger posts to its received (``inflow``) or shipped column."""
    direct = "in" if inflow else "out"
    sign = "positive " if inflow else "negative "
    parts = [_posting(s) for s in spec.sources if s.direction == direct]
    parts += [_posting(s, sign) for s in spec.sources if s.direction == "signed"]
    return ", ".join(parts) or "nothing"


def _ledgers(schema: SchemaConfig, derived: dict[Target, str]) -> None:
    """A ledger posted from sources writes its own columns, its entity's balance and its fees."""
    for spec in schema.stock_flows:
        if not spec.sourced:
            continue
        flow = _ledger_flow(spec)
        unit = spec.period_unit
        name = f"ledger {spec.table}"
        entity = spec.entity
        opening = f"{entity.table}.{entity.opening_column}" if entity and entity.opening_column \
            else "0"
        derived[(spec.table, spec.open_column)] = (
            f"{name}: {opening} on an entity's first row, then the previous closing")
        derived[(spec.table, spec.received_column)] = (
            f"{name}: the {unit}'s total of {_ledger_side(spec, True)}")
        derived[(spec.table, spec.shipped_column)] = (
            f"{name}: the {unit}'s total of {_ledger_side(spec, False)}, as a positive amount")
        derived[(spec.table, spec.close_column)] = f"{name}: opening plus inflows less outflows"
        derived[(spec.table, spec.period_column)] = f"{name}: the posting's {unit}"
        if entity is not None and entity.balance_column:
            derived[(entity.table, entity.balance_column)] = f"derived: {opening} {flow} ({name})"
        fee, source = spec.fee, spec.fee_source
        if fee is not None and source is not None:
            derived[(fee.table, source.amount_column)] = f"{name}: {_number(fee.amount)} per fee"
            derived[(fee.table, source.time_column)] = (
                f"{name}: the {fee.trigger} row that triggered the fee")


def posted_rows(schema: SchemaConfig) -> dict[str, str]:
    """How many rows each table a sourced ledger writes holds."""
    rows: dict[str, str] = {}
    for spec in schema.stock_flows:
        if not spec.sourced:
            continue
        unit = spec.period_unit
        span = (f"from its first {unit} with a posting to its last" if spec.rows == "span"
                else "with a posting")
        rows[spec.table] = f"rows: one per {spec.sku_column} and {unit} {span} (ledger)"
        fee = spec.fee
        if fee is not None:
            where = "".join(f", {k} = {v}" for k, v in (fee.where or {}).items())
            cap = f", at most {fee.max_per_day} a day" if fee.max_per_day else ""
            rows[fee.table] = (f"rows: one per {fee.trigger} debit that leaves the balance below "
                               f"{_number(fee.floor)}{where}{cap} (ledger {spec.table})")
    return rows


def _contained(schema: SchemaConfig, derived: dict[Target, str]) -> None:
    """A contained child time is moved inside its parent's span where it falls outside."""
    for rel in schema.relationships:
        if not (rel.parent_time and rel.parent_end and rel.child_time) or rel.child_time_table:
            continue
        col = next((c for c in schema.get_columns(rel.child_table) if c.name == rel.child_time),
                   None)
        base = _describe_date(col.distribution_params or {}) if col is not None else None
        span = f"inside {rel.parent_table}.{rel.parent_time} to {rel.parent_end}"
        derived[(rel.child_table, rel.child_time)] = f"{base}, {span}" if base else span


def cascade_clause(event: ScenarioEvent) -> str:
    """The flag a cascading event reads, as ``the user churned``."""
    return f"the {singularize(event.table)} {event.column}"


def cascade_rules(schema: SchemaConfig) -> dict[Target, str]:
    """How each column an event sets on child rows is filled.

    The value holds exactly for the children of flagged parents; the
    description lists the draw every other row takes.
    """
    derived: dict[Target, str] = {}
    for event in schema.events or []:
        if event.modifier_type != "set" or event.modifier_value is not True:
            continue
        for child, overrides in (event.propagate_to or {}).items():
            cols = {c.name: c for c in schema.get_columns(child)}
            for name, value in overrides.items():
                col = cols.get(name)
                params = (col.distribution_params or {}) if col is not None else {}
                rule = f"{value} exactly when {cascade_clause(event)}"
                if params.get("choices"):
                    rule += f"; otherwise {_describe_choices(_without(params, value))}"
                derived[(child, name)] = rule
    return derived


def derived_columns(schema: SchemaConfig) -> dict[Target, str]:
    """How each column a later generation pass rewrites is derived.

    Passes are applied in the generator's order, so a later one replaces an
    earlier one's description: declared formulas, then each table's line
    amounts and route geography, then contained times, lifecycles and
    posted ledgers, then roll-ups across tables, then event cascades.
    """
    derived: dict[Target, str] = {}
    for table in schema.tables:
        base: dict[str, str | None] = {}
        for col in schema.get_columns(table.name):
            params = col.distribution_params or {}
            text = _declared_derivation(params)
            if text is not None:
                derived[(table.name, col.name)] = text
            base[col.name] = _describe_distribution(params)
        _amount_from_price(schema, table.name, derived)
        _route_geo(schema, table.name, base, derived)
    _contained(schema, derived)
    _lifecycles(schema, derived)
    _ledgers(schema, derived)
    _rollups(schema, derived)
    derived.update(cascade_rules(schema))
    return derived
