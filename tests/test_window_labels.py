"""Window labels: 1 exactly when an entity's event falls in ``[t, t + window]``.

The label is computed from the final timestamps, so it is exact by
construction; the certificate recomputes it in SQL, and the audit recomputes
it again with a different algorithm.
"""

import copy

import duckdb
import numpy as np
import pandas as pd
import pytest
import yaml
from pydantic import ValidationError

import misata
from misata.attestation import _typed_condition, attest, derive_invariants
from misata.coherence import coherence_audit
from misata.composition import PASS_ORDER, column_writers
from misata.feasibility import InfeasibleSchema, find_conflicts
from misata.rules.binding import implied_bindings
from misata.rules.enforce import COMPILERS, compile_rules
from misata.schema import Column, Degradation, SensorResponse, WindowEvent, WindowLabel
from misata.simulator import DataSimulator
from misata.windowlabels import (
    apply_window_labels,
    event_mask,
    same_window_label,
    window_delta,
)
from chunking_support import chunked

WEAR = Degradation(table="readings", units=40, responses=[
    SensorResponse(column="wear", baseline=0.0, at_failure=1.0, noise=0.2, decimals=3,
                   floor=0.0)])

FAILURE_24 = WindowLabel(
    table="readings", time_column="cycle", entity_key="unit_id",
    label_column="failure_within_24", window=24,
    event=WindowEvent(table="readings", time_column="cycle", entity_key="unit_id",
                      where={"machine_failure": 1}))

SESSIONS = {
    "name": "shop", "seed": 7,
    "tables": {
        "users": {"rows": 60, "columns": {
            "user_id": {"type": "int", "unique": True, "min": 1, "max": 60}}},
        "sessions": {"rows": 900, "columns": {
            "session_id": {"type": "int", "unique": True, "min": 1, "max": 900},
            "user_id": {"type": "foreign_key"},
            "started_at": {"type": "datetime", "start": "2025-01-01", "end": "2025-03-31"}}},
        "purchases": {"rows": 150, "columns": {
            "purchase_id": {"type": "int", "unique": True, "min": 1, "max": 150},
            "user_id": {"type": "foreign_key"},
            "purchased_at": {"type": "datetime", "start": "2025-01-01", "end": "2025-03-31"},
            "status": {"type": "categorical", "choices": ["paid", "refunded"],
                       "probabilities": [0.8, 0.2]}}},
    },
    "relationships": [
        {"parent_table": "users", "child_table": "sessions",
         "parent_key": "user_id", "child_key": "user_id"},
        {"parent_table": "users", "child_table": "purchases",
         "parent_key": "user_id", "child_key": "user_id"},
    ],
    "window_labels": [{
        "table": "sessions", "time_column": "started_at", "entity_key": "user_id",
        "label_column": "buys_within_7d", "window": "7d",
        "event": {"table": "purchases", "time_column": "purchased_at",
                  "entity_key": "user_id", "where": {"status": "paid"}}}],
}


def _spec(window, where=None, **changes) -> WindowLabel:
    fields = dict(table="r", time_column="t", entity_key="unit", label_column="soon",
                  window=window, event=WindowEvent(table="e", time_column="t",
                                                   entity_key="unit", where=where))
    fields.update(changes)
    return WindowLabel(**fields)


def _schema_with(spec: Degradation, **changes) -> dict:
    schema = {"name": "fleet", "seed": 2020,
              "tables": {"readings": {"rows": 10, "columns": {
                  "quality": {"type": "categorical", "choices": ["L", "M", "H"]}}}},
              "degradations": [spec.model_dump()]}
    schema.update(changes)
    return schema


def _write(tables: dict, directory):
    for name, frame in tables.items():
        frame.to_parquet(directory / f"{name}.parquet", index=False)
    return directory


def _brute_force(rows: pd.DataFrame, events: pd.DataFrame, spec: WindowLabel) -> list:
    """The label row by row, straight from its definition."""
    delta = window_delta(spec.window)
    out = []
    for _, row in rows.iterrows():
        mine = events[events[spec.event.entity_key] == row[spec.entity_key]]
        times = mine[spec.event.time_column]
        out.append(int(((times >= row[spec.time_column])
                        & (times <= row[spec.time_column] + delta)).any()))
    return out


def _kinds(config) -> list:
    return [c.kind for c in find_conflicts(config)]


# --------------------------------------------------------------------------- #
# The label itself
# --------------------------------------------------------------------------- #

def test_label_is_one_exactly_within_the_closed_window():
    rows = pd.DataFrame({"unit": [1] * 6, "cycle": [1, 2, 3, 4, 5, 6]})
    events = pd.DataFrame({"unit": [1], "cycle": [6], "failed": [1]})
    spec = WindowLabel(table="r", time_column="cycle", entity_key="unit", label_column="soon",
                       window=2, event=WindowEvent(table="e", time_column="cycle",
                                                   entity_key="unit", where={"failed": 1}))
    assert apply_window_labels(rows, events, spec)["soon"].tolist() == [0, 0, 0, 1, 1, 1]


def test_timestamp_window():
    event = pd.Timestamp("2025-03-05 13:30:00")
    offsets = [pd.Timedelta(hours=-25), pd.Timedelta(hours=-24, seconds=-1),
               pd.Timedelta(hours=-24), pd.Timedelta(minutes=-1), pd.Timedelta(0),
               pd.Timedelta(hours=1)]
    rows = pd.DataFrame({"unit": [1] * 6, "t": [event + o for o in offsets]})
    events = pd.DataFrame({"unit": [1], "t": [event]})
    labels = apply_window_labels(rows, events, _spec("24h"))["soon"].tolist()
    assert labels == [0, 0, 1, 1, 1, 0]


def test_timezone_aware_times_compare_as_utc_instants():
    rows = pd.DataFrame({"unit": [1, 1], "t": pd.to_datetime(
        ["2025-03-05 08:00", "2025-03-04 07:59"]).tz_localize("America/New_York")})
    events = pd.DataFrame({"unit": [1], "t": [pd.Timestamp("2025-03-05 13:00")]})
    assert apply_window_labels(rows, events, _spec("1d"))["soon"].tolist() == [1, 0]


def test_several_events_entities_without_events_and_row_order():
    rng = np.random.default_rng(3)
    rows = pd.DataFrame({"unit": rng.integers(1, 6, 400), "t": rng.integers(0, 200, 400)})
    events = pd.DataFrame({"unit": rng.integers(1, 4, 40), "t": rng.integers(0, 200, 40)})
    spec = _spec(15)
    labelled = apply_window_labels(rows, events, spec)
    assert labelled["soon"].tolist() == _brute_force(rows, events, spec)
    assert (labelled.loc[labelled["unit"] >= 4, "soon"] == 0).all()
    assert labelled.drop(columns="soon").equals(rows)
    assert labelled["soon"].dtype == np.int64


def test_where_selects_events_by_value_and_by_membership():
    rows = pd.DataFrame({"unit": [1, 1, 2], "t": [0, 10, 0]})
    events = pd.DataFrame({"unit": [1, 1, 2], "t": [5, 12, 3], "kind": ["a", "b", "c"]})
    assert apply_window_labels(rows, events, _spec(5, {"kind": "b"}))["soon"].tolist() \
        == [0, 1, 0]
    assert apply_window_labels(rows, events, _spec(5, {"kind": ["a", "c"]}))["soon"].tolist() \
        == [1, 0, 1]


def test_text_event_values_match_typed_columns_as_sql_does():
    rows = pd.DataFrame({"unit": [1, 2], "t": [0, 0]})
    events = pd.DataFrame({"unit": [1, 2], "t": [1, 1], "failed": [1, 0],
                           "flag": [True, False]})
    declared = {"failed": Column(name="failed", type="int"),
                "flag": Column(name="flag", type="boolean")}
    assert apply_window_labels(rows, events, _spec(2, {"failed": ["1"]}), declared)[
        "soon"].tolist() == [1, 0]
    assert apply_window_labels(rows, events, _spec(2, {"flag": "true"}), declared)[
        "soon"].tolist() == [1, 0]


def test_missing_times_and_entities_are_never_labelled():
    rows = pd.DataFrame({"unit": [1, None, 1], "t": [0.0, 0.0, None]})
    events = pd.DataFrame({"unit": [1, None], "t": [1.0, None]})
    assert apply_window_labels(rows, events, _spec(2))["soon"].tolist() == [1, 0, 0]


def test_no_events_labels_every_row_zero():
    rows = pd.DataFrame({"unit": [1, 2], "t": [0, 1]})
    events = pd.DataFrame({"unit": pd.Series([], dtype=int), "t": pd.Series([], dtype=int)})
    assert apply_window_labels(rows, events, _spec(2))["soon"].tolist() == [0, 0]


@pytest.mark.parametrize("window, delta", [
    (24, 24.0), (0.5, 0.5), ("30m", pd.Timedelta(minutes=30)),
    ("24h", pd.Timedelta(hours=24)), ("7d", pd.Timedelta(days=7))])
def test_window_delta(window, delta):
    assert window_delta(window) == delta


@pytest.mark.parametrize("window", ["24", "24 h", "1w", "-1h", True, float("inf")])
def test_a_malformed_window_is_refused_at_parse(window):
    with pytest.raises(ValidationError, match="window"):
        _spec(window)


@pytest.mark.parametrize("declared,column,wanted", [
    ({"type": "int"}, [0, 1], "1"),
    ({"type": "int"}, ["0", "1"], 1),
    ({"type": "float"}, [0.0, 1.0], [1, 2]),
    ({"type": "boolean"}, [False, True], "true"),
    ({"type": "boolean"}, ["false", "true"], True),
    ({"type": "categorical", "distribution_params": {"choices": [0, 1]}}, ["0", "1"], 1),
    ({"type": "categorical", "distribution_params": {"choices": [0, 1]}}, [0, 1], "1"),
    ({"type": "text"}, ["no", "yes"], "yes"),
], ids=["text-on-int", "int-on-int-held-as-text", "list-on-float", "text-on-bool",
        "bool-on-bool-held-as-text", "int-choice-held-as-text", "text-on-int-choice", "text"])
def test_a_where_value_matches_as_the_certificate_reads_it(declared, column, wanted):
    spec = Column(name="k", **declared)
    events = pd.DataFrame({"k": column})
    assert event_mask(events, {"k": wanted}, {"k": spec}).tolist() == [False, True]
    con = duckdb.connect()
    con.register("events", events)
    sql = _typed_condition(spec, "k", wanted, "events")
    assert [row[0] for row in con.execute(f"SELECT {sql} FROM events").fetchall()] == \
        [False, True]


def test_equal_declarations_spelled_differently_are_the_same():
    assert same_window_label(_spec(24, {"failed": 1}), _spec(24.0, {"failed": ["1"]}))
    assert not same_window_label(_spec(24, {"failed": 1}), _spec(25, {"failed": 1}))


# --------------------------------------------------------------------------- #
# Generation
# --------------------------------------------------------------------------- #

def test_degradation_failure_window_is_exact_and_attests(tmp_path):
    config = misata.compat.from_dict_schema(
        _schema_with(WEAR, window_labels=[FAILURE_24.model_dump()]))
    tables = misata.generate_from_schema(config)
    df = tables["readings"]
    life = df.groupby("unit_id")["cycle"].transform("max")
    assert (df["failure_within_24"] == (df["cycle"] >= life - 24).astype(int)).all()
    result = attest(_write(tables, tmp_path), config)
    assert result.passed, result.summary()
    assert "event_labels.window_label_agrees" in [r["rule"] for r in result.rules]
    assert "readings.failure_within_24.window_label" in [i["id"] for i in result.invariants]


def test_a_separate_event_table_with_timestamps(tmp_path):
    config = misata.compat.from_dict_schema(SESSIONS)
    tables = misata.generate_from_schema(config)
    sessions, purchases = tables["sessions"], tables["purchases"]
    spec = config.window_labels[0]
    expected = _brute_force(sessions, purchases[purchases["status"] == "paid"], spec)
    assert sessions["buys_within_7d"].tolist() == expected
    assert 0 < sum(expected) < len(expected)
    assert (sessions["started_at"].dt.time != pd.Timestamp("00:00").time()).any()
    result = attest(_write(tables, tmp_path), config)
    assert result.passed, result.summary()
    assert "sessions.buys_within_7d.window_label" in [i["id"] for i in result.invariants]


def _collect(stream) -> dict:
    out: dict = {}
    for name, batch in stream:
        out.setdefault(name, []).append(batch)
    return {name: pd.concat(parts, ignore_index=True) for name, parts in out.items()}


def test_labels_do_not_depend_on_batch_size_or_streaming():
    fleet = _schema_with(WEAR, window_labels=[FAILURE_24.model_dump()])
    whole = misata.generate_from_schema(misata.compat.from_dict_schema(fleet))
    small = _collect(DataSimulator(misata.compat.from_dict_schema(fleet), batch_size=97)
                     .generate_all())
    streamed = _collect(misata.generate_stream(misata.compat.from_dict_schema(fleet)))
    fingerprint = misata.fingerprint(whole)["__all__"]
    assert misata.fingerprint(small)["__all__"] == fingerprint
    assert misata.fingerprint(streamed)["__all__"] == fingerprint


def test_labels_follow_the_rows_at_any_batch_size_and_when_streamed():
    whole = misata.generate_from_schema(misata.compat.from_dict_schema(SESSIONS))
    streamed = _collect(misata.generate_stream(misata.compat.from_dict_schema(SESSIONS)))
    assert misata.fingerprint(streamed)["__all__"] == misata.fingerprint(whole)["__all__"]
    small = _collect(chunked(misata.compat.from_dict_schema(SESSIONS), 97)
                     .generate_all())
    spec = misata.compat.from_dict_schema(SESSIONS).window_labels[0]
    purchases = small["purchases"]
    assert small["sessions"]["buys_within_7d"].tolist() == _brute_force(
        small["sessions"], purchases[purchases["status"] == "paid"], spec)


def test_labels_are_written_after_every_other_pass():
    config = misata.compat.from_dict_schema(SESSIONS)
    assert PASS_ORDER[-1] == "window_label"
    assert column_writers(config, "sessions") == {"buys_within_7d": ["window_labels"]}


# --------------------------------------------------------------------------- #
# The certificate's SQL
# --------------------------------------------------------------------------- #

def _observed(spec: WindowLabel, rows: pd.DataFrame, events: pd.DataFrame) -> str:
    schema = misata.compat.from_dict_schema({
        "name": "w", "tables": {
            spec.table: {"rows": 1, "columns": {
                spec.entity_key: {"type": "int"},
                spec.time_column: {"type": "datetime" if isinstance(spec.window, str)
                                   else "int"}}},
            spec.event.table: {"rows": 1, "columns": {
                spec.event.entity_key: {"type": "int"},
                spec.event.time_column: {"type": "datetime" if isinstance(spec.window, str)
                                         else "int"}}}},
        "window_labels": [spec.model_dump()]})
    (invariant,) = [i for i in derive_invariants(schema) if i.kind == "window_label"]
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.register(spec.table, rows)
    con.register(spec.event.table, events)
    return str(con.execute(invariant.sql).fetchone()[0])


def test_the_invariant_recomputes_the_closed_window_in_sql():
    event = pd.Timestamp("2025-03-05 13:30:00")
    offsets = [-25, -24, 0, 1]
    rows = pd.DataFrame({"unit": [1] * 4, "t": [event + pd.Timedelta(hours=o)
                                                for o in offsets]})
    events = pd.DataFrame({"unit": [1], "t": [event]})
    spec = _spec("24h")
    labelled = apply_window_labels(rows, events, spec)
    assert _observed(spec, labelled, events) == "0"
    flipped = labelled.assign(soon=1 - labelled["soon"])
    assert _observed(spec, flipped, events) == "4"
    assert _observed(spec, labelled.assign(soon=None), events) == "4"


def test_the_invariant_on_numeric_times_applies_the_where():
    rows = pd.DataFrame({"unit": [1, 1, 1], "t": [3, 4, 5]})
    events = pd.DataFrame({"unit": [1, 1], "t": [5, 6], "failed": [0, 1]})
    spec = _spec(2, {"failed": 1})
    labelled = apply_window_labels(rows, events, spec)
    assert labelled["soon"].tolist() == [0, 1, 1]
    assert _observed(spec, labelled, events) == "0"
    assert _observed(spec, labelled.assign(soon=[1, 1, 1]), events) == "1"


def test_a_tampered_label_fails_the_certificate(tmp_path):
    config = misata.compat.from_dict_schema(SESSIONS)
    tables = misata.generate_from_schema(config)
    tables["sessions"].loc[0, "buys_within_7d"] = 1 - tables["sessions"].loc[0, "buys_within_7d"]
    result = attest(_write(tables, tmp_path), config)
    assert {f["id"] for f in result.failures} == {
        "sessions.buys_within_7d.window_label",
        "rule.event_labels.window_label_agrees@1[sessions]"}


# --------------------------------------------------------------------------- #
# The audit
# --------------------------------------------------------------------------- #

def test_the_audit_recomputes_the_label():
    config = misata.compat.from_dict_schema(SESSIONS)
    tables = misata.generate_from_schema(config)
    clean = coherence_audit(tables, schema=config)
    assert "window_label_mismatch" not in [f.kind for f in clean.findings]
    tables["sessions"]["buys_within_7d"] = 1 - tables["sessions"]["buys_within_7d"]
    (finding,) = [f for f in coherence_audit(tables, schema=config).findings
                  if f.kind == "window_label_mismatch"]
    assert finding.rows_affected == len(tables["sessions"])
    assert (finding.table, finding.column) == ("sessions", "buys_within_7d")


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #

def _sessions_with(**label) -> dict:
    spec = {**SESSIONS["window_labels"][0], **label}
    return {**SESSIONS, "window_labels": [spec]}


def test_number_window_on_datetime_is_refused():
    config = misata.compat.from_dict_schema(_sessions_with(window=7))
    assert "window_unit_mismatch" in _kinds(config)
    with pytest.raises(InfeasibleSchema, match="window_unit_mismatch|duration"):
        misata.generate_from_schema(config)


def test_duration_window_on_a_numeric_time_is_refused():
    config = misata.compat.from_dict_schema(
        _schema_with(WEAR, window_labels=[{**FAILURE_24.model_dump(), "window": "24h"}]))
    assert "window_unit_mismatch" in _kinds(config)


def test_a_time_that_is_neither_number_nor_timestamp_is_refused():
    config = misata.compat.from_dict_schema(_sessions_with(
        event={**SESSIONS["window_labels"][0]["event"], "time_column": "status"}))
    assert "window_unit_mismatch" in _kinds(config)


def test_times_of_different_kinds_are_refused():
    config = misata.compat.from_dict_schema(_sessions_with(
        event={**SESSIONS["window_labels"][0]["event"], "time_column": "purchase_id"}))
    assert "window_unit_mismatch" in _kinds(config)


@pytest.mark.parametrize("change", [
    {"time_column": "ended_at"},
    {"entity_key": "account_id"},
    {"table": "visits"},
    {"event": {"table": "purchases", "time_column": "purchased_at", "entity_key": "user_id",
               "where": {"state": "paid"}}},
])
def test_unknown_tables_and_columns_are_refused(change):
    assert "window_label_unknown_column" in _kinds(misata.compat.from_dict_schema(_sessions_with(**change)))


@pytest.mark.parametrize("window", [-7, 0, "0d"])
def test_a_window_that_is_not_positive_is_refused(window):
    time_type = "int" if isinstance(window, int) else "datetime"
    spec = _sessions_with(window=window)
    if time_type == "int":
        spec = _sessions_with(window=window, time_column="session_id",
                              event={**SESSIONS["window_labels"][0]["event"],
                                     "time_column": "purchase_id"})
    assert "window_not_positive" in _kinds(misata.compat.from_dict_schema(spec))


@pytest.mark.parametrize("label", ["started_at", "user_id", "session_id"])
def test_a_label_over_another_column_is_refused(label):
    config = misata.compat.from_dict_schema(_sessions_with(label_column=label))
    assert "window_label_overwrites" in _kinds(config)


def test_a_label_another_declaration_writes_is_refused():
    config = misata.compat.from_dict_schema({
        **SESSIONS, "missingness": [{"table": "sessions", "column": "buys_within_7d",
                                     "rate": 0.1}]})
    assert "window_label_overwrites" in _kinds(config)


def test_a_label_over_a_degradation_column_is_refused():
    config = misata.compat.from_dict_schema(_schema_with(
        WEAR, window_labels=[{**FAILURE_24.model_dump(), "label_column": "rul_cycles"}]))
    assert "window_label_overwrites" in _kinds(config)


FLAGGED = {
    "name": "flags", "seed": 4,
    "tables": {"readings": {"rows": 300, "columns": {
        "reading_id": {"type": "int", "unique": True, "min": 1, "max": 300},
        "unit_id": {"type": "int", "min": 1, "max": 6},
        "cycle": {"type": "int", "min": 1, "max": 50},
        "failed": {"type": "int", "min": 0, "max": 1},
        "state": {"type": "categorical", "choices": ["true", "false", "unknown"]},
        "code": {"type": "categorical", "choices": [0, 1], "probabilities": [0.8, 0.2]}}}},
}


def _flagged(where: dict) -> dict:
    return {**FLAGGED, "window_labels": [{
        "table": "readings", "time_column": "cycle", "entity_key": "unit_id",
        "label_column": "soon", "window": 3,
        "event": {"table": "readings", "time_column": "cycle", "entity_key": "unit_id",
                  "where": where}}]}


@pytest.mark.parametrize("where", [{"failed": "1.5"}, {"failed": "yes"}, {"state": True},
                                   {"code": 2}],
                         ids=["fraction-on-int", "word-on-int", "bool-on-text-choices",
                              "outside-the-choices"])
def test_a_where_value_the_column_cannot_hold_is_refused(where):
    config = misata.compat.from_dict_schema(_flagged(where))
    assert "window_label_where_invalid" in _kinds(config)
    with pytest.raises(InfeasibleSchema, match="event.where readings"):
        misata.generate_from_schema(config)


def test_a_word_on_a_degradation_flag_is_refused():
    label = {**FAILURE_24.model_dump(), "event": {**FAILURE_24.event.model_dump(),
                                                  "where": {"machine_failure": "yes"}}}
    assert "window_label_where_invalid" in _kinds(
        misata.compat.from_dict_schema(_schema_with(WEAR, window_labels=[label])))


@pytest.mark.parametrize("where,values", [
    ({"failed": "1"}, ["1"]), ({"failed": 1.0}, ["1"]), ({"code": 1}, ["1"]),
    ({"code": "1"}, ["1"]), ({"state": "true"}, ["true"]),
], ids=["text-on-int", "float-on-int", "int-choice", "text-of-int-choice", "text-choice"])
def test_generation_certificate_and_rule_read_where_values_alike(tmp_path, where, values):
    config = misata.compat.from_dict_schema(_flagged(where))
    assert _kinds(config) == []
    tables = misata.generate_from_schema(config)
    assert 0 < tables["readings"]["soon"].sum() < len(tables["readings"])
    (binding,) = [b for b in implied_bindings(config)
                  if b.rule == "event_labels.window_label_agrees"]
    assert binding.params["event_values"] == values
    for fmt in ("csv", "parquet"):
        out = tmp_path / fmt
        out.mkdir()
        frame = tables["readings"]
        if fmt == "csv":
            frame.to_csv(out / "readings.csv", index=False)
        else:
            frame.to_parquet(out / "readings.parquet", index=False)
        result = attest(out, config)
        assert result.passed, result.summary()
        assert [r["status"] for r in result.rules] == ["passed"]


def test_a_valid_window_label_raises_no_conflict():
    assert _kinds(misata.compat.from_dict_schema(SESSIONS)) == []
    assert _kinds(misata.compat.from_dict_schema(
        _schema_with(WEAR, window_labels=[FAILURE_24.model_dump()]))) == []


# --------------------------------------------------------------------------- #
# Rules: implied bindings and enforcement
# --------------------------------------------------------------------------- #

def test_a_single_column_where_implies_the_rule():
    config = misata.compat.from_dict_schema(_schema_with(WEAR, window_labels=[FAILURE_24.model_dump()]))
    (binding,) = [b for b in implied_bindings(config)
                  if b.rule == "event_labels.window_label_agrees"]
    assert binding.source == "implied"
    assert binding.roles == {
        "rows": "readings", "rows_time": "cycle", "rows_entity": "unit_id",
        "label": "failure_within_24", "events": "readings", "events_time": "cycle",
        "events_entity": "unit_id", "events_kind": "machine_failure"}
    assert binding.params == {"event_values": ["1"], "window": 24}


@pytest.mark.parametrize("where", [None, {"status": "paid", "user_id": 1}])
def test_no_rule_is_implied_without_exactly_one_where_column(where):
    event = {**SESSIONS["window_labels"][0]["event"], "where": where}
    config = misata.compat.from_dict_schema(_sessions_with(event=event))
    assert [b for b in implied_bindings(config)
            if b.rule == "event_labels.window_label_agrees"] == []


BINDING = {"rule": "event_labels.window_label_agrees", "roles": {
    "rows": "sessions", "rows_time": "started_at", "rows_entity": "user_id",
    "label": "buys_within_7d", "events": "purchases", "events_time": "purchased_at",
    "events_entity": "user_id", "events_kind": "status"},
    "params": {"event_values": ["paid"], "window": "7d"}}


def test_binding_the_rule_adds_the_window_label():
    schema = {k: v for k, v in SESSIONS.items() if k != "window_labels"}
    sessions = schema["tables"]["sessions"]
    schema["tables"] = {**schema["tables"], "sessions": {**sessions, "columns": {
        **sessions["columns"], "buys_within_7d": {"type": "int", "min": 0, "max": 1}}}}
    compiled = compile_rules(misata.compat.from_dict_schema({**schema, "rules": [BINDING]}))
    assert compiled.conflicts == ()
    (label,) = compiled.schema.window_labels
    assert same_window_label(label, misata.compat.from_dict_schema(SESSIONS).window_labels[0])
    assert compiled.rules[0].added and not compiled.rules[0].satisfied


def test_binding_the_rule_to_a_declared_label_is_satisfied():
    compiled = compile_rules(misata.compat.from_dict_schema({**SESSIONS, "rules": [BINDING]}))
    assert compiled.conflicts == ()
    assert len(compiled.schema.window_labels) == 1
    assert compiled.rules[0].satisfied and not compiled.rules[0].added


def test_binding_the_rule_to_a_different_label_conflicts():
    binding = {**BINDING, "params": {"event_values": ["paid"], "window": "3d"}}
    compiled = compile_rules(misata.compat.from_dict_schema({**SESSIONS, "rules": [binding]}))
    assert [c.kind for c in compiled.conflicts] == ["rule_enforcement_conflict"]
    assert "window" in compiled.conflicts[0].arithmetic


def test_the_compiler_is_registered():
    assert "window_label" in COMPILERS


# --------------------------------------------------------------------------- #
# Schema forms
# --------------------------------------------------------------------------- #

def test_yaml_round_trip_and_editor_schema(tmp_path):
    from misata.yaml_schema import load_yaml_schema, save_yaml_schema

    jsonschema = pytest.importorskip("jsonschema")
    config = misata.compat.from_dict_schema(SESSIONS)
    path = tmp_path / "misata.yaml"
    save_yaml_schema(config, path)
    document = yaml.safe_load(path.read_text())
    assert document["window_labels"][0]["window"] == "7d"
    errors = list(jsonschema.Draft202012Validator(misata.experimental.json_schema()).iter_errors(document))
    assert errors == [], [e.message for e in errors]
    assert load_yaml_schema(path).window_labels == config.window_labels


def test_the_editor_schema_refuses_a_malformed_window():
    jsonschema = pytest.importorskip("jsonschema")
    document = {"name": "x", "tables": [], "window_labels": [
        {**SESSIONS["window_labels"][0], "window": "1w"}]}
    assert list(jsonschema.Draft202012Validator(misata.experimental.json_schema()).iter_errors(document))


def test_a_malformed_dict_label_is_refused_not_skipped():
    config = misata.compat.from_dict_schema(_sessions_with(window="1w"))
    assert "declaration_rejected" in _kinds(config)


def test_the_certificate_sql_quotes_every_value():
    spec = _spec(2, {"kind": ["it's", "b"]})
    rows = pd.DataFrame({"unit": [1], "t": [0]})
    events = pd.DataFrame({"unit": [1], "t": [1], "kind": ["it's"]})
    labelled = apply_window_labels(rows, events, spec)
    assert labelled["soon"].tolist() == [1]
    assert _observed(spec, labelled, events) == "0"


def test_duckdb_reads_the_written_label_as_an_integer(tmp_path):
    config = misata.compat.from_dict_schema(SESSIONS)
    tables = misata.generate_from_schema(config)
    _write(tables, tmp_path)
    kind = duckdb.sql(f"SELECT typeof(buys_within_7d) FROM '{tmp_path}/sessions.parquet' "
                      f"LIMIT 1").fetchall()[0][0]
    assert kind == "BIGINT"


def test_events_held_only_by_the_target_are_refused():
    from misata.exceptions import MisataError

    simulator = DataSimulator(misata.compat.from_dict_schema(SESSIONS), skip_tables=["purchases"])
    with pytest.raises(MisataError, match="purchases"):
        list(simulator.generate_all())


def test_a_window_label_is_part_of_the_spec_digest():
    with_label = misata.compat.from_dict_schema(SESSIONS)
    without = misata.compat.from_dict_schema({k: v for k, v in SESSIONS.items() if k != "window_labels"})
    assert '"window_labels"' not in without.spec_json()
    assert '"window_labels":[{' in with_label.spec_json().replace(" ", "")


# --------------------------------------------------------------------------- #
# Nothing generated reads a label: it is written last
# --------------------------------------------------------------------------- #

def _with_session_column(name: str, definition: dict) -> dict:
    sessions = SESSIONS["tables"]["sessions"]
    tables = {**SESSIONS["tables"], "sessions": {
        **sessions, "columns": {**sessions["columns"], name: definition}}}
    return {**SESSIONS, "tables": tables}


READERS = {
    "conditional missingness": {**SESSIONS, "missingness": [{
        "table": "sessions", "column": "started_at", "rate": 0.5,
        "when_column": "buys_within_7d", "when_value": 1}]},
    "formula": _with_session_column(
        "doubled", {"type": "int", "formula": "buys_within_7d * 2"}),
    "relationship filter": {
        **SESSIONS,
        "tables": {**SESSIONS["tables"], "visits": {"rows": 50, "columns": {
            "session_id": {"type": "foreign_key"}}}},
        "relationships": [*SESSIONS["relationships"], {
            "parent_table": "sessions", "child_table": "visits",
            "parent_key": "session_id", "child_key": "session_id",
            "filters": {"buys_within_7d": 1}}]},
    "constraint": {**SESSIONS, "constraints": [{
        "table": "sessions", "name": "late_if_buying", "type": "when_then",
        "when_column": "buys_within_7d", "when_op": "==", "when_value": 1,
        "then_column": "session_id", "then": "not_null"}]},
    "scenario event": {**SESSIONS, "events": [{
        "name": "promo", "table": "sessions", "column": "session_id",
        "condition": "buys_within_7d == 1", "modifier_type": "add", "modifier_value": 1}]},
    "column dependency": _with_session_column("tier", {
        "type": "categorical", "choices": ["a", "b"], "depends_on": "buys_within_7d",
        "mapping": {"0": ["a"], "1": ["b"]}}),
}


@pytest.mark.parametrize("schema", list(READERS.values()), ids=list(READERS))
def test_a_declaration_reading_the_label_is_refused(schema):
    # from_dict_schema routes envelope constraints into the table dicts it is
    # given, so each case parses its own copy.
    config = misata.compat.from_dict_schema(copy.deepcopy(schema))
    (conflict,) = [c for c in find_conflicts(config)
                   if c.kind == "window_label_read_before_written"]
    assert conflict.where == "sessions.buys_within_7d"
    assert conflict.declarations[0] == "window_labels[0] on sessions.buys_within_7d"
    assert len(conflict.declarations) >= 2


def test_the_same_column_name_on_another_table_is_not_a_reader():
    purchases = SESSIONS["tables"]["purchases"]
    schema = {**SESSIONS, "tables": {**SESSIONS["tables"], "purchases": {
        **purchases, "columns": {**purchases["columns"], "buys_within_7d": {
            "type": "int", "min": 0, "max": 1}, "doubled": {
            "type": "int", "formula": "buys_within_7d * 2"}}}}}
    assert "window_label_read_before_written" not in _kinds(misata.compat.from_dict_schema(schema))


def test_entity_keys_of_different_types_are_refused():
    purchases = SESSIONS["tables"]["purchases"]
    schema = {**SESSIONS, "tables": {**SESSIONS["tables"], "purchases": {
        **purchases, "columns": {**purchases["columns"],
                                 "buyer": {"type": "categorical", "choices": ["1", "2"]}}}}}
    event = {**SESSIONS["window_labels"][0]["event"], "entity_key": "buyer"}
    schema["window_labels"] = [{**SESSIONS["window_labels"][0], "event": event}]
    assert "window_entity_type_mismatch" in _kinds(misata.compat.from_dict_schema(schema))


def test_foreign_keys_compare_as_the_key_they_reference():
    assert "window_entity_type_mismatch" not in _kinds(misata.compat.from_dict_schema(SESSIONS))
