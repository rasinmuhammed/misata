"""Rendering a bound rule to SQL: quoted identifiers, literal params, checked placeholders."""

from decimal import Decimal
from fractions import Fraction

import duckdb
import numpy as np
import pandas as pd
import pytest
import yaml

from misata.rules import Rule, RuleError, get_rule, load_pack
from misata.rules.render import RenderedRule, placeholder_problems, render
from misata.schema import JoinBinding, RuleBinding


def _rule(rule_id, roles, violations, **extra):
    return Rule.model_validate({
        "id": rule_id, "version": 1, "title": "t", "statement": "s",
        "roles": roles, "violations": violations, "fixtures": {}, **extra,
    })


CLAIM_ROLES = {
    "claims": {"kind": "table"},
    "paid": {"kind": "column", "table": "claims"},
    "claimed": {"kind": "column", "table": "claims"},
}

RULE = _rule("demo.paid_le_claimed", CLAIM_ROLES,
             "SELECT COUNT(*) FROM {claims} WHERE {paid} > {claimed}")

LIST_RULE = _rule(
    "demo.status_in",
    {"orders": {"kind": "table"}, "status": {"kind": "column", "table": "orders"}},
    "SELECT COUNT(*) FROM {orders} WHERE {status} IN ({$values})",
    params={"values": {"kind": "string_list"}},
)

WINDOW_RULE = _rule(
    "demo.resolved_within",
    {"tickets": {"kind": "table"},
     "opened": {"kind": "column", "table": "tickets"},
     "closed": {"kind": "column", "table": "tickets"}},
    "SELECT COUNT(*) FROM {tickets} WHERE {closed} > {opened} + {$window}",
    params={"window": {"kind": "window"}},
)

JOIN_RULE = _rule(
    "demo.within",
    {"claims": {"kind": "table"},
     "filed": {"kind": "column", "table": "claims"},
     "policies": {"kind": "table"},
     "start": {"kind": "column", "table": "policies"},
     "policy": {"kind": "join", "from": "claims", "to": "policies"}},
    "SELECT COUNT(*) FROM {claims} JOIN {policies} ON {policy} "
    "WHERE {claims.filed} < {policies.start}",
)

CLAIM_BINDING = {"claims": "claims", "paid": "amount_paid", "claimed": "amount_claimed"}


def binding(rule=None, **params):
    rule = rule or (WINDOW_RULE if "window" in params else LIST_RULE)
    roles = {name: name for name in rule.roles}
    return RuleBinding(rule=rule.id, roles=roles, params=params)


def test_roles_render_as_quoted_identifiers():
    out = render(RULE, RuleBinding(rule="demo.paid_le_claimed", roles=CLAIM_BINDING))
    assert isinstance(out, RenderedRule)
    assert out.violations_sql == ('SELECT COUNT(*) FROM main."claims" AS "claims" '
                                  'WHERE "amount_paid" > "amount_claimed"')
    assert out.exercised_sql == 'SELECT COUNT(*) FROM main."claims" AS "claims" WHERE TRUE'
    assert out.examples_sql is None
    assert out.invariant_id == "rule.demo.paid_le_claimed@1[claims]"
    assert out.table == "claims"
    assert out.tables == ("claims",)
    assert out.columns == (("claims", "amount_paid"), ("claims", "amount_claimed"))


def test_hostile_identifiers_render_quoted():
    out = render(RULE, RuleBinding(rule="demo.paid_le_claimed", roles={
        "claims": 'x"; DROP TABLE y; --', "paid": "a}b", "claimed": "it's"}))
    assert '"x""; DROP TABLE y; --"' in out.violations_sql
    assert '"a}b"' in out.violations_sql and '"it\'s"' in out.violations_sql
    con = duckdb.connect()
    con.execute('CREATE TABLE "x""; DROP TABLE y; --" ("a}b" INT, "it\'s" INT)')
    assert con.execute(out.violations_sql).fetchone()[0] == 0


def test_bound_names_that_look_like_placeholders_are_not_expanded():
    out = render(RULE, RuleBinding(rule="demo.paid_le_claimed",
                                   roles={"claims": "{paid}", "paid": "p", "claimed": "q"}))
    assert out.violations_sql == 'SELECT COUNT(*) FROM main."{paid}" AS "claims" WHERE "p" > "q"'


def test_string_params_are_literals():
    sql = render(LIST_RULE, binding(values=["O'Brien", "x"])).violations_sql
    assert "IN ('O''Brien', 'x')" in sql
    one = _rule("demo.one", LIST_RULE.model_dump()["roles"],
                "SELECT COUNT(*) FROM {orders} WHERE {status} = {$value}",
                params={"value": {"kind": "string"}})
    sql = render(one, binding(one, value="'; DROP TABLE t; --")).violations_sql
    assert sql.endswith("= '''; DROP TABLE t; --'")


@pytest.mark.parametrize("values", [[], "running", [1, 2], ["ok", None]],
                         ids=["empty", "bare-string", "numbers", "null"])
def test_string_list_params_must_be_non_empty_lists_of_strings(values):
    with pytest.raises(RuleError, match="demo.status_in@1.*values"):
        render(LIST_RULE, binding(values=values))


def test_window_param_rejects_text():
    assert "INTERVAL 24 HOUR" in render(WINDOW_RULE, binding(window="24h")).violations_sql
    assert "INTERVAL 30 MINUTE" in render(WINDOW_RULE, binding(window="30m")).violations_sql
    assert "INTERVAL 7 DAY" in render(WINDOW_RULE, binding(window="7d")).violations_sql
    assert "+ 24" in render(WINDOW_RULE, binding(window=24)).violations_sql
    assert "+ 1.5" in render(WINDOW_RULE, binding(window=1.5)).violations_sql
    with pytest.raises(RuleError, match="window"):
        render(WINDOW_RULE, binding(window="1 day; DROP TABLE t"))


@pytest.mark.parametrize("window", ["24h\n", "٢٤h", "24H", "h", "", True,
                                    float("nan"), float("inf"), None],
                         ids=["newline", "arabic-digits", "upper", "no-number", "empty", "bool",
                              "nan", "inf", "null"])
def test_window_param_refuses_anything_but_a_number_or_duration(window):
    with pytest.raises(RuleError, match="demo.resolved_within@1.*window"):
        render(WINDOW_RULE, binding(window=window))


NUMBER_RULE = _rule("demo.at_most", {"t": {"kind": "table"}, "c": {"kind": "column", "table": "t"}},
                    "SELECT COUNT(*) FROM {t} WHERE {c} > {$limit}",
                    params={"limit": {"kind": "number", "default": 10}})


def _count(sql, ddl, rows):
    con = duckdb.connect()
    con.execute(ddl)
    for row in rows:
        con.execute("INSERT INTO t VALUES (?)", [row])
    return con.execute(sql).fetchone()[0]


MINUS_RULE = _rule("demo.minus", {"t": {"kind": "table"}, "c": {"kind": "column", "table": "t"}},
                   "SELECT COUNT(*) FROM {t} WHERE {c} -{$n} > 100 AND {c} > 1000",
                   params={"n": {"kind": "number"}})


@pytest.mark.parametrize("n, literal", [(-5, "(-5)"), (-0.0, "(-0.0)"), (-2.5, "(-2.5)"),
                                        (5, "5"), (0.0, "0.0")])
def test_negative_numbers_are_parenthesised(n, literal):
    sql = render(MINUS_RULE, binding(MINUS_RULE, n=n)).violations_sql
    assert f"-{literal} > 100" in sql
    assert _count(sql, "CREATE TABLE t (c DOUBLE)", [200.0]) == 0


@pytest.mark.parametrize("window", [-3, -0.5, np.int64(-1)])
def test_negative_windows_are_refused(window):
    with pytest.raises(RuleError, match="demo.resolved_within@1.*window.*negative"):
        render(WINDOW_RULE, binding(window=window))


def test_a_zero_window_renders():
    assert render(WINDOW_RULE, binding(window=0)).violations_sql.endswith("+ 0")


def test_rule_windows_render_as_window_labels_render_them():
    from misata.windowlabels import window_sql

    for window in ("30m", "24h", "7d", 24, 1.5):
        assert render(WINDOW_RULE, binding(window=window)).violations_sql.endswith(
            f"+ {window_sql(window)}")


@pytest.mark.parametrize("value, literal", [
    (np.int64(7), "7"), (np.int32(-7), "(-7)"), (np.float32(1.5), "1.5"),
    (np.float64(-0.25), "(-0.25)"), (Fraction(1, 4), "0.25"),
], ids=["int64", "negative-int32", "float32", "negative-float64", "fraction"])
def test_numbers_of_any_numeric_type_render_as_plain_literals(value, literal):
    sql = render(NUMBER_RULE, binding(NUMBER_RULE, limit=value)).violations_sql
    assert sql.endswith(f"> {literal}")


def test_number_params_render_with_repr_and_fall_back_to_default():
    assert render(NUMBER_RULE, binding(NUMBER_RULE)).violations_sql.endswith("> 10")
    assert render(NUMBER_RULE, binding(NUMBER_RULE, limit=0.1)).violations_sql.endswith("> 0.1")


@pytest.mark.parametrize("limit", [True, np.True_, "10", float("nan"), float("-inf"),
                                   np.float32("nan"), Decimal(1), [1]],
                         ids=["bool", "numpy-bool", "text", "nan", "inf", "numpy-nan",
                              "decimal", "list"])
def test_number_params_refuse_non_numbers(limit):
    with pytest.raises(RuleError, match="demo.at_most@1.*limit"):
        render(NUMBER_RULE, binding(NUMBER_RULE, limit=limit))


def test_a_param_without_value_or_default_is_refused():
    with pytest.raises(RuleError, match="demo.status_in@1.*values"):
        render(LIST_RULE, binding())


def test_an_undeclared_param_is_refused():
    with pytest.raises(RuleError, match="demo.at_most@1.*colour"):
        render(NUMBER_RULE, binding(NUMBER_RULE, colour="red"))


JOIN_ROLES = {"claims": "claims", "policies": "policies", "filed": "filed_at",
              "start": "start_date", "policy": {"keys": [["policy_id", "policy_id"]]}}


def test_join_roles_render_qualified():
    out = render(JOIN_RULE, RuleBinding(rule="demo.within", roles=JOIN_ROLES))
    sql = out.violations_sql
    assert '"claims"."policy_id" = "policies"."policy_id"' in sql
    assert '"claims"."filed_at" < "policies"."start_date"' in sql
    assert out.tables == ("claims", "policies")
    assert out.columns == (("claims", "filed_at"), ("policies", "start_date"),
                           ("claims", "policy_id"), ("policies", "policy_id"))


def test_composite_joins_are_conjunctions():
    roles = dict(JOIN_ROLES, policy=JoinBinding(keys=[("a", "x"), ("b", "y")]))
    sql = render(JOIN_RULE, RuleBinding(rule="demo.within", roles=roles)).violations_sql
    assert '"claims"."a" = "policies"."x" AND "claims"."b" = "policies"."y"' in sql


def test_join_bindings_read_from_yaml():
    raw = yaml.safe_load("rule: demo.within\nroles: {policy: {keys: [[policy_id, policy_id]]}}")
    join = RuleBinding.model_validate(raw).roles["policy"]
    assert join == JoinBinding(keys=[("policy_id", "policy_id")])


def test_join_bindings_take_keys_not_on():
    with pytest.raises(ValueError):
        JoinBinding.model_validate({"on": [["a", "b"]]})


def test_tables_are_aliased_to_their_roles():
    out = render(JOIN_RULE, RuleBinding(rule="demo.within", roles={
        "claims": "c", "policies": "p", "filed": "f", "start": "s",
        "policy": {"keys": [["pid", "pid"]]}}))
    assert out.violations_sql == (
        'SELECT COUNT(*) FROM main."c" AS "claims" JOIN main."p" AS "policies" '
        'ON "claims"."pid" = "policies"."pid" WHERE "claims"."f" < "policies"."s"')
    assert out.tables == ("c", "p")
    assert out.columns == (("c", "f"), ("p", "s"), ("c", "pid"), ("p", "pid"))


SELF_JOIN_RULE = _rule(
    "demo.hired_after_manager",
    {"employees": {"kind": "table"},
     "hired": {"kind": "column", "table": "employees"},
     "managers": {"kind": "table"},
     "manager_hired": {"kind": "column", "table": "managers"},
     "manager": {"kind": "join", "from": "employees", "to": "managers"}},
    "SELECT COUNT(*) FROM {employees} JOIN {managers} ON {manager} "
    "WHERE {employees.hired} < {managers.manager_hired}",
)


def test_two_roles_bound_to_one_table_render_a_self_join():
    out = render(SELF_JOIN_RULE, RuleBinding(rule="demo.hired_after_manager", roles={
        "employees": "staff", "managers": "staff", "hired": "hired_on",
        "manager_hired": "hired_on", "manager": {"keys": [["manager_id", "id"]]}}))
    assert 'main."staff" AS "employees" JOIN main."staff" AS "managers"' in out.violations_sql
    assert out.tables == ("staff",)
    con = duckdb.connect()
    con.execute("CREATE TABLE staff (id INT, manager_id INT, hired_on INT)")
    con.execute("INSERT INTO staff VALUES (1, NULL, 10), (2, 1, 20), (3, 1, 5), (4, 2, 15)")
    assert con.execute(out.violations_sql).fetchone()[0] == 2
    assert con.execute(out.exercised_sql).fetchone()[0] == 4


def test_a_join_needs_at_least_one_column_pair():
    with pytest.raises(ValueError):
        JoinBinding(keys=[])


@pytest.mark.parametrize("role, value, message", [
    ("policy", "policy_id", "join role 'policy'"),
    ("claims", {"keys": [["a", "b"]]}, "table role 'claims'"),
    ("filed", "", "filed"),
], ids=["join-as-name", "table-as-join", "empty-name"])
def test_role_bindings_must_fit_the_role_kind(role, value, message):
    roles = dict(JOIN_ROLES, **{role: value})
    with pytest.raises(RuleError, match=f"demo.within@1.*{message}"):
        render(JOIN_RULE, RuleBinding(rule="demo.within", roles=roles))


def test_unbound_role_and_version_mismatch_are_named():
    roles = {k: v for k, v in CLAIM_BINDING.items() if k != "claimed"}
    with pytest.raises(RuleError, match="demo.paid_le_claimed@1.*claimed"):
        render(RULE, RuleBinding(rule="demo.paid_le_claimed", roles=roles))
    with pytest.raises(RuleError, match="demo.paid_le_claimed@1.*version 2"):
        render(RULE, RuleBinding(rule="demo.paid_le_claimed", version=2, roles=CLAIM_BINDING))
    assert render(RULE, RuleBinding(rule="demo.paid_le_claimed", version=1, roles=CLAIM_BINDING))


def test_unknown_role_and_other_rule_are_named():
    with pytest.raises(RuleError, match="demo.paid_le_claimed@1.*ghost"):
        render(RULE, RuleBinding(rule="demo.paid_le_claimed", roles=dict(CLAIM_BINDING, ghost="g")))
    with pytest.raises(RuleError, match="demo.other.*demo.paid_le_claimed"):
        render(RULE, RuleBinding(rule="demo.other", roles=CLAIM_BINDING))


def test_applies_when_filters_exercised_and_is_parenthesised():
    rule = _rule("demo.guarded", CLAIM_ROLES,
                 "SELECT COUNT(*) FROM {claims} WHERE {applies_when} AND {paid} > {claimed}",
                 applies_when="{paid} IS NULL OR {claimed} > 0",
                 examples="SELECT * FROM {claims} WHERE {applies_when}")
    out = render(rule, RuleBinding(rule="demo.guarded", roles=CLAIM_BINDING))
    guard = '("amount_paid" IS NULL OR "amount_claimed" > 0)'
    assert out.violations_sql == (f'SELECT COUNT(*) FROM main."claims" AS "claims" WHERE {guard} '
                                  'AND "amount_paid" > "amount_claimed"')
    assert out.exercised_sql == f'SELECT COUNT(*) FROM main."claims" AS "claims" WHERE {guard}'
    assert out.examples_sql == f'SELECT * FROM main."claims" AS "claims" WHERE {guard}'


def test_default_exercised_counts_the_subject_table():
    rule = _rule("demo.subject", JOIN_RULE.model_dump(by_alias=True)["roles"],
                 JOIN_RULE.violations, subject="policies")
    out = render(rule, RuleBinding(rule="demo.subject", roles=JOIN_ROLES))
    assert out.exercised_sql == 'SELECT COUNT(*) FROM main."policies" AS "policies" WHERE TRUE'
    assert out.invariant_id == "rule.demo.subject@1[policies]"


@pytest.mark.parametrize("sql, placeholder", [
    ("SELECT COUNT(*) FROM {claims} WHERE {nope}", "{nope}"),
    ("SELECT COUNT(*) FROM {claims} WHERE {$missing} > 0", "{$missing}"),
    ("SELECT COUNT(*) FROM {claims} WHERE {paid.claimed} > 0", "{paid.claimed}"),
    ("SELECT COUNT(*) FROM {claims} WHERE {claims.nope} > 0", "{claims.nope}"),
    ("SELECT COUNT(*) FROM {claims} WHERE {claims.claims} > 0", "{claims.claims}"),
    ("SELECT {claims}.* FROM {claims}", "{claims}"),
], ids=["unknown-role", "unknown-param", "column-as-table", "unknown-column", "table-as-column",
        "table-as-qualifier"])
def test_unknown_placeholder_is_a_pack_error(sql, placeholder):
    problems = placeholder_problems(_rule("demo.bad", CLAIM_ROLES, sql))
    assert len(problems) == 1 and placeholder in problems[0] and "violations" in problems[0]
    with pytest.raises(RuleError, match="placeholder"):
        render(_rule("demo.bad", CLAIM_ROLES, sql),
               RuleBinding(rule="demo.bad", roles=CLAIM_BINDING))


def test_qualified_column_must_belong_to_its_table():
    sql = "SELECT COUNT(*) FROM {claims} JOIN {policies} ON {policy} WHERE {claims.start} > 0"
    problems = placeholder_problems(_rule("demo.bad", JOIN_RULE.model_dump(by_alias=True)["roles"],
                                          sql))
    assert problems and "{claims.start}" in problems[0]


def test_applies_when_cannot_refer_to_itself():
    rule = _rule("demo.loop", CLAIM_ROLES, "SELECT COUNT(*) FROM {claims} WHERE {applies_when}",
                 applies_when="{applies_when} AND {paid} > 0")
    problems = placeholder_problems(rule)
    assert len(problems) == 1 and "applies_when" in problems[0]
    assert placeholder_problems(RULE) == []


def test_packs_refuse_unknown_placeholders(tmp_path):
    from test_rules_model import PACK

    path = tmp_path / "demo.yaml"
    path.write_text(PACK.replace("WHERE {paid} > {claimed}", "WHERE {paid} > {nope}"))
    with pytest.raises(RuleError, match=r"demo.paid_le_claimed.*\{nope\}"):
        load_pack(path)


@pytest.mark.parametrize("rule_id", ["insurance.paid_le_claimed", "insurance.resolved_after_filed",
                                     "insurance.filed_within_policy"])
@pytest.mark.parametrize("which", ["positive", "negative"])
def test_insurance_rules_count_their_fixture_violations(rule_id, which):
    rule = get_rule(rule_id)
    fixture = rule.fixtures[which]
    out = render(rule, RuleBinding(rule=rule_id, roles=fixture.roles, params=fixture.params))
    con = duckdb.connect()
    for name, rows in fixture.tables.items():
        frame = pd.DataFrame(rows)  # noqa: F841
        con.execute(f"CREATE TABLE {name} AS SELECT * FROM frame")
    assert con.execute(out.violations_sql).fetchone()[0] == fixture.violations
    assert con.execute(out.exercised_sql).fetchone()[0] > 0
    assert len(con.execute(out.examples_sql).fetchall()) == fixture.violations


CHOICE_RULE = _rule(
    "demo.unit", {"t": {"kind": "table"}, "c": {"kind": "column", "table": "t"}},
    "SELECT COUNT(*) FROM {t} WHERE {c} = {$unit}",
    params={"unit": {"kind": "string", "default": "day", "choices": ["day", "month"]}},
)


def test_a_param_outside_its_choices_is_refused():
    roles = {"t": "t", "c": "c"}
    assert "'month'" in render(CHOICE_RULE, RuleBinding(rule="demo.unit", roles=roles,
                                                         params={"unit": "month"})).violations_sql
    with pytest.raises(RuleError, match="demo.unit@1.*unit.*'week'.*day, month"):
        render(CHOICE_RULE, RuleBinding(rule="demo.unit", roles=roles, params={"unit": "week"}))


def test_a_default_outside_the_choices_is_refused():
    with pytest.raises(ValueError, match="default.*choices"):
        _rule("demo.unit", {"t": {"kind": "table"}}, "SELECT 0 FROM {t}",
              params={"unit": {"kind": "string", "default": "week", "choices": ["day"]}})


TYPED_ROLES = {
    "claims": {"kind": "table"},
    "paid": {"kind": "column", "table": "claims", "type": "numeric"},
    "claimed": {"kind": "column", "table": "claims", "type": "numeric"},
    "filed": {"kind": "column", "table": "claims", "type": "temporal"},
    "note": {"kind": "column", "table": "claims"},
}
TYPED_RULE = _rule("demo.typed", TYPED_ROLES,
                   "SELECT COUNT(*) FROM {claims} WHERE {paid} > {claimed} AND {filed} IS NOT NULL")


def test_typed_columns_are_read_as_their_declared_types():
    roles = {"claims": "c", "paid": "p", "claimed": "p", "filed": "f", "note": "n"}
    out = render(TYPED_RULE, RuleBinding(rule="demo.typed", roles=roles))
    unconverted = " OR ".join(
        f'("{c}" IS NOT NULL '
        f'AND TRIM(CAST("{c}" AS VARCHAR)) <> \'\' AND (TRY_CAST("{c}" AS {t}) IS NULL))'
        for c, t in (("p", "DOUBLE"), ("f", "TIMESTAMP")))
    assert out.violations_sql == (
        'SELECT COALESCE((SELECT COUNT(*) FROM (SELECT * REPLACE (TRY_CAST("p" AS DOUBLE) AS "p", '
        'TRY_CAST("f" AS TIMESTAMP) AS "f") FROM (SELECT * FROM main."c" WHERE NOT ('
        + unconverted + '))) AS "claims" '
        'WHERE "p" > "p" AND "f" IS NOT NULL), 0) + '
        '(SELECT COUNT(*) FROM main."c" WHERE ' + unconverted + ')')
    assert [(c.table, c.column, c.sql_type) for c in out.conversions] == [
        ("c", "p", "DOUBLE"), ("c", "f", "TIMESTAMP")]
    assert all(c.sql_type != "VARCHAR" for c in out.conversions)


def _typed_claims(rows):
    con = duckdb.connect()
    con.execute("CREATE TABLE c (p VARCHAR, q VARCHAR, f VARCHAR, n VARCHAR)")
    con.executemany("INSERT INTO c VALUES (?, ?, ?, ?)", rows)
    roles = {"claims": "c", "paid": "p", "claimed": "q", "filed": "f", "note": "n"}
    return con, render(TYPED_RULE, RuleBinding(rule="demo.typed", roles=roles))


def test_typed_columns_compare_as_values_whatever_the_stored_type():
    con, out = _typed_claims([("10", "9", None, "x"), ("2", "9", "2024-01-01", "y")])
    assert con.execute(out.violations_sql).fetchone()[0] == 0
    con.execute("UPDATE c SET f = '2024-02-01' WHERE p = '10'")
    assert con.execute(out.violations_sql).fetchone()[0] == 1


def test_values_that_do_not_convert_are_violations_and_exercise_the_rule():
    con, out = _typed_claims([("abc", "9", "2024-01-01", "not a date"),
                              ("1", "9", "2024-13-40", "x"), ("", "9", None, " ")])
    assert con.execute(out.violations_sql).fetchone()[0] == 2
    # Each row is counted once: the two rows holding a value that does not
    # convert by the conversion term, the blank one by the rule itself.
    assert con.execute(out.exercised_sql).fetchone()[0] == 3
    counts = [con.execute(c.count_sql).fetchone()[0] for c in out.conversions]
    assert counts == [1, 0, 1]
    assert out.conversions[0].reason(1) == "1 value of c.p is not DOUBLE"
    assert out.conversions[2].reason(3) == "3 values of c.f are not TIMESTAMP"


UNCONVERTED_RULE = _rule(
    "demo.unconverted", TYPED_ROLES,
    "SELECT COUNT(*) FROM {claims} WHERE NOT EXISTS (SELECT 1 FROM {unconverted:claims})")


def test_the_unconverted_rows_of_a_table_render_typed_under_its_role():
    roles = {"claims": "c", "paid": "p", "claimed": "p", "filed": "f", "note": "n"}
    out = render(UNCONVERTED_RULE, RuleBinding(rule="demo.unconverted", roles=roles))
    unconverted = " OR ".join(
        f'("{c}" IS NOT NULL '
        f'AND TRIM(CAST("{c}" AS VARCHAR)) <> \'\' AND (TRY_CAST("{c}" AS {t}) IS NULL))'
        for c, t in (("p", "DOUBLE"), ("f", "TIMESTAMP")))
    typed = 'SELECT * REPLACE (TRY_CAST("p" AS DOUBLE) AS "p", TRY_CAST("f" AS TIMESTAMP) AS "f")'
    assert out.violations_sql.startswith(
        f'SELECT COALESCE((SELECT COUNT(*) FROM ({typed} FROM (SELECT * FROM main."c" WHERE NOT ('
        f'{unconverted}))) AS "claims" WHERE NOT EXISTS (SELECT 1 FROM ({typed} FROM '
        f'(SELECT * FROM main."c" WHERE {unconverted})) AS "claims")), 0)')


def test_a_table_with_no_typed_column_has_no_unconverted_rows():
    rule = _rule("demo.none", CLAIM_ROLES,
                 "SELECT COUNT(*) FROM {unconverted:claims}")
    out = render(rule, RuleBinding(rule="demo.none", roles={
        "claims": "c", "paid": "p", "claimed": "q"}))
    assert out.violations_sql == 'SELECT COUNT(*) FROM (SELECT * FROM main."c" WHERE FALSE) AS "claims"'
    con = duckdb.connect()
    con.execute("CREATE TABLE c AS SELECT 1 AS p, 2 AS q")
    assert con.execute(out.violations_sql).fetchone() == (0,)


def test_a_hostile_name_is_not_read_as_an_unconverted_placeholder():
    roles = {"claims": "{unconverted:claims}", "paid": "p", "claimed": "q"}
    out = render(_rule("demo.none", CLAIM_ROLES, "SELECT COUNT(*) FROM {claims}"),
                 RuleBinding(rule="demo.none", roles=roles))
    assert out.violations_sql == 'SELECT COUNT(*) FROM main."{unconverted:claims}" AS "claims"'


@pytest.mark.parametrize("sql,problem", [
    ("SELECT COUNT(*) FROM {unconverted:nothing}", "names no declared table role"),
    ("SELECT COUNT(*) FROM {unconverted:paid}", "names no declared table role"),
])
def test_an_unconverted_placeholder_names_a_table_role(sql, problem):
    rule = _rule("demo.bad", CLAIM_ROLES, sql)
    assert any(problem in line for line in placeholder_problems(rule))


# --------------------------------------------------------------------------- #
# Bound tables named like a rule's own common table expressions
# --------------------------------------------------------------------------- #

_CTE = __import__("re").compile(r"(?i)(?:\bWITH|,)\s+(?:RECURSIVE\s+)?([A-Za-z_][A-Za-z0-9_]*)\s+AS\s*\(")


def _cte_names(rule):
    sql = " ".join(text for text in (rule.violations, rule.exercised, rule.examples) if text)
    return sorted({name.lower() for name in _CTE.findall(sql)})


def _renamed_fixture(rule, which, old, new):
    """The rule's fixture with table ``old`` bound and stored as ``new``."""
    from misata.rules.model import RuleFixture

    fixture = rule.fixtures[which]
    table_roles = {role for role, spec in rule.roles.items() if spec.kind == "table"}
    roles = {role: (new if role in table_roles and value == old else value)
             for role, value in fixture.roles.items()}
    tables = {(new if name == old else name): rows for name, rows in fixture.tables.items()}
    return RuleFixture.model_validate({**fixture.model_dump(), "roles": roles, "tables": tables})


def _shadow_cases():
    from misata.rules.loader import builtin_packs

    for pack in builtin_packs().values():
        for rule in pack.rules:
            names = _cte_names(rule)
            tables = sorted({value for role, value in rule.fixtures["negative"].roles.items()
                             if rule.roles[role].kind == "table"})
            for table in tables:
                for name in names:
                    if name not in {t.lower() for t in tables}:
                        yield pytest.param(rule.key, table, name, id=f"{rule.key}:{table}->{name}")


@pytest.mark.parametrize("key,table,name", list(_shadow_cases()))
def test_a_bound_table_named_like_a_cte_is_not_shadowed(key, table, name):
    from misata.rules.evaluate import connect_frames, evaluate_rule
    from misata.rules.evaluate import _fixture_binding, _fixture_frames

    rule_id, version = key.split("@")
    rule = get_rule(rule_id, int(version))
    for which in ("positive", "negative"):
        fixture = _renamed_fixture(rule, which, table, name)
        con = connect_frames(_fixture_frames(rule, fixture))
        try:
            outcome = evaluate_rule(con, rule, _fixture_binding(rule, fixture))
        finally:
            con.close()
        assert outcome.status != "not_exercised", outcome.reason
        assert outcome.violations == rule.fixtures[which].violations, which


def test_some_shipped_rule_has_tables_to_shadow():
    assert len(list(_shadow_cases())) >= 8


def test_a_folder_table_named_like_a_cte_checks_and_attests(tmp_path):
    """Files read by the verifier's own connection resolve past the rule's CTEs too."""
    import subprocess
    import sys

    from misata.rules.check import check

    rule = get_rule("accounting.statement_totals_match")
    (name,) = [n for n in _cte_names(rule) if n == "flows"]
    tables = sorted({value for role, value in rule.fixtures["negative"].roles.items()
                     if rule.roles[role].kind == "table"})
    for table in tables:
        fixture = _renamed_fixture(rule, "negative", table, name)
        folder = tmp_path / table
        folder.mkdir()
        for stored, rows in fixture.tables.items():
            pd.DataFrame.from_records(rows).to_csv(folder / f"{stored}.csv", index=False)
        binding = {"rule": rule.id, "roles": fixture.roles, "params": fixture.params}
        report = check(folder, [binding], attest=True)
        (outcome,) = report.outcomes
        assert outcome.violations == fixture.violations, table
        done = subprocess.run([sys.executable, str(folder / "verify.py")], capture_output=True,
                              text=True, check=False)
        assert done.returncode == 1 and "FAIL  rule.accounting" in done.stdout, done.stdout
