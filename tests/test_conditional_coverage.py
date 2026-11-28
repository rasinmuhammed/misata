"""Conditional child requirement: ``min_children`` held only for parents matching ``min_children_when``.

"Every inpatient encounter has at least one claim" says nothing about
outpatient encounters. The declaration covers the matching parents by
construction, leaves the others free to have none, refuses combinations
that cannot hold before any row exists, and is certified by an invariant
that recomputes the requirement on the written files.
"""

from __future__ import annotations

import copy
import json
import warnings
from pathlib import Path

import pandas as pd
import pytest

import misata
from misata.attestation import attest
from misata.feasibility import InfeasibleSchema, find_conflicts
from misata.schema import Relationship
from misata.simulator import DataSimulator

INVARIANT = "encounters.encounter_id->claims.encounter_id.min_children"

ENCOUNTER_CLAIMS = {
    "__seed__": 11,
    "encounters": {
        "__rows__": 400,
        "encounter_id": {"type": "integer", "unique": True, "min": 1, "max": 400},
        "encounter_type": {"type": "categorical",
                           "choices": ["outpatient", "emergency", "inpatient"],
                           "probabilities": [0.62, 0.23, 0.15]},
    },
    "claims": {
        "__rows__": 300,
        "claim_id": {"type": "integer", "unique": True, "min": 1, "max": 300},
        "encounter_id": {"type": "foreign_key", "references": "encounters.encounter_id"},
    },
    "__relationships__": [{"parent_table": "encounters", "parent_key": "encounter_id",
                           "child_table": "claims", "child_key": "encounter_id",
                           "min_children": 1,
                           "min_children_when": {"encounter_type": "inpatient"}}],
}


def _spec(**relationship) -> dict:
    spec = copy.deepcopy(ENCOUNTER_CLAIMS)
    spec["__relationships__"][0].update(relationship)
    return spec


def _generate(spec: dict, **kwargs) -> dict:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return misata.generate_from_schema(misata.from_dict_schema(spec), **kwargs)


def _per_parent(tables: dict) -> pd.Series:
    enc, claims = tables["encounters"], tables["claims"]
    return claims.groupby("encounter_id").size().reindex(enc["encounter_id"], fill_value=0)


def _matching(tables: dict, values) -> pd.Series:
    enc = tables["encounters"]
    return enc["encounter_type"].isin(values).to_numpy()


def _write(tables: dict, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name, frame in tables.items():
        frame.to_csv(directory / f"{name}.csv", index=False)
    return directory


def _kinds(spec: dict) -> set:
    return {c.kind for c in find_conflicts(misata.from_dict_schema(spec))}


# --------------------------------------------------------------------------- #
# Generation
# --------------------------------------------------------------------------- #

def test_only_matching_parents_are_covered():
    tables = _generate(ENCOUNTER_CLAIMS)
    enc, claims = tables["encounters"], tables["claims"]
    covered = set(claims["encounter_id"])
    inpatient = set(enc.loc[enc["encounter_type"] == "inpatient", "encounter_id"])
    assert inpatient and inpatient <= covered
    assert len(set(enc["encounter_id"]) - covered) > 0


def test_a_membership_condition_covers_every_listed_value():
    spec = _spec(min_children=2, min_children_when={"encounter_type": ["inpatient", "emergency"]})
    spec["claims"]["__rows__"] = 500
    spec["claims"]["claim_id"]["max"] = 500
    tables = _generate(spec)
    counts = _per_parent(tables)
    matching = _matching(tables, ["inpatient", "emergency"])
    assert counts[matching].min() >= 2
    assert (counts[~matching] == 0).any()


def test_non_matching_parents_keep_popularity_weighted_children():
    tables = _generate(ENCOUNTER_CLAIMS)
    outpatient = _per_parent(tables)[_matching(tables, ["outpatient"])]
    assert outpatient.sum() > 0 and outpatient.max() >= 3


def test_filters_restrict_the_targets_and_the_condition_narrows_coverage():
    spec = _spec()
    spec["encounters"]["status"] = {"type": "categorical", "choices": ["open", "closed"],
                                    "probabilities": [0.3, 0.7]}
    spec["__relationships__"][0]["filters"] = {"status": "closed"}
    tables = _generate(spec)
    enc, counts = tables["encounters"], _per_parent(tables)
    closed = (enc["status"] == "closed").to_numpy()
    inpatient = (enc["encounter_type"] == "inpatient").to_numpy()
    assert counts[~closed].sum() == 0
    assert counts[closed & inpatient].min() >= 1
    assert (counts[closed & ~inpatient] == 0).any()


def test_coverage_holds_in_small_batches_and_streams_like_a_whole_run():
    schema = misata.from_dict_schema(ENCOUNTER_CLAIMS)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        whole = misata.generate_from_schema(schema)
        small = {}
        for name, frame in DataSimulator(schema, batch_size=7).generate_all():
            small.setdefault(name, []).append(frame)
        streamed = {}
        for name, frame in misata.generate_stream(schema):
            streamed.setdefault(name, []).append(frame)
    small = {n: pd.concat(f, ignore_index=True) for n, f in small.items()}
    streamed = {n: pd.concat(f, ignore_index=True) for n, f in streamed.items()}
    assert _per_parent(small)[_matching(small, ["inpatient"])].min() >= 1
    assert misata.fingerprint(streamed)["__all__"] == misata.fingerprint(whole)["__all__"]


def test_same_seed_same_rows():
    a, b = _generate(ENCOUNTER_CLAIMS), _generate(ENCOUNTER_CLAIMS)
    assert misata.fingerprint(a)["__all__"] == misata.fingerprint(b)["__all__"]


def test_matching_parents_beyond_the_context_cap_are_covered(monkeypatch):
    monkeypatch.setattr(DataSimulator, "MAX_CONTEXT_ROWS", 50)
    tables = _generate(ENCOUNTER_CLAIMS)
    assert _per_parent(tables)[_matching(tables, ["inpatient"])].min() >= 1


# --------------------------------------------------------------------------- #
# Certificate
# --------------------------------------------------------------------------- #

def test_conditional_coverage_is_attested(tmp_path):
    schema = misata.from_dict_schema(ENCOUNTER_CLAIMS)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    result = attest(_write(tables, tmp_path), schema, write=False)
    assert result.passed, result.summary()
    assert any(i["kind"] == "min_children" and i["id"] == INVARIANT for i in result.invariants)


def test_an_uncovered_matching_parent_fails_the_certificate(tmp_path):
    schema = misata.from_dict_schema(ENCOUNTER_CLAIMS)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    enc = tables["encounters"]
    doomed = enc.loc[enc["encounter_type"] == "inpatient", "encounter_id"].iloc[0]
    tables["claims"] = tables["claims"][tables["claims"]["encounter_id"] != doomed]
    failures = {f["id"] for f in attest(_write(tables, tmp_path), schema, write=False).failures}
    assert INVARIANT in failures


def test_an_uncovered_non_matching_parent_still_passes(tmp_path):
    schema = misata.from_dict_schema(ENCOUNTER_CLAIMS)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    enc = tables["encounters"]
    spared = set(enc.loc[enc["encounter_type"] != "inpatient", "encounter_id"])
    tables["claims"] = tables["claims"][~tables["claims"]["encounter_id"].isin(spared)]
    assert attest(_write(tables, tmp_path), schema, write=False).passed


def test_filters_are_part_of_the_certified_predicate(tmp_path):
    spec = _spec()
    spec["encounters"]["status"] = {"type": "categorical", "choices": ["open", "closed"],
                                    "probabilities": [0.3, 0.7]}
    spec["__relationships__"][0]["filters"] = {"status": ["closed"]}
    schema = misata.from_dict_schema(spec)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    invariant = next(i for i in attest(_write(tables, tmp_path), schema, write=False).invariants
                     if i["id"] == INVARIANT)
    assert invariant["passed"] and "'closed'" in invariant["sql"]
    assert "'inpatient'" in invariant["sql"]


def test_a_boolean_condition_is_read_typed(tmp_path):
    spec = _spec(min_children_when={"is_inpatient": True})
    spec["encounters"]["is_inpatient"] = {"type": "boolean", "probability": 0.2}
    schema = misata.from_dict_schema(spec)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    flagged = tables["encounters"]["is_inpatient"].astype(bool).to_numpy()
    assert flagged.any() and _per_parent(tables)[flagged].min() >= 1
    result = attest(_write(tables, tmp_path), schema, write=False)
    assert result.passed and INVARIANT in {i["id"] for i in result.invariants}


def test_a_relationship_with_filters_and_no_condition_is_not_certified_as_before():
    spec = _spec(min_children_when=None)
    spec["encounters"]["status"] = {"type": "categorical", "choices": ["open", "closed"]}
    spec["__relationships__"][0]["filters"] = {"status": "closed"}
    from misata.attestation import derive_invariants
    ids = {i.id for i in derive_invariants(misata.from_dict_schema(spec))}
    assert INVARIANT not in ids


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #

def test_conditional_coverage_beyond_capacity_is_refused():
    spec = _spec()
    spec["encounters"]["__rows__"] = 1000
    spec["encounters"]["encounter_id"]["max"] = 1000
    spec["encounters"]["encounter_type"]["probabilities"] = [0.05, 0.05, 0.9]
    spec["claims"]["__rows__"] = 10
    spec["claims"]["claim_id"]["max"] = 10
    conflicts = find_conflicts(misata.from_dict_schema(spec))
    capacity = [c for c in conflicts if c.kind == "min_children_exceeds_capacity"]
    assert capacity and "900" in capacity[0].arithmetic
    with pytest.raises(InfeasibleSchema):
        _generate(spec)


def test_capacity_counts_only_the_matching_share():
    spec = _spec()
    spec["claims"]["__rows__"] = 100
    spec["claims"]["claim_id"]["max"] = 100
    assert "min_children_exceeds_capacity" not in _kinds(spec)
    spec["__relationships__"][0]["min_children"] = 2
    assert "min_children_exceeds_capacity" in _kinds(spec)


def test_a_condition_on_a_missing_column_is_refused():
    assert "min_children_when_invalid" in _kinds(_spec(min_children_when={"ward": "icu"}))


def test_a_value_outside_the_declared_choices_is_refused():
    conflicts = [c for c in find_conflicts(misata.from_dict_schema(
        _spec(min_children_when={"encounter_type": ["inpatient", "inpatinet"]})))
        if c.kind == "min_children_when_invalid"]
    assert conflicts and "inpatinet" in conflicts[0].arithmetic


def test_a_condition_without_a_minimum_is_refused():
    assert "min_children_when_invalid" in _kinds(_spec(min_children=0))


def test_a_condition_on_a_column_rewritten_after_the_key_is_refused():
    spec = _spec()
    spec["__typos__"] = [{"table": "encounters", "column": "encounter_type", "count": 5}]
    conflicts = [c for c in find_conflicts(misata.from_dict_schema(spec))
                 if c.kind == "min_children_when_invalid"]
    assert conflicts and "typos" in conflicts[0].arithmetic


def test_a_condition_on_a_lifecycle_state_reads_the_final_states(tmp_path):
    spec = _spec(min_children_when={"stage": "closed"})
    spec["encounters"]["stage"] = {"type": "string"}
    spec["encounters"]["opened_on"] = {"type": "date", "start": "2025-01-01",
                                       "end": "2025-06-30"}
    spec["encounters"]["closed_at"] = {"type": "datetime", "nullable": True}
    spec["encounters"]["__lifecycles__"] = [{
        "name": "stage", "state_column": "stage", "start_column": "opened_on",
        "initial": "open",
        "states": [{"name": "open"},
                   {"name": "closed", "timestamp": "closed_at", "terminal": True}],
        "transitions": [["open", "closed"]], "weights": {"open": 0.6, "closed": 0.4}}]
    schema = misata.from_dict_schema(spec)
    assert "min_children_when_invalid" not in {c.kind for c in find_conflicts(schema)}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    closed = (tables["encounters"]["stage"] == "closed").to_numpy()
    counts = _per_parent(tables)
    assert closed.any() and counts[closed].min() >= 1 and (counts[~closed] == 0).any()
    result = attest(_write(tables, tmp_path), schema, write=False)
    assert result.passed and INVARIANT in {i["id"] for i in result.invariants}


def test_a_condition_on_a_self_reference_is_refused():
    spec = {
        "employees": {"__rows__": 20,
                      "employee_id": {"type": "integer", "unique": True, "min": 1, "max": 20},
                      "grade": {"type": "categorical", "choices": ["staff", "lead"]},
                      "manager_id": {"type": "foreign_key",
                                     "references": "employees.employee_id"}},
        "__relationships__": [{"parent_table": "employees", "parent_key": "employee_id",
                               "child_table": "employees", "child_key": "manager_id",
                               "min_children": 1, "min_children_when": {"grade": "lead"}}],
    }
    assert "min_children_when_invalid" in _kinds(spec)


# --------------------------------------------------------------------------- #
# Schema surface
# --------------------------------------------------------------------------- #

def test_the_condition_is_left_out_of_the_digest_text_while_unset():
    plain = misata.from_dict_schema(_spec(min_children_when=None))
    assert "min_children_when" not in plain.spec_json()
    assert '"min_children_when":{"encounter_type":"inpatient"}' in \
        misata.from_dict_schema(ENCOUNTER_CLAIMS).spec_json().replace(" ", "")


def test_inline_foreign_key_carries_the_condition():
    spec = copy.deepcopy(ENCOUNTER_CLAIMS)
    del spec["__relationships__"]
    spec["claims"]["encounter_id"] = {"type": "foreign_key", "foreign_key": {
        "table": "encounters", "column": "encounter_id", "min_children": 1,
        "min_children_when": {"encounter_type": "inpatient"}}}
    rel = misata.from_dict_schema(spec).relationships[0]
    assert rel.min_children_when == {"encounter_type": "inpatient"}


def test_yaml_relationship_carries_the_condition(tmp_path):
    from misata.yaml_schema import load_yaml_schema
    path = tmp_path / "misata.yaml"
    path.write_text(
        "tables:\n"
        "  encounters:\n"
        "    rows: 10\n"
        "    columns:\n"
        "      encounter_id: {type: int, unique: true, min: 1, max: 10}\n"
        "      encounter_type: {type: categorical, choices: [outpatient, inpatient]}\n"
        "  claims:\n"
        "    rows: 20\n"
        "    columns:\n"
        "      encounter_id: {type: foreign_key}\n"
        "relationships:\n"
        "  - {parent: encounters.encounter_id, child: claims.encounter_id, min_children: 1,\n"
        "     min_children_when: {encounter_type: inpatient}}\n")
    rel = load_yaml_schema(path).relationships[0]
    assert rel.min_children_when == {"encounter_type": "inpatient"}


def test_the_published_json_schema_accepts_the_condition():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((Path(misata.__file__).parent / "_schemas" /
                         "misata.schema.json").read_text())
    document = {"name": "care", "tables": {
        "encounters": {"rows": 10, "columns": {
            "encounter_type": {"type": "categorical", "choices": ["outpatient", "inpatient"]}}},
        "claims": {"rows": 20, "columns": {"encounter_id": {"type": "foreign_key"}}}},
        "relationships": [{"parent": "encounters.encounter_id", "child": "claims.encounter_id",
                           "min_children": 1,
                           "min_children_when": {"encounter_type": ["inpatient"]}}]}
    assert list(jsonschema.Draft202012Validator(schema).iter_errors(document)) == []


def test_the_model_defaults_to_no_condition():
    rel = Relationship(parent_table="a", child_table="b", parent_key="id", child_key="a_id")
    assert rel.min_children_when is None


def test_appending_children_covers_the_matching_parents_already_stored(tmp_path):
    import sqlite3

    from misata.db import seed_database

    schema = misata.from_dict_schema(ENCOUNTER_CLAIMS)
    url = f"sqlite:///{tmp_path / 'care.db'}"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        seed_database(schema, url, create=True)
        with sqlite3.connect(tmp_path / "care.db") as conn:
            conn.execute("DELETE FROM claims")
        seed_database(schema, url, append=True)
    with sqlite3.connect(tmp_path / "care.db") as conn:
        uncovered = conn.execute(
            "SELECT COUNT(*) FROM encounters e WHERE e.encounter_type = 'inpatient' AND NOT "
            "EXISTS (SELECT 1 FROM claims c WHERE c.encounter_id = e.encounter_id)").fetchone()[0]
        claims = conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0]
    assert claims == 300 and uncovered == 0


def test_the_condition_columns_are_recorded_as_read_by_the_relationship():
    from misata.composition import column_readers

    readers = column_readers(misata.from_dict_schema(ENCOUNTER_CLAIMS), "encounters")
    assert readers == {"encounter_type": ["min_children_when encounters->claims"]}


def test_coverage_composes_with_temporal_eligibility(tmp_path):
    spec = _spec(parent_time="admitted_at", child_time="submitted_at")
    spec["encounters"]["admitted_at"] = {"type": "datetime", "start": "2025-01-01",
                                         "end": "2025-06-30"}
    spec["claims"]["submitted_at"] = {"type": "datetime", "start": "2025-01-01",
                                      "end": "2025-12-31"}
    schema = misata.from_dict_schema(spec)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    merged = tables["claims"].merge(tables["encounters"], on="encounter_id")
    assert (pd.to_datetime(merged["submitted_at"]) >= pd.to_datetime(merged["admitted_at"])).all()
    assert _per_parent(tables)[_matching(tables, ["inpatient"])].min() >= 1
    assert attest(_write(tables, tmp_path), schema, write=False).passed


def test_a_condition_on_a_unique_key_is_refused():
    spec = _spec()
    spec["claims"]["encounter_id"]["unique"] = True
    assert "min_children_when_invalid" in _kinds(spec)


# --------------------------------------------------------------------------- #
# Realised capacity, typed values, skipped claims
# --------------------------------------------------------------------------- #

def _near_capacity(seed: int) -> dict:
    spec = _spec()
    spec["__seed__"] = seed
    spec["encounters"]["__rows__"] = 1000
    spec["encounters"]["encounter_id"]["max"] = 1000
    spec["claims"]["__rows__"] = 150
    spec["claims"]["claim_id"]["max"] = 150
    return spec


def test_matching_parents_beyond_the_child_rows_are_refused_or_all_covered():
    refused = covered = 0
    for seed in range(12):
        try:
            tables = _generate(_near_capacity(seed))
        except InfeasibleSchema as exc:
            assert [c.kind for c in exc.conflicts] == ["min_children_exceeds_capacity"]
            assert "generated encounters rows match" in exc.conflicts[0].arithmetic
            refused += 1
            continue
        assert _per_parent(tables)[_matching(tables, ["inpatient"])].min() >= 1
        covered += 1
    assert refused and covered


def test_lenient_generation_warns_instead_of_refusing_realised_capacity():
    schema = misata.from_dict_schema(_near_capacity(next(
        seed for seed in range(12) if _realised_inpatient(seed) > 150)))
    with pytest.warns(Warning, match="min_children=1 needs at least"):
        tables = misata.generate_from_schema(schema, strict=False)
    assert len(tables["claims"]) == 150


def _realised_inpatient(seed: int) -> int:
    spec = _near_capacity(seed)
    del spec["__relationships__"]
    spec["claims"]["encounter_id"] = {"type": "integer", "min": 1, "max": 1000}
    tables = _generate(spec)
    return int((tables["encounters"]["encounter_type"] == "inpatient").sum())


def test_an_unknown_matching_share_is_left_to_the_realised_count():
    spec = _spec(min_children_when={"severity": 3})
    spec["encounters"]["severity"] = {"type": "integer", "min": 1, "max": 5}
    assert "min_children_exceeds_capacity" not in _kinds(spec)
    tables = _generate(spec)
    severe = (tables["encounters"]["severity"] == 3).to_numpy()
    assert severe.any() and _per_parent(tables)[severe].min() >= 1


@pytest.mark.parametrize("column, declared, written, typed", [
    ("severity", {"type": "integer", "min": 1, "max": 5}, "3", 3),
    ("ward", {"type": "categorical", "choices": ["1", "2", "3"]}, 2, "2"),
    ("seen_on", {"type": "date", "start": "2025-01-01", "end": "2025-01-04"},
     "2025-01-02", pd.Timestamp("2025-01-02")),
    ("urgent", {"type": "boolean", "probability": 0.2}, "true", True),
])
def test_a_condition_value_is_read_as_the_column_type(tmp_path, column, declared, written,
                                                      typed):
    spec = _spec(min_children_when={column: written})
    spec["encounters"][column] = declared
    schema = misata.from_dict_schema(spec)
    assert "min_children_when_invalid" not in {c.kind for c in find_conflicts(schema)}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    values = tables["encounters"][column]
    if isinstance(typed, pd.Timestamp):
        values = pd.to_datetime(values)
    matching = (values == typed).to_numpy()
    assert matching.any() and _per_parent(tables)[matching].min() >= 1
    result = attest(_write(tables, tmp_path), schema, write=False)
    assert result.passed, result.summary()
    assert INVARIANT in {i["id"] for i in result.invariants}


def test_a_text_column_reads_a_number_as_its_text():
    from misata.conditions import coerce_condition
    from misata.schema import Column

    assert coerce_condition(Column(name="code", type="text"), [3, "a"]) == ["3", "a"]


@pytest.mark.parametrize("declared, written", [
    ({"type": "integer", "min": 1, "max": 5}, "three"),
    ({"type": "integer", "min": 1, "max": 5}, 2.5),
    ({"type": "date", "start": "2025-01-01", "end": "2025-01-04"}, "someday"),
    ({"type": "boolean"}, "maybe"),
])
def test_a_condition_value_the_column_cannot_hold_is_refused(declared, written):
    spec = _spec(min_children_when={"extra": written})
    spec["encounters"]["extra"] = declared
    conflicts = [c for c in find_conflicts(misata.from_dict_schema(spec))
                 if c.kind == "min_children_when_invalid"]
    assert conflicts and "cannot be read as" in conflicts[0].arithmetic


def test_a_filter_value_the_column_cannot_hold_is_refused():
    spec = _spec()
    spec["encounters"]["severity"] = {"type": "integer", "min": 1, "max": 5}
    spec["__relationships__"][0]["filters"] = {"severity": "high"}
    assert "min_children_when_invalid" in _kinds(spec)


def test_noise_on_a_condition_column_names_the_claim_as_skipped(tmp_path):
    spec = _spec()
    spec["__noise__"] = {"typo_rate": 0.01}
    schema = misata.from_dict_schema(spec)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    result = attest(_write(tables, tmp_path), schema, write=False)
    assert INVARIANT not in {i["id"] for i in result.invariants}
    skipped = [s for s in result.skipped if s["id"] == INVARIANT]
    assert skipped and skipped[0]["kind"] == "min_children"
    assert "encounter_type" in skipped[0]["reason"]


def test_a_text_filter_value_on_an_integer_column_restricts_the_draw(tmp_path):
    spec = _spec()
    spec["encounters"]["region"] = {"type": "integer", "min": 1, "max": 3}
    spec["__relationships__"][0]["filters"] = {"region": "1"}
    schema = misata.from_dict_schema(spec)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    enc, claims = tables["encounters"], tables["claims"]
    assert claims["encounter_id"].notna().all()
    region = enc.set_index("encounter_id")["region"]
    assert (region.loc[claims["encounter_id"]] == 1).all()
    owed = ((enc["region"] == 1) & (enc["encounter_type"] == "inpatient")).to_numpy()
    assert owed.any() and _per_parent(tables)[owed].min() >= 1
    assert attest(_write(tables, tmp_path), schema, write=False).passed


def test_a_matching_filter_value_draws_the_same_rows_as_before():
    from misata.simulator import _parent_match

    frame = pd.DataFrame({"status": ["open", "closed", "closed"], "n": [1, 2, 3]})
    for conditions in ({"status": "closed"}, {"status": ["open", "closed"]}, {"n": 2},
                       {"missing": 1}):
        raw = _parent_match(frame, conditions)
        assert (raw == _parent_match(frame, conditions, {})).all()
    assert _parent_match(frame, {"status": "closed"}).tolist() == [False, True, True]


def test_appending_children_reads_stored_dates_as_dates(tmp_path):
    import sqlite3

    from misata.db import seed_database

    spec = _spec(min_children_when={"seen_on": "2025-01-02"})
    spec["encounters"]["seen_on"] = {"type": "date", "start": "2025-01-01",
                                     "end": "2025-01-04"}
    schema = misata.from_dict_schema(spec)
    path = tmp_path / "care.db"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        seed_database(schema, f"sqlite:///{path}", create=True)
        with sqlite3.connect(path) as conn:
            conn.execute("DELETE FROM claims")
        seed_database(schema, f"sqlite:///{path}", append=True)
    with sqlite3.connect(path) as conn:
        owed, uncovered = conn.execute(
            "SELECT COUNT(*), SUM(NOT EXISTS (SELECT 1 FROM claims c "
            "WHERE c.encounter_id = e.encounter_id)) FROM encounters e "
            "WHERE date(e.seen_on) = '2025-01-02'").fetchone()
    assert owed > 0 and uncovered == 0


def test_noise_on_other_columns_keeps_the_claim(tmp_path):
    spec = _spec()
    spec["encounters"]["note"] = {"type": "categorical", "choices": ["a", "b"]}
    spec["__noise__"] = {"typo_rate": 0.05, "typo_columns": ["note"]}
    schema = misata.from_dict_schema(spec)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    result = attest(_write(tables, tmp_path), schema, write=False)
    assert INVARIANT in {i["id"] for i in result.invariants}
    assert not [s for s in result.skipped if s["id"] == INVARIANT]


def test_noise_naming_the_condition_column_is_named_in_the_reason():
    from misata.attestation import skipped_claims

    spec = _spec()
    spec["__noise__"] = {"typo_rate": 0.05, "typo_columns": ["encounter_type"]}
    skipped = [s for s in skipped_claims(misata.from_dict_schema(spec)) if s["id"] == INVARIANT]
    assert skipped and "typo_columns ['encounter_type']" in skipped[0]["reason"]
