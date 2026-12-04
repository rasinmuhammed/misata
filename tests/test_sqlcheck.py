"""One CHECK translator, whichever database rendered the expression."""

import pytest

from misata.schema import Column
from misata.sqlcheck import EmptyRule, apply_rules, normalise, translate_check

SAME_RULE = [
    # As written, as Postgres's pg_get_constraintdef renders it, as DuckDB does.
    ("credit_limit >= 0 AND credit_limit <= 5000",
     "CHECK (((credit_limit >= (0)::numeric) AND (credit_limit <= (5000)::numeric)))",
     "((credit_limit >= 0) AND (credit_limit <= 5000))"),
    ("plan IN ('basic', 'plus')",
     "CHECK ((plan = ANY (ARRAY['basic'::text, 'plus'::text])))",
     "(plan IN ('basic', 'plus'))"),
    ("plan IN ('basic', 'plus')",
     "CHECK (((plan)::text = ANY ((ARRAY['basic'::character varying, 'plus'::character varying])::text[])))",
     "CHECK((plan IN ('basic', 'plus')))"),
    ("closed_at IS NULL OR closed_at >= created_at",
     "CHECK (((closed_at IS NULL) OR (closed_at >= created_at)))",
     "((closed_at IS NULL) OR (closed_at >= created_at))"),
    ("age BETWEEN 18 AND 99", "CHECK (((age >= 18) AND (age <= 99)))", "(age BETWEEN 18 AND 99)"),
    ("length(email) <= 40", "CHECK ((length((email)::text) <= 40))", "(length(email) <= 40)"),
    ("x >= -5 AND -2 >= x",
     "CHECK (((x >= '-5'::integer) AND ('-2'::integer >= x)))",
     "((x >= CAST('-5' AS INTEGER)) AND (CAST('-2' AS INTEGER) >= x))"),
]


@pytest.mark.parametrize("written, postgres, duckdb", SAME_RULE)
def test_every_rendering_translates_to_the_same_rule(written, postgres, duckdb):
    expected = translate_check(written)
    assert expected.complete
    for rendering in (postgres, duckdb):
        got = translate_check(rendering)
        assert got.complete, rendering
        assert got.columns == expected.columns or _same_range(got, expected)
        assert got.pairs == expected.pairs


def _same_range(a, b):
    """BETWEEN and two bounds describe the same closed range."""
    strip = lambda rules: {c: {k: v for k, v in r.items() if not k.startswith("_")}
                           for c, r in rules.items()}
    return strip(a.columns) == strip(b.columns)


def test_shapes_are_read_as_declarations():
    t = translate_check("quantity > 0 AND 1 > discount AND status = 'open' AND note IS NOT NULL")
    assert t.complete
    assert t.columns["quantity"] == {"min": 0.0, "_strict_min": True}
    assert t.columns["discount"] == {"max": 1.0, "_strict_max": True}
    assert t.columns["status"] == {"choices": ["open"]}
    assert t.not_null == ["note"]


def test_a_pair_is_read_as_an_ordering():
    assert translate_check("ends_at > starts_at").pairs == [("ends_at", ">", "starts_at")]


@pytest.mark.parametrize("expression", [
    "code LIKE 'A%'", "a > 0 OR b > 0", "kind NOT IN ('x')", "lower(email) = email",
    "price <> 0",
])
def test_anything_else_is_left_unread_with_a_reason(expression):
    t = translate_check(expression)
    assert not t.complete
    assert "cannot translate" in t.reason


def test_a_partly_read_check_keeps_what_it_read_and_reports_the_rest():
    t = translate_check("qty > 0 AND code LIKE 'A%'")
    assert t.columns["qty"]["min"] == 0.0
    assert t.unread == ["code LIKE 'A%'"]


def test_quoted_identifiers_and_strings_with_commas():
    t = translate_check("\"Tier\" IN ('a, b', 'it''s')")
    assert t.columns["Tier"]["choices"] == ["a, b", "it's"]


def test_normalise_strips_only_what_the_database_added():
    assert normalise("CHECK ((length((email)::text) <= 40))") == "length(email) <= 40"


@pytest.mark.parametrize("expression", ["state IN ('CA')", "CHECK ((state IN ('CA')))",
                                        "state = ANY (ARRAY['CA'::text])", "n IN (3)"])
def test_a_one_item_list_keeps_its_parentheses(expression):
    t = translate_check(expression)
    assert t.complete, t.unread
    assert len(next(iter(t.columns.values()))["choices"]) == 1


def test_a_quoted_number_outside_a_range_comparison_stays_a_string():
    assert translate_check("code = '-5'").columns == {"code": {"choices": ["-5"]}}


@pytest.mark.parametrize("col_type", ["text", "date", "boolean"])
def test_a_numeric_bound_on_a_column_of_another_type_is_refused(col_type):
    with pytest.raises(EmptyRule, match="numeric bound"):
        apply_rules(Column(name="code", type=col_type), {"min": -5.0})
