"""The story parser accounts for every claim it reads, with its position.

Each phrase the parser consumes becomes a ``Claim`` carrying its character
span. Any number the parser did not consume becomes an ``unrecognized`` claim,
so a sentence never loses a figure without the report saying so.
"""

import warnings

import pytest

from misata.exceptions import ConformanceWarning, MisataInterpretationWarning
from misata.interpretation import Interpretation
from misata.story_claims import NUMBER_TOKEN, ClaimLedger
from misata.story_lexicon import NOT_UNDERSTOOD_REASON
from misata.interpretation import Claim
from misata.story_parser import StoryParser


def _parse(sentence: str, **kwargs):
    parser = StoryParser()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        schema = parser.parse(sentence, **kwargs)
    return parser, schema, caught


# ── counts, rates, coverage and years ─────────────────────────────────────

def test_counts_are_honoured_claims_with_spans():
    p = StoryParser()
    s = "A hospital with 500 patients and 50 doctors"
    p.parse(s)
    counts = [c for c in p.interpretation().claims if c.kind == "count"]
    assert {(c.text, c.table, c.stated) for c in counts} == {("500 patients", "patients", 500), ("50 doctors", "doctors", 50)}
    assert all(s[c.span[0]:c.span[1]] == c.text for c in counts)
    assert all(c.status == "honored" for c in counts)


def test_unrecognised_rate_is_reported_with_its_span():
    p = StoryParser()
    s = "SaaS startup with 500 users and 7% refund rate"
    with pytest.warns(MisataInterpretationWarning):
        p.parse(s)
    [c] = p.interpretation().not_honored
    assert c.kind == "unrecognized" and s[c.span[0]:c.span[1]].startswith("7%")
    assert c.text == "7% refund rate"
    assert c.reason


@pytest.mark.parametrize("sentence", ["A SaaS company with 5k users", "A SaaS company with 1,000 customers",
                                      "A fintech with 2.5% fraud", "A SaaS company with 12 % churn"])
def test_every_number_is_covered(sentence):
    p = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        p.parse(sentence)
    assert p._ledger.uncovered_numbers(sentence) == []


@pytest.mark.parametrize("sentence, table", [
    ("A freelance marketplace with 500 sellers and 2000 buyers", "buyers"),
    ("A logistics company with 2024 drivers", "drivers"),
    ("An edtech platform with 2000 students", "students"),
    ("A CRM with 2000 companies", "companies"),
    ("A food delivery app with 2000 restaurants", "restaurants"),
    ("A crypto platform with 2000 wallets", "wallets"),
])
def test_a_count_in_the_year_range_still_sizes_its_table(sentence, table):
    p, schema, _ = _parse(sentence)
    claims = p.interpretation().claims
    [claim] = [c for c in claims if c.table == table]
    assert claim.kind == "count" and claim.status == "honored"
    assert next(t for t in schema.tables if t.name == table).row_count == claim.stated
    assert not any(c.kind == "period" for c in claims)
    assert p.interpretation().not_honored == ()


def test_a_year_is_a_period_claim():
    p = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        p.parse("A SaaS company with 500 users, founded 2024")
    assert any(c.kind == "period" and c.text == "2024" for c in p.interpretation().claims)


def test_a_year_after_in_is_a_window():
    p = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        p.parse("A SaaS company with 500 users in 2024")
    [window] = [c for c in p.interpretation().claims if c.kind == "window"]
    assert (window.text, window.status) == ("in 2024", "honored")


# ── number tokens and the ledger ──────────────────────────────────────────

@pytest.mark.parametrize("token", ["5k", "1,000", "2.5%", "12 %", "$50k", "10x", "1.5M", "500"])
def test_number_token_matches_whole_figures(token):
    match = NUMBER_TOKEN.search(f"with {token} of them")
    assert match is not None and match.group(0) == token


@pytest.mark.parametrize("text", ["Q3", "B2B", "H1", "covid19", "3rd"])
def test_number_token_ignores_digits_inside_words(text):
    assert NUMBER_TOKEN.search(text) is None


def test_ledger_reports_numbers_outside_recorded_spans():
    sentence = "500 users and 7% churn"
    ledger = ClaimLedger()
    ledger.record(Claim(text="500 users", span=(0, 9), kind="count", status="honored"))
    assert ledger.uncovered_numbers(sentence) == [("7%", (14, 16))]
    assert [c.text for c in ledger.claims()] == ["500 users"]


def test_ledger_keeps_the_first_claim_for_a_span():
    ledger = ClaimLedger()
    ledger.record(Claim(text="500 users", span=(0, 9), kind="count", status="honored"))
    ledger.record(Claim(text="500 users", span=(0, 9), kind="count", status="not_honored"))
    assert [c.status for c in ledger.claims()] == ["honored"]


def test_an_unrecognised_clause_stops_before_the_next_claim():
    sentence = "SaaS startup with 7% refund rate on 500 users"
    p, _, _ = _parse(sentence)
    [c] = p.interpretation().not_honored
    assert c.text == "7% refund rate on"
    assert any(x.kind == "count" and x.text == "500 users" for x in p.interpretation().claims)


def test_a_thousands_separator_does_not_end_the_clause():
    sentence = "SaaS startup with 500 users and 7% discounts of 1,250 dollars, mostly in winter"
    p, _, _ = _parse(sentence)
    assert [c.text for c in p.interpretation().not_honored] == ["7% discounts of 1,250 dollars", "mostly", "winter"]


# ── extractors record what they consumed ──────────────────────────────────

def test_a_flat_rate_is_an_honoured_rate_claim():
    sentence = "A fintech company with 5000 transactions and a 2% fraud rate"
    p, schema, _ = _parse(sentence)
    [rate] = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert rate.status == "honored"
    assert (rate.table, rate.column, rate.stated) == ("transactions", "is_fraud", 0.02)
    assert sentence[rate.span[0]:rate.span[1]] == rate.text and "2%" in rate.text
    assert p.interpretation().not_honored == ()


def test_a_rate_range_is_one_claim_over_both_anchors():
    sentence = "A fintech company with 5000 transactions where fraud rises from 3% in Q1 to 8% by Q4"
    p, _, _ = _parse(sentence)
    [rate] = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert rate.status == "honored" and "3%" in rate.text and "8%" in rate.text
    assert p._ledger.uncovered_numbers(sentence) == []


def test_saas_growth_is_an_honoured_rate_claim():
    sentence = "A SaaS company with 500 users and 15% growth"
    p, _, caught = _parse(sentence)
    growth = [c for c in p.interpretation().claims if c.text == "15% growth"]
    assert [c.status for c in growth] == ["honored"]
    assert not [w for w in caught if issubclass(w.category, MisataInterpretationWarning)]


def test_curve_targets_are_honoured_target_claims():
    sentence = "An ecommerce store with revenue from $50k in Jan to $200k in Dec"
    p, schema, _ = _parse(sentence)
    targets = [c for c in p.interpretation().claims if c.kind == "target"]
    assert {c.text for c in targets} == {"revenue from $50k in Jan", "$200k in Dec"}
    curve = schema.outcome_curves[0]
    assert all((c.table, c.column, c.status) == (curve.table, curve.column, "honored") for c in targets)
    assert p._ledger.uncovered_numbers(sentence) == []


def test_a_multiplier_on_a_built_curve_is_honoured():
    sentence = "An ecommerce store with 4000 orders where revenue saw 10x growth"
    p, schema, _ = _parse(sentence)
    assert schema.outcome_curves
    [mult] = [c for c in p.interpretation().claims if "10x" in c.text]
    assert mult.status == "honored" and mult.kind == "target"


def test_a_year_used_by_a_curve_is_honoured():
    sentence = "An ecommerce store with revenue from $50k in Jan to $200k in Dec 2025"
    p, _, _ = _parse(sentence)
    [year] = [c for c in p.interpretation().claims if c.kind == "period" and c.text == "2025"]
    assert year.status == "honored"


def test_a_year_nothing_uses_is_not_honoured():
    p, _, _ = _parse("A SaaS company with 500 users, founded 2024")
    [year] = [c for c in p.interpretation().claims if c.text == "2024"]
    assert year.status == "not_honored" and year.reason


def test_a_count_with_no_table_is_not_honoured():
    sentence = "A B2B SaaS company with 1,500 customers and 6,000 invoices."
    p, _, caught = _parse(sentence, default_rows=1500)
    [c] = p.interpretation().not_honored
    assert c.text == "6,000 invoices"
    messages = [str(w.message) for w in caught if issubclass(w.category, MisataInterpretationWarning)]
    assert len(messages) == 1 and "6,000 invoices" in messages[0]


def test_a_missing_entity_is_an_unrecognised_claim_naming_the_built_tables():
    sentence = "A SaaS company with 500 users and their payments"
    p, schema, _ = _parse(sentence)
    [c] = p.interpretation().not_honored
    assert (c.kind, c.text) == ("unrecognized", "payments")
    assert sentence[c.span[0]:c.span[1]] == "payments"
    assert all(t.name in c.reason for t in schema.tables)


def test_unsupported_jargon_is_a_not_honoured_claim():
    sentence = "An HR dataset with 5000 employees where age correlates with salary"
    p, _, _ = _parse(sentence)
    [c] = [c for c in p.interpretation().not_honored if c.reason != NOT_UNDERSTOOD_REASON]
    assert "correlat" in c.text and sentence[c.span[0]:c.span[1]] == c.text


# ── warnings, reports and other surfaces ──────────────────────────────────

def test_one_interpretation_warning_per_not_honoured_claim():
    sentence = "SaaS startup with 500 users, 7% refund rate and 3% chargebacks"
    p, _, caught = _parse(sentence)
    interp = [w for w in caught if issubclass(w.category, MisataInterpretationWarning)]
    not_honored = p.interpretation().not_honored
    assert len(not_honored) == 2 and len(interp) == 2
    for claim, w in zip(not_honored, interp, strict=True):
        assert claim.text in str(w.message) and claim.reason in str(w.message)
    assert not [w for w in caught if issubclass(w.category, ConformanceWarning)]


def test_a_fully_honoured_sentence_is_quiet():
    sentence = "A hospital with 500 patients and 50 doctors"
    p, _, caught = _parse(sentence)
    assert not [w for w in caught if issubclass(w.category, MisataInterpretationWarning)]
    assert p.interpretation().not_honored == ()


def test_detection_report_lists_not_honoured_claims():
    p, _, _ = _parse("SaaS startup with 500 users and 7% refund rate")
    assert "not understood: 7% refund rate" in p.detection_report().warnings


def test_interpretation_is_reset_by_each_parse():
    p = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        p.parse("SaaS startup with 500 users and 7% refund rate")
        p.parse("A hospital with 500 patients and 50 doctors")
    interp = p.interpretation()
    assert isinstance(interp, Interpretation)
    assert interp.sentence == "A hospital with 500 patients and 50 doctors"
    assert interp.not_honored == ()
    assert all(c.actual is None for c in interp.claims)


def test_a_structured_spec_leaves_its_table_counts_as_claims():
    spec = (
        "Table 1: customers\n"
        "Rows: exactly 500\n"
        "Columns:\n  customer_id\n  name\n  email\n  signup_date\n\n"
        "Table 2: orders\n"
        "Rows: exactly 2,000\n"
        "Columns:\n  order_id\n  customer_id\n  amount\n  order_date\n\n"
        "Rules:\ncustomer_id must match values from customers table\n"
    )
    from misata.spec_prompt import looks_like_spec
    assert looks_like_spec(spec)
    p, schema, _ = _parse(spec)
    counts = {(c.table, c.stated, c.status) for c in p.interpretation().claims if c.kind == "count"}
    assert counts == {("customers", 500, "honored"), ("orders", 2000, "honored")}
    assert all(spec[c.span[0]:c.span[1]] == c.text for c in p.interpretation().claims if c.kind == "count")


def _interpretation_warnings(caught):
    return [str(w.message) for w in caught if issubclass(w.category, MisataInterpretationWarning)]


def test_an_untranslated_spec_rule_warns_once_as_an_interpretation_warning():
    spec = (
        "Table 1: products\n"
        "Rows: exactly 50\n"
        "Columns:\n  product_id\n  name\n  price\n\n"
        "Table 2: product_reviews\n"
        "Rows: exactly 300\n"
        "Columns:\n  review_id\n  product_id\n  rating\n  sentiment\n\n"
        "Rules:\nproduct_id must match values from products table\n"
        "sentiment must match rating\n"
    )
    p, _, caught = _parse(spec)
    [rule] = p.interpretation().not_honored
    assert "sentiment must match rating" in rule.text
    assert _interpretation_warnings(caught) == [m for m in _interpretation_warnings(caught) if rule.text in m]
    assert len(_interpretation_warnings(caught)) == 1
    assert not [w for w in caught if issubclass(w.category, ConformanceWarning)]


def test_a_spec_count_that_is_not_met_warns():
    spec = (
        "Table 1: customers\n"
        "Rows: exactly 500\n"
        "Columns:\n  customer_id\n  name\n  email\n\n"
        "Table 2: audit_log\n"
        "Rows: exactly 70\n\n"
        "Table 3: orders\n"
        "Rows: exactly 900\n"
        "Columns:\n  order_id\n  customer_id\n  amount\n\n"
        "Rules:\ncustomer_id must match values from customers table\n"
    )
    p, schema, caught = _parse(spec)
    assert "audit_log" not in {t.name for t in schema.tables}
    not_honored = p.interpretation().not_honored
    [count] = [c for c in not_honored if c.kind == "count"]
    assert (count.table, count.stated) == ("audit_log", 70)
    messages = _interpretation_warnings(caught)
    assert len(messages) == len(not_honored) == len(set(messages))
    assert any(count.text in m for m in messages)


def test_a_decimal_growth_rate_is_read_whole():
    sentence = "A SaaS company with 500 users and 2.5% growth"
    p, schema, caught = _parse(sentence)
    [growth] = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert (growth.text, growth.status, growth.stated) == ("2.5% growth", "honored", 0.025)
    [event] = [e for e in schema.events if e.name == "MRR_Growth"]
    assert event.modifier_value == 1.025
    assert not _interpretation_warnings(caught)


def test_a_rate_read_from_part_of_a_figure_is_not_honoured():
    sentence = "A SaaS company with 500 users and 1,500% growth"
    p, _, _ = _parse(sentence)
    [growth] = p.interpretation().not_honored
    assert (growth.kind, growth.text) == ("rate", "1,500% growth")
    assert "500%" in growth.reason and "1,500%" in growth.reason


@pytest.mark.parametrize("period", ["2024-01", "2024-01-15", "2024/01/15"])
def test_a_written_date_is_one_period_claim(period):
    sentence = f"A SaaS company with 500 users since {period}"
    p, _, _ = _parse(sentence)
    [claim] = [c for c in p.interpretation().claims if c.kind == "period"]
    assert claim.text == period
    assert [c.text for c in p.interpretation().not_honored] == ["since", period]
    assert p._ledger.uncovered_numbers(sentence) == []


@pytest.mark.parametrize("text,tokens", [
    ("since 2024-01", ["2024-01"]), ("on 2024/01/15", ["2024/01/15"]),
    ("from 2024-2025", ["2024", "2025"]), ("2024-13", ["2024", "13"]),
])
def test_number_token_reads_calendar_dates_whole(text, tokens):
    assert [m.group(0) for m in NUMBER_TOKEN.finditer(text)] == tokens


# ── flat rates are exact; per-period and conflicting rates are refused ────

README_CHURN = "SaaS startup with 500 users, monthly subscriptions, and 12% churn"


def test_twelve_percent_churn_is_exactly_sixty_of_five_hundred():
    import misata
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        t = misata.generate(README_CHURN, seed=42)
    assert int(t["users"]["churned"].sum()) == 60


def test_the_readme_churn_sentence_is_honoured():
    p, _, _ = _parse(README_CHURN)
    [rate] = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert (rate.status, rate.text, rate.stated) == ("honored", "12% churn", 0.12)
    assert rate.declaration == "users.churned exact_incidence rate=0.12"


def test_flat_churn_uses_exact_incidence_not_a_rate_curve():
    schema = StoryParser().parse("A SaaS company with 500 users and 12% churn")
    col = next(c for c in schema.get_columns("users") if c.name == "churned")
    assert col.distribution_params["exact_incidence"] == {"mode": "exact", "rate": 0.12}
    assert "probability" not in col.distribution_params
    assert not [rc for rc in schema.rate_curves if rc.column == "churned"]


def test_a_flat_rate_on_any_boolean_column_is_exact_incidence():
    p, schema, _ = _parse("A fintech company with 5000 transactions and a 2% fraud rate")
    col = next(c for c in schema.get_columns("transactions") if c.name == "is_fraud")
    assert col.distribution_params["exact_incidence"] == {"mode": "exact", "rate": 0.02}
    assert not [rc for rc in schema.rate_curves if rc.column == "is_fraud"]
    [rate] = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert rate.declaration == "transactions.is_fraud exact_incidence rate=0.02"


def test_a_flat_cancellation_rate_is_exact_churn():
    p, schema, _ = _parse("A SaaS company with 500 users and a 10% cancellation rate")
    churned = next(c for c in schema.get_columns("users") if c.name == "churned")
    assert churned.distribution_params["exact_incidence"] == {"mode": "exact", "rate": 0.1}
    assert not [rc for rc in schema.rate_curves if rc.column == "status"]
    [rate] = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert rate.status == "honored"
    assert rate.declaration == "users.churned exact_incidence rate=0.1; subscriptions cancelled when the user churned"


@pytest.mark.parametrize("phrase", ["20% monthly churn", "20% churn per month", "churn of 5% a week",
                                    "20% churn rate per month", "12% churn a year"])
def test_per_period_rate_is_refused_not_misread(phrase):
    p, schema, caught = _parse(f"A SaaS company with 5k users and {phrase}")
    [c] = p.interpretation().not_honored
    assert c.kind == "rate" and "per-period" in c.reason
    assert c.text == phrase
    col = next(c for c in schema.get_columns("users") if c.name == "churned")
    assert "exact_incidence" not in col.distribution_params
    assert col.distribution_params["probability"] == 0.15
    assert not [rc for rc in schema.rate_curves if rc.column == "churned"]
    assert len(_interpretation_warnings(caught)) == 1


def test_conflicting_rates_are_refused():
    p, schema, _ = _parse("A SaaS company with 500 users, 12% churn, and churn of 15%")
    refused = p.interpretation().not_honored
    assert {c.stated for c in refused} == {0.12, 0.15}
    assert all(c.kind == "rate" for c in refused)
    by_value = {c.stated: c.reason for c in refused}
    assert "15%" in by_value[0.12] and "12%" in by_value[0.15]
    col = next(c for c in schema.get_columns("users") if c.name == "churned")
    assert "exact_incidence" not in col.distribution_params
    assert not [rc for rc in schema.rate_curves if rc.column == "churned"]


def test_a_repeated_rate_is_one_declaration():
    p, schema, _ = _parse("A SaaS company with 500 users, 12% churn, and churn of 12%")
    rates = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert [c.status for c in rates] == ["honored", "honored"]
    col = next(c for c in schema.get_columns("users") if c.name == "churned")
    assert col.distribution_params["exact_incidence"] == {"mode": "exact", "rate": 0.12}


@pytest.mark.parametrize("sentence, phrase, column, rate", [
    ("A SaaS company with 1000 users. Churn is 8%.", "Churn is 8%", "users.churned", 0.08),
    ("A SaaS company with 1000 users. The churn rate is 4%.", "churn rate is 4%", "users.churned", 0.04),
    ("A SaaS company with 1000 users. Our churn rate was 6%.", "churn rate was 6%", "users.churned", 0.06),
    ("A SaaS company with 1000 users. Churn stands at 5%.", "Churn stands at 5%", "users.churned", 0.05),
    ("A fintech company with 4000 customers. Fraud is 1.5%.", "Fraud is 1.5%", "transactions.is_fraud", 0.015),
])
def test_a_rate_stated_as_its_own_clause_is_exact(sentence, phrase, column, rate):
    p, _, _ = _parse(sentence)
    [claim] = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert (claim.status, claim.text, claim.stated) == ("honored", phrase, rate)
    assert claim.declaration == f"{column} exact_incidence rate={rate:g}"
    assert p.interpretation().not_honored == ()


@pytest.mark.parametrize("sentence", ["A SaaS company with 1000 users. Growth is 20%.",
                                      "An ecommerce store with 1000 orders. The return is 20% of revenue."])
def test_a_linked_figure_that_is_not_a_rate_is_reported(sentence):
    p, schema, _ = _parse(sentence)
    assert not [c for c in p.interpretation().claims if c.kind == "rate"]
    assert any(c.text.startswith("20%") for c in p.interpretation().not_honored)
    assert not schema.rate_curves


def test_period_anchored_rate_stays_a_rate_curve():
    schema = StoryParser().parse("A fintech with 2000 customers and 3% fraud in Q1 rising to 8% by Q4")
    assert any(rc.column == "is_fraud" and rc.interpolate for rc in schema.rate_curves)


def test_a_sentence_with_a_rate_is_deterministic():
    import misata
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        first = misata.fingerprint(misata.generate(README_CHURN, seed=42))["__all__"]
        second = misata.fingerprint(misata.generate(README_CHURN, seed=42))["__all__"]
    assert first == second


@pytest.mark.parametrize("sentence", [README_CHURN, "A SaaS company with 500 users, 12% churn on annual plans"])
def test_a_period_word_outside_the_rate_leaves_it_overall(sentence):
    p, schema, _ = _parse(sentence)
    [rate] = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert (rate.status, rate.text) == ("honored", "12% churn")
    col = next(c for c in schema.get_columns("users") if c.name == "churned")
    assert col.distribution_params["exact_incidence"] == {"mode": "exact", "rate": 0.12}


def test_a_negated_form_is_not_read_as_its_root():
    sentence = "A social network with 1000 users, 80% active users and 20% inactive users"
    p, schema, caught = _parse(sentence)
    rates = [(c.status, c.text, c.declaration) for c in p.interpretation().claims if c.kind == "rate"]
    assert rates == [("honored", "80% active", "users.is_active exact_incidence rate=0.8"),
                     ("honored", "20% inactive", "users.is_active exact_incidence rate=0.8")]
    col = next(c for c in schema.get_columns("users") if c.name == "is_active")
    assert col.distribution_params["exact_incidence"] == {"mode": "exact", "rate": 0.8}
    assert not _interpretation_warnings(caught)


def test_a_period_unit_on_another_figure_does_not_qualify_the_rate():
    sentence = "A fintech company with 5000 transactions and a 2% fraud rate on 100K payments per month"
    p, schema, _ = _parse(sentence)
    [rate] = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert (rate.status, rate.text, rate.stated) == ("honored", "2% fraud rate", 0.02)
    [other] = p.interpretation().not_honored
    assert other.kind == "unrecognized" and other.text.startswith("100K")
    col = next(c for c in schema.get_columns("transactions") if c.name == "is_fraud")
    assert col.distribution_params["exact_incidence"] == {"mode": "exact", "rate": 0.02}


@pytest.mark.parametrize("window", ["in a year", "over a year", "within a month"])
def test_a_rate_over_a_window_is_overall(window):
    p, schema, _ = _parse(f"A SaaS company with 500 users and 12% churn {window}")
    [rate] = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert (rate.status, rate.text) == ("honored", "12% churn")
    col = next(c for c in schema.get_columns("users") if c.name == "churned")
    assert col.distribution_params["exact_incidence"] == {"mode": "exact", "rate": 0.12}


@pytest.mark.parametrize("figure,read", [("1,500%", "500%"), ("1,050%", "050%")])
def test_a_rate_read_from_part_of_a_larger_figure_is_not_honoured(figure, read):
    sentence = f"A SaaS company with 500 users and {figure} churn"
    p, schema, _ = _parse(sentence)
    [churn] = p.interpretation().not_honored
    assert (churn.kind, churn.text) == ("rate", f"{figure} churn")
    assert churn.reason == f"the figure was read as {read} rather than {figure}"
    col = next(c for c in schema.get_columns("users") if c.name == "churned")
    assert "exact_incidence" not in col.distribution_params


@pytest.mark.parametrize("sentence", [
    "A fintech with 2000 customers and 3% fraud in Q1 rising to 8% by Q4",
    "A fintech company with 5000 transactions and a 2% fraud rate on 100K payments per month",
    "A SaaS startup with 10K subscribers. Monthly churn rate of 3%.",
])
def test_every_claim_span_slices_to_its_text(sentence):
    p, _, _ = _parse(sentence)
    claims = p.interpretation().claims
    assert all(c.span[1] > c.span[0] and sentence[c.span[0]:c.span[1]] == c.text for c in claims)


@pytest.mark.parametrize("sentence,column,rate", [
    ("A fintech company with 5000 transactions and 3% fraud in markets", "is_fraud", 0.03),
    ("A SaaS company with 500 users and 4% churn in decline", "churned", 0.04),
    ("A fintech company with 5000 transactions and 3% fraud by the mayor", "is_fraud", 0.03),
    ("A fintech company with 5000 transactions and 3% fraud on junior accounts", "is_fraud", 0.03),
    ("A fintech company with 5000 transactions and 3% fraud to augment risk", "is_fraud", 0.03),
    ("A SaaS company with 500 users and 4% churn and mar growth", "churned", 0.04),
    ("A SaaS company with 500 users and 4% churn in marketing", "churned", 0.04),
])
def test_a_month_inside_a_word_does_not_anchor_a_rate(sentence, column, rate):
    _, schema, _ = _parse(sentence)
    table = "users" if column == "churned" else "transactions"
    col = next(c for c in schema.get_columns(table) if c.name == column)
    assert col.distribution_params["exact_incidence"] == {"mode": "exact", "rate": rate}
    assert not [rc for rc in schema.rate_curves if rc.column == column]


# ── stated attributes and the defaults behind them ────────────────────────

MONTHLY = "SaaS startup with 500 users, monthly subscriptions, and 12% churn"


def _column(schema, table, name):
    return next(c for c in schema.get_columns(table) if c.name == name)


def _attribute_claims(parser):
    return [c for c in parser.interpretation().claims if c.kind == "attribute"]


def test_monthly_subscriptions_are_all_monthly():
    import misata
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        t = misata.generate(MONTHLY, seed=42)
    assert set(t["subscriptions"]["billing_cycle"]) == {"monthly"}


def test_a_bound_label_is_an_honoured_attribute_claim():
    p, schema, caught = _parse(MONTHLY)
    [claim] = _attribute_claims(p)
    assert (claim.text, claim.status, claim.table, claim.column, claim.stated) == (
        "monthly", "honored", "subscriptions", "billing_cycle", "monthly")
    assert claim.declaration == "subscriptions.billing_cycle = monthly"
    assert MONTHLY[claim.span[0]:claim.span[1]] == "monthly"
    params = _column(schema, "subscriptions", "billing_cycle").distribution_params
    assert params["choices"] == ["monthly"] and params["probabilities"] == [1.0]
    assert not _interpretation_warnings(caught)


def test_two_named_labels_keep_both():
    p, schema, _ = _parse("A SaaS company with 500 users and monthly and annual subscriptions")
    params = _column(schema, "subscriptions", "billing_cycle").distribution_params
    assert sorted(params["choices"]) == ["annual", "monthly"]
    assert dict(zip(params["choices"], params["probabilities"], strict=True)) == pytest.approx(
        {"monthly": 0.35, "annual": 0.65})
    assert [c.status for c in _attribute_claims(p)] == ["honored", "honored"]


def test_named_labels_keep_their_template_weights_renormalised():
    _, schema, _ = _parse("A SaaS company with 500 users and pro or enterprise subscriptions")
    params = _column(schema, "subscriptions", "plan").distribution_params
    assert params["choices"] == ["pro", "enterprise"]
    assert params["probabilities"] == pytest.approx([0.25 / 0.30, 0.05 / 0.30])


@pytest.mark.parametrize("sentence", [
    "A SaaS company with 500 users and subscriptions billed monthly",
    "A SaaS company with 500 users and subscriptions that renew monthly",
    "A SaaS company with 500 users and a monthly report",
])
def test_a_label_outside_the_window_is_reported_unbound(sentence):
    p, s, caught = _parse(sentence)
    col = _column(s, "subscriptions", "billing_cycle")
    assert len(col.distribution_params["choices"]) == 2
    [c] = [c for c in p.interpretation().not_honored if c.text == "monthly"]
    assert c.kind == "attribute" and c.reason.startswith("unbound")
    assert "subscriptions.billing_cycle" in c.reason
    assert sentence[c.span[0]:c.span[1]] == "monthly"
    assert any("'monthly'" in m for m in _interpretation_warnings(caught))


def test_a_label_matching_two_columns_is_reported_ambiguous():
    # "programming" is both an instructor's expertise and a course category.
    sentence = "An online learning platform with 500 students and 40 instructors teaching programming"
    p, schema, _ = _parse(sentence)
    [c] = [c for c in p.interpretation().not_honored if c.text == "programming"]
    assert c.kind == "attribute" and c.reason.startswith("ambiguous")
    assert "instructors.expertise" in c.reason and "courses.category" in c.reason
    assert len(_column(schema, "courses", "category").distribution_params["choices"]) > 1
    assert len(_column(schema, "instructors", "expertise").distribution_params["choices"]) > 1


def test_the_noun_a_label_modifies_settles_which_column_it_sets():
    p, schema, _ = _parse("An online learning platform with 500 students and programming courses")
    [c] = _attribute_claims(p)
    assert (c.status, c.declaration) == ("honored", "courses.category = programming")
    assert _column(schema, "courses", "category").distribution_params["choices"] == ["programming"]
    assert len(_column(schema, "instructors", "expertise").distribution_params["choices"]) > 1


def test_a_label_on_a_column_the_cancellation_rate_does_not_declare_is_bound():
    sentence = "A SaaS company with 500 users, active subscriptions and a 10% cancellation rate"
    p, schema, _ = _parse(sentence)
    [c] = _attribute_claims(p)
    assert (c.text, c.status) == ("active", "honored")
    assert _column(schema, "subscriptions", "status").distribution_params["choices"] == ["active"]


def test_a_label_inside_another_claim_is_not_recorded_again():
    p, _, _ = _parse("A SaaS startup with 10K subscribers. Monthly churn rate of 3%.")
    assert _attribute_claims(p) == []


def test_function_word_labels_are_not_read_as_choices():
    # "IN" is a state code in the insurance template and "US" a country code
    # in the travel one; as words they are almost never a choice.
    p, _, _ = _parse("An insurance company with 1000 customers in 5 states")
    assert _attribute_claims(p) == []
    p, _, _ = _parse("A travel site with 500 users and 50 hotels near us")
    assert _attribute_claims(p) == []


def test_a_bound_sentence_is_deterministic():
    import misata
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        first = misata.fingerprint(misata.generate(MONTHLY, seed=7))["__all__"]
        second = misata.fingerprint(misata.generate(MONTHLY, seed=7))["__all__"]
    assert first == second


def _defaults(sentence):
    p, _, _ = _parse(sentence)
    return {(d.table, d.column): d.value for d in p.interpretation().defaults}


def test_unmentioned_columns_are_listed_as_defaults():
    d = _defaults("A SaaS company with 500 users")
    assert ("subscriptions", "billing_cycle") in d and ("subscriptions", None) in d
    assert ("users", "email") not in d


def test_defaults_render_the_template_choice():
    d = _defaults("A SaaS company with 500 users")
    assert d[("subscriptions", None)] == "rows = 600"
    assert ("users", None) not in d
    assert d[("subscriptions", "billing_cycle")] == "monthly 35% / annual 65%"
    assert d[("users", "churned")] == "true 15%"
    assert d[("users", "signup_date")] == "2022-01-01 to 2024-12-30"
    assert d[("subscriptions", "mrr")].startswith("by plan:")
    for structural in [("users", "user_id"), ("users", "name"), ("subscriptions", "user_id"),
                       ("subscriptions", "subscription_id")]:
        assert structural not in d


def test_a_stated_column_is_not_a_default():
    d = _defaults(MONTHLY)
    assert ("subscriptions", "billing_cycle") not in d
    assert ("users", "churned") not in d
    assert ("subscriptions", "plan") in d


def test_unstated_dates_are_listed_as_defaults():
    p, _, _ = _parse("A SaaS company with 500 users")
    assert any(d.table == "users" and d.column == "signup_date" for d in p.interpretation().defaults)


def test_a_numeric_distribution_is_listed_with_its_parameters():
    d = _defaults("An online shop with 1000 customers and 5000 orders")
    assert [k for k in d if k[0] == "orders"] and all(isinstance(v, str) and v for v in d.values())
    shaped = [v for (t, _), v in d.items() if v.startswith(("lognormal", "normal", "uniform", "beta"))]
    assert shaped


def test_defaults_follow_table_then_column_order():
    p, schema, _ = _parse("A SaaS company with 500 users")
    order = {t.name: i for i, t in enumerate(schema.tables)}
    cols = {(t.name, c.name): j for t in schema.tables for j, c in enumerate(schema.get_columns(t.name))}
    keys = [(order[d.table], -1 if d.column is None else cols[(d.table, d.column)])
            for d in p.interpretation().defaults]
    assert keys == sorted(keys)


@pytest.mark.parametrize("sentence", [
    "A SaaS company with 500 users and monthly paid subscriptions",
    "A SaaS company with 500 users and Monthly-Subscriptions",
])
def test_a_label_binds_across_adjectives_and_hyphens(sentence):
    p, schema, _ = _parse(sentence)
    [c] = _attribute_claims(p)
    assert (c.text.lower(), c.status) == ("monthly", "honored")
    assert _column(schema, "subscriptions", "billing_cycle").distribution_params["choices"] == ["monthly"]


@pytest.mark.parametrize("sentence", [
    "A SaaS company with 500 users and monthly revenue from subscriptions",
    "A SaaS company with 500 users, a monthly report and subscriptions",
])
def test_a_label_separated_from_the_noun_stays_unbound(sentence):
    p, schema, _ = _parse(sentence)
    [c] = _attribute_claims(p)
    assert c.status == "not_honored" and c.reason.startswith("unbound")
    assert len(_column(schema, "subscriptions", "billing_cycle").distribution_params["choices"]) == 2


def test_a_count_per_label_is_refused_not_bound():
    sentence = "A SaaS company with 500 users and 300 monthly and 200 annual subscriptions"
    p, schema, _ = _parse(sentence)
    claims = _attribute_claims(p)
    assert [(c.text, c.status) for c in claims] == [("300 monthly", "not_honored"),
                                                    ("200 annual", "not_honored")]
    assert all(c.reason == ("a count per label needs an exact category split, which the sentence "
                            "path cannot express; declare the counts in a schema") for c in claims)
    assert len(_column(schema, "subscriptions", "billing_cycle").distribution_params["choices"]) == 2
    assert next(t for t in schema.tables if t.name == "subscriptions").row_count == 600
    assert not [c for c in p.interpretation().claims if c.kind == "unrecognized"]
    assert not [c for c in p.interpretation().claims if c.kind == "count" and c.table == "subscriptions"]


def test_a_default_distribution_is_described_by_the_prior_the_engine_uses():
    d = _defaults("A fintech company with 5000 transactions")
    assert d[("transactions", "amount")].endswith(
        "; otherwise domain prior for 'amount': lognormal mu=4 sigma=1.3, min 0.01, max 15000")
    assert "transaction_type == 'deposit': lognormal mu=6.9 sigma=0.8" in d[("transactions",
                                                                              "amount")]


def _defaults_and_data(sentence, rows=600):
    import misata
    p, schema, _ = _parse(sentence, default_rows=rows)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema, seed=42)
    return {(d.table, d.column): d.value for d in p.interpretation().defaults}, tables


def test_an_amount_derived_from_its_product_price_is_described_as_derived():
    d, t = _defaults_and_data("An online shop with 300 customers and 600 orders")
    assert d[("orders", "amount")] == "derived: quantity * products.price"
    orders = t["orders"].merge(t["products"][["product_id", "price"]], on="product_id")
    assert (orders["amount"] - orders["quantity"] * orders["price"]).abs().max() < 0.011


def test_a_count_rolled_up_from_child_rows_is_described_as_derived():
    d, t = _defaults_and_data("A social network with 300 users")
    assert d[("users", "post_count")] == "derived: count of posts per user_id"
    counts = t["users"]["user_id"].map(t["posts"]["user_id"].value_counts()).fillna(0)
    assert (t["users"]["post_count"] == counts).all()


def test_a_prior_default_matches_the_data():
    import numpy as np
    d, t = _defaults_and_data("A fintech company with 300 customers", rows=3000)
    assert "otherwise domain prior for 'amount': lognormal mu=4 sigma=1.3" in d[("transactions",
                                                                               "amount")]
    purchases = t["transactions"][t["transactions"]["transaction_type"] == "purchase"]
    logs = np.log(purchases["amount"])
    assert abs(logs.mean() - 4.0) < 0.1 and abs(logs.std() - 1.3) < 0.1


# ── subscription status follows churn ──────────────────────────────────────

@pytest.mark.parametrize("sentence", [
    "SaaS startup with 500 users and 12% churn",
    "A SaaS company with customers, subscriptions and invoices",
])
@pytest.mark.parametrize("seed", [1, 42, 7])
def test_cancelled_iff_user_churned(sentence, seed):
    import misata

    t = misata.generate(sentence, seed=seed)
    merged = t["subscriptions"].merge(t["users"][["user_id", "churned"]], on="user_id")
    assert len(merged) > 0
    assert ((merged["status"] == "cancelled") == merged["churned"].astype(bool)).all()


@pytest.mark.parametrize("sentence", ["SaaS startup with 500 users and 12% churn", "A SaaS company with 200 users"])
def test_churn_status_rule_is_listed_as_a_default(sentence):
    p = StoryParser()
    p.parse(sentence)
    [rule] = [d.value for d in p.interpretation().defaults if (d.table, d.column) == ("subscriptions", "status")]
    assert rule.startswith("cancelled exactly when the user churned; otherwise active 83%")


def test_churn_status_is_deterministic():
    import misata

    a = misata.generate("SaaS startup with 500 users and 12% churn", seed=3)
    b = misata.generate("SaaS startup with 500 users and 12% churn", seed=3)
    assert misata.fingerprint(a)["__all__"] == misata.fingerprint(b)["__all__"]


@pytest.mark.parametrize("seed", [42, 7])
@pytest.mark.parametrize("sentence,share", [
    ("A SaaS company with 500 users and 15% cancellation rate", 0.15),
    ("A SaaS company with 500 users, 12% churn and 12% cancellation rate", 0.12),
])
def test_a_cancellation_rate_is_the_churn_rate(sentence, share, seed):
    import misata

    t = misata.generate(sentence, seed=seed)
    merged = t["subscriptions"].merge(t["users"][["user_id", "churned"]], on="user_id")
    assert ((merged["status"] == "cancelled") == merged["churned"].astype(bool)).all()
    assert t["users"]["churned"].sum() == round(500 * share)


def test_a_cancellation_rate_equal_to_the_churn_rate_is_honoured():
    p = StoryParser()
    p.parse("A SaaS company with 500 users, 12% churn and 12% cancellation rate")
    rates = [c for c in p.interpretation().claims if c.kind == "rate"]
    assert [c.status for c in rates] == ["honored", "honored"]
    assert {c.declaration for c in rates} == {"users.churned exact_incidence rate=0.12"}


def test_a_cancellation_rate_that_disagrees_with_churn_is_refused():
    p = StoryParser()
    p.parse("A SaaS company with 500 users, 12% churn and 15% cancellation rate")
    by_text = {c.text: c for c in p.interpretation().claims if c.kind == "rate"}
    assert by_text["12% churn"].status == "honored"
    refused = by_text["15% cancellation rate"]
    assert refused.status == "not_honored" and "12% churn" in refused.reason


def test_the_churn_rule_is_listed_when_a_label_claims_the_status_column():
    p = StoryParser()
    p.parse("A SaaS company with 500 users, active subscriptions and a 10% cancellation rate")
    [rule] = [d.value for d in p.interpretation().defaults if (d.table, d.column) == ("subscriptions", "status")]
    assert rule.startswith("cancelled exactly when the user churned")


# ── curve targets and qualitative readings ────────────────────────────────

def _curve_frame(t, rep):
    """The rows of the curve the report's curve claims name, with their month."""
    import pandas as pd

    [curve] = StoryParser().parse(rep.sentence).outcome_curves
    claimed = {(c.table, c.column) for c in rep.claims if c.kind in ("target", "qualitative")}
    assert claimed == {(curve.table, curve.column)}
    df = t[curve.table]
    months = pd.to_datetime(df[curve.time_column]).dt.month
    return df[curve.column], months


def _monthly_totals(t, rep):
    values, months = _curve_frame(t, rep)
    return values.groupby(months).sum().round(2).to_dict()


def _quarter_totals(t, rep):
    values, months = _curve_frame(t, rep)
    return values.groupby((months - 1) // 3 + 1).sum().to_dict()


def _generate(sentence, seed=42):
    import misata

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        t = misata.generate(sentence, seed=seed)
    return t, _interpretation_warnings(caught)


def _by_text(rep):
    return {c.text: c for c in rep.claims}


def test_strong_q4_flat_q2_is_reported_and_holds():
    t, warned = _generate("SaaS revenue: strong Q4, flat Q2")
    rep = t.report
    assert {c.text for c in rep.interpreted} >= {"strong Q4", "flat Q2"}
    q = _quarter_totals(t, rep)
    assert q[4] > q[3]
    claims = _by_text(rep)
    assert claims["strong Q4"].declaration == "subscriptions.mrr Q4 × 1.15 of baseline (curve months 10-12)"
    assert claims["flat Q2"].declaration == "subscriptions.mrr Q2 × 1 of trend (curve months 4-6)"
    assert claims["flat Q2"].reason == "read as following the curve's trend; not held level"
    assert (claims["strong Q4"].stated, claims["flat Q2"].stated) == (1.15, 1.0)
    assert claims["strong Q4"].actual == pytest.approx(q[4], abs=0.01)
    assert claims["flat Q2"].actual == pytest.approx(q[2], abs=0.01)
    assert not warned


def test_stated_month_targets_are_exact():
    t, warned = _generate("SaaS mrr $50k in January, doubled by December")
    m = _monthly_totals(t, t.report)
    assert m[1] == pytest.approx(50_000, abs=0.01) and m[12] == pytest.approx(100_000, abs=0.01)
    claims = _by_text(t.report)
    target, doubled = claims["mrr $50k in January"], claims["doubled by December"]
    assert (target.kind, target.status) == ("target", "honored")
    assert target.declaration == "subscriptions.mrr curve month 1 = 50000"
    assert target.stated == 50_000 and target.actual == pytest.approx(50_000, abs=0.01)
    assert (doubled.kind, doubled.status) == ("target", "honored")
    assert doubled.declaration == "subscriptions.mrr curve month 12 / month 1 = 2"
    assert doubled.stated == 2.0 and doubled.actual == 2.0
    assert not warned


def test_a_dip_and_a_peak_hold_their_direction():
    t, warned = _generate("SaaS mrr: dip in March, peak in November")
    m = _monthly_totals(t, t.report)
    assert m[3] < m[2] and m[11] > m[10]
    claims = _by_text(t.report)
    assert claims["dip in March"].declaration == "subscriptions.mrr March × 0.7 of baseline (curve month 3)"
    assert claims["peak in November"].declaration == (
        "subscriptions.mrr November × 1.25 of baseline (curve month 11)")
    assert {claims["dip in March"].status, claims["peak in November"].status} == {"interpreted"}
    assert claims["dip in March"].actual == pytest.approx(m[3], abs=0.01)
    assert not warned


def test_stated_values_in_two_months_are_exact():
    t, warned = _generate("SaaS company: MRR from $50k in January to $200k in December")
    m = _monthly_totals(t, t.report)
    assert m[1] == pytest.approx(50_000, abs=0.01) and m[12] == pytest.approx(200_000, abs=0.01)
    claims = _by_text(t.report)
    assert claims["MRR from $50k in January"].declaration == "subscriptions.mrr curve month 1 = 50000"
    assert claims["$200k in December"].declaration == "subscriptions.mrr curve month 12 = 200000"
    for text, value in (("MRR from $50k in January", 50_000), ("$200k in December", 200_000)):
        assert claims[text].status == "honored"
        assert claims[text].actual == pytest.approx(value, abs=0.01)
    assert not warned


def test_a_range_without_months_is_two_targets():
    sentence = "An ecommerce store with revenue from $50k to $200k over 18 months"
    p, _, _ = _parse(sentence)
    targets = {c.text: c for c in p.interpretation().claims if c.kind == "target"}
    assert targets["revenue from $50k"].declaration == "orders.amount curve month 1 = 50000"
    assert targets["to $200k"].declaration == "orders.amount curve month 18 = 200000"
    assert all(sentence[c.span[0]:c.span[1]] == c.text for c in targets.values())


def test_a_quarter_target_names_its_three_months():
    p, _, _ = _parse("An ecommerce store with revenue of $100k in Q2 and $300k in Q4")
    targets = {c.text: c for c in p.interpretation().claims if c.kind == "target"}
    assert targets["revenue of $100k in Q2"].declaration == "orders.amount curve months 4-6 = 100000 each"
    assert targets["revenue of $100k in Q2"].stated == 100_000


def test_a_qualitative_word_overridden_by_a_quarter_is_not_honoured():
    # The quarter's dip is applied after the month's peak, so November dips.
    t, warned = _generate("SaaS mrr: dip in Q4, peak in November")
    claims = _by_text(t.report)
    assert claims["dip in Q4"].status == "interpreted"
    peak = claims["peak in November"]
    assert peak.status == "not_honored"
    assert peak.reason == "replaced by 'dip in Q4', which sets November ×0.7"
    assert [w for w in warned if "peak in November" in w]


@pytest.mark.parametrize("sentence,replaced,by", [
    ("SaaS mrr: peak in November, flat Q4", "peak in November", "replaced by 'flat Q4', which sets November ×1"),
    ("SaaS mrr: dip in November, slow Q4", "dip in November", "replaced by 'slow Q4', which sets November ×0.8"),
    ("SaaS mrr: peak in November, Black Friday", "peak in November",
     "replaced by 'Black Friday', which sets November ×1.55"),
    ("SaaS mrr: Black Friday, cyber monday", "cyber monday", "replaced by 'Black Friday', which sets November ×1.55"),
    ("SaaS mrr $50k in January, $80k in November, peak in November", "peak in November",
     "replaced by '$80k in November', which pins curve month 11 to 80000"),
])
def test_a_reading_a_later_phrase_replaces_is_refused_when_parsed(sentence, replaced, by):
    p, schema, _ = _parse(sentence)
    claims = {c.text: c for c in p.interpretation().claims}
    assert (claims[replaced].status, claims[replaced].reason) == ("not_honored", by)
    # Every reading left standing declares the factor its months carry.
    import re

    applied = p._qualitative_month_sources(sentence)[0]
    survivors = [c for c in claims.values() if c.kind == "qualitative" and c.status != "not_honored"]
    for claim in survivors:
        first, last = re.search(r"curve months? (\d+)(?:-(\d+))?\)$", claim.declaration).groups()
        assert {applied[m] for m in range(int(first), int(last or first) + 1)} == {claim.stated}


def test_a_flat_reading_follows_the_trend():
    p, _, _ = _parse("SaaS mrr from $50k in January to $200k in December, flat Q2")
    [flat] = [c for c in p.interpretation().claims if c.text == "flat Q2"]
    assert flat.status == "interpreted" and flat.declaration.endswith("× 1 of trend (curve months 4-6)")
    assert flat.reason == "read as following the curve's trend; not held level"


def test_a_multiplier_pivoting_on_a_misplaced_month_is_refused_with_it():
    from misata.story_curve_claims import aligned

    p, schema, _ = _parse("SaaS mrr $50k in January, doubled by December")
    [curve] = schema.outcome_curves
    for col in schema.get_columns(curve.table):
        if col.name == curve.time_column:
            col.distribution_params["start"] = "2022-02-01"
    # Curve claims hold canonical spans until parse() moves them onto the written sentence.
    refused = {p._as_written(p._canonical.text, c.span): c
               for c in aligned(p._curve_claims, sorted(p._calendar_spans), schema)}
    for text in ("$50k in January", "doubled by December"):
        assert refused[text].status == "not_honored" and "February 2022" in refused[text].reason


def test_real_estate_months_are_calendar_months():
    t, warned = _generate("A real estate market with sales of $5M in January, doubled by December")
    claims = _by_text(t.report)
    target, doubled = claims["sales of $5M in January"], claims["doubled by December"]
    assert (target.status, target.actual) == ("honored", 5_000_000)
    assert (doubled.status, doubled.actual) == ("honored", 2.0)
    m = _monthly_totals(t, t.report)
    assert m[1] == pytest.approx(5_000_000, abs=0.01)
    assert not warned


def test_curve_claims_are_deterministic():
    import misata

    first, _ = _generate("SaaS mrr $50k in January, doubled by December", seed=7)
    second, _ = _generate("SaaS mrr $50k in January, doubled by December", seed=7)
    assert misata.fingerprint(first)["__all__"] == misata.fingerprint(second)["__all__"]
    assert first.report == second.report


# ── trends the data cannot carry ──────────────────────────────────────────

@pytest.mark.parametrize("sentence, phrase, domain", [
    ("An edtech platform with 5k students: back to school surge, New Year spike", "back to school surge", "edtech"),
    ("An edtech platform with 5k students: back to school surge, New Year spike", "New Year spike", "edtech"),
    ("Social media app with 5k users: follower spike in March", "spike in March", "social"),
    ("CRM with 500 companies: strong Q4 push, Q4 slump", "strong Q4 push", "crm"),
    ("CRM with 500 companies: strong Q4 push, Q4 slump", "Q4 slump", "crm"),
    ("Streaming platform with 5k subscribers: summer slump", "summer slump", "streaming"),
    ("Edtech platform with 5k students: enrollments doubled by December", "enrollments doubled by December",
     "edtech"),
    ("Travel platform with 5k users: summer peak, winter slump", "summer peak", "travel"),
    ("Travel platform with 5k users: summer peak, winter slump", "winter slump", "travel"),
    ("Insurance company with 2k customers: claims surge after hurricane in September",
     "claims surge after hurricane in September", "insurance"),
])
def test_a_trend_without_an_outcome_curve_is_not_honoured(sentence, phrase, domain):
    p, schema, caught = _parse(sentence)
    assert not schema.outcome_curves
    claim = _by_text(p.interpretation())[phrase]
    assert (claim.kind, claim.status) == ("qualitative", "not_honored")
    assert claim.reason == (f"a trend needs an outcome curve, and the {domain} template builds none; "
                            "declare outcome_curves in a schema")
    assert sentence[claim.span[0]:claim.span[1]] == phrase
    assert _interpretation_warnings(caught)


def test_a_trend_on_a_template_that_built_no_curve_from_the_sentence():
    p, schema, _ = _parse("Tech company with 1000 employees: hiring spree in Q2")
    assert not schema.outcome_curves
    claim = _by_text(p.interpretation())["spree in Q2"]
    assert claim.status == "not_honored"
    assert claim.reason == ("a trend needs an outcome curve, and the hr template built none from this "
                            "sentence; declare outcome_curves in a schema")


@pytest.mark.parametrize("sentence", ["A SaaS company with 5k users and high churn",
                                      "A SaaS company with 5k users and low churn"])
def test_a_level_of_churn_is_not_read_as_a_curve(sentence):
    p, _, _ = _parse(sentence)
    [claim] = p.interpretation().not_honored
    assert claim.text.endswith(" churn") and claim.kind == "qualitative"
    assert claim.reason == ("a trend needs an outcome curve, and the saas template built none from this "
                            "sentence; declare outcome_curves in a schema")


@pytest.mark.parametrize("sentence, phrase, subject, where, month", [
    ("SaaS company: MRR from $50k in Jan to $100k in Dec, churn spikes in Q3", "spikes in Q3", "churn",
     "subscriptions.mrr", 8),
    ("Logistics company with 500 drivers: shipping cost surge in Q4, delays spike in December",
     "spike in December", "delays", "shipments.cost", 12),
])
def test_a_trend_about_another_measure_stays_off_the_curve(sentence, phrase, subject, where, month):
    p, schema, _ = _parse(sentence)
    [curve] = schema.outcome_curves
    claim = _by_text(p.interpretation())[phrase]
    assert (claim.kind, claim.status) == ("qualitative", "not_honored")
    assert claim.reason == f"{subject!r} is not {where}, the only curve this template builds"
    _, bare, _ = _parse(sentence.replace(f", {subject} {phrase}", ""))
    assert curve.curve_points[month - 1] == bare.outcome_curves[0].curve_points[month - 1]


def test_a_trend_on_the_curve_is_still_applied():
    p, schema, _ = _parse("SaaS company: MRR from $50k in Jan to $100k in Dec, Q3 slump")
    assert schema.outcome_curves
    assert _by_text(p.interpretation())["Q3 slump"].status == "interpreted"
    assert p.interpretation().not_honored == ()


# ── lists that mix labels with other words ────────────────────────────────

@pytest.mark.parametrize("sentence, strays, labels, where", [
    ("A global SaaS with US, UK, India and Germany users", ["US", "UK"], ["India", "Germany"], "users.country"),
    ("UK insurance company with 1k customers and motor and home policies", ["motor"], ["home"],
     "policies.policy_type"),
    ("Asian streaming platform with K-drama and anime content", ["anime"], ["drama"], "content.genre"),
    ("A SaaS company with 1000 users and monthly and quarterly subscriptions", ["quarterly"], ["monthly"],
     "subscriptions.billing_cycle"),
])
def test_a_list_mixing_labels_with_other_words_binds_nothing(sentence, strays, labels, where):
    p, schema, _ = _parse(sentence)
    claims = _by_text(p.interpretation())
    for word in strays:
        assert claims[word].status == "not_honored"
        assert claims[word].reason.startswith(f"not a value of {where} (values: ")
    for label in labels:
        assert claims[label].status == "not_honored"
        assert claims[label].reason.startswith("not bound: listed with ")
        assert claims[label].reason.endswith(f"which is not a value of {where}")
    table, column = where.split(".")
    assert len(_column(schema, table, column).distribution_params["choices"]) > len(labels)


def test_a_capitalised_function_word_label_is_read():
    p, _, _ = _parse("Travel platform with 500 users: US users")
    claims = [c for c in p.interpretation().claims if c.kind == "attribute"]
    assert [(c.text, c.status, c.stated) for c in claims] == [("US", "honored", "US")]


@pytest.mark.parametrize("sentence, table, column, labels", [
    ("Streaming platform with 1000 users and drama content", "content", "genre", {"drama"}),
    ("SaaS company with 500 accounts and monthly subscriptions", "subscriptions", "billing_cycle", {"monthly"}),
    ("SaaS startup with 500 users, 12% churn, monthly and annual subscriptions", "subscriptions",
     "billing_cycle", {"monthly", "annual"}),
])
def test_words_before_a_list_are_not_its_members(sentence, table, column, labels):
    p, schema, _ = _parse(sentence)
    attributes = _attribute_claims(p)
    assert {c.text for c in attributes} == labels
    assert all(c.status == "honored" and (c.table, c.column) == (table, column) for c in attributes)
    assert set(_column(schema, table, column).distribution_params["choices"]) == labels


def test_a_list_qualifier_is_not_a_member():
    p, _, _ = _parse("A SaaS company with 500 users, mostly US and UK users")
    claims = p.interpretation().claims
    assert not [c for c in claims if c.kind == "attribute" and "mostly" in c.text]
    assert [c.text for c in claims if c.reason == NOT_UNDERSTOOD_REASON] == ["mostly US"]
    assert p.detected_locale == "en_GB"


def test_a_count_before_one_label_counts_the_table_and_binds_the_label():
    p, schema, _ = _parse("Travel booking site with 500 US users")
    claims = p.interpretation().claims
    [count] = [c for c in claims if c.kind == "count"]
    assert (count.text, count.table, count.stated, count.status) == ("500 US users", "users", 500, "honored")
    assert next(t for t in schema.tables if t.name == "users").row_count == 500
    [label] = _attribute_claims(p)
    assert (label.text, label.status, label.declaration) == ("US", "honored", "users.country = US")
    assert p.interpretation().not_honored == ()


def test_a_count_before_a_hyphenated_label_counts_the_table_and_binds_the_label():
    p, schema, _ = _parse("A hospital with 3000 follow-up appointments")
    [count] = [c for c in p.interpretation().claims if c.kind == "count"]
    assert (count.text, count.table, count.stated, count.status) == (
        "3000 follow-up appointments", "appointments", 3000, "honored")
    assert next(t for t in schema.tables if t.name == "appointments").row_count == 3000
    [label] = _attribute_claims(p)
    assert (label.text, label.status) == ("follow-up", "honored")
    assert p.interpretation().not_honored == ()


@pytest.mark.parametrize("sentence, phrase", [
    ("SaaS mrr $50k in January, doubled by December, winter slump", "winter slump"),
    ("Ecommerce store with 10k orders: revenue from $10k in Jan to $120k in Dec, end-of-year rush",
     "end-of-year rush"),
    ("Ecommerce orders: Black Friday spike, autumn dip", "autumn dip"),
])
def test_a_trend_word_no_reading_covers_is_reported(sentence, phrase):
    p, schema, _ = _parse(sentence)
    assert schema.outcome_curves
    claim = _by_text(p.interpretation())[phrase]
    assert (claim.kind, claim.status, claim.reason) == ("qualitative", "not_honored", f"no reading for {phrase!r}")


def test_an_event_and_its_trend_word_are_one_reading():
    p, _, _ = _parse("Marketplace with 1k sellers: Black Friday GMV spike, slow Q1")
    claim = _by_text(p.interpretation())["Black Friday GMV spike"]
    assert claim.status == "interpreted" and "November × 1.55" in claim.declaration
    assert p.interpretation().not_honored == ()


def test_a_multiplier_claim_covers_the_period_it_names():
    p, _, _ = _parse("SaaS mrr $50k in January, doubled by December")
    assert _by_text(p.interpretation())["doubled by December"].status == "honored"


def test_a_level_beside_a_time_of_day_is_a_trend():
    p, _, _ = _parse("Food delivery app with 3k customers and low overnight volume")
    claim = _by_text(p.interpretation())["low overnight"]
    assert (claim.kind, claim.status) == ("qualitative", "not_honored")


@pytest.mark.parametrize("sentence, readings", [
    ("Ecommerce orders: Black Friday then January dip", {"Black Friday", "January dip"}),
    ("Ecommerce orders: Black Friday and summer slump", {"Black Friday", "summer slump"}),
])
def test_an_event_span_stops_at_a_connector(sentence, readings):
    p, _, _ = _parse(sentence)
    qualitative = {c.text: c for c in p.interpretation().claims if c.kind == "qualitative"}
    assert set(qualitative) == readings
    assert all(c.status == "interpreted" for c in qualitative.values())


def test_an_event_does_not_swallow_a_trend_after_a_connector():
    p, _, _ = _parse("Ecommerce orders: Black Friday and holiday rush")
    claims = _by_text(p.interpretation())
    assert claims["Black Friday"].status == "interpreted"
    assert (claims["holiday rush"].status, claims["holiday rush"].reason) == ("not_honored", "no reading for 'holiday rush'")


@pytest.mark.parametrize("sentence", ["A ride app with 500 drivers and surge pricing",
                                      "Food delivery app with 300 restaurants and peak hours",
                                      "Ecommerce store with 1000 customers and checkout drop-off"])
def test_a_trend_word_naming_a_thing_is_not_a_trend(sentence):
    p, _, _ = _parse(sentence)
    assert not [c for c in p.interpretation().claims if c.kind == "qualitative"]


def test_a_season_and_its_trend_word_are_still_a_trend():
    p, _, _ = _parse("Travel platform with 5k users: winter slump")
    assert _by_text(p.interpretation())["winter slump"].status == "not_honored"


def test_a_word_listed_with_an_unbound_label_is_reported():
    p, _, _ = _parse("An ecommerce store with customers in the US and Germany")
    claims = _by_text(p.interpretation())
    assert claims["Germany"].reason.startswith("unbound")
    assert claims["US"].status == "not_honored"
    assert claims["US"].reason.startswith("not a value of customers.country (values: United States")


def test_a_list_with_an_ambiguous_member_binds_nothing():
    p, schema, _ = _parse("A streaming service with drama, comedy and documentary content")
    claims = _by_text(p.interpretation())
    assert claims["documentary"].reason.startswith("ambiguous")
    for label in ("drama", "comedy"):
        assert claims[label].status == "not_honored"
        assert claims[label].reason == "not bound: listed with 'documentary', which names more than one column"
    assert len(_column(schema, "content", "genre").distribution_params["choices"]) > 3


def test_counts_per_label_in_one_list_are_one_split_request():
    p, _, _ = _parse("Travel booking site with 500 US and 300 UK users")
    claims = p.interpretation().claims
    assert [(c.text, c.kind, c.status) for c in claims] == [
        ("500 US", "attribute", "not_honored"), ("300 UK", "attribute", "not_honored")]
    assert all("count per label" in c.reason for c in claims)


@pytest.mark.parametrize("sentence, phrase", [
    ("Ecommerce orders with peak season in December", "peak season in December"),
    ("Ecommerce orders: holiday peak season", "holiday peak season"),
    ("Ecommerce store with 1000 orders and peak season", "peak season"),
])
def test_peak_season_is_a_trend_phrase(sentence, phrase):
    p, _, _ = _parse(sentence)
    claim = _by_text(p.interpretation())[phrase]
    assert (claim.kind, claim.status) == ("qualitative", "not_honored")


def test_a_month_before_its_word_lands_on_the_curve():
    t, _ = _generate("Ecommerce store with 5000 orders and a January dip")
    assert _by_text(t.report)["January dip"].status == "interpreted"
    totals = _monthly_totals(t, t.report)
    assert totals[1] < totals[2] and totals[1] < totals[12]


def test_may_before_a_trend_word_is_a_verb():
    p, schema, _ = _parse("Ecommerce store with 5000 orders: sales may peak in December")
    qualitative = [c for c in p.interpretation().claims if c.kind == "qualitative"]
    assert [(c.text, c.status) for c in qualitative] == [("peak in December", "interpreted")]
    points = {pt["month"]: pt["target_value"] for pt in schema.outcome_curves[0].curve_points}
    assert points[12] > points[11] and points[5] == points[4]


def test_a_month_before_peak_raises_that_month():
    p, schema, _ = _parse("Ecommerce store with 5000 orders: a March peak")
    assert _by_text(p.interpretation())["March peak"].status == "interpreted"
    points = {pt["month"]: pt["target_value"] for pt in schema.outcome_curves[0].curve_points}
    assert points[3] > points[2] and points[3] > points[4]


def test_a_stray_trend_claim_includes_its_measure_nouns():
    p, _, _ = _parse("Ecommerce orders: Black Friday then sales spike")
    claims = _by_text(p.interpretation())
    assert claims["Black Friday"].status == "interpreted"
    stray = claims["sales spike"]
    assert (stray.status, stray.reason) == ("not_honored", "no reading for 'sales spike'")
    assert "spike" not in claims


def test_a_count_before_a_label_list_sizes_its_table():
    p, schema, _ = _parse("SaaS company with 500 free and premium users")
    claims = _by_text(p.interpretation())
    assert schema.get_table("users").row_count == 500
    assert claims["500 free and premium users"].status == "honored"
    assert claims["free"].reason.startswith("unbound: 'free' would set subscriptions.plan")
    assert claims["premium"].reason.startswith("not a value of subscriptions.plan")
    assert not [c for c in p.interpretation().claims if c.kind == "unrecognized"]


# ── a percentage before a label is a share ────────────────────────────────

def _generated(sentence: str, rows: int = 2000):
    import misata

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return misata.generate(sentence, seed=42, rows=rows)


@pytest.mark.parametrize("sentence, phrase, table, column, label, rate", [
    ("A gaming company with 1000 players and 30% premium players", "30% premium",
     "players", "account_type", "premium", 0.3),
    ("A crypto exchange with 1000 users and 1% failed transactions", "1% failed",
     "transactions", "status", "failed", 0.01),
])
def test_a_percentage_before_a_label_is_an_exact_share(sentence, phrase, table, column, label, rate):
    from misata.simulator import round_half_up

    result = _generated(sentence)
    [claim] = [c for c in result.report.claims if c.text == phrase]
    assert claim.kind == "rate" and claim.status == "honored"
    assert (claim.table, claim.column) == (table, column)
    assert claim.params["rate_points"] == (("all", rate),) and claim.params["true_value"] == label
    values = result[table][column]
    assert int((values == label).sum()) == round_half_up(rate * len(values))
    assert values.nunique() > 1
    assert not [c for c in result.report.claims if c.kind == "attribute" and c.text == label]


def test_a_period_label_stated_as_a_share_is_not_a_per_period_rate():
    result = _generated("A SaaS company with 500 users and 40% annual subscriptions")
    [claim] = [c for c in result.report.claims if c.text == "40% annual"]
    assert claim.status == "honored"
    cycles = result["subscriptions"]["billing_cycle"]
    assert (cycles == "annual").mean() == pytest.approx(0.4)


def test_a_share_on_a_table_without_time_is_refused_and_restricts_nothing():
    parser, schema, _ = _parse("An ecommerce store with 200 products and 30% electronics products")
    [claim] = [c for c in parser.interpretation().claims if c.text == "30% electronics"]
    assert claim.status == "not_honored"
    assert claim.reason.startswith("a share of a label needs an exact category split")
    [category] = [c for c in schema.get_columns("products") if c.name == "category"]
    assert len(category.distribution_params["choices"]) > 1


# ── a label describing the business ───────────────────────────────────────

@pytest.mark.parametrize("sentence, label", [
    ("A crypto exchange with 1000 users", "exchange"),
    ("A mobile game with 1000 players", "mobile"),
    ("An enterprise SaaS platform with 1000 users", "enterprise"),
    ("A premium streaming service with 1000 users", "premium"),
    ("A remote company with 200 employees", "remote"),
])
def test_a_label_describing_the_business_is_interpreted_and_strict_passes(sentence, label):
    import misata

    result = misata.generate(sentence, seed=42, rows=300, strict=True)
    [claim] = [c for c in result.report.claims if c.text == label]
    assert claim.kind == "attribute" and claim.status == "interpreted"
    assert claim.reason == "describes the business, not a column"
    assert claim.declaration is None


# ── a count read as another table ─────────────────────────────────────────

def test_a_count_whose_noun_names_no_table_is_interpreted_as_the_sized_table():
    parser, schema, _ = _parse("A pharma trial with 400 patients")
    [claim] = [c for c in parser.interpretation().claims if c.kind == "count"]
    assert claim.text == "400 patients"
    assert claim.status == "interpreted" and claim.reason == "read as the employees table"
    assert claim.table == "employees" and claim.declaration == "employees.row_count = 400"
    assert not [d for d in parser.interpretation().defaults if d.table == "employees" and d.column is None]


def test_a_count_whose_noun_names_its_table_is_honoured():
    parser, _, _ = _parse("A SaaS company with 1000 customers")
    [claim] = [c for c in parser.interpretation().claims if c.kind == "count"]
    assert claim.status == "honored" and claim.table == "users" and claim.reason is None


# ── a rate stated for a quarter ───────────────────────────────────────────

def test_a_quarter_rate_holds_in_each_of_its_months():
    import pandas as pd

    from misata.simulator import round_half_up

    result = _generated("A SaaS company with 1000 users and 20% churn in Q3 2023", rows=1000)
    [claim] = [c for c in result.report.claims if c.kind == "rate"]
    assert claim.status == "honored"
    assert claim.declaration == "users.churned rate_curve 2023-07=0.2, 2023-08=0.2, 2023-09=0.2"
    assert claim.params["rate_points"] == (("2023-07", 0.2), ("2023-08", 0.2), ("2023-09", 0.2))
    users = result["users"]
    months = pd.to_datetime(users["signup_date"]).dt.to_period("M").astype(str)
    for month in ("2023-07", "2023-08", "2023-09"):
        rows = users[months == month]
        assert int(rows["churned"].sum()) == round_half_up(0.2 * len(rows))


def test_a_quarter_rate_without_a_year_is_measured_in_every_year():
    result = _generated("A SaaS company with 1000 users and 20% churn in Q3", rows=1000)
    [claim] = [c for c in result.report.claims if c.kind == "rate"]
    assert claim.status == "honored" and claim.actual == pytest.approx(0.2, abs=0.02)
    assert claim.params["rate_points"] == (("7", 0.2), ("8", 0.2), ("9", 0.2))


# ── multiplier word forms ─────────────────────────────────────────────────

@pytest.mark.parametrize("sentence, phrase, factor", [
    ("A SaaS company with 1000 users where revenue doubles by December", "revenue doubles by December", 2.0),
    ("A SaaS company with 1000 users where revenue triples over the year", "revenue triples over the year", 3.0),
    ("A SaaS company with 1000 users where revenue halves", "revenue halves", 0.5),
    ("A SaaS company with 1000 users where MRR quadruples", "MRR quadruples", 4.0),
    ("A SaaS company with 1000 users where revenue grows twice", "twice", 2.0),
])
def test_every_form_of_a_multiplier_word_is_applied(sentence, phrase, factor):
    result = _generated(sentence, rows=1000)
    [claim] = [c for c in result.report.claims if c.text == phrase]
    assert claim.kind == "target" and claim.status == "honored"
    assert claim.params["ratio"] == factor and claim.actual == pytest.approx(factor)


@pytest.mark.parametrize("sentence, phrase", [
    ("A SaaS company with 1000 users where Q4 revenue is double Q3", "double Q3"),
    ("An ecommerce store with 1000 customers where sales grew twice as fast", "twice as fast"),
])
def test_a_multiplier_comparing_two_things_is_reported_not_applied(sentence, phrase):
    parser, _, _ = _parse(sentence)
    [claim] = [c for c in parser.interpretation().claims if c.text == phrase]
    assert claim.status == "not_honored"
    assert claim.reason.startswith("a multiplier between two periods or measures")
    assert not [c for c in parser.interpretation().claims if c.kind == "target"]


def test_a_multiplier_word_naming_a_thing_is_not_a_trend():
    parser, _, _ = _parse("A hotel booking platform with 500 bookings of double rooms")
    assert [(c.text, c.reason) for c in parser.interpretation().claims if "double" in c.text] == [
        ("double", NOT_UNDERSTOOD_REASON)]


# ── zero rates, percent words and growth percentages ──────────────────────

def test_a_zero_rate_is_an_exact_zero():
    result = _generated("A SaaS company with 1000 users and 0% churn", rows=1000)
    [claim] = [c for c in result.report.claims if c.text == "0% churn"]
    assert claim.status == "honored" and claim.params["exact_rate"] == 0.0
    assert int(result["users"]["churned"].sum()) == 0


@pytest.mark.parametrize("sentence, phrase", [
    ("A SaaS company with 1000 users and 12 percent churn", "12 percent churn"),
    ("A SaaS company with 1000 users and churn of 12 percent", "churn of 12 percent"),
    ("A SaaS company with 1000 users and 12 per cent churn", "12 per cent churn"),
])
def test_a_percent_word_reads_like_a_percent_sign(sentence, phrase):
    result = _generated(sentence, rows=1000)
    [claim] = [c for c in result.report.claims if c.kind == "rate"]
    assert claim.text == phrase and sentence[claim.span[0]:claim.span[1]] == phrase
    assert claim.status == "honored" and claim.params["exact_rate"] == 0.12
    assert int(result["users"]["churned"].sum()) == 120
    assert result.report.sentence == sentence


def test_a_growth_percentage_is_reported_with_its_reason():
    parser, _, _ = _parse("A SaaS company with 1000 users where MRR grows 50%")
    [claim] = [c for c in parser.interpretation().claims if c.text == "MRR grows 50%"]
    assert claim.status == "not_honored" and claim.kind == "target"
    assert claim.reason.startswith("a growth percentage of 100% or less")


def test_a_growth_percentage_above_one_hundred_is_a_multiplier_with_any_growth_verb():
    parser, _, _ = _parse("An ecommerce store with 1000 customers where revenue rose 300%")
    [claim] = [c for c in parser.interpretation().claims if c.text == "revenue rose 300%"]
    assert claim.status == "honored" and claim.params["ratio"] == 4.0


@pytest.mark.parametrize("sentence, phrase, reason", [
    ("A SaaS company with 1000 users who log in twice a week", "twice a week",
     "a frequency per week is not a growth multiplier"),
    ("An ecommerce store with 1000 customers who order twice a month", "twice a month",
     "a frequency per month is not a growth multiplier"),
    ("A SaaS company with 1000 users and revenue doubling every quarter", "doubling every quarter",
     "a multiplier per quarter compounds every period"),
    ("An ecommerce store with 1000 customers where revenue doubled every quarter",
     "doubled every quarter", "a multiplier per quarter compounds every period"),
])
def test_a_multiplier_word_before_a_frequency_is_not_growth(sentence, phrase, reason):
    parser, _, _ = _parse(sentence)
    claims = parser.interpretation().claims
    [claim] = [c for c in claims if phrase in c.text]
    assert claim.status == "not_honored" and claim.reason.startswith(reason)
    assert not [c for c in claims if c.kind == "target"]
