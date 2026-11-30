"""Children per parent read from a sentence.

"each customer has 3-5 orders", "an average of 4 orders per customer" and
"300 companies, each with 2 to 6 contacts" size the child table from its
parents and, for a range or an exact figure, bound every parent's children.
A per-parent figure is never a table total, and a statement no direct
relationship can carry, or that a stated child total contradicts, is
refused with its reason.
"""

from __future__ import annotations

import warnings

import pytest

import misata
from misata.story_numbers import canonical_sentence
from misata.story_parser import StoryParser
from misata.story_relationships import (
    CONTRADICTS_TOTAL_REASON,
    NO_RELATIONSHIP_REASON,
    PerParent,
    find_per_parent,
)


def _parse(sentence: str) -> tuple[StoryParser, misata.SchemaConfig]:
    parser = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        schema = parser.parse(sentence, default_rows=1000)
    return parser, schema


def _rel(schema, parent: str, child: str):
    return next(r for r in schema.relationships
                if r.parent_table == parent and r.child_table == child)


def _found(sentence: str) -> tuple[PerParent, ...]:
    canonical = canonical_sentence(sentence)
    return find_per_parent(canonical.text, canonical.numbers)


# --- the phrase reader ---------------------------------------------------------

@pytest.mark.parametrize("sentence, expected", [
    ("each customer has 3-5 orders", ("customer", "orders", 3, 5, None, True)),
    ("every user has between 1 and 3 subscriptions", ("user", "subscriptions", 1, 3, None, True)),
    ("each user has exactly 2 subscriptions", ("user", "subscriptions", 2, 2, None, True)),
    ("every player has 5 achievements", ("player", "achievements", 5, 5, None, True)),
    ("each driver has a single vehicle", ("driver", "vehicle", 1, 1, None, True)),
    ("every doctor sees about 20 patients", ("doctor", "patients", 20, 20, 20.0, False)),
    ("an average of 4 orders per customer", ("customer", "orders", 4, 4, 4.0, True)),
    ("on average 5 orders per customer", ("customer", "orders", 5, 5, 5.0, True)),
    ("roughly 2 accounts per customer", ("customer", "accounts", 2, 2, 2.0, False)),
    ("an average of 3 order items per order", ("order", "order items", 3, 3, 3.0, True)),
    ("300 companies, each with 2 to 6 contacts", ("companies", "contacts", 2, 6, None, True)),
    ("1200 users, each with one subscription", ("users", "subscription", 1, 1, None, True)),
    ("500 users each with 3 orders", ("users", "orders", 3, 3, None, True)),
])
def test_phrasings_are_read(sentence, expected):
    (found,) = _found(sentence)
    assert (found.parent_noun, found.child_noun, found.low, found.high, found.mean,
            found.exact) == expected


def test_span_starts_at_the_quantifier_and_ends_at_the_noun():
    sentence = "A store with 1000 customers where each customer has 3-5 orders today"
    (found,) = _found(sentence)
    assert sentence[found.span[0]:found.span[1]] == found.text == "each customer has 3-5 orders"


@pytest.mark.parametrize("sentence", [
    "A SaaS company with 2000 users and 2% churn per month",
    "An insurance company with 3000 policies and 2% of policies cancelled each month",
    "A store with 500 customers and 2000 orders",
    "each month brings 400 orders",
    "one of every customer's orders",
    "A clinic with 40 doctors and 2 visits per week",
    "A shop selling 300 products for $50 per month",
])
def test_phrases_that_state_no_children_per_parent(sentence):
    assert _found(sentence) == ()


# --- declarations --------------------------------------------------------------

def test_range_per_parent():
    _, s = _parse("An ecommerce store with 1000 customers where each customer has 3-5 orders")
    rel = _rel(s, "customers", "orders")
    assert (rel.min_children, rel.max_children, s.get_table("orders").row_count) == (3, 5, 4000)


def test_range_sizes_the_child_table_as_a_reported_default():
    parser, _ = _parse("An ecommerce store with 1000 customers where each customer has 3-5 orders")
    assert any(d.table == "orders" and "the middle of 3-5" in d.value
               for d in parser.interpretation().defaults)


def test_mean_per_parent():
    parser, s = _parse("An ecommerce store with 200 customers and an average of 4 orders per customer")
    assert s.get_table("orders").row_count == 800
    (claim,) = [c for c in parser.interpretation().claims if c.kind == "relationship"]
    assert (claim.status, claim.params["mean"]) == ("honored", 4)


def test_inexact_mean_is_interpreted():
    parser, s = _parse("An ecommerce store with 2000 customers where every customer places about 3 orders")
    assert s.get_table("orders").row_count == 6000
    assert [c.status for c in parser.interpretation().claims if c.kind == "relationship"] == [
        "interpreted"]


def test_mean_with_a_fraction_of_a_row_rounds_half_up():
    _, s = _parse("A travel site with 1501 users and an average of 2.5 bookings per user")
    assert s.get_table("bookings").row_count == 3753


def test_each_with_range():
    _, s = _parse("A CRM with 300 companies, each with 2 to 6 contacts")
    assert (_rel(s, "companies", "contacts").min_children, s.get_table("contacts").row_count) == (2, 1200)


def test_exact_figure_fixes_every_parent():
    _, s = _parse("A SaaS company with 800 users where each user has exactly 2 subscriptions")
    rel = _rel(s, "users", "subscriptions")
    assert (rel.min_children, rel.max_children, s.get_table("subscriptions").row_count) == (2, 2, 1600)


def test_per_parent_figure_is_not_a_total():
    parser, _ = _parse("A SaaS company with 500 users, each user has between 1 and 3 subscriptions")
    assert all(c.declaration != "subscriptions.row_count = 3" for c in parser.interpretation().claims)
    assert [c.text for c in parser.interpretation().not_honored] == []


def test_indirect_link_is_refused():
    parser, _ = _parse("A hospital with 50 doctors; every doctor sees about 20 patients")
    assert [c.reason for c in parser.interpretation().not_honored][:1] == [
        NO_RELATIONSHIP_REASON.format(parent="doctors", child="patients", parent_singular="doctor")]


def test_range_that_contradicts_stated_total_is_refused():
    parser, s = _parse(
        "An ecommerce store with 1000 customers and 2000 orders, each customer has 3-5 orders")
    assert s.get_table("orders").row_count == 2000
    assert _rel(s, "customers", "orders").max_children is None
    (refused,) = [c for c in parser.interpretation().claims if c.kind == "relationship"]
    assert refused.status == "not_honored"
    assert refused.reason == CONTRADICTS_TOTAL_REASON.format(
        total=2000, child="orders", parents=1000, parent="customers", stated="3 to 5")


def test_stated_total_inside_the_range_stands():
    parser, s = _parse(
        "An ecommerce store with 1000 customers and 4500 orders, where each customer has 3-5 orders")
    rel = _rel(s, "customers", "orders")
    assert (rel.min_children, rel.max_children, s.get_table("orders").row_count) == (3, 5, 4500)
    assert [c.status for c in parser.interpretation().claims if c.kind == "relationship"] == [
        "honored"]


def test_mean_that_contradicts_stated_total_is_refused():
    parser, s = _parse(
        "A SaaS company with 400 users and 2000 subscriptions, an average of 3 subscriptions per user")
    assert s.get_table("subscriptions").row_count == 2000
    assert [c.text for c in parser.interpretation().not_honored] == [
        "an average of 3 subscriptions per user"]


def test_measure_rechecks_the_range_on_rows():
    from misata.interpretation import measure

    parser, schema = _parse("A CRM with 300 companies, each with 2 to 6 contacts")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema, seed=3)
    (claim,) = [c for c in measure(parser.interpretation(), tables, schema).claims
                if c.kind == "relationship"]
    assert claim.status == "honored"

    contacts = tables["contacts"].copy()
    crowded = contacts["company_id"].iloc[0]
    contacts.loc[contacts.index[:10], "company_id"] = crowded
    (broken,) = [c for c in measure(parser.interpretation(), {**tables, "contacts": contacts},
                                    schema).claims if c.kind == "relationship"]
    assert broken.status == "not_honored"


@pytest.mark.slow
def test_rows_carry_the_range():
    t = misata.generate("An ecommerce store with 300 customers where each customer has 3-5 orders",
                        seed=42)
    assert [c.status for c in t.report.claims if c.kind == "relationship"] == ["honored"]
    counts = (t["orders"]["customer_id"].value_counts()
              .reindex(t["customers"]["customer_id"], fill_value=0))
    assert counts.between(3, 5).all() and len(t["orders"]) == 1200
