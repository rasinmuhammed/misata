"""Domain templates hold the rules of their domain by construction and certify them by name."""

from __future__ import annotations

import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import misata
from misata.attestation import attest
from misata.exceptions import ConformanceWarning
from misata.feasibility import InfeasibleSchema
from chunking_support import chunked

INSURANCE_RULES = ["insurance.filed_within_policy", "insurance.paid_le_claimed",
                   "insurance.resolved_after_filed"]


def _after_only(kind: str) -> dict:
    return {
        "__seed__": 42,
        "t": {
            "__rows__": 500,
            "id": {"type": "int", "unique": True},
            "filed_at": {"type": kind, "start": "2018-01-01", "end": "2024-12-31"},
            "resolved_at": {"type": kind, "after_column": "filed_at",
                            "min_delta_days": 7, "max_delta_days": 180},
        },
    }


def _write(tables: dict, directory: Path) -> Path:
    for name, frame in tables.items():
        frame.to_parquet(directory / f"{name}.parquet", index=False)
    return directory


def _insurance(seed: int) -> tuple[misata.SchemaConfig, dict]:
    config = misata.parse("an insurance company with 2k claims")
    config.seed = seed
    return config, misata.generate_from_schema(config)


@pytest.mark.parametrize("kind", ["date", "datetime"])
def test_after_column_holds_on_its_own(kind):
    df = misata.generate_from_schema(misata.compat.from_dict_schema(_after_only(kind)))["t"]
    filed, resolved = pd.to_datetime(df.filed_at), pd.to_datetime(df.resolved_at)
    gap = resolved - filed
    assert (resolved < filed).sum() == 0
    assert gap.min() >= pd.Timedelta(days=7) - pd.Timedelta(days=1)
    assert gap.max() <= pd.Timedelta(days=181)


@pytest.mark.parametrize("kind", ["date", "datetime"])
def test_after_column_keeps_its_gap_when_the_row_moves_after_its_parent(kind):
    schema = _after_only(kind)
    schema["p"] = {"__rows__": 200, "id": {"type": "int", "unique": True},
                   "start_date": {"type": "date", "start": "2015-01-01", "end": "2024-12-31"}}
    schema["t"]["p_id"] = {"type": "foreign_key", "references": "p.id"}
    df = misata.generate_from_schema(misata.compat.from_dict_schema(schema))["t"]
    gap = pd.to_datetime(df.resolved_at) - pd.to_datetime(df.filed_at)
    assert gap.min() >= pd.Timedelta(days=7) and gap.max() <= pd.Timedelta(days=180)


@pytest.mark.parametrize("follow", ["after_column", "relative_to"])
@pytest.mark.parametrize(("low", "high"), [(1, 1), (1, 2), (0, 3)])
def test_a_date_after_a_moment_is_its_base_s_day_plus_the_declared_gap(follow, low, high):
    schema = {
        "__seed__": 3,
        "p": {"__rows__": 300, "id": {"type": "int", "unique": True},
              "at": {"type": "datetime", "start": "2024-01-01", "end": "2024-06-30"}},
        "t": {"__rows__": 3000, "id": {"type": "int", "unique": True},
              "p_id": {"type": "foreign_key", "references": "p.id"},
              "at": {"type": "datetime", "start": "2024-01-01", "end": "2024-06-30"},
              "on": {"type": "date", "min_delta_days": low}},
    }
    if follow == "after_column":
        schema["t"]["on"].update(after_column="at", max_delta_days=high)
    else:
        schema["t"]["on"].update(relative_to="p.at", max_delta_days=high)
    tables = misata.generate_from_schema(misata.compat.from_dict_schema(schema))
    t = tables["t"]
    base = (pd.to_datetime(t["at"]) if follow == "after_column"
            else pd.to_datetime(t.p_id.map(tables["p"].set_index("id")["at"])))
    on = pd.to_datetime(t["on"])
    assert (on == on.dt.normalize()).all()
    assert set((on - base.dt.normalize()).dt.days) == set(range(low, high + 1))


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_a_date_keeps_its_calendar_gap_when_containment_moves_its_base(seed):
    spec = {"name": "c", "seed": seed, "tables": {
        "p": {"rows": 200, "columns": {
            "pid": {"type": "int", "unique": True, "min": 1, "max": 200},
            "start_at": {"type": "datetime", "start": "2024-01-01", "end": "2024-06-30"},
            "end_at": {"type": "datetime", "after_column": "start_at",
                       "min_delta_days": 2, "max_delta_days": 5}}},
        "c": {"rows": 2000, "columns": {
            "cid": {"type": "int", "unique": True, "min": 1, "max": 2000},
            "pid": {"type": "foreign_key"},
            "at": {"type": "datetime", "start": "2024-01-01", "end": "2024-07-10"},
            "on": {"type": "date", "after_column": "at",
                   "min_delta_days": 1, "max_delta_days": 1}}}},
        "relationships": [{"parent_table": "p", "child_table": "c", "parent_key": "pid",
                           "child_key": "pid", "parent_time": "start_at",
                           "parent_end": "end_at", "child_time": "at"}]}
    child = misata.generate_from_schema(misata.compat.from_dict_schema(spec))["c"]
    gap = pd.to_datetime(child["on"]) - pd.to_datetime(child["at"]).dt.normalize()
    assert (gap == pd.Timedelta(days=1)).all()


def test_travel_dates_follow_their_booking_by_at_least_a_day():
    tables = misata.generate("a travel company", seed=42)
    booked, travel = (pd.to_datetime(tables["bookings"][c]) for c in ("booked_at", "travel_date"))
    assert (travel - booked.dt.normalize()).min() >= pd.Timedelta(days=1)


@pytest.mark.parametrize("kind", ["date", "datetime"])
def test_latest_bounds_a_time_after_a_column_of_its_row(kind):
    schema = _after_only(kind)
    schema["t"]["resolved_at"]["latest"] = "2024-06-30"
    schema["t"]["filed_at"]["end"] = "2024-06-29"
    df = misata.generate_from_schema(misata.compat.from_dict_schema(schema))["t"]
    filed, resolved = pd.to_datetime(df.filed_at), pd.to_datetime(df.resolved_at)
    assert resolved.max() <= pd.Timestamp("2024-06-30") and (resolved >= filed).all()
    settled = filed < pd.Timestamp("2024-06-30") - pd.Timedelta(days=181)
    assert ((resolved - filed)[settled] >= pd.Timedelta(days=7)).all()


@pytest.mark.parametrize(("sentence", "table", "columns"), [
    ("an edtech platform", "enrollments", ["completed_at"]),
    ("a travel company", "bookings", ["travel_date"]),
    ("a streaming service", "subscribers", ["last_active_at", "churned_at"]),
])
def test_template_gaps_stay_inside_the_template_window(sentence, table, columns):
    with warnings.catch_warnings():
        warnings.simplefilter("error", ConformanceWarning)
        frame = misata.generate(sentence, seed=42)[table]
    for column in columns:
        assert pd.to_datetime(frame[column]).max() <= pd.Timestamp("2024-12-31 23:59:59"), column


@pytest.mark.parametrize(("sentence", "table", "column", "base", "low"), [
    ("an edtech platform", "enrollments", "completed_at", "enrolled_at", 7),
    ("a travel company", "bookings", "travel_date", "booked_at", 1),
    ("a streaming service", "subscribers", "churned_at", "signup_at", 30),
])
def test_template_gaps_keep_their_declared_minimum(sentence, table, column, base, low):
    frame = misata.generate(sentence, seed=42)[table]
    after, before = pd.to_datetime(frame[column]), pd.to_datetime(frame[base])
    if column == "travel_date":
        before = before.dt.normalize()
    assert ((after - before).dropna() >= pd.Timedelta(days=low)).all()


def test_a_derived_timestamp_keeps_a_time_of_day_of_its_own():
    df = misata.generate_from_schema(misata.compat.from_dict_schema(_after_only("datetime")))["t"]
    filed, resolved = pd.to_datetime(df.filed_at), pd.to_datetime(df.resolved_at)
    assert (resolved.dt.time != filed.dt.time).mean() > 0.9
    assert resolved.dt.hour.nunique() > 12


@pytest.mark.parametrize("seed", [42, 7])
def test_insurance_template_holds_and_certifies_its_rules(tmp_path, seed):
    config, tables = _insurance(seed)
    c, p = tables["claims"], tables["policies"]
    assert (c.amount_paid > c.amount_claimed).sum() == 0
    assert (pd.to_datetime(c.resolved_at) < pd.to_datetime(c.filed_at)).sum() == 0
    joined = c.merge(p[["policy_id", "start_date", "end_date"]], on="policy_id")
    filed = pd.to_datetime(joined.filed_at)
    assert (filed < pd.to_datetime(joined.start_date)).sum() == 0
    assert (filed.dt.normalize() > pd.to_datetime(joined.end_date)).sum() == 0
    result = attest(_write(tables, tmp_path), config)
    assert result.passed
    assert sorted(r["rule"] for r in result.rules) == INSURANCE_RULES
    assert all(r["status"] == "passed" for r in result.rules)
    assert {r["source"] for r in result.rules} == {"template"}


def test_insurance_settlements_are_a_share_of_the_claim_without_a_pile_up_at_it():
    _, tables = _insurance(42)
    c = tables["claims"]
    paid = c.dropna(subset=["amount_paid"])
    ratio = paid.amount_paid / paid.amount_claimed
    assert 0.75 < ratio.mean() < 0.85
    assert (np.isclose(paid.amount_paid, paid.amount_claimed)).mean() < 0.01
    assert c.loc[c.status.isin(["under_review", "denied", "withdrawn"]), "amount_paid"].isna().all()


def test_the_insurance_sentence_attests_its_rules_by_name(tmp_path):
    sentence = "an insurance company with 2k claims"
    result = misata.generate(sentence, seed=42)
    attested = attest(_write(dict(result), tmp_path), misata.parse(sentence), write=False)
    assert attested.passed
    assert sorted(r["rule"] for r in attested.rules) == INSURANCE_RULES
    assert "claims.amount_paid: lognormal" not in result.report.summary()


def _contained(kind: str, seed: int) -> dict:
    return {
        "name": "contained", "seed": seed,
        "tables": {
            "policies": {"rows": 100, "columns": {
                "policy_id": {"type": "int", "unique": True, "min": 1, "max": 100},
                "start_date": {"type": "date", "start": "2020-01-01", "end": "2023-12-31"},
                "end_date": {"type": "date", "after_column": "start_date",
                             "min_delta_days": 90, "max_delta_days": 365}}},
            "claims": {"rows": 1000, "columns": {
                "claim_id": {"type": "int", "unique": True, "min": 1, "max": 1000},
                "policy_id": {"type": "int"},
                "filed_at": {"type": kind, "start": "2018-01-01", "end": "2025-12-31"},
                "resolved_at": {"type": kind, "after_column": "filed_at",
                                "min_delta_days": 7, "max_delta_days": 30}}}},
        "relationships": [{"parent_table": "policies", "child_table": "claims",
                           "parent_key": "policy_id", "child_key": "policy_id",
                           "parent_time": "start_date", "parent_end": "end_date",
                           "child_time": "filed_at"}],
    }


@pytest.mark.parametrize("kind", ["date", "datetime"])
def test_a_contained_time_carries_its_declared_followers(kind):
    config = misata.compat.from_dict_schema(_contained(kind, 3))
    tables = misata.generate_from_schema(config)
    c, p = tables["claims"], tables["policies"]
    joined = c.merge(p, on="policy_id")
    filed = pd.to_datetime(joined.filed_at)
    assert (filed < pd.to_datetime(joined.start_date)).sum() == 0
    assert (filed.dt.normalize() > pd.to_datetime(joined.end_date)).sum() == 0
    gap = pd.to_datetime(c.resolved_at) - pd.to_datetime(c.filed_at)
    assert gap.min() >= pd.Timedelta(days=7) and gap.max() <= pd.Timedelta(days=30)
    again = misata.generate_from_schema(misata.compat.from_dict_schema(_contained(kind, 3)))
    assert misata.fingerprint(again)["__all__"] == misata.fingerprint(tables)["__all__"]


@pytest.mark.parametrize("seed", [42, 7])
def test_insurance_resolutions_keep_their_declared_gap(seed):
    _, tables = _insurance(seed)
    c = tables["claims"].dropna(subset=["resolved_at"])
    gap = pd.to_datetime(c.resolved_at) - pd.to_datetime(c.filed_at)
    assert gap.min() >= pd.Timedelta(days=7) and gap.max() <= pd.Timedelta(days=180)


@pytest.mark.parametrize("seed", [42, 7])
def test_insurance_customers_join_within_the_data_window(seed):
    _, tables = _insurance(seed)
    since = pd.to_datetime(tables["customers"].customer_since)
    born = pd.to_datetime(tables["customers"].date_of_birth)
    assert since.max() <= pd.Timestamp("2024-12-31")
    assert ((since - born).dt.days >= 18 * 365).all()


def _uniform_probe(seed: int) -> dict:
    return {
        "name": "probe", "seed": seed,
        "tables": {
            "policies": {"rows": 3000, "columns": {
                "policy_id": {"type": "int", "unique": True, "min": 1, "max": 3000},
                "start_date": {"type": "date", "start": "2015-01-01", "end": "2024-12-31"},
                "end_date": {"type": "date", "after_column": "start_date",
                             "min_delta_days": 365, "max_delta_days": 1825}}},
            "claims": {"rows": 5000, "columns": {
                "claim_id": {"type": "int", "unique": True, "min": 1, "max": 5000},
                "policy_id": {"type": "int"},
                "filed_at": {"type": "datetime", "start": "2016-01-01", "end": "2024-12-31"}}}},
        "relationships": [{"parent_table": "policies", "child_table": "claims",
                           "parent_key": "policy_id", "child_key": "policy_id",
                           "parent_time": "start_date", "parent_end": "end_date",
                           "child_time": "filed_at"}],
    }


@pytest.mark.parametrize("seed", [42, 7])
def test_a_contained_time_keeps_its_declared_distribution(seed):
    tables = misata.generate_from_schema(misata.compat.from_dict_schema(_uniform_probe(seed)))
    c, p = tables["claims"], tables["policies"]
    per_year = pd.to_datetime(c.filed_at).dt.year.value_counts()
    assert set(per_year.index) == set(range(2016, 2025))
    assert per_year.max() / per_year.min() < 1.25
    joined = c.merge(p, on="policy_id")
    filed = pd.to_datetime(joined.filed_at)
    assert (filed < pd.to_datetime(joined.start_date)).sum() == 0
    assert (filed.dt.normalize() > pd.to_datetime(joined.end_date)).sum() == 0


@pytest.mark.parametrize("seed", [42, 7])
def test_insurance_claims_per_year_track_policies_in_force(seed):
    _, tables = _insurance(seed)
    filed = pd.to_datetime(tables["claims"].filed_at)
    start = pd.to_datetime(tables["policies"].start_date)
    end = pd.to_datetime(tables["policies"].end_date)
    years = range(2017, 2025)
    rate = [(filed.dt.year == y).sum()
            / ((start <= pd.Timestamp(f"{y}-07-01")) & (end >= pd.Timestamp(f"{y}-07-01"))).sum()
            for y in years]
    assert max(rate) / min(rate) < 1.6


def test_a_key_reached_through_another_table_follows_that_key():
    schema = {
        "name": "hop", "seed": 11,
        "tables": {
            "users": {"rows": 200, "columns": {
                "user_id": {"type": "int", "unique": True, "min": 1, "max": 200},
                "created_at": {"type": "datetime", "start": "2023-01-01", "end": "2023-12-31"}}},
            "orders": {"rows": 300, "columns": {
                "order_id": {"type": "int", "unique": True, "min": 1, "max": 300},
                "ordered_at": {"type": "datetime", "start": "2023-06-01", "end": "2024-06-30"}}},
            "lines": {"rows": 1000, "columns": {
                "line_id": {"type": "int", "unique": True, "min": 1, "max": 1000},
                "user_id": {"type": "int"},
                "order_id": {"type": "int"}}}},
        "relationships": [
            {"parent_table": "orders", "child_table": "lines",
             "parent_key": "order_id", "child_key": "order_id"},
            {"parent_table": "users", "child_table": "lines",
             "parent_key": "user_id", "child_key": "user_id",
             "parent_time": "created_at", "child_time": "ordered_at",
             "child_time_table": "orders"}],
    }
    tables = misata.generate_from_schema(misata.compat.from_dict_schema(schema))
    lines = tables["lines"]
    assert list(lines.columns) == ["line_id", "user_id", "order_id"]
    when = lines.order_id.map(tables["orders"].set_index("order_id").ordered_at)
    born = lines.user_id.map(tables["users"].set_index("user_id").created_at)
    assert (pd.to_datetime(when) < pd.to_datetime(born)).sum() == 0


@pytest.mark.parametrize("kind", ["date", "datetime"])
def test_a_contained_follower_carries_its_base(kind):
    schema = _contained(kind, 5)
    claims = schema["tables"]["claims"]["columns"]
    claims["reported_at"] = claims.pop("resolved_at")
    claims["reported_at"].update(after_column="filed_at", min_delta_days=1, max_delta_days=10)
    claims["closed_at"] = {"type": kind, "after_column": "reported_at",
                           "min_delta_days": 7, "max_delta_days": 30}
    schema["relationships"][0]["child_time"] = "reported_at"
    tables = misata.generate_from_schema(misata.compat.from_dict_schema(schema))
    c, p = tables["claims"], tables["policies"]
    joined = c.merge(p, on="policy_id")
    reported = pd.to_datetime(joined.reported_at)
    assert (reported < pd.to_datetime(joined.start_date)).sum() == 0
    assert (reported.dt.normalize() > pd.to_datetime(joined.end_date)).sum() == 0
    first = reported - pd.to_datetime(joined.filed_at)
    second = pd.to_datetime(joined.closed_at) - reported
    assert first.min() >= pd.Timedelta(days=1) and first.max() <= pd.Timedelta(days=10)
    assert second.min() >= pd.Timedelta(days=7) and second.max() <= pd.Timedelta(days=30)


def _chain_spec(policy_start: tuple[str, str], span: tuple[int, int], filed: tuple[str, str],
                seed: int = 3, **relationship) -> dict:
    return {
        "name": "chain", "seed": seed,
        "tables": {
            "policies": {"rows": 300, "columns": {
                "policy_id": {"type": "int", "unique": True, "min": 1, "max": 300},
                "start_date": {"type": "date", "start": policy_start[0], "end": policy_start[1]},
                "end_date": {"type": "date", "after_column": "start_date",
                             "min_delta_days": span[0], "max_delta_days": span[1]}}},
            "claims": {"rows": 2000, "columns": {
                "claim_id": {"type": "int", "unique": True, "min": 1, "max": 2000},
                "policy_id": {"type": "int"},
                "filed_at": {"type": "datetime", "start": filed[0], "end": filed[1]},
                "reported_at": {"type": "datetime", "after_column": "filed_at",
                                "min_delta_days": 1, "max_delta_days": 10}}}},
        "relationships": [{"parent_table": "policies", "child_table": "claims",
                           "parent_key": "policy_id", "child_key": "policy_id",
                           "parent_time": "start_date", "parent_end": "end_date",
                           "child_time": "reported_at", **relationship}],
    }


def _outside_span(tables: dict) -> int:
    joined = tables["claims"].merge(tables["policies"], on="policy_id")
    reported = pd.to_datetime(joined.reported_at)
    return int(((reported < pd.to_datetime(joined.start_date))
                | (reported.dt.normalize() > pd.to_datetime(joined.end_date))).sum())


def _chain_holds(tables: dict, filed: tuple[str, str]) -> None:
    c = tables["claims"]
    head = pd.to_datetime(c.filed_at)
    assert head.min() >= pd.Timestamp(filed[0])
    assert head.max() < pd.Timestamp(filed[1]) + pd.Timedelta(days=1)
    gap = pd.to_datetime(c.reported_at) - head
    assert gap.min() >= pd.Timedelta(days=1) and gap.max() <= pd.Timedelta(days=10)


def test_a_contained_chain_stays_inside_its_head_window_when_the_spans_cover_it(tmp_path):
    filed = ("2020-01-01", "2020-12-31")
    config = misata.compat.from_dict_schema(_chain_spec(("2018-01-01", "2020-12-15"), (30, 120), filed))
    tables = misata.generate_from_schema(config)
    _chain_holds(tables, filed)
    assert _outside_span(tables) == 0
    assert attest(_write(tables, tmp_path), config, write=False).passed


def test_rows_whose_span_misses_the_window_keep_the_window_and_are_reported(tmp_path):
    filed = ("2020-01-01", "2020-12-31")
    config = misata.compat.from_dict_schema(_chain_spec(("2015-01-01", "2020-03-31"), (30, 60), filed))
    with pytest.warns(ConformanceWarning, match=r"\d+ row\(s\) have a parent span that does not meet"):
        tables = misata.generate_from_schema(config)
    _chain_holds(tables, filed)
    assert _outside_span(tables) > 0
    result = attest(_write(tables, tmp_path), config, write=False)
    assert not result.passed
    failure = next(f for f in result.failures if f["kind"] == "temporal_containment")
    assert int(failure["observed"]) == _outside_span(tables)


def test_a_window_that_starts_after_every_span_ends_is_refused():
    config = misata.compat.from_dict_schema(
        _chain_spec(("2015-01-01", "2016-12-31"), (30, 60), ("2020-01-01", "2020-12-31")))
    with pytest.raises(InfeasibleSchema) as refused:
        misata.generate_from_schema(config)
    assert "containment_window_impossible" in [c.kind for c in refused.value.conflicts]


@pytest.mark.parametrize("coverage", [{"min_children": 1},
                                      {"min_children": 1, "min_children_when": {"tier": "gold"}}])
def test_coverage_gives_rows_only_to_parents_in_force(coverage):
    filed = ("2016-01-01", "2024-12-31")
    spec = _chain_spec(("2015-01-01", "2024-12-31"), (60, 365), filed, seed=42, **coverage)
    spec["tables"]["policies"]["columns"]["tier"] = {
        "type": "categorical", "choices": ["gold", "basic"], "probabilities": [0.4, 0.6]}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(misata.compat.from_dict_schema(spec))
    _chain_holds(tables, filed)
    assert _outside_span(tables) == 0


def test_a_time_reached_through_two_keys_is_refused():
    spec = {
        "name": "two", "seed": 1,
        "tables": {
            "users": {"rows": 10, "columns": {
                "user_id": {"type": "int", "unique": True, "min": 1, "max": 10},
                "created_at": {"type": "datetime", "start": "2023-01-01", "end": "2023-06-30"}}},
            "orders": {"rows": 20, "columns": {
                "order_id": {"type": "int", "unique": True, "min": 1, "max": 20},
                "ordered_at": {"type": "datetime", "start": "2023-07-01", "end": "2023-12-31"}}},
            "lines": {"rows": 40, "columns": {
                "line_id": {"type": "int", "unique": True, "min": 1, "max": 40},
                "user_id": {"type": "int"}, "order_id": {"type": "int"},
                "return_id": {"type": "int"}}}},
        "relationships": [
            {"parent_table": "orders", "child_table": "lines",
             "parent_key": "order_id", "child_key": "order_id"},
            {"parent_table": "orders", "child_table": "lines",
             "parent_key": "order_id", "child_key": "return_id"},
            {"parent_table": "users", "child_table": "lines",
             "parent_key": "user_id", "child_key": "user_id",
             "parent_time": "created_at", "child_time": "ordered_at",
             "child_time_table": "orders"}],
    }
    with pytest.raises(InfeasibleSchema) as refused:
        misata.generate_from_schema(misata.compat.from_dict_schema(spec))
    conflict = next(c for c in refused.value.conflicts if c.kind == "eligibility_via_ambiguous")
    assert "order_id" in conflict.arithmetic and "return_id" in conflict.arithmetic


def test_a_plain_contained_time_keeps_its_own_window(tmp_path):
    filed = ("2020-01-01", "2020-12-31")
    config = misata.compat.from_dict_schema(_chain_spec(("2015-01-01", "2020-03-31"), (30, 60), filed,
                                                 child_time="filed_at"))
    with pytest.warns(ConformanceWarning, match="does not meet the declared window of filed_at"):
        tables = misata.generate_from_schema(config)
    _chain_holds(tables, filed)
    assert not attest(_write(tables, tmp_path), config, write=False).passed


def test_causality_is_measured_from_the_declared_child_time():
    # A parent may start after a claim was filed so long as the claim was
    # reported inside the policy: the filed time keeps its own window.
    filed = ("2020-01-01", "2020-12-31")
    config = misata.compat.from_dict_schema(
        _chain_spec(("2015-01-01", "2024-12-31"), (30, 400), filed, seed=2))
    with warnings.catch_warnings():
        warnings.simplefilter("error", ConformanceWarning)
        tables = misata.generate_from_schema(config)
    _chain_holds(tables, filed)
    assert _outside_span(tables) == 0


BANKING_RULES = ["accounting.opening_equals_prior_closing",
                 "accounting.opening_equals_prior_closing",
                 "banking.balance_equals_opening_plus_posted", "banking.eod_includes_fees",
                 "banking.no_activity_after_close", "banking.overdraft_fee_only_when_overdrawn",
                 "banking.reg_e_overdraft_opt_in", "banking.sign_matches_side",
                 "banking.statement_totals_include_fees"]
FINTECH = "a fintech with 500 customers and 5000 transactions"


@pytest.fixture(scope="module")
def fintech() -> tuple[misata.SchemaConfig, dict]:
    config = misata.parse(FINTECH)
    config.seed = 42
    return config, misata.generate_from_schema(config)


def test_the_fintech_sentence_attests_every_banking_rule(tmp_path):
    result = misata.generate(FINTECH, seed=42)
    attested = attest(_write(dict(result), tmp_path), misata.parse(FINTECH), write=False)
    assert attested.passed, attested.summary()
    assert sorted(r["rule"] for r in attested.rules) == BANKING_RULES
    assert {r["status"] for r in attested.rules} == {"passed"}
    assert {r["source"] for r in attested.rules} == {"template", "implied"}


def test_fintech_accounts_are_quiet_outside_their_open_window(fintech):
    _, tables = fintech
    a, t = tables["accounts"], tables["transactions"]
    j = t.merge(a, on="account_id", suffixes=("", "_account"))
    when = pd.to_datetime(j.transaction_date)
    assert (when < pd.to_datetime(j.opened_at)).sum() == 0
    for end in ("inactive_since", "closed_at"):
        assert (when.dt.normalize() > pd.to_datetime(j[end])).sum() == 0
    assert set(a.status) == {"active", "dormant", "closed"}
    assert a.loc[a.status == "closed", "inactive_since"].notna().all()
    closed = a[a.closed_at.notna()]
    assert (pd.to_datetime(closed.closed_at) >= pd.to_datetime(closed.inactive_since)).all()


def test_fintech_balances_reconcile_and_overdrafts_are_occasional(fintech):
    _, tables = fintech
    a, t, fees = tables["accounts"], tables["transactions"], tables["fees"]
    posted = t[t.status == "completed"].groupby("account_id").signed_amount.sum()
    charged = fees.groupby("account_id").amount.sum()
    expected = (a.set_index("account_id").opening_balance
                .add(posted, fill_value=0).sub(charged, fill_value=0)).round(2)
    assert np.allclose(a.set_index("account_id").balance, expected.loc[a.account_id], atol=0.005)
    deposit = a[a.account_side == "deposit"]
    assert 0.02 < (deposit.balance < 0).mean() < 0.15
    assert fees.fee_type.eq("overdraft").all() and len(fees) > 0
    months = pd.to_datetime(fees.fee_date).dt.to_period("M")
    open_months = t.assign(m=pd.to_datetime(t.transaction_date).dt.to_period("M")) \
        .drop_duplicates(["account_id", "m"]).shape[0]
    assert 0.005 < fees.assign(m=months).drop_duplicates(["account_id", "m"]).shape[0] \
        / open_months < 0.08
    charged_side = fees.merge(a, on="account_id").account_side
    assert charged_side.eq("deposit").all()


def test_fintech_channels_follow_the_transaction_type(fintech):
    _, tables = fintech
    t = tables["transactions"]
    assert t.loc[t.transaction_type == "withdrawal", "channel"].eq("atm").all()
    assert t.loc[t.transaction_type == "transfer", "channel"].isin(
        ["transfer", "standing_order"]).all()
    assert t.loc[t.channel == "standing_order", "is_recurring"].all()
    assert not t.loc[t.channel.isin(["atm", "card_pos"]), "is_recurring"].any()
    credits = t.transaction_type.isin(["deposit", "refund", "payment", "interest"])
    assert t.direction.eq(np.where(credits, "credit", "debit")).all()
    assert set(t.loc[t.account_side == "credit", "transaction_type"]) == {
        "purchase", "refund", "payment"}
    assert "payment" not in set(t.loc[t.account_side == "deposit", "transaction_type"])


def test_fintech_template_streams_as_it_generates(fintech):
    config, tables = fintech
    streamed: dict = {}
    for name, batch in misata.generate_stream(config):
        streamed.setdefault(name, []).append(batch)
    streamed = {name: pd.concat(parts, ignore_index=True) for name, parts in streamed.items()}
    assert misata.fingerprint(streamed)["__all__"] == misata.fingerprint(tables)["__all__"]


def test_fintech_yaml_round_trips(fintech, tmp_path):
    config, tables = fintech
    path = tmp_path / "fintech.yaml"
    misata.experimental.save_yaml_schema(config, path)
    again = misata.generate_from_schema(misata.yaml_schema.load_yaml_schema(path))
    assert misata.fingerprint(again)["__all__"] == misata.fingerprint(tables)["__all__"]


def test_fintech_rows_show_no_new_tells(fintech):
    _, tables = fintech
    report = misata.realism_report(tables)
    flagged = {(c.check, c.table) for c in report.checks if c.status != "pass"}
    assert flagged <= {("too_clean", "customers"), ("too_clean", "transactions")}
    assert report.score >= 0.95


def test_a_table_that_reconciles_row_by_row_is_not_too_clean():
    rng = np.random.default_rng(3)
    opening = rng.lognormal(7, 1, 200).round(2)
    credits, debits = rng.lognormal(5, 1, 200).round(2), rng.lognormal(5, 1, 200).round(2)
    ledger = pd.DataFrame({"account_id": range(200), "balance_date": "2024-01-01",
                           "opening_balance": opening, "credits": credits, "debits": debits,
                           "closing_balance": (opening + credits - debits).round(2)})
    checks = misata.realism_report({"ledger": ledger}).checks
    assert "too_clean" not in {c.check for c in checks}
    ledger["closing_balance"] = ledger["closing_balance"] + 1.0
    flagged = [c for c in misata.realism_report({"ledger": ledger}).checks
               if c.check == "too_clean"]
    assert [c.status for c in flagged] == ["warn"]


def test_a_reconciling_ledger_still_has_its_other_columns_audited():
    rng = np.random.default_rng(4)
    opening = rng.lognormal(7, 1, 200).round(2)
    credits, debits = rng.lognormal(5, 1, 200).round(2), rng.lognormal(5, 1, 200).round(2)
    ledger = pd.DataFrame({"opening_balance": opening, "credits": credits, "debits": debits,
                           "closing_balance": (opening + credits - debits).round(2),
                           **{f"note_{i}": rng.integers(0, 9, 200) for i in range(5)}})
    flagged = [c for c in misata.realism_report({"ledger": ledger}).checks
               if c.check == "too_clean"]
    assert [(c.status, c.evidence["non_key_columns"]) for c in flagged] == [("warn", 5)]


def _report_line(table: str, column: str) -> str:
    return next(d.value for d in misata.generate(FINTECH, seed=42).report.defaults
                if (d.table, d.column) == (table, column))


def test_the_fintech_report_says_what_each_ledger_column_holds():
    assert _report_line("transactions", "account_side") == "same as account_id.account_side"
    credits = _report_line("daily_balances", "credits")
    debits = _report_line("daily_balances", "debits")
    assert "fees" not in credits and "positive transactions.signed_amount" in credits
    assert "fees.amount" in debits and "negative transactions.signed_amount" in debits


def test_each_account_type_transacts_as_it_does_at_a_bank(fintech):
    _, tables = fintech
    t = tables["transactions"].merge(tables["accounts"][["account_id", "account_type"]],
                                     on="account_id", suffixes=("", "_account"))
    kinds = t.groupby("account_type_account").transaction_type.agg(set).to_dict()
    assert kinds["investment"] <= {"deposit", "transfer"}
    assert "purchase" not in kinds["savings"] and "interest" in kinds["savings"]
    assert kinds["credit"] <= {"purchase", "refund", "payment"}
    assert {"purchase", "withdrawal", "deposit"} <= kinds["checking"]
    cardless = t.account_type_account.isin(["savings", "investment"])
    assert not t.loc[cardless, "channel"].isin(["card_pos", "card_online"]).any()
    assert t.account_type.eq(t.account_type_account).all()
    charged = tables["fees"].merge(tables["accounts"], on="account_id")
    assert charged.account_type.eq("checking").all()
    assert not t.loc[t.account_type_account != "checking", "overdraft_eligible"].any()


HEALTHCARE_RULES = ["healthcare.admitted_has_no_discharge", "healthcare.claim_after_discharge",
                    "healthcare.outcome_after_submission"]
HOSPITAL = "a hospital with 2000 patients"
END = "2024-12-31 23:59:59"


def _hospital(seed: int) -> tuple[misata.SchemaConfig, dict]:
    config = misata.parse(HOSPITAL)
    config.seed = seed
    return config, misata.generate_from_schema(config)


@pytest.fixture(scope="module")
def hospital() -> tuple[misata.SchemaConfig, dict]:
    return _hospital(42)


def test_healthcare_template_certifies_its_rules(hospital, tmp_path):
    config, tables = hospital
    result = attest(_write(tables, tmp_path), config, write=False)
    assert result.passed, result.summary()
    assert sorted(r["rule"] for r in result.rules) == HEALTHCARE_RULES
    assert all(r["status"] == "passed" for r in result.rules)
    assert {r["source"] for r in result.rules} == {"template"}


@pytest.mark.parametrize("seed", [42, 7])
def test_hospital_stays_last_as_long_as_their_type(seed):
    _, tables = _hospital(seed)
    e = tables["encounters"]
    done = e[e.status == "discharged"]
    hours = (pd.to_datetime(done.discharged_at) - pd.to_datetime(done.admitted_at)) \
        .dt.total_seconds() / 3600
    by_type = hours.groupby(done.encounter_type).median()
    assert 0.75 < by_type["outpatient"] < 3
    assert 2.5 < by_type["emergency"] < 8
    assert 48 < by_type["inpatient"] < 130
    shares = e.encounter_type.value_counts(normalize=True)
    assert np.allclose(shares[["outpatient", "emergency", "inpatient"]], [0.62, 0.23, 0.15],
                       atol=0.02)


@pytest.mark.parametrize("seed", [42, 7])
def test_only_patients_in_the_hospital_when_the_data_ends_are_still_admitted(seed):
    _, tables = _hospital(seed)
    e = tables["encounters"]
    admitted = e[e.status == "admitted"]
    assert admitted.discharged_at.isna().all()
    assert e.loc[e.status == "discharged", "discharged_at"].notna().all()
    assert pd.to_datetime(e.discharged_at).max() <= pd.Timestamp("2024-12-31 23:59:59")
    assert (pd.to_datetime(admitted.admitted_at) >= pd.Timestamp("2024-09-01")).all()
    assert len(admitted) < 0.02 * len(e)


@pytest.mark.parametrize("seed", [42, 7])
def test_encounters_fall_after_the_patient_registered(seed):
    _, tables = _hospital(seed)
    j = tables["encounters"].merge(tables["patients"], on="patient_id")
    assert (pd.to_datetime(j.admitted_at) >= pd.to_datetime(j.registered_at)).all()


@pytest.mark.parametrize("seed", [42, 7])
def test_claims_follow_discharge_and_payers_decide_after_submission(seed):
    _, tables = _hospital(seed)
    e, c = tables["encounters"], tables["claims"]
    j = c.merge(e, on="encounter_id", suffixes=("", "_encounter"))
    assert j.status.eq("discharged").all()
    assert j.encounter_type.eq(j.encounter_type_encounter).all()
    submitted, discharged = pd.to_datetime(j.submitted_at), pd.to_datetime(j.discharged_at)
    lag = (submitted - discharged).dt.total_seconds() / 86_400
    assert lag.between(0, 31).all() and lag.median() <= 10
    assert submitted.max() <= pd.Timestamp(END)
    settled = discharged < pd.Timestamp(END) - pd.Timedelta(days=30)
    assert (lag[settled] >= 1).all()
    late = discharged > pd.Timestamp(END) - pd.Timedelta(days=3)
    assert late.any() and lag[late].max() <= 3
    decided = pd.to_datetime(c.decided_at)
    pending = c.outcome.eq("pending")
    assert decided[pending].isna().all() and decided[~pending].notna().all()
    wait = (decided - pd.to_datetime(c.submitted_at)).dt.days.dropna()
    assert wait.between(3, 60).all() and 7 <= wait.median() <= 21
    assert (pd.to_datetime(c.submitted_at[pending]) >= pd.Timestamp("2024-10-01")).all()
    assert pending.mean() < 0.06
    discharged = e[e.status == "discharged"]
    assert discharged.encounter_id.isin(c.encounter_id).all()
    per_encounter = c.encounter_id.value_counts()
    assert 0.1 < (per_encounter >= 2).mean() < 0.3 and per_encounter.max() <= 6


@pytest.mark.parametrize("seed", [42, 7])
def test_patients_arrive_when_their_kind_of_care_is_given(seed):
    _, tables = _hospital(seed)
    e = tables["encounters"]
    when = pd.to_datetime(e.admitted_at)
    clinic = e.encounter_type == "outpatient"
    assert when[clinic].dt.hour.between(7, 18).mean() > 0.99
    assert (when[clinic].dt.dayofweek >= 5).mean() < 0.06
    emergency = when[e.encounter_type == "emergency"]
    assert emergency.dt.hour.lt(7).mean() > 0.1
    assert (emergency.dt.dayofweek >= 5).mean() > 0.22


@pytest.mark.parametrize("seed", [42, 7])
def test_claim_amounts_follow_the_encounter_type(seed):
    _, tables = _hospital(seed)
    c = tables["claims"]
    billed = c.groupby("encounter_type").amount_billed.median()
    assert billed["inpatient"] > 10 * billed["emergency"] > 10 * billed["outpatient"]
    decided = c[c.outcome != "pending"]
    assert (decided.amount_allowed <= decided.amount_billed).all()
    assert decided.loc[decided.outcome == "denied", "amount_allowed"].eq(0).all()
    paid = decided[decided.outcome == "paid"]
    assert paid.amount_allowed.gt(0).all()
    assert 0.3 < (paid.amount_allowed / paid.amount_billed).median() < 0.65
    assert c.loc[c.outcome == "pending", "amount_allowed"].isna().all()
    denial = decided.groupby("encounter_type").outcome.apply(lambda s: s.eq("denied").mean())
    assert denial["inpatient"] > denial["outpatient"]


def test_hospital_template_streams_as_it_generates(hospital):
    config, tables = hospital
    streamed: dict = {}
    for name, batch in misata.generate_stream(config):
        streamed.setdefault(name, []).append(batch)
    streamed = {name: pd.concat(parts, ignore_index=True) for name, parts in streamed.items()}
    assert misata.fingerprint(streamed)["__all__"] == misata.fingerprint(tables)["__all__"]


def test_hospital_yaml_round_trips(hospital, tmp_path):
    config, tables = hospital
    path = tmp_path / "hospital.yaml"
    misata.experimental.save_yaml_schema(config, path)
    again = misata.generate_from_schema(misata.yaml_schema.load_yaml_schema(path))
    assert misata.fingerprint(again)["__all__"] == misata.fingerprint(tables)["__all__"]


def test_hospital_rows_show_no_new_tells(hospital):
    _, tables = hospital
    report = misata.realism_report(tables)
    flagged = {(c.check, c.table) for c in report.checks if c.status != "pass"}
    assert flagged <= {("too_clean", "patients")}, report.summary()
    assert report.score >= 0.95


def _hospital_line(table: str, column: str) -> str:
    return next(d.value for d in misata.generate(HOSPITAL, seed=42).report.defaults
                if (d.table, d.column) == (table, column))


def test_the_hospital_report_says_how_each_new_column_is_filled():
    assert "once admitted lasted" in _hospital_line("encounters", "discharged_at")
    assert "encounter_type == 'inpatient'" in _hospital_line("encounters", "discharged_at")
    assert "a route unfinished by" in _hospital_line("encounters", "status")
    assert _hospital_line("claims", "encounter_type") == "same as encounter_id.encounter_type"
    assert _hospital_line("claims", "submitted_at").endswith(
        "after encounters.discharged_at, most of them short, by 2024-12-31T23:59:59")
    assert "otherwise 2022-01-01 to 2024-12-31, busiest at 09:00, 3.47% at weekends" in \
        _hospital_line("encounters", "admitted_at")
    assert "empty where outcome == pending" in _hospital_line("claims", "decided_at")
    assert "pending where decided_at > 2024-12-31T23:59:59" in _hospital_line("claims", "outcome")
    allowed = _hospital_line("claims", "amount_allowed")
    assert "where(outcome == 'denied', 0.0, round(amount_billed * allowed_ratio, 2))" in allowed
    assert "empty where outcome in [pending]" in allowed


@pytest.fixture(scope="module")
def hospital_example() -> tuple[misata.SchemaConfig, dict]:
    return _load_example("healthcare_hospital").build()


def test_admitted_patients_have_no_discharge_date(hospital_example):
    _config, tables = hospital_example
    adm = tables["admissions"]
    assert adm.loc[adm.status == "admitted", "discharge_date"].notna().sum() == 0
    assert (adm.status == "admitted").sum() > 0
    assert adm.loc[adm.status != "admitted", "discharge_date"].notna().all()


def test_the_hospital_example_certifies_healthcare(hospital_example, tmp_path):
    config, tables = hospital_example
    result = attest(_write(tables, tmp_path), config, write=False)
    assert result.passed, result.summary()
    assert sorted(r["rule"] for r in result.rules) == HEALTHCARE_RULES
    assert all(r["status"] == "passed" for r in result.rules)


def test_the_hospital_example_bills_every_finished_stay_after_it_ends(hospital_example):
    _config, tables = hospital_example
    adm, claims = tables["admissions"], tables["claims"]
    finished = adm[adm.status != "admitted"]
    assert finished.admission_id.isin(claims.admission_id).all()
    j = claims.merge(adm, on="admission_id")
    submitted, discharged = pd.to_datetime(j.submitted_at), pd.to_datetime(j.discharge_date)
    assert (submitted >= discharged).all()
    end = pd.Timestamp("2025-12-01 23:59:59")
    assert submitted.max() <= end
    settled = discharged < end - pd.Timedelta(days=30)
    assert ((submitted - discharged)[settled] >= pd.Timedelta(days=1)).all()
    stay = finished.length_of_stay_days
    assert stay.notna().all() and adm.loc[adm.status == "admitted", "length_of_stay_days"].isna().all()


def _latest_spec(**child: object) -> dict:
    return {
        "name": "latest", "seed": 5,
        "tables": {
            "stays": {"rows": 200, "columns": {
                "stay_id": {"type": "int", "unique": True, "min": 1, "max": 201},
                "ended_at": {"type": "datetime", "start": "2024-12-20", "end": "2024-12-31"}}},
            "bills": {"rows": 400, "columns": {
                "bill_id": {"type": "int", "unique": True, "min": 1, "max": 401},
                "stay_id": {"type": "foreign_key"},
                "billed_at": {"type": "datetime", "relative_to": "stays.ended_at",
                              "min_delta_days": 5, "max_delta_days": 20, **child}}}},
        "relationships": ["stays.stay_id -> bills.stay_id"],
    }


def test_a_time_bounded_by_latest_never_passes_it_and_never_precedes_its_parent():
    end = pd.Timestamp("2024-12-31 23:59:59")
    tables = misata.generate_from_schema(misata.compat.from_dict_schema(
        _latest_spec(latest="2024-12-31T23:59:59")))
    j = tables["bills"].merge(tables["stays"], on="stay_id")
    billed, ended = pd.to_datetime(j.billed_at), pd.to_datetime(j.ended_at)
    assert billed.max() <= end and (billed >= ended).all()
    # A stay ending within the five-day minimum of the end is billed between its end and the end.
    close = ended > end - pd.Timedelta(days=5)
    assert close.any() and (billed[close] < ended[close] + pd.Timedelta(days=5)).all()
    # Spread over the room left, not piled on the end: at most a chance collision
    # on the same second, and none on the end itself.
    assert billed[close].nunique() >= 0.98 * close.sum() and not (billed[close] == end).any()


@pytest.mark.parametrize("kind", ["date", "datetime"])
def test_rows_whose_gap_latest_shortens_are_counted_in_a_warning(kind):
    spec = _latest_spec(latest="2024-12-31T23:59:59")
    spec["tables"]["bills"]["columns"]["billed_at"]["type"] = kind
    with pytest.warns(misata.ConformanceWarning) as record:
        tables = misata.generate_from_schema(misata.compat.from_dict_schema(spec))
    j = tables["bills"].merge(tables["stays"], on="stay_id")
    ended, billed = pd.to_datetime(j.ended_at), pd.to_datetime(j.billed_at)
    if kind == "date":
        ended = ended.dt.normalize()
    short = int((billed - ended < pd.Timedelta(days=5)).sum())
    assert short > 0
    assert any(f"bills.billed_at: {short} row(s) follow a time in stays.ended_at within "
               f"min_delta_days (5) of latest" in str(w.message) for w in record)


def test_no_warning_when_latest_shortens_no_gap():
    spec = _latest_spec(latest="2024-12-31T23:59:59")
    spec["tables"]["stays"]["columns"]["ended_at"]["end"] = "2024-12-26"
    with warnings.catch_warnings():
        warnings.simplefilter("error", misata.ConformanceWarning)
        misata.generate_from_schema(misata.compat.from_dict_schema(spec))


def test_rows_whose_parent_is_already_past_latest_are_counted_in_a_warning():
    spec = _latest_spec(latest="2024-12-25T00:00:00")
    with pytest.warns(misata.ConformanceWarning,
                      match=r"bills\.billed_at: \d+ row\(s\) follow a time in stays\.ended_at "
                            r"already past latest"):
        tables = misata.generate_from_schema(misata.compat.from_dict_schema(spec))
    j = tables["bills"].merge(tables["stays"], on="stay_id")
    late = pd.to_datetime(j.ended_at) > pd.Timestamp("2024-12-25")
    assert late.any()
    assert (pd.to_datetime(j.billed_at[~late]) <= pd.Timestamp("2024-12-25")).all()


def test_a_date_bounded_by_latest_holds_for_a_parent_on_the_last_day():
    spec = _latest_spec(latest="2024-12-31")
    spec["tables"]["bills"]["columns"]["billed_at"]["type"] = "date"
    spec["tables"]["stays"]["columns"]["ended_at"]["start"] = "2024-12-31"
    tables = misata.generate_from_schema(misata.compat.from_dict_schema(spec))
    billed = pd.to_datetime(tables["bills"].billed_at)
    assert (billed == pd.Timestamp("2024-12-31")).all()


@pytest.mark.parametrize("bad, message", [
    ({"latest": "end of year"}, "not a date or timestamp"),
])
def test_latest_must_be_an_instant(bad, message):
    with pytest.raises(ValueError, match=message):
        misata.compat.from_dict_schema(_latest_spec(**bad))


def test_latest_needs_a_parent_time():
    from misata.schema import Column

    with pytest.raises(ValueError, match="declares no relative_to"):
        Column(name="billed_at", type="datetime",
               distribution_params={"latest": "2024-12-31T23:59:59"})


def _load_example(name: str):
    import importlib.util
    import sys

    path = Path(__file__).resolve().parents[1] / "examples" / f"{name}.py"
    sys.path.insert(0, str(path.parent))
    try:
        module_spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[name] = module
        module_spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


@pytest.fixture(scope="module")
def bank() -> tuple[misata.SchemaConfig, dict]:
    return _load_example("bank_in_a_box").build()


def test_bank_in_a_box_certifies_banking(bank, tmp_path):
    config, tables = bank
    result = attest(_write(tables, tmp_path), config, write=False)
    assert result.passed, result.summary()
    assert result.rules and all(r["status"] == "passed" for r in result.rules)
    assert sorted(r["rule"] for r in result.rules) == BANKING_RULES
    assert result.statement["predicate"]["result"] == "PASSED"


def test_bank_accounts_transact_only_while_open(bank):
    _, tables = bank
    a, t = tables["accounts"], tables["transactions"]
    j = t.merge(a, on="account_id", suffixes=("", "_account"))
    when = pd.to_datetime(j.txn_ts)
    assert (when < pd.to_datetime(j.opened_date)).sum() == 0
    for end in ("inactive_since", "closed_at"):
        assert (when.dt.normalize() > pd.to_datetime(j[end])).sum() == 0
    assert set(a.status) == {"active", "dormant", "closed"}


def test_bank_overdraft_fees_follow_the_running_balance(bank):
    _, tables = bank
    a, t, fees = tables["accounts"], tables["transactions"], tables["fees"]
    posted = t[t.status == "completed"].groupby("account_id").signed_amount_aed.sum()
    charged = fees.groupby("account_id").amount_aed.sum()
    expected = (a.set_index("account_id").opening_balance_aed
                .add(posted, fill_value=0).sub(charged, fill_value=0)).round(2)
    assert np.allclose(a.set_index("account_id").balance_aed, expected.loc[a.account_id],
                       atol=0.005)
    assert len(fees) > 0
    charged_on = fees.merge(a, on="account_id")
    assert charged_on.account_type.isin(["current", "salary"]).all()
    trigger = fees.merge(t, on="txn_id", suffixes=("", "_txn"))
    assert trigger.overdraft_eligible.all() and trigger.direction.eq("debit").all()


def test_bank_transaction_types_follow_the_account_type(bank):
    _, tables = bank
    t = tables["transactions"]
    kinds = t.groupby("account_type").transaction_type.agg(set).to_dict()
    for cardless in ("savings", "call_deposit"):
        assert "purchase" not in kinds[cardless]
        assert not t.loc[t.account_type == cardless, "channel"].isin(
            ["card_pos", "card_online", "wallet", "atm"]).any()
    assert {"purchase", "withdrawal", "deposit"} <= kinds["current"]
    assert t.loc[t.transaction_type == "withdrawal", "channel"].eq("atm").all()
    assert not t.loc[~t.account_type.isin(["current", "salary"]), "overdraft_eligible"].any()
    credits = t.transaction_type.isin(["deposit", "refund", "interest"])
    assert t.direction.eq(np.where(credits, "credit", "debit")).all()


def test_bank_fees_are_charged_at_the_debit_that_overdrew(bank):
    _, tables = bank
    fees, t = tables["fees"], tables["transactions"]
    assert "charged_at" in fees.columns and "fee_date" not in fees.columns
    trigger = fees.merge(t, on="txn_id", suffixes=("", "_txn"))
    assert (pd.to_datetime(trigger.charged_at).dt.normalize()
            == pd.to_datetime(trigger.txn_ts).dt.normalize()).all()


def test_bank_salaries_arrive_monthly_at_the_customers_salary(bank):
    _, tables = bank
    t = tables["transactions"]
    payroll = t[t.channel == "payroll"].assign(m=pd.to_datetime(t.txn_ts).dt.to_period("M"))
    assert payroll.groupby(["account_id", "m"]).size().max() == 1
    assert payroll.is_recurring.all()
    assert set(payroll.account_type) <= {"current", "salary"}
    paid = payroll.merge(tables["accounts"][["account_id", "customer_id"]], on="account_id") \
        .merge(tables["customers"][["customer_id", "monthly_salary_aed"]], on="customer_id")
    assert np.allclose(paid.amount_aed, paid.monthly_salary_aed)
    assert paid.groupby("customer_id").account_id.nunique().max() == 1


def test_bank_customers_carry_valid_emirates_ids_and_matching_names(bank):
    from misata.people import CULTURE_POOLS, lookup_nationality_culture

    customers = bank[1]["customers"]
    bank_example = _load_example("bank_in_a_box")
    ids = customers["emirates_id"]
    assert ids.str.fullmatch(r"784-\d{4}-\d{7}-\d").all()
    assert ids.str.replace("-", "").map(bank_example._luhn_valid).all()
    parts = customers["full_name"].str.split()
    for first, last, nationality in zip(parts.str[0], parts.str[-1], customers["nationality"],
                                        strict=True):
        pool = CULTURE_POOLS[lookup_nationality_culture(nationality)]
        assert first in pool["male"] + pool["female"] and last in pool["last"], (
            first, last, nationality)


def test_the_bank_follows_its_seed(bank):
    _, tables = bank
    _, other = _load_example("bank_in_a_box").build(7)
    assert misata.fingerprint(other)["__all__"] != misata.fingerprint(tables)["__all__"]


@pytest.fixture(scope="module")
def planted(bank) -> tuple[misata.SchemaConfig, dict, pd.DataFrame]:
    config, tables = bank
    shipped, plant = _load_example("bank_in_a_box").plant_rings(
        config, {name: frame.copy() for name, frame in tables.items()})
    return config, shipped, plant.answer_key


def test_planted_rings_post_through_the_books(planted, tmp_path):
    config, tables, _ = planted
    result = attest(_write(tables, tmp_path), config, write=False)
    assert result.passed, result.summary()
    assert sorted(r["rule"] for r in result.rules) == BANKING_RULES


def _template(description: str, merchant: str) -> str:
    import re

    text = description.replace(merchant.upper(), "{M}")
    text = re.sub(r"DUBAI|ABU DHABI|SHARJAH|AJMAN|AL AIN", "{C}", text)
    return re.sub(r"\d+", "#", text)


def test_planted_fraud_rows_look_like_organic_rows(planted):
    _, tables, _ = planted
    tx = tables["transactions"]
    ring = tx.fraud_case_id.notna()
    assert ring.sum() > 500
    labels = ["fraud_typology", "fraud_case_id"]
    nulls = pd.DataFrame({"ring": tx[ring].isna().mean(), "organic": tx[~ring].isna().mean()})
    assert nulls.drop(index=labels).eq(0).all().all(), nulls
    for column in ("transaction_type", "channel", "direction", "account_side", "merchant_name"):
        assert set(tx.loc[ring, column]) <= set(tx.loc[~ring, column]), column
    pairs = set(zip(tx.channel, tx.merchant_category))
    assert set(zip(tx.loc[ring, "channel"], tx.loc[ring, "merchant_category"])) <= \
        set(zip(tx.loc[~ring, "channel"], tx.loc[~ring, "merchant_category"])) <= pairs
    templates = tx.apply(lambda r: _template(r.description, r.merchant_name), axis=1)
    assert set(templates[ring]) <= set(templates[~ring])
    bands = _load_example("bank_in_a_box")._load_bands()
    low = tx.merchant_category.map(lambda c: bands[c][0])
    high = tx.merchant_category.map(lambda c: bands[c][1])
    outside = (tx.amount_aed < low) | (tx.amount_aed > high)
    assert set(tx.loc[ring & outside, "merchant_category"]) <= \
        set(tx.loc[~ring & outside, "merchant_category"])
    hours = pd.to_datetime(tx.txn_ts).dt.hour
    night = hours.lt(6)
    assert abs(night[ring].mean() - night[~ring].mean()) < 0.03
    rows = tx[ring].merge(tables["accounts"], on="account_id", suffixes=("", "_account"))
    when = pd.to_datetime(rows.txn_ts)
    assert (when < pd.to_datetime(rows.opened_date)).sum() == 0
    assert (when.dt.normalize() > pd.to_datetime(rows.inactive_since)).sum() == 0
    signed = np.where(rows.direction == "credit", rows.amount_aed, -rows.amount_aed)
    assert np.allclose(rows.signed_amount_aed, signed)


def test_the_shipped_evalpack_attests(planted, tmp_path):
    config, tables, answer_key = planted
    evalpack = _load_example("bank_evalpack")
    shipped = evalpack.build_bank_evalpack(tables, answer_key, tmp_path / "pack")
    assert shipped["certificate"]["all_match"]
    out = shipped["output_dir"]
    result = attest(Path(out) / "tables", config, write=False)
    assert result.passed, result.summary()
    assert {r["status"] for r in result.rules} == {"passed"}


def test_the_demo_bundle_reconciles_every_rollup():
    bundle = _load_example("build_demo_bundle").build()
    assert bundle["meta"]["rollups_reconciled"] == bundle["meta"]["rollups_total"]


ROOT = Path(__file__).resolve().parents[1]
ACCOUNTING_RULES = ["accounting.first_statement_opening", "accounting.journal_balanced",
                    "accounting.opening_equals_prior_closing",
                    "accounting.statement_totals_match", "accounting.trial_balance_zero"]


@pytest.fixture(scope="module")
def statements_example() -> tuple[misata.SchemaConfig, dict]:
    config = misata.yaml_schema.load_yaml_schema(ROOT / "examples" / "accounting_statements.yaml")
    return config, misata.generate_from_schema(config)


def test_accounting_statements_certify_five_rules(statements_example, tmp_path):
    path = ROOT / "examples" / "accounting_statements.yaml"
    config, tables = statements_example
    result = attest(_write(tables, tmp_path), config, spec_path=path)
    assert result.passed and len(result.rules) == 5, result.summary()
    assert sorted(r["rule"] for r in result.rules) == ACCOUNTING_RULES
    assert all(r["status"] == "passed" for r in result.rules)


def test_each_account_opens_with_one_deposit_and_posts_only_while_open(statements_example):
    _config, tables = statements_example
    accounts, postings = tables["accounts"], tables["postings"]
    opening = postings[postings.kind == "opening_deposit"]
    assert opening.account_id.is_unique and set(opening.account_id) == set(accounts.account_id)
    both = postings.merge(accounts, on="account_id", suffixes=("", "_account"))
    assert (both.posted_on >= both.opened_on).all()
    assert (both.loc[both.kind == "opening_deposit", "posted_on"]
            == both.loc[both.kind == "opening_deposit", "opened_on"]).all()
    first = postings.groupby("account_id").posted_on.min()
    assert opening.posted_on.eq(opening.account_id.map(first)).all()
    assert (opening.amount >= 50).all() and (accounts.opening_balance == 0).all()


def test_the_journal_records_each_posting_in_its_ledger_accounts(statements_example):
    _config, tables = statements_example
    lines = tables["journal_lines"].merge(tables["postings"], on="posting_id")
    assert lines.groupby("posting_id").line_no.apply(sorted).map([1, 2].__eq__).all()
    debit, credit = lines[lines.line_no == 1], lines[lines.line_no == 2]
    assert (debit.debit == debit.amount).all() and (debit.credit == 0).all()
    assert (credit.credit == credit.amount).all() and (credit.debit == 0).all()
    deposits = np.where(lines.account_type == "savings", 2120, 2110)
    cash_in = lines.kind.isin(["opening_deposit", "deposit"])
    expected = np.select(
        [cash_in, lines.kind == "withdrawal", lines.kind == "interest", lines.kind == "fee"],
        [np.where(lines.line_no == 1, 1010, deposits),
         np.where(lines.line_no == 1, deposits, 1010),
         np.where(lines.line_no == 1, 5110, deposits),
         np.where(lines.line_no == 1, deposits, 4410)])
    assert (lines.gl_account == expected).all()


def test_statements_rarely_overdraw_and_interest_lands_on_savings(statements_example):
    _config, tables = statements_example
    accounts, postings = tables["accounts"], tables["postings"]
    statements = tables["statements"].merge(accounts[["account_id", "account_type"]],
                                            on="account_id")
    checking = statements[statements.account_type == "checking"]
    savings = statements[statements.account_type == "savings"]
    assert (checking.closing_balance < 0).mean() < 0.05
    assert (savings.closing_balance < 0).mean() < 0.01
    kinds = postings.kind.value_counts(normalize=True)
    assert kinds["withdrawal"] > kinds["deposit"] > kinds["interest"] > kinds["fee"]
    interest = postings[postings.kind == "interest"]
    assert (interest.account_type == "savings").mean() > 0.8 and interest.amount.median() < 5
    last = statements.sort_values("period").groupby("account_id").closing_balance.last()
    assert np.allclose(accounts.set_index("account_id").balance, last.loc[accounts.account_id])


def test_the_statements_example_streams_and_round_trips(statements_example, tmp_path):
    config, tables = statements_example
    streamed: dict = {}
    for name, batch in misata.generate_stream(config):
        streamed.setdefault(name, []).append(batch)
    streamed = {name: pd.concat(parts, ignore_index=True) for name, parts in streamed.items()}
    whole = misata.fingerprint(tables)["__all__"]
    assert misata.fingerprint(streamed)["__all__"] == whole
    path = tmp_path / "statements.yaml"
    misata.experimental.save_yaml_schema(config, path)
    again = misata.generate_from_schema(misata.yaml_schema.load_yaml_schema(path))
    assert misata.fingerprint(again)["__all__"] == whole


def _yaml_schema(spec: dict, directory: Path) -> misata.SchemaConfig:
    import yaml
    path = directory / "schema.yaml"
    path.write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    return misata.yaml_schema.load_yaml_schema(path)


def _numbered_lines(directory: Path) -> misata.SchemaConfig:
    return _yaml_schema({
        "name": "numbered", "seed": 3,
        "tables": {
            "entries": {"rows": 300, "columns": {
                "entry_id": {"type": "int", "unique": True, "min": 1, "max": 300}}},
            "lines": {"rows": 600, "columns": {
                "line_id": {"type": "int", "unique": True, "min": 1, "max": 600},
                "entry_id": {"type": "foreign_key"},
                "line_no": {"type": "int", "min": 1, "max": 2},
                "side": {"type": "categorical", "choices": ["debit", "credit"],
                         "formula": "where(line_no == 1, 'debit', 'credit')"}},
                "constraints": [{"name": "numbered", "type": "unique_combination",
                                 "group_by": ["entry_id", "line_no"]}]}},
        "relationships": [{"parent": "entries.entry_id", "child": "lines.entry_id",
                           "min_children": 2}],
    }, directory)


def test_formulas_follow_line_numbers_given_over_the_whole_table(tmp_path):
    from misata.simulator import DataSimulator
    frames: dict = {}
    for name, frame in chunked(_numbered_lines(tmp_path), 97).generate_all():
        frames.setdefault(name, []).append(frame)
    lines = pd.concat(frames["lines"], ignore_index=True)
    assert lines.groupby("entry_id").line_no.apply(sorted).map([1, 2].__eq__).all()
    assert lines.side.eq(np.where(lines.line_no == 1, "debit", "credit")).all()


def _opening_spec(**relationship: object) -> dict:
    return {
        "name": "opening", "seed": 5,
        "tables": {
            "accounts": {"rows": 120, "columns": {
                "account_id": {"type": "int", "unique": True, "min": 1, "max": 120},
                "opened_on": {"type": "date", "start": "2024-01-01", "end": "2024-10-31"}}},
            "postings": {"rows": 1500, "columns": {
                "posting_id": {"type": "int", "unique": True, "min": 1, "max": 1500},
                "posted_on": {"type": "date", "start": "2024-02-01", "end": "2024-12-31"},
                "account_id": {"type": "foreign_key"},
                "kind": {"type": "categorical", "choices": ["opening_deposit", "deposit",
                                                            "withdrawal"],
                         "probabilities": [0.0, 0.4, 0.6]},
                "amount": {"type": "float", "distribution": "uniform", "min": 1.0,
                           "max": 100.0, "profiles": [{"when": "kind == 'opening_deposit'",
                                                       "min": 1000.0, "max": 2000.0}]}}}},
        "relationships": [{"parent": "accounts.account_id", "child": "postings.account_id",
                           "parent_time": "opened_on", "child_time": "posted_on",
                           "min_children": 1, **relationship}],
    }


def _opening_deposits(directory: Path, **relationship: object) -> misata.SchemaConfig:
    return _yaml_schema(_opening_spec(**relationship), directory)


def _first_child_refusal(directory: Path, spec: dict) -> str:
    """The lint error a first_child schema draws; generation refuses it the same way."""
    from misata.lint import lint_schema
    config = _yaml_schema(spec, directory)
    with pytest.raises(InfeasibleSchema):
        misata.generate_from_schema(config)
    return " | ".join(f.message for f in lint_schema(config) if f.severity == "error")


@pytest.mark.parametrize("batch_size", [97, 10_000])
def test_each_parent_s_first_child_holds_the_declared_values_at_the_parent_s_time(
        tmp_path, batch_size):
    from misata.simulator import DataSimulator
    config = _opening_deposits(tmp_path, first_child={"kind": "opening_deposit"})
    frames: dict = {}
    for name, frame in chunked(config, batch_size).generate_all():
        frames.setdefault(name, []).append(frame)
    accounts, postings = (pd.concat(frames[n], ignore_index=True) for n in ("accounts", "postings"))
    opening = postings[postings.kind == "opening_deposit"]
    assert opening.account_id.is_unique and set(opening.account_id) == set(accounts.account_id)
    opened = opening.merge(accounts, on="account_id")
    assert (opened.posted_on == opened.opened_on).all()
    first = postings.groupby("account_id").posted_on.min()
    assert opening.posted_on.eq(opening.account_id.map(first)).all()
    assert opening.amount.between(1000, 2000).all()
    assert postings.loc[postings.kind != "opening_deposit", "amount"].le(100).all()


def test_the_first_child_streams_as_it_generates(tmp_path):
    config = _opening_deposits(tmp_path, first_child={"kind": "opening_deposit"})
    whole = misata.generate_from_schema(config)
    streamed: dict = {}
    for name, batch in misata.generate_stream(config):
        streamed.setdefault(name, []).append(batch)
    streamed = {name: pd.concat(parts, ignore_index=True) for name, parts in streamed.items()}
    assert misata.fingerprint(streamed)["__all__"] == misata.fingerprint(whole)["__all__"]


def test_a_first_child_needs_the_parent_and_child_times():
    from misata.schema import Relationship
    with pytest.raises(ValueError, match="first_child places"):
        Relationship(parent_table="accounts", child_table="postings", parent_key="account_id",
                     child_key="account_id", first_child={"kind": "opening_deposit"})


def test_first_child_columns_follow_the_key_whatever_order_they_are_declared_in(tmp_path):
    spec = _opening_spec(first_child={"kind": "opening_deposit"})
    columns = spec["tables"]["postings"]["columns"]
    spec["tables"]["postings"]["columns"] = dict(sorted(columns.items()))
    config = _yaml_schema(spec, tmp_path)
    tables = misata.generate_from_schema(config)
    accounts, postings = tables["accounts"], tables["postings"]
    opening = postings[postings.kind == "opening_deposit"].merge(accounts, on="account_id")
    assert opening.account_id.is_unique and len(opening) == len(accounts)
    assert (opening.posted_on == opening.opened_on).all()
    first = postings.groupby("account_id").posted_on.min()
    assert opening.posted_on.eq(opening.account_id.map(first)).all()


@pytest.mark.parametrize(("change", "reason"), [
    ({"parent_time": "opened"}, "accounts has no column opened (parent_time)"),
    ({"child_time": "posted"}, "postings has no column posted (child_time)"),
    ({"first_child": {"kind": "opening"}}, "postings.kind holds only"),
    ({"first_child": {"posting_id": 7}}, "postings.posting_id is unique"),
    ({"first_child": {"amount": 5000.0}}, "is outside it"),
    ({"first_child": {"amount": "lots"}}, "'lots' cannot be read as float"),
    ({"first_child": {"memo": "x"}}, "postings has no column memo"),
])
def test_a_first_child_that_cannot_hold_is_refused_before_generation(tmp_path, change, reason):
    spec = _opening_spec(first_child={"kind": "opening_deposit"})
    spec["relationships"][0].update(change)
    assert reason in _first_child_refusal(tmp_path, spec)


def _timed_opening_spec(parent_type: str, child_type: str, contained: bool) -> dict:
    spec = _opening_spec(first_child={"kind": "opening_deposit"})
    spec["tables"]["accounts"]["columns"]["opened_on"]["type"] = parent_type
    spec["tables"]["postings"]["columns"]["posted_on"]["type"] = child_type
    if contained:
        spec["tables"]["accounts"]["columns"]["closed_on"] = {
            "type": parent_type, "after_column": "opened_on",
            "min_delta_days": 400, "max_delta_days": 500}
        spec["relationships"][0]["parent_end"] = "closed_on"
    return spec


@pytest.mark.parametrize("contained", [False, True])
def test_a_date_first_child_under_a_datetime_parent_is_refused(tmp_path, contained):
    spec = _timed_opening_spec("datetime", "date", contained)
    refusal = _first_child_refusal(tmp_path, spec)
    assert "postings.posted_on is a date and accounts.opened_on a datetime" in refusal
    assert "make the child time a datetime or the parent time a date" in refusal
    from misata.simulator import DataSimulator
    with pytest.raises(misata.MisataError, match="would fall at midnight before its parent"):
        list(DataSimulator(_yaml_schema(spec, tmp_path), strict=False).generate_all())


@pytest.mark.parametrize("contained", [False, True])
@pytest.mark.parametrize("kind", ["date", "datetime"])
def test_a_first_child_of_the_parent_s_time_type_attests(tmp_path, kind, contained):
    config = _yaml_schema(_timed_opening_spec(kind, kind, contained), tmp_path)
    tables = misata.generate_from_schema(config)
    result = attest(_write(tables, tmp_path), config, write=False)
    assert result.passed, result.summary()
    assert "accounts.account_id->postings.account_id.first_child" in \
        {i["id"] for i in result.invariants}


def test_a_first_child_whose_rows_are_rewritten_is_refused(tmp_path):
    spec = _opening_spec(first_child={"kind": "opening_deposit"})
    spec["duplicates"] = [{"table": "postings", "count": 40, "keys": ["posting_id"]}]
    refusal = _first_child_refusal(tmp_path, spec)
    assert "duplicates rewrite(s) whole rows of postings" in refusal


def test_a_first_child_whose_parent_rows_are_rewritten_is_refused(tmp_path):
    spec = _opening_spec(first_child={"kind": "opening_deposit"})
    spec["duplicates"] = [{"table": "accounts", "count": 20, "keys": ["account_id"]}]
    refusal = _first_child_refusal(tmp_path, spec)
    assert "duplicates rewrite(s) whole rows of accounts" in refusal


def test_a_first_child_on_a_unique_key_is_refused(tmp_path):
    spec = _opening_spec(first_child={"kind": "opening_deposit"})
    spec["tables"]["postings"]["rows"] = 120
    spec["tables"]["postings"]["columns"]["account_id"]["unique"] = True
    assert "postings.account_id is unique" in _first_child_refusal(tmp_path, spec)


def test_a_first_child_that_eligibility_cannot_place_stops_generation(tmp_path):
    config = _opening_deposits(tmp_path, first_child={"kind": "opening_deposit"})
    config.relationships[0].parent_time = "opened"
    from misata.simulator import DataSimulator
    with pytest.raises(misata.MisataError, match="could not be placed"):
        list(DataSimulator(config, strict=False).generate_all())


def test_a_first_child_value_the_draw_also_gives_is_a_warning(tmp_path):
    from misata.lint import lint_schema
    spec = _opening_spec(first_child={"kind": "opening_deposit"})
    spec["tables"]["postings"]["columns"]["kind"]["profiles"] = [
        {"when": "posted_on > '2024-06-01'", "probabilities": [0.1, 0.3, 0.6]}]
    config = _yaml_schema(spec, tmp_path)
    warnings_ = [f.message for f in lint_schema(config) if f.severity == "warning"]
    assert any("'opening_deposit' weight" in w for w in warnings_)
    assert "'opening_deposit' weight" in misata.explain(config).summary()
    clean = _opening_deposits(tmp_path, first_child={"kind": "opening_deposit"})
    assert not [f for f in lint_schema(clean) if "weight in its own draw" in f.message]


def test_the_certificate_checks_every_first_child(tmp_path):
    config = _opening_deposits(tmp_path, first_child={"kind": "opening_deposit"})
    tables = misata.generate_from_schema(config)
    explained = misata.explain(config)
    assert any(i["kind"] == "first_child" for i in explained.invariants)
    assert "first_child: each accounts row's first postings row holds kind=opening_deposit" \
        in explained.summary()
    held = attest(_write(tables, tmp_path), config, write=False)
    assert held.passed, held.summary()
    postings = tables["postings"].copy()
    relabelled = postings.index[postings.kind == "opening_deposit"][0]
    postings.loc[relabelled, "kind"] = "deposit"
    broken = tmp_path / "broken"
    broken.mkdir()
    failed = attest(_write({**tables, "postings": postings}, broken), config, write=False)
    assert not failed.passed
    assert [i["id"] for i in failed.failures] == \
        ["accounts.account_id->postings.account_id.first_child"]


def test_a_later_writer_of_a_first_child_column_is_listed(tmp_path):
    from misata.composition import column_writers
    config = _opening_deposits(tmp_path, first_child={"kind": "opening_deposit"})
    assert column_writers(config, "postings")["kind"] == ["first_child accounts->postings"]
    assert column_writers(config, "postings")["posted_on"] == ["first_child accounts->postings"]

