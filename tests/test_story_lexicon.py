"""The coverage pass: every content word is read, named by the schema, or reported."""

from __future__ import annotations

import warnings

import pytest
from story_examples import EXAMPLES

import misata
from misata.errors import MisataInterpretationError
from misata.story_claims import ClaimLedger
from misata.story_lexicon import (
    FRAMING_WORDS,
    FUNCTION_WORDS,
    NOT_UNDERSTOOD_REASON,
    record_unread_words,
    unread_runs,
    words,
)
from misata.story_parser import StoryParser


def _parse(sentence: str) -> StoryParser:
    parser = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        parser.parse(sentence, default_rows=1000)
    return parser


def _unread(sentence: str) -> list[str]:
    return [c.text for c in _parse(sentence).interpretation().claims if c.reason == NOT_UNDERSTOOD_REASON]


def test_unknown_words_are_reported():
    [text] = _unread("A SaaS company with 500 users and purple elephants")
    assert text == "purple elephants"


def test_documented_sentences_have_no_unread_words():
    for sentence, expect in EXAMPLES.items():
        assert set(_unread(sentence)) <= set(expect.not_honored), sentence


def test_framing_words_state_no_fact():
    facts = ({f for spec in StoryParser.RATE_NOUN_MAP.values() for f in spec["forms"]}
             | set(StoryParser.MONTHS) | set(StoryParser.QUALITATIVE_MONTH_FACTORS)
             | {"no", "not", "without", "zero", "none", "never", "day", "week", "month", "quarter", "year",
                "daily", "weekly", "monthly", "quarterly", "yearly", "annual", "grows", "growth", "decline"})
    assert not FRAMING_WORDS & facts
    assert not FUNCTION_WORDS & {"no", "not", "without", "never", "none", "nobody", "nothing"}


def test_strict_refuses_unread_word():
    with pytest.raises(MisataInterpretationError):
        misata.generate("A SaaS company with 500 users and purple elephants", rows=200, seed=1, strict=True)


def test_unread_runs_survive_punctuation():
    s = "Acme's U.S. e-commerce store 🚀 with 500 customers, and zorblax!"
    claims = _parse(s).interpretation().claims
    for c in claims:
        assert s[c.span[0]:c.span[1]] == c.text
    assert "zorblax" in [c.text for c in claims if c.status == "not_honored"]


def test_runs_relocate_through_rewritten_numbers():
    s = "A SaaS company with two thousand users and purple elephants"
    not_honored = _parse(s).interpretation().not_honored
    assert ("purple elephants", (43, 59)) in [(c.text, c.span) for c in not_honored]


def test_words_drop_possessives_and_keep_hyphens():
    found = words("Acme's e-commerce store, the U.S. market")
    assert [w for w, _ in found] == ["acme", "e-commerce", "store", "the", "u", "s", "market"]
    assert found[0][1] == (0, 4)


def test_runs_join_across_spaces_and_hyphens_only():
    ledger = ClaimLedger()
    s = "with blue whales, red-green zorblax"
    assert [s[a:b] for a, b in unread_runs(s, ledger, frozenset())] == ["blue whales", "red-green zorblax"]


def test_words_a_claim_covers_are_read():
    from misata.interpretation import Claim

    ledger = ClaimLedger()
    s = "purple elephants"
    ledger.record(Claim(text="purple", span=(0, 6), kind="count", status="honored"))
    assert unread_runs(s, ledger, frozenset()) == ((7, 16),)


def test_vocabulary_and_singulars_are_read():
    ledger = ClaimLedger()
    assert unread_runs("the elephants with a trunk", ledger, frozenset({"elephant", "trunk"})) == ()


def test_recorded_run_is_a_not_honoured_claim():
    ledger = ClaimLedger()
    record_unread_words("with zorblax", ledger, frozenset())
    [claim] = ledger.claims()
    assert (claim.text, claim.span, claim.kind, claim.status, claim.reason) == (
        "zorblax", (5, 12), "unrecognized", "not_honored", NOT_UNDERSTOOD_REASON)


def test_opening_business_noun_names_the_domain():
    assert _unread("A gym with 300 members") == []
    assert _unread("A law firm with 40 lawyers and 900 cases") == []


def test_ordinary_sentences_report_nothing():
    for sentence in ("An ecommerce store with 1000 customers and 5000 orders",
                     "A realistic fintech dataset with 2000 transactions and 2% fraud",
                     "A hospital with 200 doctors and 3000 patients",
                     "Generate a SaaS app with 1k users and 10% churn"):
        assert _unread(sentence) == [], sentence


def test_a_term_no_reader_acts_on_is_reported_in_any_domain():
    assert _unread("A fintech with 2000 customers and SEPA transactions") == ["SEPA"]


def test_rate_noun_with_no_column_to_carry_it_is_reported():
    assert _unread("A crypto exchange with 5000 transactions and fraud detection") == ["fraud detection"]


def test_cadence_word_no_reader_acts_on_is_reported():
    assert _unread("A church with 300 congregants and weekly donations") == ["weekly"]


def test_cadence_word_a_column_carries_is_read():
    assert _unread("A SaaS company with 1500 users and monthly subscriptions") == []


def test_rate_noun_a_column_carries_is_read():
    assert _unread("A fintech with 2000 transactions, some fraudulent") == []


def test_keyword_of_a_domain_that_lost_is_reported():
    assert _unread("An ecommerce store with 1000 orders and a leaderboard") == ["leaderboard"]


def test_keyword_of_a_locale_that_lost_is_reported():
    assert "London" in _unread("A SaaS company in Berlin and Munich with 500 users and staff in London")


def test_region_without_a_locale_is_reported_even_in_the_opening_phrase():
    assert _unread("Australian real estate agency with 400 properties") == ["Australian"]


def test_a_place_after_the_business_noun_is_reported():
    assert _unread("A gym in Ohio with 300 members") == ["Ohio"]


def test_a_capitalised_function_word_is_a_name():
    assert _unread("A SaaS company with 500 users in the US") == ["US"]


@pytest.mark.parametrize("sentence, unread", [
    ("A SaaS company with 500 users and revenue at the end of each month", ["revenue", "end", "each month"]),
    ("A SaaS company with 500 users and revenue that rises", ["revenue", "rises"]),
    ("An ecommerce store with 1000 orders and strong seasonality", ["seasonality"]),
])
def test_reader_word_outside_any_claim_is_reported(sentence, unread):
    assert _unread(sentence) == unread


@pytest.mark.parametrize("sentence", [
    "A SaaS company with 500 users and revenue growing 10% each month",
    "A fintech with 5000 customers and a 0.5% fraud rate",
    "Ecommerce store with 5k orders: revenue from $80k in Jan to $120k in Oct",
])
def test_reader_word_inside_a_claim_is_read(sentence):
    assert _unread(sentence) == []


@pytest.mark.parametrize("sentence, figure", [
    ("A food delivery app with 1000 orders between midnight and 6am", "6am"),
    ("A food delivery app with 1000 orders placed by 10pm", "10pm"),
    ("A food delivery app with 1000 orders delivered within 2h", "2h"),
])
def test_figure_with_a_unit_is_reported(sentence, figure):
    assert figure in " ".join(c.text for c in _parse(sentence).interpretation().not_honored)
