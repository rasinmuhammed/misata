"""Tests for correlation-aware mimic() and the fidelity_report scorer."""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
import pytest

import misata


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _correlated_frame(n: int = 3000, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    age = rng.normal(40, 10, n).clip(18, 80)
    salary = 20000 + age * 1200 + rng.normal(0, 8000, n)   # strong +corr with age
    years_exp = (age - 18) * 0.7 + rng.normal(0, 3, n)     # strong +corr with age
    lucky = rng.uniform(0, 100, n)                          # independent
    return pd.DataFrame({
        "age": age.round(1),
        "salary": salary.round(0),
        "years_exp": years_exp.round(1),
        "lucky": lucky.round(1),
    })


# ---------------------------------------------------------------------------
# Correlation-aware mimic
# ---------------------------------------------------------------------------

def test_mimic_preserves_strong_correlations():
    """The synthetic twin must reproduce the real correlation structure."""
    real = _correlated_frame()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=len(real), seed=42)["table"]

    real_r = real["age"].corr(real["salary"])
    syn_r = syn["age"].corr(syn["salary"])
    assert real_r > 0.7, "fixture sanity: age/salary should be strongly correlated"
    assert abs(syn_r - real_r) < 0.15, (
        f"mimic lost the age/salary correlation: real {real_r:.2f}, synthetic {syn_r:.2f}"
    )


def test_mimic_keeps_independent_columns_independent():
    """An uncorrelated column must not pick up spurious correlation."""
    real = _correlated_frame()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=len(real), seed=42)["table"]

    syn_r = abs(syn["age"].corr(syn["lucky"]))
    assert syn_r < 0.15, f"independent column gained spurious correlation: {syn_r:.2f}"


def test_mimic_profile_emits_correlations():
    """The profiler must attach detected correlations to the Table."""
    from misata.profiler import DataProfiler

    real = _correlated_frame()
    schema = DataProfiler().profile(real, table_name="t")
    corrs = schema.tables[0].correlations
    assert corrs, "profiler emitted no correlations for a correlated frame"
    pairs = {frozenset((c["col_a"], c["col_b"])) for c in corrs}
    assert frozenset(("age", "salary")) in pairs


def test_mimic_no_real_row_leakage():
    """No synthetic row may be an exact copy of a real row."""
    real = _correlated_frame(n=1500)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=len(real), seed=42)["table"]
    leaks = real.merge(syn, how="inner")
    assert len(leaks) == 0, f"{len(leaks)} real rows leaked into the synthetic copy"


# ---------------------------------------------------------------------------
# fidelity_report
# ---------------------------------------------------------------------------

def test_fidelity_identical_data_scores_near_one():
    """A frame compared with itself must score ~1.0 on marginals and correlations."""
    real = _correlated_frame()
    rep = misata.experimental.fidelity_report(real, real, ml_efficacy=False)
    assert rep.marginal_score > 0.99
    assert rep.correlation_score is not None and rep.correlation_score > 0.99
    assert rep.overall_score > 0.99


def test_fidelity_detects_marginal_mismatch():
    """A frame with shifted/scaled columns must score lower on marginals."""
    real = _correlated_frame()
    wrong = real.copy()
    wrong["salary"] = wrong["salary"] * 5 + 100000   # very different distribution
    rep = misata.experimental.fidelity_report(wrong, real, ml_efficacy=False)
    assert rep.marginal_score < 0.95, "fidelity failed to flag a shifted column"


def test_fidelity_detects_broken_correlations():
    """Shuffling one column destroys joint structure; correlation score must drop."""
    real = _correlated_frame()
    broken = real.copy()
    broken["salary"] = broken["salary"].sample(frac=1.0, random_state=1).values
    rep_good = misata.experimental.fidelity_report(real, real, ml_efficacy=False)
    rep_bad = misata.experimental.fidelity_report(broken, real, ml_efficacy=False)
    assert rep_bad.correlation_score < rep_good.correlation_score - 0.1


def test_fidelity_mimic_twin_scores_high():
    """End to end: a mimic twin should score well against its source."""
    real = _correlated_frame()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=len(real), seed=42)["table"]
    rep = misata.experimental.fidelity_report(syn, real, ml_efficacy=False)
    assert rep.overall_score > 0.85, f"twin fidelity unexpectedly low: {rep.overall_score}"


def test_fidelity_no_target_skips_ml():
    """Without a target column, ml_efficacy must be None."""
    real = _correlated_frame()
    rep = misata.experimental.fidelity_report(real, real)
    assert rep.ml_efficacy is None


def test_fidelity_summary_renders():
    """summary() must produce a non-empty string."""
    real = _correlated_frame()
    rep = misata.experimental.fidelity_report(real, real, ml_efficacy=False)
    text = rep.summary()
    assert "Overall fidelity" in text and len(text) > 0


# ---------------------------------------------------------------------------
# Empirical marginal fallback + small-magnitude bug
# ---------------------------------------------------------------------------

def test_mimic_small_magnitude_column_not_blown_up():
    """Regression: a column in [0, 0.05] must not be mimicked as uniform[0, 1].

    The old constant-column guard used an absolute std threshold and a max(mx,
    mn+1) fallback, which forced the range to 1.0 for small-magnitude columns.
    """
    rng = np.random.default_rng(0)
    real = pd.DataFrame({"err": np.abs(rng.normal(0, 0.012, 4000)).round(5)})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=4000, seed=1)["table"]
    assert syn["err"].max() < 0.1, f"range blew up: max={syn['err'].max()}"
    rep = misata.experimental.fidelity_report(syn, real, ml_efficacy=False)
    assert rep.marginal_score > 0.9, f"small-magnitude column fidelity low: {rep.marginal_score}"


def test_mimic_empirical_fallback_for_bimodal():
    """A bimodal column (no parametric fit) must still be reproduced faithfully."""
    rng = np.random.default_rng(0)
    bimodal = np.concatenate([rng.normal(10, 1, 2000), rng.normal(40, 2, 2000)])
    real = pd.DataFrame({"x": bimodal.round(2)})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=4000, seed=1)["table"]
    rep = misata.experimental.fidelity_report(syn, real, ml_efficacy=False)
    # A single normal/lognormal cannot capture two modes; empirical should.
    assert rep.marginal_score > 0.9, f"bimodal fidelity low: {rep.marginal_score}"


def test_empirical_distribution_generates_in_range():
    """The empirical distribution samples within the stored quantile range."""
    from misata.schema import Column, SchemaConfig, Table
    from misata.simulator import DataSimulator

    quantiles = [0.0, 0.1, 0.25, 0.5, 0.8, 1.0, 2.5, 5.0]
    schema = SchemaConfig(
        name="e", seed=3,
        tables=[Table(name="t", row_count=1000)],
        columns={"t": [Column(name="v", type="float",
                              distribution_params={"distribution": "empirical",
                                                   "quantiles": quantiles, "decimals": 2})]},
    )
    df = {n: d for n, d in DataSimulator(schema).generate_all()}["t"]
    assert df["v"].min() >= quantiles[0] - 1e-6
    assert df["v"].max() <= quantiles[-1] + 1e-6


def test_constant_column_stays_constant():
    """A single-value column must mimic to that same value, not uniform[v, v+1]."""
    real = pd.DataFrame({"k": [7.5] * 500, "x": np.random.default_rng(0).normal(0, 1, 500)})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=500, seed=1)["table"]
    assert syn["k"].nunique() == 1 and syn["k"].iloc[0] == 7.5


# ---------------------------------------------------------------------------
# Conditional numeric-by-category
# ---------------------------------------------------------------------------

def _category_driven_frame(n: int = 4000, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    plan = rng.choice(["starter", "pro", "enterprise"], n, p=[0.6, 0.3, 0.1])
    base = {"starter": 30000, "pro": 70000, "enterprise": 160000}
    income = np.array([rng.normal(base[p], base[p] * 0.15) for p in plan])
    return pd.DataFrame({"plan": plan, "income": income.round(0)})


def test_mimic_preserves_category_driven_numeric():
    """income-by-plan means must survive mimic (conditional structure)."""
    real = _category_driven_frame()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=len(real), seed=7)["table"]
    real_means = real.groupby("plan")["income"].mean()
    syn_means = syn.groupby("plan")["income"].mean()
    for plan in real_means.index:
        rel_err = abs(syn_means[plan] - real_means[plan]) / real_means[plan]
        assert rel_err < 0.15, f"{plan}: income mean off by {rel_err:.0%}"


def test_mimic_conditional_coexists_with_correlation():
    """A category-driven column and a numeric correlation must both survive."""
    rng = np.random.default_rng(0)
    n = 4000
    age = rng.normal(40, 10, n).clip(18, 80)
    salary = 20000 + age * 1200 + rng.normal(0, 8000, n)
    plan = rng.choice(["s", "p", "e"], n, p=[0.6, 0.3, 0.1])
    base = {"s": 30000, "p": 70000, "e": 160000}
    income = np.array([rng.normal(base[p], base[p] * 0.15) for p in plan])
    real = pd.DataFrame({"age": age.round(1), "salary": salary.round(0),
                         "plan": plan, "income": income.round(0)})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=n, seed=7)["table"]
    assert abs(syn["age"].corr(syn["salary"]) - real["age"].corr(real["salary"])) < 0.15
    syn_means = syn.groupby("plan")["income"].mean()
    assert syn_means["e"] > syn_means["p"] > syn_means["s"], "plan ordering lost"


# ---------------------------------------------------------------------------
# Row-count fidelity at scale (regression for batch-truncation bug)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rows", [5000, 25000])
def test_mimic_generates_exact_row_count_above_batch(rows):
    """Requests larger than the 10k batch size must not be truncated."""
    real = pd.DataFrame({"x": np.random.default_rng(0).normal(50, 10, 300)})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=rows, seed=1)["table"]
    assert len(syn) == rows, f"requested {rows}, got {len(syn)}"


def test_mimic_scale_preserves_patterns():
    """Generating 50x the source rows preserves correlation structure."""
    real = _correlated_frame(n=400)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        big = misata.experimental.mimic(real, rows=20000, seed=7)["table"]
    assert len(big) == 20000
    assert abs(big["age"].corr(big["salary"]) - real["age"].corr(real["salary"])) < 0.15


# ---------------------------------------------------------------------------
# privacy_report
# ---------------------------------------------------------------------------

def test_privacy_report_twin_is_safe():
    """A mimic twin must have no exact copies and a healthy DCR ratio."""
    real = _correlated_frame()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=len(real), seed=7)["table"]
    rep = misata.experimental.privacy_report(syn, real)
    assert rep.exact_match_rate == 0.0
    assert rep.dcr_ratio >= 0.8
    assert rep.safe


def test_privacy_report_flags_real_copy():
    """Comparing the real data with itself must flag total leakage."""
    real = _correlated_frame()
    rep = misata.experimental.privacy_report(real, real)
    assert rep.exact_match_rate == 1.0
    assert rep.dcr_ratio < 0.5
    assert not rep.safe


def test_privacy_report_summary_renders():
    real = _correlated_frame()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=len(real), seed=7)["table"]
    text = misata.experimental.privacy_report(syn, real).summary()
    assert "Privacy" in text and "DCR" in text


@pytest.mark.skipif(
    pytest.importorskip("sklearn", reason="scikit-learn not installed") is None,
    reason="needs scikit-learn",
)
def test_fidelity_ml_efficacy_runs_when_sklearn_present():
    """When sklearn is available, the TSTR path returns a usable ratio."""
    real = _correlated_frame()
    # add a learnable binary target derived from the features
    real = real.copy()
    real["high_earner"] = (real["salary"] > real["salary"].median()).astype(int)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        syn = misata.experimental.mimic(real, rows=len(real), seed=42)["table"]
    rep = misata.experimental.fidelity_report(syn, real, target_column="high_earner")
    assert rep.ml_efficacy is not None and rep.ml_efficacy.get("available")
    assert 0.0 <= rep.ml_efficacy["efficacy_ratio"] <= 1.0


class TestIdentifiersAreNotPhones:
    """A dashed identifier is not a phone number because it has dashes."""

    @staticmethod
    def _source(column: str):
        import numpy as np
        import pandas as pd

        rng = np.random.default_rng(1)
        return pd.DataFrame({
            "patient_id": range(1, 301),
            column: [f"{rng.integers(100, 899)}-{rng.integers(10, 99)}-{rng.integers(1000, 9999)}"
                     for _ in range(300)],
        })

    def test_an_ssn_column_stays_an_ssn(self):
        import re

        import misata

        out = misata.experimental.mimic(self._source("ssn"), seed=3, table_name="p")["p"]["ssn"]
        assert out.str.fullmatch(r"[1-8]\d{2}-[1-9]\d-[1-9]\d{3}").all(), out.head().tolist()
        assert not out.str.contains(re.escape("+1")).any()

    def test_an_unnamed_dashed_identifier_keeps_its_shape(self):
        import misata

        out = misata.experimental.mimic(self._source("member_ref"), seed=3, table_name="p")["p"]["member_ref"]
        assert out.str.fullmatch(r"\d{3}-\d{2}-\d{4}").all(), out.head().tolist()
