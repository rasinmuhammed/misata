"""Absence and shares read from a sentence.

"no refunds", "without churn", "zero fraud", "none of them churned" and "no
orders are cancelled" state that something never happens: a boolean column
is declared at an exact rate of 0, and a label is removed from its column.
A negated fact nothing in the schema carries, or a negated table, is
refused with the whole phrase. Shares written as "N% on the pro plan",
"N% paid with PayPal" or "N% of matches are ranked" each declare one flat
rate, and a split over several labels is refused share by share.
"""

from __future__ import annotations

import warnings

import pytest

import misata
from misata.story_attributes import SHARE_REASON, exclude_label
from misata.story_negation import (
    NEGATED_TABLE_REASON,
    NEGATION_REASON,
    find_negations,
)
from misata.story_parser import StoryParser


def _parse(sentence: str) -> tuple[StoryParser, misata.SchemaConfig]:
    parser = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        schema = parser.parse(sentence, default_rows=1000)
    return parser, schema


def _col(schema, table: str, column: str):
    return next(c for c in schema.get_columns(table) if c.name == column)


def _choices(schema, table: str, column: str) -> list:
    return list(_col(schema, table, column).distribution_params["choices"])


def _flat_rate(schema, table: str, column: str, value) -> float | None:
    for curve in schema.rate_curves or []:
        points = curve.rate_points or []
        if (curve.table, curve.column, curve.true_value) == (table, column, value) and len(points) == 1:
            return float(points[0]["rate"])
    return None


def _refused(parser: StoryParser) -> list[tuple[str, str]]:
    return [(c.text, c.reason) for c in parser.interpretation().not_honored]


# --- the phrase reader ---------------------------------------------------------

@pytest.mark.parametrize("text, cue, target, scope", [
    ("a store with no refunds", "no", "refunds", None),
    ("500 users without churn", "without", "churn", None),
    ("2000 customers and zero fraud", "zero", "fraud", None),
    ("500 users, none of them churned", "none", "churned", None),
    ("a store where no orders are cancelled", "no", "cancelled", "orders"),
    ("a marketplace where none of the orders were cancelled", "none", "cancelled", "orders"),
    ("a saas company where nobody churns", "nobody", "churns", None),
    ("1500 orders that are never returned", "never", "returned", None),
    ("800 customers and no fraudulent transactions", "no", "fraudulent transactions", None),
    ("1000 deals and no closed lost deals", "no", "closed lost deals", None),
])
def test_negation_phrases_are_found(text, cue, target, scope):
    [negation] = find_negations(text)
    assert (negation.cue, negation.target, negation.scope) == (cue, target, scope)
    assert text[negation.span[0]:negation.span[1]] == negation.text


@pytest.mark.parametrize("text", [
    "no more than 5% churn", "no less than 2% fraud", "no fewer than 3 orders", "not only orders but returns",
    "a no-code platform", "a no code platform", "nothing but refunds", "users that no longer churn",
    "not just orders",
])
def test_phrases_that_do_not_negate_are_not_found(text):
    assert find_negations(text) == ()


# --- what a negation declares ------------------------------------------------

def test_without_churn_is_rate_zero():
    _, schema = _parse("A SaaS company with 500 users without churn")
    assert _col(schema, "users", "churned").distribution_params["exact_incidence"] == {"mode": "exact", "rate": 0.0}


@pytest.mark.parametrize("sentence, table, column", [
    ("A fintech with 2000 customers and zero fraud", "transactions", "is_fraud"),
    ("A SaaS company with 500 users, none of them churned", "users", "churned"),
    ("A SaaS company where nobody churns", "users", "churned"),
    ("A fintech whose transactions are never fraudulent", "transactions", "is_fraud"),
    ("A fintech with 800 customers and no fraudulent transactions", "transactions", "is_fraud"),
])
def test_negated_flag_is_declared_at_zero(sentence, table, column):
    parser, schema = _parse(sentence)
    assert _col(schema, table, column).distribution_params["exact_incidence"]["rate"] == 0.0
    [claim] = [c for c in parser.interpretation().claims if c.kind == "rate"]
    assert (claim.status, claim.stated, claim.params["exact_rate"]) == ("honored", 0.0, 0.0)
    assert not parser.interpretation().not_honored


@pytest.mark.parametrize("sentence, table, column, remaining", [
    ("A marketplace with 4000 orders and no refunds", "orders", "status",
     ["completed", "shipped", "pending", "cancelled"]),
    ("An ecommerce store where no orders are cancelled", "orders", "status",
     ["completed", "shipped", "pending", "returned"]),
    ("A crypto exchange with 5000 transactions and no failed transactions", "transactions", "status",
     ["confirmed", "pending"]),
    ("A gaming platform with 1000 players and no abandoned matches", "matches", "result", ["win", "loss", "draw"]),
    ("An insurance company with 3000 policies and no life policies", "policies", "policy_type",
     ["auto", "home", "health", "renters", "umbrella", "business"]),
    ("A hospital with 2000 patients and no emergency appointments", "appointments", "type",
     ["in-person", "telehealth", "follow-up"]),
    ("A logistics company where none of the shipments are returned", "shipments", "status",
     ["delivered", "in_transit", "pending", "failed"]),
])
def test_negated_label_is_excluded(sentence, table, column, remaining):
    parser, schema = _parse(sentence)
    assert sorted(_choices(schema, table, column)) == sorted(remaining)
    [claim] = [c for c in parser.interpretation().claims if c.kind == "attribute" and c.table == table]
    assert claim.status == "honored"
    assert sorted(claim.params["labels"]) == sorted(remaining)
    assert not parser.interpretation().not_honored


@pytest.mark.parametrize("sentence, table, column, remaining", [
    ("A fintech with 1000 customers and no failed or reversed transactions.", "transactions", "status",
     ["completed", "pending"]),
    ("An online store with 300 customers and no cancelled or returned orders.", "orders", "status",
     ["completed", "shipped", "pending"]),
    ("An online store with 300 customers and no cancelled and returned orders.", "orders", "status",
     ["completed", "shipped", "pending"]),
    ("An online store with 300 customers and without cancelled, returned orders.", "orders", "status",
     ["completed", "shipped", "pending"]),
    ("An online store with 300 customers and neither cancelled nor returned orders.", "orders", "status",
     ["completed", "shipped", "pending"]),
    ("An online store with 300 customers and no cancelled, returned or pending orders.", "orders", "status",
     ["completed", "shipped"]),
])
def test_negation_distributes_over_a_coordinated_list(sentence, table, column, remaining):
    parser, schema = _parse(sentence)
    assert _choices(schema, table, column) == remaining
    claims = [c for c in parser.interpretation().claims if c.kind == "attribute"]
    assert claims and all(c.status == "honored" and list(c.params["labels"]) == remaining for c in claims)
    assert not parser.interpretation().not_honored


def test_and_after_a_negated_noun_starts_a_new_fact():
    parser, schema = _parse("An ecommerce store with 1000 orders, no refunds and pending orders")
    assert _choices(schema, "orders", "status") == ["pending"]


def test_label_a_negated_list_cannot_exclude_is_refused_not_bound():
    parser, schema = _parse("A fintech with 1000 customers and no fraud or completed transactions")
    assert "completed" in _choices(schema, "transactions", "status")
    refused = dict(_refused(parser))
    assert "completed transactions" in refused
    assert not any(c.status == "honored" and c.params.get("labels") == ("completed",)
                   for c in parser.interpretation().claims)


@pytest.mark.slow
def test_negated_list_keeps_the_ledgers_posting():
    tables = misata.generate("A fintech with 1000 customers and no failed or reversed transactions.", seed=1)
    assert set(tables["transactions"]["status"]) == {"completed", "pending"}
    assert all(len(tables[name]) > 0 for name in ("daily_balances", "statements", "fees"))


@pytest.mark.parametrize("sentence, phrase", [
    ("A fintech with 1000 customers and reversed transactions", "reversed"),
    ("A fintech with 1000 customers and no completed transactions", "no completed transactions"),
])
def test_label_that_stops_every_posting_is_refused(sentence, phrase):
    parser, schema = _parse(sentence)
    assert "completed" in _choices(schema, "transactions", "status")
    reasons = dict(_refused(parser))
    assert "daily_balances" in reasons[phrase]


def test_exclusion_renormalises_the_remaining_weights():
    _, schema = _parse("A marketplace with 4000 orders and no refunds")
    weights = _col(schema, "orders", "status").distribution_params["probabilities"]
    assert len(weights) == 4 and abs(sum(weights) - 1.0) < 1e-9


def test_exclude_label_keeps_template_order():
    _, schema = _parse("A marketplace with 4000 orders")
    before = _choices(schema, "orders", "status")
    remaining = exclude_label(schema, ("orders", "status"), "refunded")
    assert remaining == [c for c in before if c != "refunded"] == _choices(schema, "orders", "status")


@pytest.mark.parametrize("sentence, phrase", [
    ("An ecommerce store with 1000 orders and no refunds", "no refunds"),
    ("A logistics company with 2000 shipments and no delays", "no delays"),
])
def test_negation_nothing_can_carry_is_refused(sentence, phrase):
    parser, _ = _parse(sentence)
    assert _refused(parser) == [(phrase, NEGATION_REASON.format(target=phrase.split(" ", 1)[1]))]


@pytest.mark.parametrize("sentence, phrase, source", [
    ("A SaaS company with 800 users and no cancelled subscriptions", "no cancelled subscriptions",
     "users.churned"),
    ("A fintech with 400 customers and no closed accounts", "no closed accounts", "lifecycle"),
])
def test_negation_of_a_derived_label_is_refused(sentence, phrase, source):
    parser, _ = _parse(sentence)
    [(text, reason)] = _refused(parser)
    assert text == phrase and source in reason


@pytest.mark.parametrize("sentence, phrase", [
    ("A marketplace with no sellers from outside the US", "no sellers from outside the US"),
    ("A SaaS company with 1000 users and no subscriptions", "no subscriptions"),
    ("A hospital with 200 patients and no doctors", "no doctors"),
])
def test_negated_table_is_refused(sentence, phrase):
    parser, _ = _parse(sentence)
    assert _refused(parser) == [(phrase, NEGATED_TABLE_REASON)]


def test_failed_label_is_not_restricted_to_itself():
    _, schema = _parse("A fintech with 3000 transactions and no failed transactions")
    assert "failed" not in _choices(schema, "transactions", "status")
    assert len(_choices(schema, "transactions", "status")) == 3


@pytest.mark.parametrize("sentence", [
    "A SaaS company with no more than 5% churn", "A no-code platform with 300 users",
    "Not only orders but returns", "A SaaS company with 500 users that no longer churn",
])
def test_cues_that_do_not_negate(sentence):
    parser, schema = _parse(sentence)
    assert all((c.distribution_params or {}).get("exact_incidence", {}).get("rate") != 0.0
               for cols in schema.columns.values() for c in cols)
    assert not any(c.params.get("exact_rate") == 0.0 for c in parser.interpretation().claims)


def test_negation_and_rate_on_one_column_are_both_refused():
    parser, schema = _parse("A SaaS company with 1000 users, 5% churn and no churn")
    assert [text for text, _ in _refused(parser)] == ["5% churn", "no churn"]
    assert "exact_incidence" not in _col(schema, "users", "churned").distribution_params


def test_negation_and_share_of_one_label_are_both_refused():
    parser, schema = _parse("A marketplace with 4000 orders, 8% refunded orders and no refunds")
    assert [text for text, _ in _refused(parser)] == ["8% refunded", "no refunds"]
    assert "refunded" in _choices(schema, "orders", "status")
    assert _flat_rate(schema, "orders", "status", "refunded") is None


# --- rates and shares --------------------------------------------------------

@pytest.mark.parametrize("sentence, table, value, rate", [
    ("A marketplace with 5000 orders and a 4% refund rate", "orders", "refunded", 0.04),
    ("A food delivery app with 7000 orders where 3% of orders are refunded", "orders", "refunded", 0.03),
    ("An insurance company with 9000 payments and 2% refunds", "payments", "refunded", 0.02),
    ("A travel site with 3000 bookings and 11% cancellations", "bookings", "cancelled", 0.11),
])
def test_refund_and_cancellation_rates(sentence, table, value, rate):
    parser, schema = _parse(sentence)
    assert _flat_rate(schema, table, "status", value) == rate
    assert not parser.interpretation().not_honored


def test_refund_rate_without_a_carrier_stays_refused():
    parser, _ = _parse("SaaS startup with 500 users and 7% refund rate")
    assert [text for text, _ in _refused(parser)] == ["7% refund rate"]


@pytest.mark.parametrize("sentence, table, column, value, rate", [
    ("A SaaS company with 1000 users, 40% on the pro plan", "subscriptions", "plan", "pro", 0.4),
    ("A streaming service with 5000 subscribers, 30% on the family plan", "subscribers", "plan", "family", 0.3),
    ("An ecommerce store with 5000 orders, 35% paid with PayPal", "orders", "payment_method", "paypal", 0.35),
    ("An ecommerce store with 2000 orders where 20% pay via bank transfer", "orders", "payment_method",
     "bank_transfer", 0.2),
    ("An insurance company with 4000 payments, 12% paid by check", "payments", "method", "check", 0.12),
    ("A gaming platform with 3000 players where 40% of matches are ranked", "matches", "game_mode", "ranked", 0.4),
    ("A CRM with 2000 deals where 22% of deals are closed won", "deals", "stage", "closed_won", 0.22),
    ("A SaaS company with 4000 users where two thirds of subscriptions are monthly", "subscriptions",
     "billing_cycle", "monthly", 0.666667),
])
def test_single_label_share_phrasings(sentence, table, column, value, rate):
    parser, schema = _parse(sentence)
    assert _flat_rate(schema, table, column, value) == rate
    assert not parser.interpretation().not_honored


@pytest.mark.parametrize("sentence, refused", [
    ("A SaaS company with 1000 users, 60% monthly and 40% annual subscriptions", ["60% monthly", "40% annual"]),
    ("A streaming service with 3000 subscribers, 50% basic and 20% premium subscribers",
     ["50% basic", "20% premium"]),
    ("A marketplace with 2000 orders, 70% shipped and 30% pending orders", ["70% shipped", "30% pending"]),
    ("An ecommerce store with 1000 orders, 50% paid with PayPal and 30% with Apple Pay",
     ["50% paid with PayPal", "30% with Apple Pay"]),
    ("An ecommerce store with 1000 orders, 60% paid by card and 40% by PayPal",
     ["60% paid by card", "40% by PayPal"]),
])
def test_multi_label_split_is_refused_whole(sentence, refused):
    parser, schema = _parse(sentence)
    assert _refused(parser) == [(text, SHARE_REASON) for text in refused]
    assert not schema.rate_curves


@pytest.mark.parametrize("sentence, phrase", [
    ("A SaaS company with 2000 users where three quarters of subscriptions are active",
     "three quarters of subscriptions are active"),
    ("A SaaS company with 2000 users and 10% paused subscriptions", "10% paused"),
])
def test_share_of_a_column_a_cascade_rewrites_is_refused(sentence, phrase):
    parser, schema = _parse(sentence)
    assert not [rc for rc in schema.rate_curves or [] if (rc.table, rc.column) == ("subscriptions", "status")]
    [claim] = [c for c in parser.interpretation().not_honored if c.text == phrase]
    assert "users.churned" in claim.reason and "cancelled" in claim.reason


# --- generated rows ------------------------------------------------------------

@pytest.mark.slow
def test_rows_hold_negation():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate("A marketplace with 1000 orders and no refunds", seed=42)
    assert "refunded" not in set(tables["orders"].status)
    assert not tables.report.not_honored


@pytest.mark.slow
def test_rows_hold_zero_churn():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate("A SaaS company with 500 users without churn", seed=42)
    assert int(tables["users"].churned.sum()) == 0
    assert not tables.report.not_honored
