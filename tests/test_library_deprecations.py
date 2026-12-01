"""Generating data triggers no deprecation warning from pandas or NumPy.

A user who runs with ``-W error::DeprecationWarning`` must get rows, not an
exception, whichever supported pandas and NumPy they resolve. The run-time
checks turn every ``DeprecationWarning`` and ``FutureWarning`` attributed to
a ``misata`` module into an error while generating dated templates and
schemas. Some deprecations only warn on newer pandas than the one the suite
pins, so a static check also refuses the deprecated datetime accessors and
NumPy's unit-less ``NaT`` in the package source.
"""

from __future__ import annotations

import ast
import contextlib
import warnings
from collections.abc import Iterator
from pathlib import Path

import pytest

import misata

PACKAGE = Path(misata.__file__).resolve().parent

#: Datetime accessors pandas deprecates in favour of their snake-case names.
DEPRECATED_ACCESSORS = {
    "dayofweek": "day_of_week",
    "dayofyear": "day_of_year",
    "daysinmonth": "days_in_month",
    "weekofyear": "isocalendar().week",
}

SENTENCES = [
    "A hospital with patients, doctors and appointments",
    "A SaaS company with subscriptions and churn",
    "A pharma research team logging timesheets for clinical trials",
    "A streaming service with subscribers, episodes and watch history",
    "An HR system with employees, payroll and hiring",
]


@contextlib.contextmanager
def _strict() -> Iterator[None]:
    """A block in which a deprecation raised from ``misata`` code is an error."""
    with warnings.catch_warnings():
        for category in (DeprecationWarning, FutureWarning):
            warnings.filterwarnings("error", category=category, module=r"misata(\.|$)")
        yield


@pytest.mark.parametrize("sentence", SENTENCES)
def test_templates_generate_without_deprecations(sentence: str):
    with _strict():
        tables = misata.generate(sentence, rows=200, seed=42)
    assert tables


def _lifecycle_schema():
    from misata.schema import Column, Lifecycle, LifecycleState, SchemaConfig, Table

    window = {"start": "2024-01-01", "end": "2024-12-31"}
    stamps = ["placed_at", "shipped_at", "completed_at"]
    return SchemaConfig(
        name="orders",
        tables=[Table(name="orders", row_count=300)],
        columns={"orders": [
            Column(name="order_id", type="int", unique=True, distribution_params={"min": 1, "max": 300}),
            Column(name="order_date", type="datetime",
                   distribution_params={"start": "2024-01-01", "end": "2024-06-30"}),
            Column(name="status", type="categorical",
                   distribution_params={"choices": ["placed", "shipped", "completed"]}),
            *[Column(name=name, type="datetime", nullable=True, distribution_params=window)
              for name in stamps],
        ]},
        lifecycles=[Lifecycle(
            name="order_lifecycle", table="orders", state_column="status",
            start_column="order_date", initial="placed",
            states=[LifecycleState(name=state, timestamp=stamp)
                    for state, stamp in zip(["placed", "shipped", "completed"], stamps)],
            transitions=[("placed", "shipped"), ("shipped", "completed")],
            weights={"placed": 0.3, "shipped": 0.3, "completed": 0.4},
        )],
        seed=7,
    )


def test_lifecycle_generates_without_deprecations():
    with _strict():
        tables = misata.generate_from_schema(_lifecycle_schema())
    assert tables["orders"]["shipped_at"].isna().any()


def _sources() -> list[Path]:
    return sorted(PACKAGE.rglob("*.py"))


def test_no_deprecated_datetime_accessors():
    found = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in DEPRECATED_ACCESSORS:
                found.append(f"{path.relative_to(PACKAGE)}:{node.lineno} .{node.attr} "
                             f"(use .{DEPRECATED_ACCESSORS[node.attr]})")
    assert not found, "\n".join(found)


def test_no_unitless_numpy_nat():
    found = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"datetime64", "timedelta64"}
                    and len(node.args) == 1 and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "NaT"):
                found.append(f"{path.relative_to(PACKAGE)}:{node.lineno}")
    assert not found, "NaT needs a unit, e.g. np.datetime64('NaT', 'ns'):\n" + "\n".join(found)
