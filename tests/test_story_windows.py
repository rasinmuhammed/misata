"""Time windows read from a sentence, and the reference date that replaces the clock.

"in 2022", "during Q3 2024", "between March and September 2023" and "over
the last 18 months" bound every event date the sentence's tables carry.
Relative windows end at the reference date, 2024-12-31 unless ``today`` is
given, so a seed gives the same rows on any calendar day. With no window,
every template date still ends by the reference date.
"""

from __future__ import annotations

import importlib.util
import sys
import warnings
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

import misata
from misata.compat import from_dict_schema
from misata.errors import MisataError
from misata.story_parser import StoryParser
from misata.story_windows import (
    CURVE_OUTSIDE_WINDOW_REASON,
    EXEMPT_DATE_WORDS,
    MANY_WINDOWS_REASON,
    REFERENCE_DATE,
    bound_dates,
    find_windows,
    parse_today,
)

ROOT = Path(__file__).resolve().parent.parent


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


snapshot = _load_tool("snapshot_goldens")
if str(ROOT / "tools") not in sys.path:
    sys.path.append(str(ROOT / "tools"))
# Imported by name, as the corpus test and the scorer's worker processes import it.
scorer = importlib.import_module("sentence_score")


def _parse(sentence: str, **options) -> tuple[StoryParser, misata.SchemaConfig]:
    parser = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        schema = parser.parse(sentence, default_rows=500, **options)
    return parser, schema


def _col(schema, table: str, column: str):
    return next(c for c in schema.get_columns(table) if c.name == column)


def _bounds(schema, table: str, column: str) -> tuple[str, str]:
    params = _col(schema, table, column).distribution_params
    return params["start"], params["end"]


def _window_claims(parser: StoryParser):
    return [c for c in parser.interpretation().claims if c.kind == "window"]


def _event_dates(tables) -> dict[str, pd.Series]:
    """Every non-exempt date column's non-null values, by ``table.column``."""
    found = {}
    for name, df in tables.items():
        for column in df.columns:
            if any(word in column.lower() for word in EXEMPT_DATE_WORDS):
                continue
            if pd.api.types.is_datetime64_any_dtype(df[column]):
                values = df[column].dropna()
                if len(values):
                    found[f"{name}.{column}"] = values
    return found


# --- the phrase reader ---------------------------------------------------------

@pytest.mark.parametrize("phrase, start, end", [
    ("in 2022", "2022-01-01", "2022-12-31"),
    ("from Jan 2023 to June 2024", "2023-01-01", "2024-06-30"),
    ("during Q3 2024", "2024-07-01", "2024-09-30"),
    ("between March and September 2023", "2023-03-01", "2023-09-30"),
    ("over the last 18 months", "2023-07-01", "2024-12-31"),
    ("in the past two years", "2023-01-01", "2024-12-31"),
    ("over the last year", "2024-01-01", "2024-12-31"),
    ("last year", "2023-01-01", "2023-12-31"),
    ("this year", "2024-01-01", "2024-12-31"),
    ("since 2023", "2023-01-01", "2024-12-31"),
    ("since March 2024", "2024-03-01", "2024-12-31"),
    ("in March 2024", "2024-03-01", "2024-03-31"),
    ("throughout 2023", "2023-01-01", "2023-12-31"),
    ("from 2021 to 2023", "2021-01-01", "2023-12-31"),
    ("between 2020 and 2022", "2020-01-01", "2022-12-31"),
    ("from March 2023 to February 2024", "2023-03-01", "2024-02-29"),
    ("in Q4 2022", "2022-10-01", "2022-12-31"),
    ("over the last 3 months", "2024-10-01", "2024-12-31"),
    ("in the past 30 days", "2024-12-02", "2024-12-31"),
    ("in 1995", "1995-01-01", "1995-12-31"),
])
def test_window_phrases(phrase, start, end):
    text = f"An ecommerce store with 1000 orders {phrase}"
    [window] = find_windows(text, REFERENCE_DATE)
    assert (window.start, window.end) == (date.fromisoformat(start), date.fromisoformat(end))
    assert text[window.span[0]:window.span[1]].endswith(phrase.split()[-1])


@pytest.mark.parametrize("phrase, relative", [
    ("in 2022", False), ("during Q3 2024", False), ("over the last 18 months", True),
    ("since 2023", True), ("this year", True), ("last year", True),
])
def test_relative_windows_are_marked(phrase, relative):
    [window] = find_windows(f"A store with 1000 orders {phrase}", REFERENCE_DATE)
    assert window.relative is relative


@pytest.mark.parametrize("text", [
    "A fintech with 2000 transactions",
    "A store with 2023 orders",
    "A store with 1000 orders in 2150",
    "A store with 1000 orders in 1850",
    "A store with 1000 orders and 20 years of history",
    "A Fortune 500 company with 1000 deals",
])
def test_phrases_that_are_not_windows(text):
    assert find_windows(text, REFERENCE_DATE) == ()


def test_curve_month_is_not_a_window():
    text = "Ecommerce revenue grows from $50000 in January to $120000 in December 2024"
    assert find_windows(text, REFERENCE_DATE, excluded=[(0, len(text))]) == ()


def test_relative_windows_end_at_today():
    [window] = find_windows("A store with orders over the last 12 months", date(2026, 6, 30))
    assert (window.start, window.end) == (date(2025, 7, 1), date(2026, 6, 30))


@pytest.mark.parametrize("value, expected", [
    (None, REFERENCE_DATE), ("2025-12-31", date(2025, 12, 31)), (date(2026, 6, 30), date(2026, 6, 30)),
    (pd.Timestamp("2026-01-02 10:00"), date(2026, 1, 2)),
])
def test_parse_today(value, expected):
    assert parse_today(value) == expected


@pytest.mark.parametrize("value", ["not a date", "2024-13-01", 20241231])
def test_parse_today_refuses_what_is_not_a_date(value):
    with pytest.raises(MisataError, match="today"):
        parse_today(value)


# --- bounding a schema ---------------------------------------------------------

def test_window_bounds_every_event_date():
    parser, schema = _parse("A logistics company with 3000 shipments between March and September 2023")
    assert _bounds(schema, "shipments", "shipped_at") == ("2023-03-01", "2023-09-29")
    assert _col(schema, "shipments", "delivered_at").distribution_params["latest"] == "2023-09-30T23:59:59"
    [claim] = _window_claims(parser)
    assert claim.status == "honored"
    assert claim.params["start"] == "2023-03-01" and claim.params["end"] == "2023-09-30"
    assert "shipments.shipped_at" in claim.params["columns"]


def test_relative_window_is_interpreted_and_today_overrides():
    sentence = "An ecommerce store with 1000 orders over the last 18 months"
    parser, schema = _parse(sentence)
    [claim] = _window_claims(parser)
    assert claim.status == "interpreted"
    assert claim.declaration.endswith(" in 2023-07-01..2024-12-31 (today taken as 2024-12-31)")
    assert claim.declaration.startswith(", ".join(claim.params["columns"]))
    parser, schema = _parse(sentence, today=date(2026, 6, 30))
    assert [c.status for c in _window_claims(parser)] == ["honored"]
    assert _bounds(schema, "orders", "order_date") == ("2025-01-01", "2026-06-30")


HIRED = "An HR system with 300 employees hired over the last 18 months."


def test_a_window_reads_the_event_it_dates():
    [hired] = find_windows(HIRED, REFERENCE_DATE)
    [payroll] = find_windows("An HR system with 400 employees and payroll in 2022", REFERENCE_DATE)
    assert (hired.event, payroll.event) == ("hired", None)


def test_window_declaration_names_the_columns_it_covers():
    parser, _ = _parse("An HR system with 400 employees and payroll in 2022")
    [claim] = _window_claims(parser)
    assert claim.status == "honored" and "employees.hire_date" not in claim.params["columns"]
    assert claim.declaration == f"{', '.join(claim.params['columns'])} in 2022-01-01..2022-12-31"


def test_a_hire_window_bounds_the_hire_date():
    _, schema = _parse(HIRED, today="2024-12-31")
    held = bound_dates(schema, date(2024, 12, 31), date(2023, 7, 1), event="hired")
    assert ("employees", "hire_date") in held and not held.left
    born = _col(schema, "employees", "date_of_birth").distribution_params
    assert born["after_column"] == "hire_date"
    assert (born["min_delta_days"], born["max_delta_days"]) == (-18250, -6570)
    schema.seed = 3
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        employees = misata.generate_from_schema(schema)["employees"]
    hired = pd.to_datetime(employees["hire_date"])
    assert hired.min() >= pd.Timestamp("2023-07-01") and hired.max() <= pd.Timestamp("2024-12-31")
    age = (hired - pd.to_datetime(employees["date_of_birth"])).dt.days
    assert age.between(6570, 18250).all()


def test_a_window_on_another_event_leaves_the_hire_date_to_its_base():
    _, schema = _parse("An HR system with 400 employees and payroll in 2022")
    held = bound_dates(schema, date(2022, 12, 31), date(2022, 1, 1))
    assert ("employees", "hire_date") not in held
    assert held.left == (("employees", "hire_date"),)
    assert _col(schema, "employees", "hire_date").distribution_params["after_column"] == \
        "date_of_birth"


def test_a_hire_window_never_claims_a_hire_date_it_does_not_hold():
    result = misata.generate(HIRED, today="2024-12-31", seed=1, rows=300)
    [claim] = [c for c in result.report.claims if c.kind == "window"]
    hired = pd.to_datetime(result["employees"]["hire_date"])
    if "employees.hire_date" in claim.params["columns"]:
        assert claim.status == "honored" and hired.min() >= pd.Timestamp("2023-07-01")
    else:
        assert claim.status == "interpreted" and "employees.hire_date" in claim.reason


def test_a_window_that_holds_no_date_is_not_honoured():
    from misata.story_windows import window_claim

    [window] = find_windows("A club with 40 members in 2022", REFERENCE_DATE)
    claim = window_claim("in 2022", window, (), REFERENCE_DATE, True)
    assert claim.status == "not_honored" and claim.reason


def test_two_windows_are_refused():
    parser, schema = _parse("An ecommerce store with 1000 orders in 2022 and during Q3 2024")
    claims = _window_claims(parser)
    assert [(c.text, c.status, c.reason) for c in claims] == [
        ("in 2022", "not_honored", MANY_WINDOWS_REASON),
        ("during Q3 2024", "not_honored", MANY_WINDOWS_REASON)]
    assert _bounds(schema, "orders", "order_date") == ("2022-01-01", "2024-12-31")


def test_window_that_excludes_the_curve_is_refused():
    parser, _ = _parse("An ecommerce store with orders during Q3 2023 and revenue grows "
                            "from $50k in January to $120k in December 2023")
    [claim] = _window_claims(parser)
    assert claim.status == "not_honored"
    assert claim.reason == CURVE_OUTSIDE_WINDOW_REASON.format(start="2023-07-01", end="2023-09-30")


def test_curve_inside_the_window_keeps_it():
    parser, schema = _parse("An ecommerce store with orders in 2023 and revenue grows "
                            "from $50k in January to $120k in December")
    [claim] = _window_claims(parser)
    assert claim.status == "honored"
    assert _bounds(schema, "orders", "order_date") == ("2023-01-01", "2023-12-31")


def test_no_window_ends_every_template_date_by_the_reference_date():
    _, schema = _parse("A CRM with contacts, deals and a sales pipeline")
    close = _col(schema, "deals", "close_date").distribution_params
    assert close["after_column"] == "created_at" and close["latest"] == "2024-12-31T23:59:59"
    _, schema = _parse("A travel site with hotel bookings, flights and reservations")
    assert _bounds(schema, "flights", "departure_at")[1] == "2024-12-31"
    _, schema = _parse("An HR system with employees, payroll and hiring")
    hire = _col(schema, "employees", "hire_date").distribution_params
    # Payroll's last day is the 30th, and every hire is paid on or after it.
    assert "max_date" not in hire and hire["latest"] == "2024-12-30T23:59:59"
    assert _col(schema, "employees", "tenure_years").distribution_params["as_of"] == "2024-12-31"


def test_today_before_a_template_range_is_refused():
    with pytest.raises(MisataError, match="signup_date"):
        _parse("A SaaS company with 500 users", today="2019-06-30")


def test_bound_dates_leaves_exempt_columns():
    _, schema = _parse("An insurance company with policyholders, premiums and claims")
    before = dict(_col(schema, "customers", "date_of_birth").distribution_params)
    bound_dates(schema, date(2023, 12, 31), date(2023, 1, 1))
    assert _col(schema, "customers", "date_of_birth").distribution_params == before
    assert "latest" not in _col(schema, "policies", "end_date").distribution_params


def test_window_moves_lifecycle_ends_and_rule_thresholds():
    _, schema = _parse("A hospital with 2500 appointments during Q2 2023")
    [lifecycle] = schema.lifecycles
    assert lifecycle.end == "2023-06-30T23:59:59"
    [rule] = [c for c in schema.get_table("claims").constraints if c.when_column == "decided_at"]
    assert rule.when_value == "2023-06-30T23:59:59"
    assert "latest" not in _col(schema, "claims", "decided_at").distribution_params


# --- the engine ------------------------------------------------------------------

def test_as_of_in_dict_schema():
    schema = {"__seed__": 1, "staff": {"rows": 50, "columns": {
        "hired": {"type": "date", "start": "2020-01-01", "end": "2020-06-30"},
        "tenure": {"type": "float", "date_diff_to": "hired", "decimals": 2, "as_of": "2022-01-01"},
        "tenure_to_end": {"type": "float", "date_diff_to": "hired", "decimals": 2},
    }}}
    with snapshot.fixed_clock("2031-02-01T08:00:00"):
        tables = misata.generate_from_schema(from_dict_schema(schema))
    staff = tables["staff"]
    hired = pd.to_datetime(staff["hired"])
    assert (staff["tenure"] == ((pd.Timestamp("2022-01-01") - hired).dt.days / 365.25).round(2)).all()
    assert (staff["tenure_to_end"] == ((pd.Timestamp("2020-06-30") - hired).dt.days
                                       / 365.25).round(2)).all()


# --- rows ----------------------------------------------------------------------

def test_today_accepts_iso_string():
    a = misata.generate("An HR system with 50 employees", rows=50, seed=3, today="2024-12-31")
    b = misata.generate("An HR system with 50 employees", rows=50, seed=3)
    assert misata.fingerprint(a)["__all__"] == misata.fingerprint(b)["__all__"]


@pytest.mark.parametrize("domain", ["hr", "crm", "travel", "realestate"])
def test_rows_do_not_depend_on_the_clock(domain):
    sentence = snapshot.SENTENCES[domain]
    prints = {snapshot.template_fingerprint(sentence, 42, clock=instant)
              for instant in ("2026-06-15T12:00:00", "2031-02-01T08:00:00")}
    assert len(prints) == 1


@pytest.mark.parametrize("domain", sorted(snapshot.SENTENCES))
def test_no_template_date_passes_the_reference_date(domain):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate(snapshot.SENTENCES[domain], rows=300, seed=42)
    late = {name: str(values.max()) for name, values in _event_dates(tables).items()
            if values.max() > pd.Timestamp("2024-12-31 23:59:59")}
    assert late == {}


def _windows_entries() -> list:
    return [pytest.param(e, id=e["id"]) for e in scorer.load_corpus()["windows"] if "window" in e]


@pytest.mark.slow
@pytest.mark.parametrize("entry", _windows_entries())
def test_corpus_windows_hold_in_rows(entry):
    options = {"today": entry["today"]} if "today" in entry else {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate(entry["sentence"], rows=400, seed=42, **options)
    start = pd.Timestamp(str(entry["window"]["start"]))
    end = pd.Timestamp(str(entry["window"]["end"])) + pd.Timedelta(hours=23, minutes=59, seconds=59)
    late = {name: str(values.max()) for name, values in _event_dates(tables).items() if values.max() > end}
    assert late == {}
    [claim] = [c for c in tables.report.claims if c.kind == "window"]
    assert claim.status in ("honored", "interpreted"), claim.reason
    early = {name: str(values.min()) for name, values in _event_dates(tables).items()
             if name in claim.params["columns"] and values.min() < start}
    assert early == {}
