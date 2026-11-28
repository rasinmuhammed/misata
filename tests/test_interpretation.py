"""Tests for the sentence interpretation report types."""

import copy
import json
import pickle

import pandas as pd

from misata.exceptions import (
    ConformanceWarning,
    MisataInterpretationError,
    MisataInterpretationWarning,
    MisataWarning,
)
from misata.interpretation import Claim, Default, GenerationResult, Interpretation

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
    res = GenerationResult({"t": df}, _report())
    assert isinstance(res, dict) and list(res) == ["t"] and res.report.sentence == SENTENCE
    assert "Not honoured" in str(res) and "t: 1 rows" in str(res)


def test_result_survives_pickle_and_copy_and_dict_drops_it():
    res = GenerationResult({"t": pd.DataFrame({"a": [1]})}, _report())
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


def test_result_survives_deepcopy():
    res = GenerationResult({"t": pd.DataFrame({"a": [1]})}, _report())
    dup = copy.deepcopy(res)
    assert dup.report == res.report and list(dup) == ["t"] and dup["t"] is not res["t"]
