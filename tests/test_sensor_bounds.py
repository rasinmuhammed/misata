"""Sensor responses that respect physical bounds, and zeros written without a sign.

A floor or ceiling on a sensor response holds in every generated row, is
applied before rounding so a bounded column reads like an instrument, and
is certified by name. Negative zero never reaches the output of any float
column, whatever produced it.
"""

import copy

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

import misata
from misata import degradation
from misata.attestation import attest, derive_invariants
from misata.feasibility import InfeasibleSchema, find_conflicts
from misata.rules.binding import implied_bindings, implied_rules
from misata.rules.enforce import COMPILERS, compile_rules
from misata.schema import Degradation, SensorResponse
from misata.simulator import DataSimulator

WEAR = Degradation(table="readings", units=40, responses=[
    SensorResponse(column="wear", baseline=0.0, at_failure=1.0, noise=0.2, decimals=3,
                   floor=0.0),
    SensorResponse(column="delta_t", baseline=0.0, at_failure=-2.0, noise=0.5, decimals=0)])

NON_NEGATIVE = {"rule": "physical.non_negative",
                "roles": {"table": "readings", "quantity": "wear"}}


def _schema_with(spec: Degradation, **changes) -> dict:
    schema = {"name": "fleet", "seed": 2020,
              "tables": {"readings": {"rows": 10, "columns": {
                  "quality": {"type": "categorical", "choices": ["L", "M", "H"]}}}},
              "degradations": [spec.model_dump()]}
    schema.update(changes)
    return schema


def _unbounded(spec: Degradation) -> Degradation:
    responses = [r.model_copy(update={"floor": None, "ceiling": None}) for r in spec.responses]
    return spec.model_copy(update={"responses": responses})


def _write(tables: dict, directory):
    for name, frame in tables.items():
        frame.to_parquet(directory / f"{name}.parquet", index=False)
    return directory


def _negative_zeros(values) -> int:
    v = np.asarray(values, dtype=float)
    return int((np.signbit(v) & (v == 0)).sum())


# --------------------------------------------------------------------------- #
# Generation
# --------------------------------------------------------------------------- #

def test_floor_holds_before_rounding():
    df = degradation.generate(WEAR, seed=2020)
    assert (df["wear"] < 0).sum() == 0
    assert (df["delta_t"] < 0).sum() > 0          # an unbounded signed sensor keeps its sign


def test_the_floor_reflects_only_values_that_fell_below_it():
    bounded = degradation.generate(WEAR, seed=2020)
    free = degradation.generate(_unbounded(WEAR), seed=2020)
    below = free["wear"] < 0
    assert below.sum() > 0
    pd.testing.assert_series_equal(bounded.loc[below, "wear"], -free.loc[below, "wear"])
    pd.testing.assert_series_equal(bounded.loc[~below, "wear"], free.loc[~below, "wear"])
    pd.testing.assert_series_equal(bounded["delta_t"], free["delta_t"])


def test_a_monotonic_response_is_clipped_at_the_floor():
    wear = SensorResponse(column="wear", baseline=0.0, at_failure=1.0, noise=0.2, decimals=3,
                          monotonic=True, floor=0.0)
    spec = WEAR.model_copy(update={"responses": [wear]})
    bounded = degradation.generate(spec, seed=2020)
    free = degradation.generate(_unbounded(spec), seed=2020)
    below = free["wear"] < 0
    assert below.sum() > 0
    assert (bounded.loc[below, "wear"] == 0).all()
    pd.testing.assert_series_equal(bounded.loc[~below, "wear"], free.loc[~below, "wear"])


#: A non-negative energy whose healthy reading sits a noise width above zero.
ENERGY = Degradation(table="readings", units=100, life_mean=220, life_std=45, life_min=40,
                     life_max=1200, responses=[
                         SensorResponse(column="ae_energy_mv2s", baseline=0.02, at_failure=1.8,
                                        shape="exponential", noise=0.02, decimals=3,
                                        floor=0.0)])


@pytest.mark.parametrize("seed", [2020, 42])
def test_readings_do_not_pile_up_at_the_floor(seed):
    values = degradation.generate(ENERGY, seed=seed)["ae_energy_mv2s"]
    assert (values < 0).sum() == 0 and _negative_zeros(values) == 0
    counts = values.round(3).value_counts()
    lowest = counts.get(0.0, 0)
    neighbours = (counts.get(0.001, 0) + counts.get(0.002, 0)) / 2
    assert neighbours > 0 and lowest <= 2 * neighbours


def test_same_seed_same_readings_with_a_reflecting_floor():
    a = degradation.generate(ENERGY, seed=7)
    b = degradation.generate(ENERGY, seed=7)
    assert misata.fingerprint({"r": a})["__all__"] == misata.fingerprint({"r": b})["__all__"]


def test_ceiling_holds_and_keeps_a_monotonic_response_monotonic():
    spec = Degradation(table="readings", units=30, responses=[
        SensorResponse(column="wear", baseline=0.0, at_failure=10.0, noise=1.5, decimals=1,
                       monotonic=True, floor=0.0, ceiling=9.5)])
    df = degradation.generate(spec, seed=11)
    assert df["wear"].min() >= 0 and df["wear"].max() <= 9.5
    assert (df["wear"] == 9.5).any()
    steps = df.groupby("unit_id")["wear"].diff().dropna()
    assert (steps >= 0).all()


@pytest.mark.parametrize("floor, decimals", [(0.001, 0), (0.3, 1), (0.25, 1)])
def test_a_floor_off_the_rounding_grid_still_holds_after_rounding(floor, decimals):
    spec = Degradation(table="readings", units=20, responses=[
        SensorResponse(column="temp_k", baseline=1.0, at_failure=2.0, noise=1.0,
                       decimals=decimals, floor=floor)])
    values = degradation.generate(spec, seed=3)["temp_k"]
    assert values.min() >= floor
    assert values.round(decimals).equals(values)


def test_no_negative_zero_anywhere():
    df = degradation.generate(WEAR, seed=2020)
    for col in ("wear", "delta_t"):
        assert _negative_zeros(df[col]) == 0


def test_negative_zero_is_normalised_on_every_float_column():
    cfg = misata.compat.from_dict_schema({"name": "z", "seed": 5, "tables": {"t": {"rows": 50, "columns": {
        "id": {"type": "int", "unique": True, "min": 1, "max": 50},
        "a": {"type": "float", "min": -1, "max": 1, "decimals": 2},
        "z": {"type": "float", "formula": "a * 0"}}}}})
    table = misata.generate_from_schema(cfg)["t"]
    assert (table["a"] < 0).any()
    for column in table.select_dtypes("float"):
        assert _negative_zeros(table[column]) == 0, column
    streamed = pd.concat([frame for _, frame in misata.generate_stream(cfg)])
    assert _negative_zeros(streamed["z"]) == 0


def test_normalising_zeros_leaves_nan_and_other_columns_alone():
    frame = pd.DataFrame({"x": [-0.0, np.nan, -1.5, 0.0], "n": [-1, 0, 1, 2],
                          "s": ["-0.0", "a", "b", "c"],
                          "f32": np.array([-0.0, 1.0, -0.0, 2.0], dtype="float32")})
    out = DataSimulator._normalise_float_zeros(frame)
    assert _negative_zeros(out["x"].fillna(1.0)) == 0 and out["x"].isna().tolist() == [
        False, True, False, False]
    assert out["x"].iloc[2] == -1.5 and out["f32"].dtype == np.float32
    assert _negative_zeros(out["f32"]) == 0
    assert out["n"].tolist() == [-1, 0, 1, 2] and out["s"].tolist() == ["-0.0", "a", "b", "c"]
    assert _negative_zeros(frame["x"].fillna(1.0)) == 1    # the input is left as it was
    clean = pd.DataFrame({"x": [1.0, 0.0]})
    assert DataSimulator._normalise_float_zeros(clean) is clean


def test_same_seed_same_fingerprint_with_a_floor():
    a = misata.generate_from_schema(misata.compat.from_dict_schema(_schema_with(WEAR)))
    b = misata.generate_from_schema(misata.compat.from_dict_schema(_schema_with(WEAR)))
    assert misata.fingerprint(a)["__all__"] == misata.fingerprint(b)["__all__"]


# --------------------------------------------------------------------------- #
# Declaring bounds
# --------------------------------------------------------------------------- #

def test_bounds_default_to_unset():
    response = SensorResponse(column="wear", baseline=0, at_failure=1)
    assert response.floor is None and response.ceiling is None


def test_a_floor_above_the_ceiling_is_refused():
    with pytest.raises(ValidationError, match="floor"):
        SensorResponse(column="wear", baseline=0, at_failure=1, floor=2.0, ceiling=1.0)


@pytest.mark.parametrize("bound", ["floor", "ceiling"])
def test_a_bound_must_be_a_finite_number(bound):
    with pytest.raises(ValidationError, match=bound):
        SensorResponse(column="wear", baseline=0, at_failure=1, **{bound: float("nan")})


def test_bounds_with_no_value_on_the_rounding_grid_are_refused():
    with pytest.raises(ValidationError, match="decimals"):
        SensorResponse(column="wear", baseline=0.5, at_failure=0.6, decimals=0,
                       floor=0.1, ceiling=0.9)


def test_bound_excluding_baseline_is_refused():
    spec = WEAR.model_copy(update={"responses": [
        SensorResponse(column="wear", baseline=0.0, at_failure=1.0, floor=0.5)]})
    with pytest.raises(InfeasibleSchema) as e:
        misata.generate_from_schema(misata.compat.from_dict_schema(_schema_with(spec)))
    (conflict,) = e.value.conflicts
    assert conflict.kind == "sensor_bound_excludes_baseline"
    assert conflict.where == "readings" and "wear" in conflict.arithmetic


def test_bound_excluding_the_failure_reading_is_refused():
    spec = WEAR.model_copy(update={"responses": [
        SensorResponse(column="wear", baseline=0.0, at_failure=1.0, ceiling=0.8)]})
    conflicts = find_conflicts(misata.compat.from_dict_schema(_schema_with(spec)))
    assert [c.kind for c in conflicts] == ["sensor_bound_excludes_baseline"]
    assert "at_failure" in conflicts[0].arithmetic


def test_bounds_survive_the_yaml_file(tmp_path):
    path = tmp_path / "misata.yaml"
    path.write_text("""
name: fleet
seed: 7
tables:
  readings:
    rows: 10
    columns:
      quality: {type: categorical, choices: [L, H]}
degradations:
  - table: readings
    units: 5
    responses:
      - {column: tool_wear_min, baseline: 0, at_failure: 200, noise: 4, decimals: 0, floor: 0, ceiling: 240}
""")
    schema = misata.yaml_schema.load_yaml_schema(path)
    (response,) = schema.degradations[0].responses
    assert (response.floor, response.ceiling) == (0.0, 240.0)


def test_the_json_schema_accepts_bounds():
    jsonschema = pytest.importorskip("jsonschema")
    import json
    from pathlib import Path

    schema = json.loads((Path(misata.__file__).parent / "_schemas" /
                         "misata.schema.json").read_text())
    document = _schema_with(WEAR)
    document["degradations"][0] = {"table": "readings", "responses": [
        {"column": "wear", "baseline": 0, "at_failure": 1, "floor": 0, "ceiling": 2}]}
    assert list(jsonschema.Draft202012Validator(schema).iter_errors(document)) == []
    document["degradations"][0]["responses"][0]["floor"] = "zero"
    assert list(jsonschema.Draft202012Validator(schema).iter_errors(document))


# --------------------------------------------------------------------------- #
# Rules and certificates
# --------------------------------------------------------------------------- #

def test_floor_implies_non_negative_and_is_certified(tmp_path):
    config = misata.compat.from_dict_schema(_schema_with(WEAR))
    tables = misata.generate_from_schema(config)
    result = attest(_write(tables, tmp_path), config, write=False)
    assert [r["rule"] for r in result.rules] == ["physical.non_negative"]
    assert result.rules[0]["source"] == "implied"
    assert any(i["kind"] == "sensor_floor" for i in result.invariants) and result.passed


def test_only_a_non_negative_floor_implies_the_rule():
    spec = WEAR.model_copy(update={"responses": [
        SensorResponse(column="delta_t", baseline=0.0, at_failure=-2.0, floor=-3.0),
        SensorResponse(column="wear", baseline=0.0, at_failure=1.0, floor=0.0)]})
    (binding,) = implied_bindings(misata.compat.from_dict_schema(_schema_with(spec)))
    assert binding.roles == {"table": "readings", "quantity": "wear"}
    (implied,) = implied_rules(misata.compat.from_dict_schema(_schema_with(spec)))
    assert "wear" in implied.basis and "floor" in implied.basis


def test_sensor_invariants_count_rows_outside_the_bounds():
    spec = WEAR.model_copy(update={"responses": [
        SensorResponse(column="wear", baseline=0.5, at_failure=1.0, floor=0.0, ceiling=2.0)]})
    found = {i.id: i for i in derive_invariants(misata.compat.from_dict_schema(_schema_with(spec)))}
    floor, ceiling = found["readings.wear.sensor_floor"], found["readings.wear.sensor_ceiling"]
    assert (floor.kind, ceiling.kind) == ("sensor_floor", "sensor_ceiling")
    assert floor.expected == "0" and '"wear" < 0' in floor.sql
    assert '"wear" > 2' in ceiling.sql


def test_a_floor_that_does_not_hold_fails_the_certificate(tmp_path):
    config = misata.compat.from_dict_schema(_schema_with(WEAR))
    tables = misata.generate_from_schema(config)
    tables["readings"].loc[0, "wear"] = -0.5
    result = attest(_write(tables, tmp_path), config, write=False)
    assert not result.passed
    failed = {i["kind"] for i in result.invariants if not i["passed"]}
    assert {"sensor_floor", "domain_rule"} <= failed


def test_sensor_bound_enforce_entry_sets_the_floor():
    assert "sensor_bound" in COMPILERS
    spec = _schema_with(_unbounded(WEAR), rules=[NON_NEGATIVE])
    config = misata.compat.from_dict_schema(spec)
    compilation = compile_rules(config)
    assert compilation.conflicts == ()
    wear = compilation.schema.degradations[0].responses[0]
    assert wear.floor == 0.0 and wear.ceiling is None
    assert compilation.rules[0].added == ("readings: sensor_bound column=wear, floor=0",)
    assert config.degradations[0].responses[0].floor is None
    assert compile_rules(compilation.schema).rules[0].satisfied == compilation.rules[0].added


def test_an_explicit_physical_rule_compiles_and_holds(tmp_path):
    config = misata.compat.from_dict_schema(_schema_with(_unbounded(WEAR), rules=[NON_NEGATIVE]))
    tables = misata.generate_from_schema(config)
    assert (tables["readings"]["wear"] < 0).sum() == 0
    result = attest(_write(tables, tmp_path), config, write=False)
    assert [(r["rule"], r["source"]) for r in result.rules] == [
        ("physical.non_negative", "declared")]
    assert result.passed


def test_kelvin_rule_floors_a_temperature_above_absolute_zero():
    spec = Degradation(table="readings", units=20, responses=[
        SensorResponse(column="temp_k", baseline=0.5, at_failure=3.0, noise=1.0, decimals=0)])
    rule = {"rule": "physical.kelvin_positive",
            "roles": {"table": "readings", "temperature": "temp_k"}}
    config = misata.compat.from_dict_schema(_schema_with(spec, rules=[rule]))
    assert compile_rules(config).schema.degradations[0].responses[0].floor == 0.001
    assert misata.generate_from_schema(config)["readings"]["temp_k"].min() >= 1


def test_sensor_bound_without_a_response_is_unenforceable():
    rule = {"rule": "physical.non_negative", "roles": {"table": "readings", "quantity": "rpm"}}
    spec = _schema_with(WEAR, rules=[rule])
    spec["tables"]["readings"]["columns"]["rpm"] = {"type": "float", "min": 0, "max": 9}
    conflicts = find_conflicts(misata.compat.from_dict_schema(spec))
    assert [c.kind for c in conflicts] == ["rule_unenforceable"]
    assert "readings.rpm" in conflicts[0].arithmetic


def test_a_stricter_declared_floor_satisfies_the_rule():
    spec = WEAR.model_copy(update={"responses": [
        SensorResponse(column="wear", baseline=1.0, at_failure=2.0, floor=0.5)]})
    compilation = compile_rules(misata.compat.from_dict_schema(_schema_with(spec, rules=[NON_NEGATIVE])))
    assert compilation.conflicts == ()
    assert compilation.rules[0].satisfied == ("readings: sensor_bound column=wear, floor=0",)
    assert compilation.schema.degradations[0].responses[0].floor == 0.5


def test_a_looser_declared_floor_conflicts_with_the_rule():
    spec = WEAR.model_copy(update={"responses": [
        SensorResponse(column="wear", baseline=1.0, at_failure=2.0, floor=-0.5)]})
    conflicts = find_conflicts(misata.compat.from_dict_schema(_schema_with(spec, rules=[NON_NEGATIVE])))
    assert [c.kind for c in conflicts] == ["rule_enforcement_conflict"]
    assert "floor=-0.5" in conflicts[0].arithmetic


@pytest.mark.parametrize("floor, decimals, holds", [
    (0.5, 0, True), (0.0004, 3, True), (0.001, 3, True), (0.0, 3, False)])
def test_a_kelvin_floor_is_compared_on_the_rounding_grid(floor, decimals, holds):
    spec = Degradation(table="readings", units=5, responses=[
        SensorResponse(column="temp_k", baseline=2.0, at_failure=3.0, decimals=decimals,
                       floor=floor)])
    rule = {"rule": "physical.kelvin_positive",
            "roles": {"table": "readings", "temperature": "temp_k"}}
    conflicts = compile_rules(misata.compat.from_dict_schema(_schema_with(spec, rules=[rule]))).conflicts
    assert [c.kind for c in conflicts] == ([] if holds else ["rule_enforcement_conflict"])


def test_a_declared_ceiling_holds_a_rule_ceiling_only_when_at_or_below_it():
    from misata.rules.enforce import EnforcementConflict, _compile_sensor_bound

    spec = WEAR.model_copy(update={"responses": [
        SensorResponse(column="wear", baseline=0.0, at_failure=1.0, ceiling=1.5)]})
    entry = {"table": "readings", "column": "wear", "ceiling": 2}
    config = misata.compat.from_dict_schema(_schema_with(spec))
    assert _compile_sensor_bound(config, entry)[0] == "satisfied"
    with pytest.raises(EnforcementConflict) as e:
        _compile_sensor_bound(config, {**entry, "ceiling": 1.2})
    assert e.value.kind == "rule_enforcement_conflict" and "ceiling=1.5" in e.value.arithmetic


def test_a_rule_floor_that_excludes_the_baseline_is_refused():
    spec = WEAR.model_copy(update={"responses": [
        SensorResponse(column="wear", baseline=-1.0, at_failure=1.0)]})
    conflicts = find_conflicts(misata.compat.from_dict_schema(_schema_with(spec, rules=[NON_NEGATIVE])))
    assert [c.kind for c in conflicts] == ["rule_enforcement_conflict"]
    assert "baseline" in conflicts[0].arithmetic


def test_a_bound_column_written_only_by_a_degradation_fits_the_binding():
    config = misata.compat.from_dict_schema(_schema_with(WEAR, rules=[NON_NEGATIVE]))
    assert find_conflicts(config) == []
    missing = copy.deepcopy(NON_NEGATIVE)
    missing["roles"]["quantity"] = "wer"
    conflicts = find_conflicts(misata.compat.from_dict_schema(_schema_with(WEAR, rules=[missing])))
    assert [c.kind for c in conflicts] == ["rule_role_unbound"]
