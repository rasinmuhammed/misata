"""Tests for the sentence interpretation report types."""

import copy
import json
import pickle
import warnings

import pandas as pd
import pytest

import misata
from misata.exceptions import (
    ConformanceWarning,
    MisataInterpretationError,
    MisataInterpretationWarning,
    MisataWarning,
)
from misata.interpretation import Claim, Default, Interpretation, SentenceResult, measure
from misata.spec_prompt import looks_like_spec
from misata.story_parser import StoryParser

SENTENCE = "SaaS startup with 500 users and 7% refund rate"


def _report():
    return Interpretation(
        sentence=SENTENCE,
        claims=(
            Claim("500 users", (18, 27), "count", "honored", "users.__rows__ = 500",
                  "users", None, 500, 500),
            Claim("7% refund rate", (32, 46), "unrecognized", "not_honored",
                  reason="no table or column for refunds"),
        ),
        defaults=(Default("subscriptions", None, "rows = 600"),),
    )


def test_located_puts_carets_under_the_span():
    r = _report()
    assert r.located(r.claims[1]).splitlines() == [SENTENCE, " " * 32 + "^" * 14]


def test_summary_has_three_sections_in_order():
    s = _report().summary()
    assert s.index("Declared from the sentence") < s.index("Assumed") < s.index("Not honoured")
    assert "7% refund rate" in s and "no table or column for refunds" in s


def test_result_is_a_dict_with_report():
    df = pd.DataFrame({"a": [1]})
    res = SentenceResult({"t": df}, _report())
    assert isinstance(res, dict) and list(res) == ["t"] and res.report.sentence == SENTENCE
    assert "Not honoured" in str(res) and "t: 1 rows" in str(res)


def test_result_survives_pickle_and_copy_and_dict_drops_it():
    res = SentenceResult({"t": pd.DataFrame({"a": [1]})}, _report())
    assert pickle.loads(pickle.dumps(res)).report == res.report
    assert copy.copy(res).report == res.report
    assert type(dict(res)) is dict


def test_error_carries_interpretation_and_locates_claims():
    err = MisataInterpretationError(_report())
    assert err.interpretation.not_honored[0].text == "7% refund rate"
    assert "^" * 14 in str(err)


def test_warning_is_a_sibling_of_conformance_warning():
    assert issubclass(MisataInterpretationWarning, MisataWarning)
    assert not issubclass(MisataInterpretationWarning, ConformanceWarning)


def test_to_dict_round_trips_through_json():
    d = json.loads(json.dumps(_report().to_dict()))
    assert d["claims"][1]["status"] == "not_honored" and d["claims"][0]["span"] == [18, 27]


def test_with_claims_replaces_claims_and_keeps_the_rest():
    r = _report()
    r2 = r.with_claims(r.claims[:1])
    assert r2.claims == r.claims[:1] and r2.sentence == SENTENCE and r2.defaults == r.defaults
    assert r2.not_honored == ()


def test_summary_shows_stated_and_actual_when_both_known():
    claim = Claim("7% refund rate", (0, 14), "rate", "interpreted", stated=0.07, actual=0.0698)
    s = Interpretation("7% refund rate", (claim,), ()).summary()
    assert "0.07 → 0.0698" in s


def test_error_survives_pickle():
    err = MisataInterpretationError(_report())
    restored = pickle.loads(pickle.dumps(err))
    assert restored.interpretation == err.interpretation and str(restored) == str(err)


def test_located_keeps_carets_aligned_for_multiline_sentences():
    sentence = "SaaS startup\nwith\t500 users"
    start = sentence.index("500")
    r = Interpretation(sentence, (Claim("500 users", (start, len(sentence)), "count", "not_honored"),), ())
    line, carets = r.located(r.claims[0]).splitlines()
    assert line == "SaaS startup with 500 users"
    assert carets == " " * start + "^" * 9


def test_located_shows_no_carets_for_a_claim_without_a_position():
    r = Interpretation("A sentence", (Claim("rule", (0, 0), "unrecognized", "not_honored"),), ())
    assert r.located(r.claims[0]) == "A sentence"


def test_claim_params_are_immutable_hashable_and_picklable():
    claim = Claim("monthly", (0, 7), "attribute", "honored", params={"labels": ["a, b", "c"]})
    assert claim.params["labels"] == ("a, b", "c")
    with pytest.raises(TypeError):
        claim.params["labels"] = ()  # type: ignore[index]
    assert hash(claim) == hash(Claim("monthly", (0, 7), "attribute", "honored",
                                     params={"labels": ("a, b", "c")}))
    assert pickle.loads(pickle.dumps(claim)) == claim
    assert copy.deepcopy(claim) == claim
    assert Claim("x", (0, 1), "count", "honored").params == {}


def test_to_dict_carries_params_as_json():
    claim = Claim("20% churn in Q3", (0, 15), "rate", "honored", "users.churned rate_curve 7=0.2",
                  "users", "churned", 0.2, params={"rate_points": (("7", 0.2),), "true_value": True})
    entry = Interpretation("s", (claim,), ()).to_dict()["claims"][0]
    assert entry["params"] == {"rate_points": [["7", 0.2]], "true_value": True}
    assert json.loads(json.dumps(entry)) == entry


def test_measure_attribute_reads_labels_that_contain_a_comma():
    subs = pd.DataFrame({"plan": ["Basic, monthly", "Pro"]})
    claim = Claim("basic", (0, 5), "attribute", "honored", "subscriptions.plan in {Basic, monthly, Pro}",
                  "subscriptions", "plan", "Basic, monthly", params={"labels": ("Basic, monthly", "Pro")})
    measured = measure(_single(claim), {"subscriptions": subs}).claims[0]
    assert measured.status == "honored" and measured.actual == "{Basic, monthly, Pro}"
    only = Claim("basic", (0, 5), "attribute", "honored", "subscriptions.plan = Basic, monthly",
                 "subscriptions", "plan", "Basic, monthly", params={"labels": ("Basic, monthly",)})
    refuted = measure(_single(only), {"subscriptions": subs}).claims[0]
    assert refuted.status == "not_honored" and "'Pro'" in refuted.reason


def test_result_survives_deepcopy():
    res = SentenceResult({"t": pd.DataFrame({"a": [1]})}, _report())
    dup = copy.deepcopy(res)
    assert dup.report == res.report and list(dup) == ["t"] and dup["t"] is not res["t"]


# ---------------------------------------------------------------------------
# generate() returns a report measured from the rows
# ---------------------------------------------------------------------------

CLEAN = "SaaS startup with 500 users, monthly subscriptions, and 12% churn"

SPEC = """Table 1: customers
Rows: exactly 40
Columns:
customer_id
name
email
segment
signup_date

Table 2: orders
Rows: exactly 120
Columns:
order_id
customer_id
amount
order_date
customer_id must match values from customers table
"""


def _quiet(fn, *args, **kwargs):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return fn(*args, **kwargs)


def test_generate_returns_measured_report():
    t = misata.generate(CLEAN, seed=42)
    churn = next(c for c in t.report.claims if c.column == "churned")
    assert churn.status == "honored" and churn.actual == pytest.approx(0.12)


def test_generate_measures_counts_and_attributes():
    t = misata.generate(CLEAN, seed=42)
    by_text = {c.text: c for c in t.report.claims}
    assert by_text["500 users"].actual == 500 == len(t["users"])
    assert by_text["monthly"].status == "honored" and by_text["monthly"].actual == "monthly"
    assert set(t["subscriptions"]["billing_cycle"]) == {"monthly"}


def test_not_honoured_claim_warns_once_each():
    with pytest.warns(MisataInterpretationWarning) as rec:
        misata.generate("SaaS startup with 500 users and 7% refund rate", seed=1)
    assert sum("7% refund rate" in str(w.message) for w in rec) == 1


def test_strict_raises_before_generating(monkeypatch):
    called = []
    monkeypatch.setattr(misata, "generate_from_schema", lambda *a, **k: called.append(1))
    with pytest.raises(MisataInterpretationError) as e:
        _quiet(misata.generate, "SaaS startup with 500 users and 7% refund rate", strict=True)
    assert not called and "7% refund rate" in str(e.value)


def test_strict_raises_before_generating_for_an_unbound_label(monkeypatch):
    called = []
    monkeypatch.setattr(misata, "generate_from_schema", lambda *a, **k: called.append(1))
    sentence = "SaaS startup with 500 users and 300 monthly and 200 annual subscriptions"
    with pytest.raises(MisataInterpretationError) as e:
        _quiet(misata.generate, sentence, strict=True)
    assert not called
    assert any(c.kind == "attribute" for c in e.value.interpretation.not_honored)


def test_strict_passes_a_clean_sentence():
    result = misata.generate("A SaaS company with 500 users and 12% churn", seed=1, strict=True)
    assert isinstance(result, SentenceResult)
    assert not result.report.not_honored


def test_strict_raises_after_generating_when_measurement_disagrees(monkeypatch):
    real = misata.generate_from_schema

    def drop_a_user(*args, **kwargs):
        tables = real(*args, **kwargs)
        tables["users"] = tables["users"].iloc[1:]
        return tables

    monkeypatch.setattr(misata, "generate_from_schema", drop_a_user)
    with pytest.raises(MisataInterpretationError) as e:
        _quiet(misata.generate, "A SaaS company with 500 users and 12% churn", seed=1, strict=True)
    count = next(c for c in e.value.interpretation.claims if c.kind == "count")
    assert count.status == "not_honored" and count.actual == 499


def test_measurement_downgrade_warns_once(monkeypatch):
    real = misata.generate_from_schema

    def drop_a_user(*args, **kwargs):
        tables = real(*args, **kwargs)
        tables["users"] = tables["users"].iloc[1:]
        return tables

    monkeypatch.setattr(misata, "generate_from_schema", drop_a_user)
    with pytest.warns(MisataInterpretationWarning) as rec:
        misata.generate("A SaaS company with 500 users and 12% churn", seed=1)
    assert sum("'500 users'" in str(w.message) for w in rec) == 1


def test_structured_spec_and_quality_retry_paths_return_reports():
    assert looks_like_spec(SPEC)
    spec = _quiet(misata.generate, SPEC, seed=1)
    assert isinstance(spec, SentenceResult) and spec.report.sentence == SPEC
    retried = _quiet(misata.generate, "A SaaS company with 200 users", seed=1, min_quality_score=1)
    assert isinstance(retried, SentenceResult)
    count = next(c for c in retried.report.claims if c.kind == "count")
    assert count.actual == 200


def test_measuring_leaves_rows_and_fingerprint_unchanged():
    result = misata.generate(CLEAN, seed=42)
    schema = _quiet(StoryParser().parse, CLEAN, default_rows=10_000)
    plain = _quiet(misata.generate_from_schema, schema, seed=42)
    assert misata.fingerprint(result)["__all__"] == misata.fingerprint(plain)["__all__"]
    assert misata.fingerprint(result) == misata.fingerprint(dict(result))


def _single(claim, sentence="s"):
    return Interpretation(sentence=sentence, claims=(claim,), defaults=())


def test_measure_rate_counts_whole_rows_with_half_up_rounding():
    users = pd.DataFrame({"churned": [True] * 3 + [False] * 2})
    claim = Claim("50% churn", (0, 9), "rate", "honored",
                  "users.churned exact_incidence rate=0.5", "users", "churned", 0.5,
                  params={"exact_rate": 0.5})
    measured = measure(_single(claim), {"users": users}).claims[0]
    assert measured.status == "honored" and measured.actual == pytest.approx(0.6)

    users = pd.DataFrame({"churned": [True] * 2 + [False] * 3})
    measured = measure(_single(claim), {"users": users}).claims[0]
    assert measured.status == "not_honored" and measured.actual == pytest.approx(0.4)
    assert "2 of 5" in measured.reason and "3" in measured.reason


def test_measure_attribute_flags_a_value_outside_the_labels():
    subs = pd.DataFrame({"billing_cycle": ["monthly", "monthly", "annual"]})
    claim = Claim("monthly", (0, 7), "attribute", "honored",
                  "subscriptions.billing_cycle = monthly", "subscriptions", "billing_cycle", "monthly",
                  params={"labels": ("monthly",)})
    measured = measure(_single(claim), {"subscriptions": subs}).claims[0]
    assert measured.status == "not_honored" and "annual" in measured.reason


def test_measure_attribute_compares_normalised_labels():
    subs = pd.DataFrame({"plan": ["Pay-As-You-Go", "pay_as_you_go"]})
    claim = Claim("pay as you go", (0, 13), "attribute", "honored",
                  "subscriptions.plan = pay as you go", "subscriptions", "plan", "pay as you go",
                  params={"labels": ("pay as you go",)})
    assert measure(_single(claim), {"subscriptions": subs}).claims[0].status == "honored"


def test_measure_leaves_unmeasurable_claims_alone():
    claims = (
        Claim("2024", (0, 4), "period", "honored", "curves dated 2024", stated=2024),
        Claim("7% refund rate", (5, 19), "unrecognized", "not_honored", reason="no column"),
        Claim("strong Q4", (20, 29), "qualitative", "interpreted", "revenue Q4 x 1.15"),
    )
    report = Interpretation("s", claims, ())
    assert measure(report, {}).claims == claims


def test_measure_reports_a_missing_table_as_not_honoured():
    claim = Claim("500 users", (0, 9), "count", "honored", "users.row_count = 500", "users", None, 500)
    measured = measure(_single(claim), {}).claims[0]
    assert measured.status == "not_honored" and measured.actual is None


def test_measure_reports_the_share_a_complement_rate_names():
    users = pd.DataFrame({"is_active": [True] * 8 + [False] * 2})
    claim = Claim("20% inactive", (0, 12), "rate", "honored",
                  "users.is_active exact_incidence rate=0.8", "users", "is_active", 0.2,
                  params={"exact_rate": 0.8})
    measured = measure(_single(claim), {"users": users}).claims[0]
    assert measured.status == "honored" and measured.actual == pytest.approx(0.2)


def test_measure_checks_a_rate_curve_in_its_anchored_period():
    schema = misata.SchemaConfig(
        name="s", tables=[misata.experimental.Table(name="orders", row_count=6)],
        columns={"orders": [misata.experimental.Column(name="status", type="categorical",
                                          distribution_params={"choices": ["ok", "returned"]}),
                            misata.experimental.Column(name="order_date", type="date")]},
        rate_curves=[misata.experimental.RateCurve(table="orders", column="status", time_column="order_date",
                                      true_value="returned",
                                      rate_points=[{"period": "2024-01", "rate": 0.5}])],
    )
    orders = pd.DataFrame({
        "status": ["returned", "ok", "ok", "returned", "returned", "returned"],
        "order_date": ["2024-01-03", "2024-01-09", "2024-01-20", "2024-01-28", "2024-02-02", "2024-02-05"],
    })
    claim = Claim("50% returns in January", (0, 22), "rate", "honored",
                  "orders.status rate_curve 2024-01=0.5", "orders", "status", 0.5,
                  params={"rate_points": (("2024-01", 0.5),), "true_value": "returned"})
    measured = measure(_single(claim), {"orders": orders}, schema).claims[0]
    assert measured.status == "honored" and measured.actual == pytest.approx(0.5)

    orders.loc[1, "status"] = "returned"
    measured = measure(_single(claim), {"orders": orders}, schema).claims[0]
    assert measured.status == "not_honored" and "in 2024-01" in measured.reason


def _attribute(values, declaration="subscriptions.billing_cycle = monthly", labels=("monthly",)):
    claim = Claim("monthly", (0, 7), "attribute", "honored", declaration,
                  "subscriptions", "billing_cycle", "monthly", params={"labels": labels})
    subs = pd.DataFrame({"billing_cycle": values})
    return measure(_single(claim), {"subscriptions": subs}).claims[0]


def test_measure_attribute_ignores_nulls():
    measured = _attribute(["monthly", None, "monthly"])
    assert measured.status == "honored" and measured.actual == "monthly"


def test_measure_attribute_treats_a_null_string_as_a_value():
    measured = _attribute(["monthly", "null"])
    assert measured.status == "not_honored" and "'null'" in measured.reason


def test_measure_attribute_refutes_an_all_null_column():
    measured = _attribute([None, None])
    assert measured.status == "not_honored" and "no row" in measured.reason


def test_measure_attribute_compares_whole_number_floats_as_integers():
    claim = Claim("3 seats", (0, 7), "attribute", "honored", "plans.seats in {3, 5}",
                  "plans", "seats", "3", params={"labels": (3, 5)})
    plans = pd.DataFrame({"seats": [3.0, 5.0, 3.0]})
    measured = measure(_single(claim), {"plans": plans}).claims[0]
    assert measured.status == "honored" and measured.actual == "{3, 5}"


def test_measure_leaves_a_rate_curve_with_no_placeable_anchor_alone():
    schema = misata.SchemaConfig(
        name="s", tables=[misata.experimental.Table(name="orders", row_count=2)],
        columns={"orders": [misata.experimental.Column(name="status", type="categorical",
                                          distribution_params={"choices": ["ok", "returned"]}),
                            misata.experimental.Column(name="order_date", type="date")]},
        rate_curves=[misata.experimental.RateCurve(table="orders", column="status", time_column="order_date",
                                      true_value="returned",
                                      rate_points=[{"period": "2025-03", "rate": 0.5}])],
    )
    orders = pd.DataFrame({"status": ["returned", "ok"], "order_date": ["2024-01-03", "2024-01-09"]})
    claim = Claim("50% returns in March", (0, 20), "rate", "honored",
                  "orders.status rate_curve 2025-03=0.5", "orders", "status", 0.5,
                  params={"rate_points": (("2025-03", 0.5),), "true_value": "returned"})
    assert measure(_single(claim), {"orders": orders}, schema).claims[0] == claim


# ── curve claims ──────────────────────────────────────────────────────────

def _monthly_schema(targets, value_mode="absolute"):
    points = [{"month": m, "target_value": v} for m, v in enumerate(targets, start=1)]
    return misata.SchemaConfig(
        name="s", tables=[misata.experimental.Table(name="orders", row_count=len(targets))],
        columns={"orders": [misata.experimental.Column(name="amount", type="float"),
                            misata.experimental.Column(name="order_date", type="date",
                                          distribution_params={"start": "2024-01-01", "end": "2024-12-31"})]},
        outcome_curves=[misata.experimental.OutcomeCurve(table="orders", column="amount", time_column="order_date",
                                            value_mode=value_mode, curve_points=points)],
    )


def _monthly_rows(totals):
    """One row per month of 2024 carrying that month's total."""
    return pd.DataFrame({"amount": totals,
                         "order_date": pd.date_range("2024-01-01", periods=len(totals), freq="MS")
                         + pd.Timedelta(days=14)})


def _curve_claim(text, kind, declaration, stated, **params):
    status = "interpreted" if kind == "qualitative" else "honored"
    return Claim(text, (0, len(text)), kind, status, declaration, "orders", "amount", stated, params=params)


def test_measure_confirms_a_stated_month_total():
    totals = [100.0] * 12
    claim = _curve_claim("$100 in Jan", "target", "orders.amount curve month 1 = 100", 100.0, months=(1,), value=100.0)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims[0]
    assert measured.status == "honored" and measured.actual == pytest.approx(100.0)


def test_measure_refutes_a_month_total_off_by_more_than_a_cent():
    claim = _curve_claim("$100 in Jan", "target", "orders.amount curve month 1 = 100", 100.0, months=(1,), value=100.0)
    rows = _monthly_rows([100.02] + [100.0] * 11)
    measured = measure(_single(claim), {"orders": rows}, _monthly_schema([100.0] * 12)).claims[0]
    assert measured.status == "not_honored" and measured.actual == pytest.approx(100.02)
    assert "100.02" in measured.reason and "curve month 1" in measured.reason


def test_measure_checks_every_month_of_a_quarter_target():
    totals = [50.0] * 3 + [100.0, 100.0, 99.0] + [50.0] * 6
    claim = _curve_claim("$100 in Q2", "target", "orders.amount curve months 4-6 = 100 each", 100.0, months=(4, 5, 6), value=100.0)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims[0]
    assert measured.status == "not_honored" and "curve month 6" in measured.reason


def test_measure_refutes_a_target_month_the_curve_does_not_have():
    totals = [100.0] * 6
    claim = _curve_claim("$100 in Dec", "target", "orders.amount curve month 12 = 100", 100.0, months=(12,), value=100.0)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims[0]
    assert measured.status == "not_honored" and "no month 12" in measured.reason


def test_measure_checks_a_multiplier_as_the_end_to_start_ratio():
    totals = [100.0] * 11 + [200.0]
    claim = _curve_claim("doubled", "target", "orders.amount curve month 12 / month 1 = 2", 2.0, end_month=12, start_month=1, ratio=2.0)
    schema = _monthly_schema(totals)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, schema).claims[0]
    assert measured.status == "honored" and measured.actual == pytest.approx(2.0)
    off = _monthly_rows([100.0] * 11 + [201.0])
    refuted = measure(_single(claim), {"orders": off}, schema).claims[0]
    assert refuted.status == "not_honored" and refuted.actual == pytest.approx(2.01)


def test_measure_reports_a_multiplier_on_a_shaped_curve_as_interpreted():
    totals = [100.0] * 11 + [200.0]
    schema = _monthly_schema([1.0] * 11 + [2.0], value_mode="relative")
    claim = _curve_claim("doubled", "target", "orders.amount curve month 12 / month 1 = 2", 2.0, end_month=12, start_month=1, ratio=2.0)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, schema).claims[0]
    assert measured.status == "interpreted" and measured.actual == pytest.approx(2.0)
    assert "approximately" in measured.reason


def test_measure_keeps_a_qualitative_reading_interpreted_with_its_total():
    totals = [100.0] * 9 + [115.0] * 3
    claim = _curve_claim("strong Q4", "qualitative",
                         "orders.amount Q4 × 1.15 of baseline (curve months 10-12)", 1.15, months=(10, 11, 12), factor=1.15)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims[0]
    assert measured.status == "interpreted" and measured.actual == pytest.approx(345.0)


def test_measure_refutes_a_qualitative_reading_its_comparison_period_contradicts():
    totals = [100.0] * 6 + [120.0] * 3 + [115.0] * 3
    claim = _curve_claim("strong Q4", "qualitative",
                         "orders.amount Q4 × 1.15 of baseline (curve months 10-12)", 1.15, months=(10, 11, 12), factor=1.15)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims[0]
    assert measured.status == "not_honored" and "curve months 7-9" in measured.reason


def test_measure_compares_a_qualitative_reading_with_an_unshaped_period():
    # Q3 is shaped by another phrase, so strong Q4 is compared with Q2.
    totals = [100.0] * 6 + [150.0] * 3 + [115.0] * 3
    q3 = _curve_claim("peak in Q3", "qualitative", "orders.amount Q3 × 1.25 of baseline (curve months 7-9)", 1.25, months=(7, 8, 9), factor=1.25)
    q4 = _curve_claim("strong Q4", "qualitative", "orders.amount Q4 × 1.15 of baseline (curve months 10-12)", 1.15, months=(10, 11, 12), factor=1.15)
    report = Interpretation("s", (q3, q4), ())
    measured = measure(report, {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims
    assert [c.status for c in measured] == ["interpreted", "interpreted"]


def test_measure_a_dip_must_fall_below_its_comparison_period():
    totals = [100.0, 100.0, 120.0] + [100.0] * 9
    claim = _curve_claim("dip in March", "qualitative",
                         "orders.amount March × 0.7 of baseline (curve month 3)", 0.7, months=(3,), factor=0.7)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims[0]
    assert measured.status == "not_honored" and "curve month 2" in measured.reason


def test_measure_never_refutes_a_flat_reading():
    totals = [100.0] * 3 + [130.0] * 3 + [100.0] * 6
    claim = _curve_claim("flat Q2", "qualitative",
                         "orders.amount Q2 × 1 of baseline (curve months 4-6)", 1.0, months=(4, 5, 6), factor=1.0)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims[0]
    assert measured.status == "interpreted" and measured.actual == pytest.approx(390.0)


def test_measure_compares_the_first_period_with_the_one_after_it():
    totals = [130.0] + [100.0] * 11
    claim = _curve_claim("dip in January", "qualitative",
                         "orders.amount January × 0.7 of baseline (curve month 1)", 0.7, months=(1,), factor=0.7)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims[0]
    assert measured.status == "not_honored" and "curve month 2" in measured.reason


def test_measure_needs_a_reading_to_clear_its_comparison_by_more_than_a_cent():
    totals = [100.0] * 9 + [100.003] * 3
    claim = _curve_claim("strong Q4", "qualitative",
                         "orders.amount Q4 × 1.15 of baseline (curve months 10-12)", 1.15, months=(10, 11, 12), factor=1.15)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims[0]
    assert measured.status == "not_honored"


def test_measure_reports_a_ratio_without_float_noise():
    totals = [3.0] + [5.0] * 10 + [6.0]
    claim = _curve_claim("doubled", "target", "orders.amount curve month 12 / month 1 = 2", 2.0, end_month=12, start_month=1, ratio=2.0)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims[0]
    assert measured.status == "honored" and measured.actual == 2.0


def test_measure_reads_a_flat_reading_against_the_trend():
    totals = [100.0] * 12
    claim = _curve_claim("flat Q2", "qualitative", "orders.amount Q2 × 1 of trend (curve months 4-6)", 1.0, months=(4, 5, 6), factor=1.0)
    measured = measure(_single(claim), {"orders": _monthly_rows(totals)}, _monthly_schema(totals)).claims[0]
    assert measured.status == "interpreted" and measured.actual == pytest.approx(300.0)


def test_unmeasured_summary_is_marked_and_measured_summary_is_not():
    from misata.interpretation import measure
    from misata.story_parser import StoryParser

    parser = StoryParser()
    schema = parser.parse("A SaaS company with 200 users", default_rows=200)
    parsed = parser.interpretation()
    assert "(not measured against rows)" in parsed.summary()
    assert parsed.to_dict()["measured"] is False
    import misata
    tables = misata.generate_from_schema(schema)
    measured = measure(parsed, tables, schema)
    assert "not measured" not in measured.summary()
    assert measured.to_dict()["measured"] is True


def test_measure_checks_a_calendar_month_anchor_in_every_year():
    schema = misata.SchemaConfig(
        name="s", tables=[misata.experimental.Table(name="orders", row_count=4)],
        columns={"orders": [misata.experimental.Column(name="status", type="categorical",
                                          distribution_params={"choices": ["ok", "returned"]}),
                            misata.experimental.Column(name="order_date", type="date")]},
        rate_curves=[misata.experimental.RateCurve(table="orders", column="status", time_column="order_date",
                                      true_value="returned", rate_points=[{"period": "7", "rate": 0.5}])],
    )
    orders = pd.DataFrame({"status": ["returned", "ok", "returned", "returned"],
                           "order_date": ["2023-07-03", "2023-07-09", "2024-07-20", "2024-07-28"]})
    claim = Claim("50% returns in July", (0, 19), "rate", "honored", "orders.status rate_curve 7=0.5",
                  "orders", "status", 0.5, params={"rate_points": (("7", 0.5),), "true_value": "returned"})
    measured = measure(_single(claim), {"orders": orders}, schema).claims[0]
    assert measured.status == "not_honored" and "in 2024-07" in measured.reason
    assert "in 2023-07" not in measured.reason
