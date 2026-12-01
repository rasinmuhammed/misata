"""Units that wear out, and a remaining-life label that is exact.

The public predictive-maintenance datasets mostly draw every row independently,
so a machine has no history: in AI4I 2020 tool wear falls as often as it rises
between consecutive readings for the same machine, and there is no
remaining-life label at all. These tests pin the properties that make the
difference.
"""

import numpy as np
import pytest

from misata.degradation import defect_frequencies, generate, verify
from misata.schema import Degradation, SensorResponse


def spec(**kw):
    base = dict(
        table="readings", units=40, life_mean=150, life_std=30,
        life_min=60, life_max=300,
        responses=[
            SensorResponse(column="tool_wear_min", baseline=0, at_failure=250,
                           noise=1.0, decimals=0, monotonic=True, floor=0),
            SensorResponse(column="vibration_mm_s", baseline=0.8, at_failure=5.2,
                           shape="exponential", noise=0.05),
        ],
    )
    base.update(kw)
    return Degradation(**base)


class TestBearingPhysics:
    """Fault frequencies follow from geometry. Nothing here is fitted, so the
    numbers are checkable against any vibration handbook."""

    def test_skf_6205_matches_the_published_value(self):
        """The bearing on the Case Western rig, at its documented speed."""
        f = defect_frequencies(1797)
        assert f["BPFO"] == pytest.approx(107.36, abs=0.01)
        assert f["BPFI"] == pytest.approx(162.19, abs=0.01)
        assert f["shaft"] == pytest.approx(29.95, abs=0.01)

    def test_inner_race_always_rings_faster_than_outer(self):
        """BPFI carries a (1 + ratio) where BPFO carries (1 - ratio), so the
        ordering holds for any bearing rather than just this one."""
        for rpm in (600, 1200, 1797, 3600):
            f = defect_frequencies(rpm)
            assert f["BPFI"] > f["BPFO"] > f["FTF"]

    def test_frequencies_scale_linearly_with_speed(self):
        a, b = defect_frequencies(900), defect_frequencies(1800)
        for k in ("BPFO", "BPFI", "BSF", "FTF"):
            assert b[k] == pytest.approx(2 * a[k], rel=1e-9)

    def test_impossible_geometry_is_refused(self):
        with pytest.raises(ValueError):
            defect_frequencies(1797, pitch_diameter=0)
        with pytest.raises(ValueError):
            defect_frequencies(1797, n_elements=0)


class TestRemainingLifeIsExact:
    def test_the_verifier_agrees(self):
        s = spec()
        report = verify(generate(s, seed=1), s)
        assert report["rul_exact"], report["findings"]
        assert report["units"] == 40

    def test_rul_is_life_minus_cycle_for_every_row(self):
        s = spec()
        df = generate(s, seed=2)
        for _, g in df.groupby("unit_id"):
            life = g.cycle.max()
            assert np.array_equal(g.rul_cycles.to_numpy(), life - g.cycle.to_numpy())

    def test_each_unit_fails_exactly_once_at_rul_zero(self):
        df = generate(spec(), seed=3)
        per_unit = df.groupby("unit_id").machine_failure.sum()
        assert (per_unit == 1).all()
        assert (df.loc[df.machine_failure == 1, "rul_cycles"] == 0).all()

    def test_row_count_is_the_sum_of_the_lives(self):
        """Not a number anyone chose. Truncating a history at a round number
        would throw away the end of the life, which is the part that matters."""
        df = generate(spec(), seed=4)
        assert len(df) == df.groupby("unit_id").cycle.max().sum()


class TestDegradationIsReal:
    def test_damage_rises_to_exactly_one(self):
        df = generate(spec(), seed=5)
        for _, g in df.groupby("unit_id"):
            d = g.sort_values("cycle").damage.to_numpy()
            assert (np.diff(d) > 0).all(), "damage must be strictly increasing"
            assert d[-1] == pytest.approx(1.0, abs=1e-6)

    def test_a_cumulative_measurement_never_falls(self):
        """Material does not come back. Noise alone made wear decrease on about
        a third of consecutive readings, which is the exact criticism aimed at
        AI4I, so `monotonic` has to hold under noise."""
        df = generate(spec(), seed=6)
        drops = df.groupby("unit_id").tool_wear_min.apply(
            lambda s: (s.diff().dropna() < 0).sum()).sum()
        assert drops == 0

    def test_wear_tracks_time_rather_than_wandering(self):
        """AI4I scores -0.024 here."""
        df = generate(spec(), seed=7)
        assert df.cycle.corr(df.tool_wear_min) > 0.85

    def test_sensors_carry_the_damage_signature(self):
        df = generate(spec(), seed=8)
        assert df.damage.corr(df.vibration_mm_s) > 0.8

    def test_an_exponential_response_stays_flat_then_climbs(self):
        """A health indicator that rises linearly is not what a spall does."""
        df = generate(spec(units=1, life_mean=200, life_std=0), seed=9)
        v = df.sort_values("cycle").vibration_mm_s.to_numpy()
        first_half = v[: len(v) // 2].max() - v[0]
        second_half = v[-1] - v[len(v) // 2]
        assert second_half > 3 * first_half


class TestTheLabelIsLearnable:
    def test_a_model_beats_guessing_the_mean_on_unseen_units(self):
        """The point of an exact label is that something can learn it. Held-out
        units, so this is generalisation across machines rather than
        interpolation within one."""
        pytest.importorskip("sklearn")
        from sklearn.ensemble import RandomForestRegressor
        from sklearn.metrics import mean_absolute_error

        df = generate(spec(units=60), seed=10)
        units = df.unit_id.unique()
        tr = df[df.unit_id.isin(units[:45])]
        te = df[df.unit_id.isin(units[45:])]
        X = ["tool_wear_min", "vibration_mm_s"]

        model = RandomForestRegressor(n_estimators=60, random_state=0).fit(
            tr[X], tr.rul_cycles)
        mae = mean_absolute_error(te.rul_cycles, model.predict(te[X]))
        naive = mean_absolute_error(
            te.rul_cycles, np.full(len(te), tr.rul_cycles.mean()))
        assert mae < naive * 0.6, f"MAE {mae:.1f} vs naive {naive:.1f}"


class TestRefusals:
    def test_an_impossible_life_range_is_refused(self):
        with pytest.raises(ValueError, match="life_min"):
            generate(spec(life_min=300, life_max=100), seed=1)

    def test_an_empty_fleet_is_refused(self):
        with pytest.raises(ValueError, match="at least one unit"):
            generate(spec(units=0), seed=1)

    def test_failure_mode_weights_must_be_positive(self):
        with pytest.raises(ValueError, match="sum to more than zero"):
            generate(spec(failure_mode_column="mode",
                          failure_modes={"A": 0.0, "B": 0.0}), seed=1)


class TestItIsDeclarable:
    def test_a_degradation_survives_the_yaml_file(self, tmp_path):
        """Three defects this week were a declaration that loaded empty."""
        import misata
        path = tmp_path / "misata.yaml"
        path.write_text("""
name: fleet
seed: 7
tables:
  readings:
    rows: 10
    columns:
      quality: {type: categorical, choices: [L, M, H]}
degradations:
  - table: readings
    units: 12
    life_mean: 100
    life_std: 10
    life_min: 50
    life_max: 200
    failure_mode_column: failure_mode
    failure_modes: {TWF: 0.6, HDF: 0.4}
    responses:
      - {column: tool_wear_min, baseline: 0, at_failure: 200, monotonic: true, decimals: 0, floor: 0}
""")
        schema = misata.yaml_schema.load_yaml_schema(path)
        assert len(schema.degradations) == 1
        d = schema.degradations[0]
        assert d.units == 12
        assert d.responses and d.responses[0].monotonic is True

        tables = misata.generate_from_schema(schema)["readings"]
        assert "rul_cycles" in tables.columns
        assert tables.unit_id.nunique() == 12
        # Columns the table declares itself still arrive.
        assert "quality" in tables.columns

    def test_a_degradation_survives_the_dict_path_too(self):
        """Registering the envelope key is not the same as building the object.

        The key was accepted by `from_dict_schema` and nothing was constructed,
        so the contract test passed while the declaration did nothing. Both
        schema entry points have to build it, because wiring one is how four
        earlier defects shipped.
        """
        import misata
        cfg = misata.compat.from_dict_schema({
            "readings": {"__rows__": 5,
                         "quality": {"type": "categorical", "choices": ["L", "H"]}},
            "__degradations__": [{
                "table": "readings", "units": 6,
                "life_mean": 40, "life_std": 5, "life_min": 20, "life_max": 80,
                "responses": [{"column": "wear", "baseline": 0, "at_failure": 100,
                               "monotonic": True, "decimals": 0, "floor": 0}],
            }],
        })
        assert len(cfg.degradations) == 1, "envelope key registered but inert"
        table = misata.generate_from_schema(cfg)["readings"]
        assert table.unit_id.nunique() == 6
        assert "rul_cycles" in table.columns


def test_every_response_shape_validates_against_the_json_schema():
    """The published JSON Schema accepts every shape the model does."""
    import json
    from pathlib import Path
    from typing import get_args

    import misata

    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((Path(misata.__file__).parent / "_schemas" /
                         "misata.schema.json").read_text())
    shapes = get_args(SensorResponse.model_fields["shape"].annotation)
    assert "kurtosis" in shapes
    for shape in shapes:
        document = {"name": "fleet", "tables": {"readings": {"rows": 10, "columns": {
            "quality": {"type": "categorical", "choices": ["L", "H"]}}}},
            "degradations": [{"table": "readings", "responses": [
                {"column": "kurtosis", "baseline": 3, "at_failure": 11, "shape": shape}]}]}
        assert list(jsonschema.Draft202012Validator(schema).iter_errors(document)) == [], shape


# --------------------------------------------------------------------------- #
# Certificates: the trajectory guarantees are attested on the written files
# --------------------------------------------------------------------------- #

#: The published predictive-maintenance shape: monotonic tool wear floored at
#: zero, process and air temperatures in kelvin, a failure label on each
#: unit's last cycle and an exact remaining-life label.
RECIPE = Degradation(
    table="readings", units=60, life_mean=180, life_std=40, life_min=40, life_max=400,
    unit_variation=0.1,
    responses=[
        SensorResponse(column="tool_wear_min", baseline=0, at_failure=240, noise=2.0,
                       decimals=0, monotonic=True, floor=0),
        SensorResponse(column="process_temperature_k", baseline=310.0, at_failure=313.5,
                       noise=0.4, decimals=1),
        SensorResponse(column="air_temperature_k", baseline=300.0, at_failure=301.0,
                       noise=0.3, decimals=1),
    ],
)

KELVIN = [{"rule": "physical.kelvin_positive",
           "roles": {"table": "readings", "temperature": column}}
          for column in ("process_temperature_k", "air_temperature_k")]

TRAJECTORY_KINDS = {"failure_label", "rul_terminal", "rul_monotonic",
                    "cycle_sequence", "sensor_monotonic"}


def _schema_with(degradation: Degradation, **changes):
    import misata

    schema = {"name": "fleet", "seed": 2020,
              "tables": {"readings": {"rows": 10, "columns": {
                  "quality": {"type": "categorical", "choices": ["L", "M", "H"]}}}},
              "degradations": [degradation.model_dump()]}
    schema.update(changes)
    return misata.compat.from_dict_schema(schema)


def _write(tables, directory):
    for name, frame in tables.items():
        frame.to_parquet(directory / f"{name}.parquet", index=False)
    return directory


def _attest(tables, config, directory):
    from misata.attestation import attest

    return attest(_write(tables, directory), config, write=False)


def _last_rows(df, unit_column="unit_id"):
    return df.groupby(unit_column)["cycle"].idxmax()


def test_a_degradation_schema_attests(tmp_path):
    import misata

    config = _schema_with(spec(responses=[spec().responses[0]]))
    result = _attest(misata.generate_from_schema(config), config, tmp_path)
    kinds = {i["kind"] for i in result.invariants}
    assert TRAJECTORY_KINDS | {"sensor_floor"} <= kinds and result.passed


def test_the_published_recipe_attests(tmp_path):
    import misata

    config = _schema_with(RECIPE, rules=KELVIN)
    result = _attest(misata.generate_from_schema(config), config, tmp_path)
    ids = {i["id"] for i in result.invariants}
    assert {"readings.machine_failure.failure_label", "readings.rul_cycles.rul_terminal",
            "readings.rul_cycles.rul_monotonic", "readings.cycle.cycle_sequence",
            "readings.tool_wear_min.sensor_monotonic",
            "readings.tool_wear_min.sensor_floor"} <= ids
    assert "readings.process_temperature_k.sensor_monotonic" not in ids
    assert result.passed, result.failures


def _label_off_the_last_cycle(df):
    first = df.index[(df["unit_id"] == "U0001") & (df["cycle"] == 5)][0]
    df.loc[first, ["machine_failure", "rul_cycles"]] = [1, 0]


def _rul_shifted_up(df):
    df.loc[df["unit_id"] == "U0002", "rul_cycles"] += 1


def _rul_rows_swapped(df):
    rows = df.index[(df["unit_id"] == "U0003") & df["cycle"].isin([10, 11])]
    df.loc[rows, "rul_cycles"] = df.loc[rows[::-1], "rul_cycles"].to_numpy()


def _cycle_repeated(df):
    df.loc[df.index[(df["unit_id"] == "U0004") & (df["cycle"] == 2)], "cycle"] = 1


def _wear_falls(df):
    df.loc[_last_rows(df)["U0005"], "tool_wear_min"] = 0


def _wear_negative(df):
    df.loc[df.index[df["unit_id"] == "U0006"][0], "tool_wear_min"] = -1


@pytest.mark.parametrize("corrupt, failing", [
    (_label_off_the_last_cycle, "readings.machine_failure.failure_label"),
    (_rul_shifted_up, "readings.rul_cycles.rul_terminal"),
    (_rul_rows_swapped, "readings.rul_cycles.rul_monotonic"),
    (_cycle_repeated, "readings.cycle.cycle_sequence"),
    (_wear_falls, "readings.tool_wear_min.sensor_monotonic"),
    (_wear_negative, "readings.tool_wear_min.sensor_floor"),
])
def test_a_broken_trajectory_fails_the_invariant_that_names_it(tmp_path, corrupt, failing):
    import misata

    config = _schema_with(RECIPE, rules=KELVIN)
    tables = misata.generate_from_schema(config)
    corrupt(tables["readings"])
    result = _attest(tables, config, tmp_path)
    assert not result.passed
    assert failing in {i["id"] for i in result.failures}


MAINTENANCE = {
    "condition_based": {"maintenance_policy": "condition_based",
                        "maintenance_trigger_damage": 0.55, "maintenance_restoration": 0.65,
                        "maintenance_wear_penalty": 0.10},
    "scheduled": {"maintenance_policy": "scheduled", "maintenance_interval_cycles": 60,
                  "maintenance_restoration": 0.5, "maintenance_wear_penalty": 0.2},
}


@pytest.mark.parametrize("policy", sorted(MAINTENANCE))
def test_a_maintained_fleet_certifies_remaining_life_per_cycle(tmp_path, policy):
    import misata

    config = _schema_with(RECIPE.model_copy(update=MAINTENANCE[policy]))
    result = _attest(misata.generate_from_schema(config), config, tmp_path)
    assert TRAJECTORY_KINDS <= {i["kind"] for i in result.invariants}
    assert result.passed, result.failures


MACHINES = {"readings": {"rows": 10, "columns": {
                "quality": {"type": "categorical", "choices": ["L", "M", "H"]},
                "logged_at": {"type": "date"}}},
            "machines": {"rows": 60, "columns": {"unit_id": {"type": "text"},
                                                 "churned": {"type": "boolean"}}}}

#: Declarations that rewrite a degradation's columns after generation, with the
#: claims each leaves uncertified and the name it is reported under.
REWRITERS = {
    "group_shares": ({"group_shares": [{
        "table": "readings", "measure": "tool_wear_min", "group_column": "quality",
        "shares": {"L": 0.2, "M": 0.3, "H": 0.5}}]},
        {"readings.tool_wear_min.sensor_monotonic", "readings.tool_wear_min.sensor_floor"},
        "group_shares"),
    "joint_distribution": ({"joint_distributions": [{
        "name": "failures", "table": "readings",
        "margins": {"machine_failure": {"0": 0.9, "1": 0.1},
                    "quality": {"L": 0.5, "M": 0.3, "H": 0.2}}}]},
        {"readings.machine_failure.failure_label", "readings.rul_cycles.rul_terminal"},
        "joint_distribution 'failures'"),
    "time_grid": ({"time_grids": [{"table": "readings", "column": "cycle",
                                   "minute_grid": 15}]},
                  {"readings.cycle.cycle_sequence", "readings.machine_failure.failure_label",
                   "readings.rul_cycles.rul_monotonic",
                   "readings.tool_wear_min.sensor_monotonic"}, "time_grids"),
    "lifecycle": ({"lifecycles": [{
        "name": "states", "table": "readings", "state_column": "rul_cycles",
        "states": [{"name": "a"}, {"name": "b"}], "transitions": [["a", "b"]]}]},
        {"readings.rul_cycles.rul_terminal", "readings.rul_cycles.rul_monotonic"},
        "lifecycle 'states'"),
    "bitemporal": ({"bitemporal": [{
        "name": "history", "table": "readings", "entity_columns": ["unit_id"],
        "valid_from": "cycle", "valid_to": "rul_cycles", "recorded_at": "logged_at",
        "superseded_at": "replaced_at"}]},
        {"readings.cycle.cycle_sequence", "readings.rul_cycles.rul_terminal"},
        "bitemporal 'history'"),
    "event_log": ({"event_logs": [{
        "name": "log", "table": "readings", "entity_table": "machines",
        "entity_key": "unit_id", "event_type_column": "machine_failure",
        "event_time_column": "logged_at", "state_events": {}, "filler_events": ["x"]}]},
        {"readings.machine_failure.failure_label", "readings.cycle.cycle_sequence"},
        "event_log 'log'"),
    "cascade": ({"events": [{
        "name": "recall", "table": "machines", "column": "churned",
        "condition": "churned == True", "modifier_type": "set", "modifier_value": True,
        "propagate_to": {"readings": {"tool_wear_min": 0}}}]},
        {"readings.tool_wear_min.sensor_monotonic"}, "cascade 'recall'"),
    "duplicates": ({"duplicates": [{"table": "readings", "count": 5}]},
                   {"readings.cycle.cycle_sequence", "readings.machine_failure.failure_label",
                    "readings.tool_wear_min.sensor_floor"}, "duplicates"),
    "missingness": ({"missingness": [{"table": "readings", "column": "rul_cycles",
                                      "rate": 0.1}]},
                    {"readings.rul_cycles.rul_terminal", "readings.rul_cycles.rul_monotonic"},
                    "missingness"),
}


@pytest.mark.parametrize("name", sorted(REWRITERS))
def test_claims_on_rewritten_columns_are_skipped_and_named(tmp_path, name):
    import misata

    declaration, skipped, writer = REWRITERS[name]
    config = _schema_with(RECIPE, tables=MACHINES, **declaration)
    result = _attest(misata.generate_from_schema(config), config, tmp_path)
    assert result.passed, result.failures
    named = {claim["id"]: claim["reason"] for claim in result.skipped}
    assert skipped <= set(named)
    assert not skipped & {i["id"] for i in result.invariants}
    assert all(f"rewritten by {writer}" in named[claim] for claim in skipped), named


def test_a_column_nothing_rewrites_keeps_its_claims():
    from misata.attestation import derive_invariants, skipped_claims

    config = _schema_with(RECIPE, **REWRITERS["missingness"][0])
    ids = {i.id for i in derive_invariants(config)}
    assert {"readings.machine_failure.failure_label", "readings.cycle.cycle_sequence",
            "readings.tool_wear_min.sensor_monotonic"} <= ids
    assert {c["reason"] for c in skipped_claims(config)} == {
        "rul_cycles is rewritten by missingness"}


def test_explain_names_each_skipped_claim():
    import misata

    config = _schema_with(RECIPE, **REWRITERS["group_shares"][0])
    report = misata.explain(config)
    skipped = {c["id"]: c["reason"] for c in report.to_dict()["skipped"]}
    assert skipped["readings.tool_wear_min.sensor_monotonic"] == (
        "tool_wear_min is rewritten by group_shares")
    assert "skips readings.tool_wear_min.sensor_monotonic: tool_wear_min is rewritten by " \
           "group_shares" in report.summary()


def test_an_omitted_floor_rule_names_its_rewriter():
    from misata.rules.binding import implied_rules

    config = _schema_with(RECIPE, **REWRITERS["group_shares"][0])
    (implied,) = implied_rules(config)
    assert implied.omitted == "tool_wear_min is rewritten by group_shares"


def test_a_frozen_v1_reader_verifies_a_certificate_with_skipped_claims(tmp_path):
    import misata
    from misata.attestation import attest
    from tests.fixtures import attestation_verify_v1 as v1

    config = _schema_with(RECIPE, **REWRITERS["group_shares"][0])
    result = attest(_write(misata.generate_from_schema(config), tmp_path), config)
    assert result.skipped and result.passed
    ok, lines = v1.verify(tmp_path)
    assert ok, lines


def test_a_certificate_with_nothing_skipped_has_no_skipped_key(tmp_path):
    import misata

    config = _schema_with(RECIPE)
    result = _attest(misata.generate_from_schema(config), config, tmp_path)
    assert "skipped" not in result.statement["predicate"]


MODES = {"failure_mode_column": "failure_type",
         "failure_modes": {"heat_dissipation": 1.0, "tool_wear": 2.0, "power": 1.0}}


def test_the_failure_mode_is_certified_on_the_last_cycle(tmp_path):
    import misata

    config = _schema_with(RECIPE.model_copy(update=MODES))
    tables = misata.generate_from_schema(config)
    result = _attest(tables, config, tmp_path)
    assert "readings.failure_type.failure_mode" in {i["id"] for i in result.invariants}
    assert result.passed, result.failures

    df = tables["readings"]
    df.loc[df.index[(df["unit_id"] == "U0001") & (df["cycle"] == 3)], "failure_type"] = "power"
    broken = _attest(tables, config, tmp_path)
    assert "readings.failure_type.failure_mode" in {i["id"] for i in broken.failures}


def test_a_failure_mode_unnamed_on_the_last_cycle_fails(tmp_path):
    import misata

    config = _schema_with(RECIPE.model_copy(update=MODES))
    tables = misata.generate_from_schema(config)
    df = tables["readings"]
    df.loc[_last_rows(df)["U0002"], "failure_type"] = "none"
    result = _attest(tables, config, tmp_path)
    assert "readings.failure_type.failure_mode" in {i["id"] for i in result.failures}


def test_a_mode_named_none_is_not_certified():
    from misata.attestation import derive_invariants

    modes = {**MODES, "failure_modes": {"none": 1.0, "heat_dissipation": 1.0}}
    config = _schema_with(RECIPE.model_copy(update=modes))
    assert "failure_mode" not in {i.kind for i in derive_invariants(config)}


def test_a_table_holds_one_degradation():
    from misata.feasibility import find_conflicts

    second = RECIPE.model_copy(update={"units": 5})
    config = _schema_with(RECIPE)
    config.degradations.append(second)
    (conflict,) = [c for c in find_conflicts(config) if c.kind == "degradation_table_shared"]
    assert conflict.where == "readings"
    assert conflict.declarations == ["degradations[0] on readings",
                                     "degradations[1] on readings"]


def test_predictive_maintenance_example_has_no_negative_wear():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "examples" / "predictive_maintenance_full.py"
    module_spec = importlib.util.spec_from_file_location("predictive_maintenance_full", path)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    _spec, df, _events = module.build(units=100, seed=2020)
    assert (df["ae_energy_mv2s"] < 0).sum() == 0
