"""Outcome curve stress tests.

Outcome curves are the narrative differentiator: a plain-English business
story produces a generated dataset whose monthly aggregates *exactly* match
the trajectory the user described.  These tests guard the contract that a
SaaS revenue ramp, a fintech transaction surge, or an ecommerce holiday
peak — written as a sentence — actually appears in the output.
"""

from __future__ import annotations

import pandas as pd
import pytest

import misata
from misata.story_parser import StoryParser


# ---------------------------------------------------------------------------
# Anchor extraction
# ---------------------------------------------------------------------------


def test_two_anchors_interpolate_linearly():
    """A 'from X in Jan to Y in Dec' story produces a 12-month linear interpolation."""
    schema = misata.parse(
        "A SaaS company with revenue rising from 50k in January 2023 to 200k in December 2023"
    )
    assert schema.outcome_curves, "Expected at least one outcome curve"
    curve = schema.outcome_curves[0]

    assert len(curve.curve_points) == 12
    points = {p["month"]: p["target_value"] for p in curve.curve_points}
    assert points[1] == pytest.approx(50_000, abs=1)
    assert points[12] == pytest.approx(200_000, abs=1)
    # Monotonic upward
    monthly = [points[m] for m in range(1, 13)]
    assert monthly == sorted(monthly), "Expected monotonically increasing curve"


def test_year_in_anchor_is_not_treated_as_value():
    """Regression: 'Jan 2023' must not be parsed as 'Jan with target value 2023'."""
    schema = misata.parse(
        "A SaaS company with revenue going from 100k in Jan 2024 to 500k in Dec 2024"
    )
    curve = schema.outcome_curves[0]
    targets = [p["target_value"] for p in curve.curve_points]
    # No anchor should be exactly 2024 — that's the year, not a target
    assert 2024 not in targets
    assert max(targets) == pytest.approx(500_000, abs=1)
    assert min(targets) == pytest.approx(100_000, abs=1)


def test_qualitative_modifier_creates_dip():
    """'dip in March' must produce a March value below the surrounding months."""
    schema = misata.parse(
        "A SaaS company with revenue from 100k in January to 200k in December, "
        "but a dip in March"
    )
    curve = schema.outcome_curves[0]
    points = {p["month"]: p["target_value"] for p in curve.curve_points}
    # March must be lower than its neighbours
    assert points[3] < points[2], "March should dip below February"
    assert points[3] < points[4], "March should dip below April"


def test_qualitative_modifier_creates_peak():
    """'peak in November' must produce November above neighbours."""
    schema = misata.parse(
        "An ecommerce store with orders rising from 1000 in January to 5000 in December, "
        "with a peak in November"
    )
    curve = schema.outcome_curves[0]
    points = {p["month"]: p["target_value"] for p in curve.curve_points}
    assert points[11] >= points[10]
    assert points[11] >= points[12]


# ---------------------------------------------------------------------------
# Generated data hits the curve targets
# ---------------------------------------------------------------------------


def _monthly_aggregate(df: pd.DataFrame, value_col: str, time_col: str) -> dict:
    """Sum a value column by month for outcome-curve verification."""
    series_time = pd.to_datetime(df[time_col])
    grouped = df.groupby(series_time.dt.to_period("M"))[value_col].sum()
    return {p.month: float(v) for p, v in grouped.items()}


def test_saas_revenue_curve_shapes_real_data():
    """Generated SaaS subscription totals must follow the described shape, not be random."""
    schema = misata.parse(
        "A SaaS company with 2000 users and revenue rising from 50k in January 2023 to "
        "200k in December 2023"
    )
    schema.seed = 42
    tables = misata.generate_from_schema(schema)

    curve = schema.outcome_curves[0]
    df = tables[curve.table]

    # The aggregate need not match the targets exactly (other realism rules
    # also apply), but the shape must be monotonically growing — January
    # totals should be lower than December totals.
    monthly = _monthly_aggregate(df, curve.column, curve.time_column)
    if not monthly:
        pytest.skip("Generated data produced no time buckets — skipping shape check")

    early = sum(v for m, v in monthly.items() if m <= 3)
    late = sum(v for m, v in monthly.items() if m >= 10)
    assert late > early, (
        f"Expected late-year totals to exceed early-year totals "
        f"(early={early:.0f}, late={late:.0f})"
    )


# ---------------------------------------------------------------------------
# Robustness — outcome-curve detection must not crash on edge cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "story",
    [
        "A SaaS company with no narrative",                                       # no curve signal
        "A SaaS company with peak in December",                                   # qualitative-only, no anchor
        "A SaaS company with revenue from 50k in Jan to 100k in Feb",             # 2-month range
        "A SaaS company with revenue from 50k in Jan to 100k in Feb over 6 months",  # explicit period
        "A SaaS company with revenue 100k in January, dip in March, peak in Nov", # mixed signals
    ],
)
def test_curve_detection_does_not_crash(story):
    """No combination of curve signals should raise an exception during parse."""
    schema = misata.parse(story)
    # If a curve was detected, it must have at least one point and a valid mode
    for curve in schema.outcome_curves:
        assert curve.curve_points, f"Empty curve_points for: {story}"
        assert curve.value_mode in ("auto", "relative", "absolute")


class TestACurveMayRunLongerThanAYear:
    """`month` in a curve point counts from the curve's start, not from January.

    It was passed straight into `pd.Timestamp(month=...)`, so declaring a
    two-year revenue curve raised `month must be in 1..12, not 24` and took the
    whole generation down. Found by building a star schema for the dataset
    gallery, which is the fourth time now that using the language on a shape it
    had not been used on found a defect the suite could not.
    """

    def _window(self, month, start="2024-01-01"):
        import pandas as pd
        from misata.engines.fact_engine import FactEngine
        engine = FactEngine.__new__(FactEngine)
        return engine._resolve_bucket_window(
            {"month": month}, 0, "month", pd.Timestamp(start))

    def test_month_one_is_the_start_month(self):
        start, end, _ = self._window(1)
        assert (start.year, start.month) == (2024, 1)
        assert (end.year, end.month) == (2024, 2)

    def test_month_thirteen_rolls_into_the_next_year(self):
        start, _, _ = self._window(13)
        assert (start.year, start.month) == (2025, 1)

    def test_a_two_year_curve_does_not_raise(self):
        start, end, _ = self._window(24)
        assert (start.year, start.month) == (2025, 12)
        assert (end.year, end.month) == (2026, 1)

    def test_it_counts_from_the_start_month_not_from_january(self):
        """A curve beginning in July, month 1 is July."""
        start, _, _ = self._window(1, start="2024-07-01")
        assert (start.year, start.month) == (2024, 7)
        start, _, _ = self._window(7, start="2024-07-01")
        assert (start.year, start.month) == (2025, 1)

    def test_a_declared_two_year_curve_lands_on_its_targets(self):
        """The end-to-end case: the numbers a learner would check."""
        import warnings, tempfile, pathlib, yaml, misata
        doc = {
            "name": "t", "seed": 3,
            "tables": {"sales": {"rows": 6000, "columns": {
                "sale_id": {"type": "integer", "primary_key": True},
                "sold_at": {"type": "datetime", "start": "2024-01-01",
                            "end": "2025-12-31"},
                "revenue": {"type": "float", "min": 5, "max": 900}}}},
            "outcome_curves": [{
                "table": "sales", "column": "revenue", "time_column": "sold_at",
                "time_unit": "month", "start_date": "2024-01-01",
                "curve_points": [{"month": 1, "target_value": 50000},
                                 {"month": 24, "target_value": 90000}]}],
        }
        p = pathlib.Path(tempfile.mkstemp(suffix=".yaml")[1])
        p.write_text(yaml.safe_dump(doc))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            df = misata.generate_from_schema(misata.yaml_schema.load_yaml_schema(str(p)))["sales"]
        import pandas as pd
        by = df.groupby(pd.to_datetime(df.sold_at).dt.strftime("%Y-%m")).revenue.sum()
        assert round(by["2024-01"], 2) == 50000.0
        assert round(by["2025-12"], 2) == 90000.0

    def test_negative_curve_target_holds(self):
        import warnings
        schema = {
            "t": {
                "__rows__": 200,
                "k": {"type": "integer", "primary_key": True},
                "d": {"type": "datetime", "min_date": "2024-01-01", "max_date": "2024-02-28"},
                "v": {"type": "float", "min": -50000, "max": 50000},
            },
            "__outcome_curves__": [{
                "table": "t", "column": "v", "time_column": "d", "time_unit": "month",
                "pattern_type": "custom", "value_mode": "absolute", "start_date": "2024-01-01",
                "curve_points": [
                    {"date": "2024-01-01", "value": 5000.0},
                    {"date": "2024-02-01", "value": -3000.0},
                ],
            }],
        }
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tables = misata.generate_from_schema(misata.compat.from_dict_schema(schema, seed=1))
        df = tables["t"]
        feb = df[df["d"].astype(str).str.startswith("2024-02")]
        assert len(feb) > 0
        assert abs(feb["v"].sum() - (-3000.0)) < 0.01

    def test_curve_fitter_normal(self):
        from misata.curve_fitting import CurveFitter
        from scipy.stats import norm
        fitter = CurveFitter()
        target_dist = norm(loc=100, scale=10)
        points = [{"x": x, "y": target_dist.pdf(x)} for x in [80, 90, 100, 110, 120]]
        params = fitter.fit_distribution(points, "normal")
        assert 99 <= params["mean"] <= 101
        assert 9 <= params["std"] <= 11

    def test_exact_curve_keeps_rows_inside_bounds(self):
        curve = [{"period": p, "value": v} for p, v in [
            ("2026-01", 50_000), ("2026-02", 60_000)]]
        df = misata.generate_from_schema({
            "name": "t", "seed": 11,
            "tables": {"invoices": {"rows": 400, "columns": {
                "invoice_id": {"type": "int", "unique": True, "min": 1, "max": 8000},
                "amount": {"type": "float", "min": 50, "max": 1000},
                "issued_at": {"type": "datetime", "start": "2026-01-01", "end": "2026-02-28"}}}},
            "outcome_curves": [{
                "table": "invoices", "column": "amount", "time_column": "issued_at",
                "time_unit": "month", "pattern_type": "custom",
                "value_mode": "absolute", "curve_points": curve}]})["invoices"]
        a = df["amount"]
        assert int((a < 50).sum()) == 0
        assert int((a > 1000).sum()) == 0


