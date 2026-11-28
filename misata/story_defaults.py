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
        return " / ".join(f"{c} {_percent(w)}" for c, w in zip(choices, weights, strict=True))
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
    parts = [f"{key} {_describe_distribution(spec) or spec}"
             for key, spec in params["mapping"].items() if isinstance(spec, dict)]
    if isinstance(params.get("default"), dict):
        parts.append(f"otherwise {_describe_distribution(params['default'])}")
    text = f"by {params['depends_on']}: " + "; ".join(parts)
    return text + (f"; min {_number(params['min'])}" if "min" in params else "")


def _describe_date(params: dict[str, Any]) -> str | None:
    """The window a date is drawn from, or the gap that derives it from its anchor.

    A derived date follows its anchor by the declared gap wherever the anchor
    lands, so a window it also carries does not bound it and is not claimed.
    """
    anchor = params.get("after_column") or params.get("relative_to")
    if anchor is None:
        return f"{params['start']} to {params['end']}" if "start" in params and "end" in params else None
    return f"{params.get('min_delta_days', 0)} to {params.get('max_delta_days', '?')} days after {anchor}"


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
    if col.type in ("date", "datetime", "time"):
        return _describe_date(params)
    if col.type == "boolean":
        return f"true {_percent(params['probability'])}" if "probability" in params else None
    if params.get("choices"):
        return _describe_choices(params)
    if "depends_on" in params and isinstance(params.get("mapping"), dict):
        return _describe_mapping(params)
    if col.type in ("int", "float"):
        return _describe_numeric(col, params, domain, locale)
    return _describe_distribution(params)


def collect_defaults(schema: SchemaConfig, claims: Iterable[Claim]) -> tuple[Default, ...]:
    """Every template choice no claim set, in table order then column order.

    A table's row count is a default unless a stated count set it; a
    column is a default unless a claim that took effect names it. A column a
    later pass derives from other columns is described by that derivation,
    not by the distribution it was first drawn from.
    """
    claims = list(claims)
    derived = derived_columns(schema)
    cascaded = cascade_rules(schema)
    realism = schema.realism
    domain = schema.domain or getattr(realism, "domain_hint", None)
    locale = getattr(realism, "locale", None)
    counted = {c.table for c in claims if c.kind == "count" and c.status != "not_honored"}
    claimed = {(c.table, c.column) for c in claims if c.column and c.status != "not_honored"}
    defaults: list[Default] = []
    for table in schema.tables:
        if table.name not in counted:
            defaults.append(Default(table.name, None, f"rows = {table.row_count}"))
        for col in schema.get_columns(table.name):
            if (table.name, col.name) in claimed:
                if (table.name, col.name) in cascaded:
                    defaults.append(Default(table.name, col.name, cascaded[(table.name, col.name)]))
                continue
            value = describe_default(col, domain, locale, derived.get((table.name, col.name)))
            if value is not None:
                defaults.append(Default(table.name, col.name, value))
    return tuple(defaults)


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

    The generator drops an inferred roll-up onto a column an outcome curve
    governs, and an inference it cannot complete adds nothing.
    """
    from misata.rollups import collect_declared_rollups, infer_rollups

    curves = {(c.table, c.column) for c in schema.outcome_curves or []}
    try:
        inferred = infer_rollups(schema)
    except Exception:  # noqa: BLE001 - mirrors the generator, which skips a failed inference
        inferred = []
    for spec in collect_declared_rollups(schema) + inferred:
        if (spec.parent_table, spec.target_column) not in curves:
            derived[(spec.parent_table, spec.target_column)] = _rollup_text(spec)


def _declared_derivation(params: dict[str, Any]) -> str | None:
    if "formula" in params:
        return f"derived: {params['formula']}"
    if "date_diff_to" in params:
        return (f"derived: years from {params['date_diff_to']} to the generation date, "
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
    amounts and route geography, then roll-ups across tables, then event cascades.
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
    _rollups(schema, derived)
    derived.update(cascade_rules(schema))
    return derived
