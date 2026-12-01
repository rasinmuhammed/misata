"""Tests for the number reader: number expressions and the canonical sentence."""

import warnings

import pytest

from misata.story_numbers import canonical_sentence, find_numbers
from misata.story_parser import (
    COUNT_ABOVE_CAP_REASON,
    DECIMAL_COUNT_REASON,
    MAX_SENTENCE_ROWS,
    ZERO_COUNT_REASON,
    StoryParser,
)


def _parse(sentence: str, **kwargs):
    parser = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        schema = parser.parse(sentence, **kwargs)
    return parser, schema


@pytest.mark.parametrize("phrase,kind,value,canonical", [
    ("two thousand users", "count", 2000, "2000"),
    ("2.5k customers", "count", 2500, "2500"),
    ("1.2M orders", "count", 1_200_000, "1200000"),
    ("1.5 million users", "count", 1_500_000, "1500000"),
    ("3,500 customers", "count", 3500, "3500"),
    ("10K users", "count", 10_000, "10000"),
    ("twenty thousand orders", "count", 20_000, "20000"),
    ("one hundred and fifty rooms", "count", 150, "150"),
    ("a dozen thousand customers", "count", 12_000, "12000"),
    ("2bn events", "count", 2e9, "2000000000"),
    ("fifteen hundred contacts", "count", 1500, "1500"),
    ("nineteen thousand five hundred transactions", "count", 19_500, "19500"),
    ("eighty-five drivers", "count", 85, "85"),
    ("a thousand customers", "count", 1000, "1000"),
    ("$50k in January", "money", 50_000, "$50000"),
    ("50 dollars a month", "money", 50, "$50"),
    ("12 percent churn", "percent", 0.12, "12%"),
    ("twelve percent churn", "percent", 0.12, "12%"),
    ("one in ten users churn", "fraction", 0.1, "10%"),
    ("one out of every 20 shipments", "fraction", 0.05, "5%"),
    ("a third of orders", "fraction", 1 / 3, "33.33333333%"),
    ("two thirds of orders", "fraction", 2 / 3, "66.66666667%"),
    ("half of orders", "fraction", 0.5, "50%"),
    ("a quarter of orders", "fraction", 0.25, "25%"),
    ("three quarters of users", "fraction", 0.75, "75%"),
])
def test_reads_each_form(phrase, kind, value, canonical):
    first = find_numbers(phrase)[0]
    assert first.kind == kind
    assert first.value == pytest.approx(value, rel=1e-9)
    assert first.canonical == canonical


@pytest.mark.parametrize("phrase,value", [
    ("a few hundred users", 300), ("several hundred users", 500), ("hundreds of users", 300),
    ("a few thousand users", 3000), ("several thousand users", 5000), ("thousands of users", 3000),
    ("dozens of courses", 36), ("a few courses", 3), ("several courses", 5),
])
def test_vague_quantity_is_inexact(phrase, value):
    [n] = find_numbers(phrase)
    assert (n.kind, n.value, n.exact) == ("count", value, False)


@pytest.mark.parametrize("phrase,low,high", [
    ("3-5 orders", 3, 5), ("3–5 orders", 3, 5), ("3 to 5 orders", 3, 5),
    ("between 1 and 3 subscriptions", 1, 3), ("between two and four tickets", 2, 4),
])
def test_ranges(phrase, low, high):
    [n] = find_numbers(phrase)
    assert (n.kind, n.value, n.high, n.canonical) == ("range", low, high, "")


def test_from_to_is_not_a_range():
    assert all(n.kind != "range" for n in find_numbers("grows from $50k to $120k"))


@pytest.mark.parametrize("text,year", [("churn in 2023", 2023), ("since 1999", 1999),
                                       ("revenue in Q3 2024", 2024), ("from March 2022", 2022)])
def test_years(text, year):
    assert [(n.kind, n.value) for n in find_numbers(text)] == [("year", year)]


def test_four_digits_before_a_count_noun_are_a_count():
    assert [n.kind for n in find_numbers("in 2000 users")] == ["count"]


def test_multiplier_is_kept_as_written():
    [n] = find_numbers("grows 3x in December")
    assert (n.kind, n.value, n.canonical) == ("multiplier", 3, "")


@pytest.mark.parametrize("text", [
    "one of the users", "no one churns", "Fortune 500 clients", "Web3 wallets", "B2B SaaS",
    "churn in Q3", "the first order", "each quarter", "a hundred percent sure", "one-to-one chat",
    "a quarter", "an app", "someone who weighs in",
])
def test_words_that_are_not_quantities(text):
    assert canonical_sentence(text).text == text


def test_found_numbers_are_sorted_and_disjoint():
    found = find_numbers("1,200 sellers, two thousand buyers and one in ten churn in 2023")
    spans = [n.span for n in found]
    assert spans == sorted(spans)
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))


def test_canonical_origin_maps_back():
    c = canonical_sentence("A SaaS company with two thousand users")
    assert c.text == "A SaaS company with 2000 users"
    assert len(c.origin) == len(c.text) + 1
    assert c.written_span((20, 24)) == (20, 32)
    assert c.written_span((25, 30)) == (33, 38)


def test_canonical_numbers_use_canonical_coordinates():
    c = canonical_sentence("With two thousand users and 12 percent churn")
    assert [c.text[s:e] for s, e in (n.span for n in c.numbers)] == ["2000", "12%"]
    assert [n.text for n in c.numbers] == ["two thousand", "12 percent"]


def test_canonical_sentence_applies_percent_words():
    c = canonical_sentence("12 per cent churn")
    assert c.text == "12% churn"
    assert c.written_span((0, 3)) == (0, 11)


@pytest.mark.parametrize("phrase,value,canonical", [
    ("half a million users", 500_000, "500000"),
    ("a half million users", 500_000, "500000"),
    ("a quarter million users", 250_000, "250000"),
    ("a quarter of a million users", 250_000, "250000"),
    ("three quarters of a million users", 750_000, "750000"),
    ("half a thousand users", 500, "500"),
])
def test_fraction_of_a_scale_is_a_count(phrase, value, canonical):
    [n] = find_numbers(phrase)
    assert (n.kind, n.value, n.exact, n.canonical) == ("count", value, True, canonical)


@pytest.mark.parametrize("phrase,value", [
    ("a couple hundred users", 200), ("a couple of hundred users", 200), ("a couple thousand users", 2000),
    ("a few million users", 3_000_000), ("several million users", 5_000_000),
])
def test_vague_multiple_of_a_scale_is_inexact(phrase, value):
    [n] = find_numbers(phrase)
    assert (n.kind, n.value, n.exact) == ("count", value, False)


@pytest.mark.parametrize("sentence,rows,status", [
    ("A SaaS company with a quarter million users", 250_000, "honored"),
    ("A SaaS company with half a million users", 500_000, "honored"),
    ("A SaaS company with a couple hundred users", 200, "interpreted"),
])
def test_parser_reads_a_scaled_count(sentence, rows, status):
    p, s = _parse(sentence, default_rows=1000)
    assert s.get_table("users").row_count == rows
    assert [c.status for c in p.interpretation().claims if c.kind == "count"] == [status]
    assert not p.interpretation().not_honored


def test_scaled_count_that_is_not_whole_is_refused():
    p, s = _parse("A SaaS company with a third of a million users", default_rows=1000)
    assert s.get_table("users").row_count != 1_000_000
    assert not [c for c in p.interpretation().claims if c.kind == "count" and c.status != "not_honored"]
    assert "a third of a million" in [c.text for c in p.interpretation().not_honored]


def test_parser_reads_words_and_reports_spans_as_written():
    p, s = _parse("A SaaS company with two thousand users", default_rows=1000)
    assert s.get_table("users").row_count == 2000
    [claim] = [c for c in p.interpretation().claims if c.kind == "count"]
    assert claim.text == "two thousand users" and claim.status == "honored"


def test_vague_count_is_interpreted():
    p, s = _parse("A SaaS company with a few hundred users", default_rows=1000)
    assert s.get_table("users").row_count == 300
    assert [c.status for c in p.interpretation().claims if c.kind == "count"] == ["interpreted"]


def test_unused_number_word_is_reported():
    p, _ = _parse("A SaaS company with 500 users and two thousand widgets", default_rows=1000)
    assert "two thousand widgets" in [c.text for c in p.interpretation().not_honored]


def test_suffix_decimal_counts_whole_figure():
    _, s = _parse("An ecommerce store with 2.5k customers")
    assert s.get_table("customers").row_count == 2500


def test_fraction_declares_a_rate():
    p, s = _parse("A SaaS company with 1000 users where one in ten users churned", default_rows=1000)
    [claim] = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert claim.status == "honored" and claim.text.startswith("one in ten")


@pytest.mark.parametrize("text", ["a few of the users", "several of our customers", "several times a day",
                                  "a few days later"])
def test_vague_words_that_do_not_count_things(text):
    assert canonical_sentence(text).text == text


@pytest.mark.parametrize("sentence, phrase, reason", [
    ("A SaaS company with ten billion users", "ten billion users", COUNT_ABOVE_CAP_REASON),
    ("A SaaS company with 0 users", "0 users", ZERO_COUNT_REASON),
    ("A SaaS company with 1.000 users", "1.000 users", DECIMAL_COUNT_REASON),
    ("A SaaS company with 1.5 users", "1.5 users", DECIMAL_COUNT_REASON),
])
def test_count_the_sentence_path_cannot_hold_is_refused(sentence, phrase, reason):
    p, s = _parse(sentence, default_rows=1000)
    assert 0 < s.get_table("users").row_count <= MAX_SENTENCE_ROWS
    assert not [c for c in p.interpretation().claims if c.kind == "count" and c.status != "not_honored"]
    assert (phrase, reason) in [(c.text, c.reason) for c in p.interpretation().not_honored]


def test_count_at_the_cap_is_honoured():
    p, s = _parse("A SaaS company with 1 billion users", default_rows=1000)
    assert s.get_table("users").row_count == MAX_SENTENCE_ROWS


def test_runaway_number_words_do_not_crash():
    p, s = _parse("A SaaS company with " + "one hundred and " * 1500 + "users", default_rows=1000)
    assert s.get_table("users").row_count <= MAX_SENTENCE_ROWS
    assert p.interpretation().not_honored
