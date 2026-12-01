"""Generation draws only from the schema's seeded streams.

NumPy's global random state is neither read nor advanced: the same schema and
seed give the same rows whatever the caller did to ``np.random``, and a
caller's own ``np.random`` sequence is the same with or without a generation
in between.
"""

import importlib.util
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import misata
from misata.formulas import FormulaEngine

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("snapshot_goldens", ROOT / "tools" / "snapshot_goldens.py")
SNAPSHOT = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SNAPSHOT)


def _jittered(seed: int = 4) -> dict:
    return {
        "__seed__": seed,
        "orders": {
            "__rows__": 500,
            "order_id": {"type": "integer", "primary_key": True},
            "amount": {"type": "float", "min": 10, "max": 100},
            "jittered": {"type": "float", "formula": "amount * (1 + random() * 0.1)"},
            "die": {"type": "integer", "formula": "randint(1, 7)"},
            "coin": {"type": "float", "formula": "np.random()"},
        },
    }


def _generate(schema) -> dict:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return misata.generate_from_schema(misata.load_schema(schema))


def test_random_in_a_formula_draws_from_the_schema_seed():
    np.random.seed(1)
    first = _generate(_jittered())
    np.random.seed(2)
    second = _generate(_jittered())
    assert misata.fingerprint(first) == misata.fingerprint(second)
    assert misata.fingerprint(_generate(_jittered(5))) != misata.fingerprint(first)


def test_random_in_a_formula_draws_once_per_row():
    orders = _generate(_jittered())["orders"]
    ratio = orders["jittered"] / orders["amount"]
    assert ratio.between(1.0, 1.1).all() and ratio.nunique() > 400
    assert set(orders["die"]) == set(range(1, 7))
    assert orders["coin"].between(0, 1).all() and orders["coin"].nunique() > 400


def test_a_formula_engine_without_a_generator_refuses_random():
    frame = pd.DataFrame({"x": [1.0, 2.0]})
    with pytest.raises(ValueError, match="rng"):
        FormulaEngine({}).evaluate(frame, "x * random()")
    drawn = FormulaEngine({}, rng=np.random.default_rng(3)).evaluate(frame, "x * random()")
    assert len(drawn) == 2


@pytest.mark.parametrize("schema", [
    pytest.param(lambda: _jittered(), id="formula_random"),
    *[pytest.param(lambda s=sentence: misata.parse(s, rows=150), id=domain)
      for domain, sentence in SNAPSHOT.SENTENCES.items()],
])
def test_generation_leaves_the_global_state_alone(schema):
    np.random.seed(11)
    before = np.random.get_state()
    built = schema()
    if isinstance(built, dict):
        _generate(built)
    else:
        built.seed = 42
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            misata.generate_from_schema(built)
    after = np.random.get_state()
    assert before[0] == after[0] and np.array_equal(before[1], after[1]) and before[2:] == after[2:]


def _global_states():
    import random

    return np.random.get_state(), random.getstate()


def _assert_untouched(before) -> None:
    after = _global_states()
    (np_before, py_before), (np_after, py_after) = before, after
    assert np_before[0] == np_after[0] and np.array_equal(np_before[1], np_after[1])
    assert np_before[2:] == np_after[2:]
    assert py_before == py_after


def _ratio(seed):
    from misata.constraints import RatioConstraint

    frame = pd.DataFrame({"tier": ["x"] * 200})
    return RatioConstraint("tier", {"a": 0.5, "b": 0.3, "c": 0.2}, seed=seed).apply(frame)["tier"].tolist()


def _smart(seed):
    from misata.smart_values import SmartValueGenerator, smart_generate

    gen = SmartValueGenerator(seed=seed)
    return (gen.generate_composite_pool("company_name", 50)
            + gen.generate_composite_pool("status", 300)
            + gen.generate_with_template("{a}-{b}", 20, {"a": ["x", "y"], "b": ["1", "2"]})
            + smart_generate("status", "orders", 20, seed=seed))


def _legacy_generators(seed):
    from misata.generators.base import GeneratorFactory, TextGenerator

    text = TextGenerator(seed=seed)
    ints = GeneratorFactory.get_generator("int", seed=seed)
    values = ints.generate(50, {"min": 1, "max": 99})
    return ([text._expand_pattern(r"[A-Z]{3}\d{2,4}") for _ in range(20)]
            + [text._expand_pattern(r"\d{9}") for _ in range(20)]
            + list(values)
            + list(ints.inject_nulls(np.arange(50.0), 0.3))
            + list(ints.inject_outliers(np.arange(50.0), 0.3)))


def _customized(seed):
    from misata.customization import (
        age_generator,
        percentage_generator,
        price_generator,
        rating_generator,
    )

    return [list(make(seed=seed)(40)) for make in (price_generator, age_generator,
                                                   rating_generator, percentage_generator)]


@pytest.mark.parametrize("draw", [_ratio, _smart, _legacy_generators, _customized],
                         ids=["ratio_constraint", "smart_values", "legacy_generators",
                              "customization"])
def test_helpers_draw_from_their_own_seeded_stream(draw):
    import random

    np.random.seed(3)
    random.seed(3)
    before = _global_states()
    first = draw(7)
    _assert_untouched(before)
    np.random.seed(4)
    random.seed(4)
    assert draw(7) == first
    assert draw(8) != first


def test_an_unseeded_evalpack_picks_its_seed_without_the_global_state(tmp_path):
    pytest.importorskip("duckdb")
    import random

    from misata.evalpack import build_evalpack

    schema = misata.load_schema({"tables": {"t": {"rows": 30, "columns": {
        "t_id": {"type": "int", "unique": True},
        "amount": {"type": "float", "min": 1, "max": 9}}}}})
    assert schema.seed is None
    np.random.seed(5)
    random.seed(5)
    before = _global_states()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        build_evalpack(schema, tmp_path / "pack")
    _assert_untouched(before)
    assert schema.seed is not None


def test_a_recomputed_random_formula_draws_the_same_values():
    schema = {
        "__seed__": 6,
        "customers": {"__rows__": 50,
                      "customer_id": {"type": "integer", "primary_key": True},
                      "spend": {"type": "float", "rollup": {
                          "from_table": "orders", "fk": "customer_id", "agg": "sum",
                          "column": "amount"}}},
        "orders": {"__rows__": 23_000,
                   "order_id": {"type": "integer", "primary_key": True},
                   "customer_id": {"type": "foreign_key", "foreign_key": {
                       "table": "customers", "column": "customer_id"}},
                   "amount": {"type": "float", "min": 1, "max": 100},
                   "noise": {"type": "float", "formula": "random()"},
                   "share": {"type": "float",
                             "formula": "amount / @customers.spend + 0 * noise + random()"}},
    }
    orders = _generate(schema)["orders"]
    spend = _generate(schema)["customers"].set_index("customer_id")["spend"]
    jitter = orders["share"] - orders["amount"] / orders["customer_id"].map(spend)
    assert jitter.between(0, 1).all()
    first = misata.compat.from_dict_schema(schema)
    from misata.simulator import DataSimulator

    sim = DataSimulator(first)
    chunk = sim._apply_formula_columns(orders.iloc[10_000:20_000].reset_index(drop=True),
                                       "orders", only={"noise"}, row_offset=10_000)
    assert np.array_equal(chunk["noise"].to_numpy(), orders["noise"].iloc[10_000:20_000].to_numpy())
    whole = sim._apply_formula_columns(orders.copy(), "orders", only={"noise"})
    assert np.array_equal(whole["noise"].to_numpy(), orders["noise"].to_numpy())
