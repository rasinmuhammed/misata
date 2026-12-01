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
