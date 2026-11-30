"""
A hospital dataset: patients, doctors, admissions, claims, diagnoses, lab_tests.

This is the schema docs/domains/healthcare.md and the studio's
/synthetic-data/healthcare page describe.

Admissions follow a lifecycle: a patient is admitted and, once the stay is
over, discharged or transferred. A stay lasts as long as its admission type
does (elective stays are shortest), and a patient still in the hospital when
the data ends is admitted, with no discharge date. Every finished stay is
billed: a claim is submitted days after discharge and decided by the payer
days to weeks later, and one the payer would decide after the data ends is
still pending. The schema binds the healthcare rules it satisfies, so the
attestation certificate re-checks each one by name on the written files.

Every guarantee below is checked in this script, not just claimed. Run it
directly to see the checks pass against freshly generated data.
"""

import json
import os
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

import misata
from misata.attestation import attest
from misata.compat import from_dict_schema

SEED = 7

# ── Real vocabulary, vendored locally so this example is self-contained ──
VOCAB_PATH = Path(__file__).parent / "data" / "healthcare_vocab.json"
VOCAB = json.loads(VOCAB_PATH.read_text())
DIAGNOSES = VOCAB["diagnoses"]          # index-aligned with...
ICD_CODES = VOCAB["icd_codes"]          # ...this. diagnoses[i] <-> icd_codes[i]
SPECIALTIES = VOCAB["specialties"]
INSURANCE_PROVIDERS = VOCAB["insurance_providers"]
N_DIAGNOSES = len(DIAGNOSES)
assert len(ICD_CODES) == N_DIAGNOSES, "diagnoses and icd_codes must be index-aligned"

# Standard adult reference ranges. Public clinical knowledge, not
# proprietary data -- the same ranges printed on any lab report.
LAB_TESTS = {
    "Hemoglobin":         {"unit": "g/dL",     "lo": 12.0, "hi": 17.5},
    "White Blood Cells":  {"unit": "x10^3/uL", "lo": 4.0,  "hi": 11.0},
    "Glucose":            {"unit": "mg/dL",    "lo": 70,   "hi": 100},
    "Creatinine":         {"unit": "mg/dL",    "lo": 0.6,  "hi": 1.3},
    "Sodium":             {"unit": "mmol/L",   "lo": 135,  "hi": 145},
    "Potassium":          {"unit": "mmol/L",   "lo": 3.5,  "hi": 5.0},
}

#: Admissions run from the first instant of DATA_START to the last of DATA_END.
DATA_START = "2024-01-01"
DATA_END = "2025-12-01"
DATA_END_INSTANT = f"{DATA_END}T23:59:59"
ADMISSION_TYPES = ["emergency", "urgent", "elective"]
#: A stay ends in one of these; both carry the discharge date.
FINISHED = ["discharged", "transferred"]


def _days(median: float, sigma: float) -> dict:
    """Lognormal length of stay in days, from half a day to sixty."""
    return {"distribution": "lognormal", "mu": round(float(np.log(median)), 4),
            "sigma": sigma, "min": 0.5, "max": 60.0}


#: Length of stay by admission type: a median of four days after an
#: emergency admission, three and a half after an urgent one and two and a
#: half after a planned (elective) one, each with a long tail.
STAY = {**_days(4.0, 0.75), "unit": "days", "profiles": [
    {"when": "admission_type == 'urgent'", **_days(3.5, 0.7)},
    {"when": "admission_type == 'elective'", **_days(2.5, 0.6)},
]}

HEALTHCARE_RULES = [
    {"rule": "healthcare.claim_after_discharge",
     "roles": {"claims": "claims", "submitted": "submitted_at", "encounters": "admissions",
               "type": "admission_type", "discharged": "discharge_date"},
     "params": {"types": ADMISSION_TYPES}},
    {"rule": "healthcare.outcome_after_submission",
     "roles": {"claims": "claims", "submitted": "submitted_at", "decided": "decided_at"}},
    {"rule": "healthcare.admitted_has_no_discharge",
     "roles": {"encounters": "admissions", "status": "status", "discharged": "discharge_date"}},
]


def schema_dict(n_patients: int = 500, n_doctors: int = 50, seed: int = SEED) -> dict:
    """The hospital's schema, sized by its patients and doctors."""
    n_admissions = n_patients * 2
    return {
        "__seed__": seed,
        "doctors": {
            "__rows__": n_doctors,
            "doctor_id": {"type": "integer", "primary_key": True},
            "first_name": {"type": "string", "text_type": "first_name"},
            "last_name": {"type": "string", "text_type": "last_name"},
            "specialty": {"type": "string", "enum": SPECIALTIES},
            "years_experience": {"type": "integer", "min": 1, "max": 35},
        },
        "patients": {
            "__rows__": n_patients,
            "patient_id": {"type": "integer", "primary_key": True},
            "first_name": {"type": "string", "text_type": "first_name"},
            "last_name": {"type": "string", "text_type": "last_name"},
            "date_of_birth": {"type": "datetime", "min_date": "1935-01-01", "max_date": "2015-01-01"},
            "gender": {"type": "string", "enum": ["Female", "Male"]},
            # Real ABO/Rh population frequencies, not uniform.
            "blood_type": {"type": "string", "enum": ["O+", "A+", "B+", "AB+", "O-", "A-", "B-", "AB-"],
                           "weights": [0.374, 0.357, 0.085, 0.034, 0.066, 0.063, 0.015, 0.006]},
            "insurance_provider": {"type": "string", "enum": INSURANCE_PROVIDERS},
        },
        "admissions": {
            "__rows__": n_admissions,
            "admission_id": {"type": "integer", "primary_key": True},
            "patient_id": {"type": "integer",
                           "foreign_key": {"table": "patients", "column": "patient_id"}},
            "doctor_id": {"type": "integer",
                          "foreign_key": {"table": "doctors", "column": "doctor_id"}},
            "admission_type": {"type": "string", "enum": ADMISSION_TYPES,
                               "weights": [0.50, 0.18, 0.32]},
            "admit_date": {"type": "datetime", "min_date": DATA_START, "max_date": DATA_END},
            # Written by the admission lifecycle below.
            "status": {"type": "string", "enum": ["admitted", *FINISHED]},
            "discharge_date": {"type": "datetime", "nullable": True},
        },
        "claims": {
            # One claim per finished stay, and a second one for some.
            "__rows__": int(n_admissions * 1.1),
            "claim_id": {"type": "integer", "primary_key": True},
            "admission_id": {"type": "integer",
                             "foreign_key": {"table": "admissions", "column": "admission_id"}},
            # Submitted one to thirty days after discharge, most within a
            # week and never after the data ends (a stay discharged within a
            # day of the end is billed before it), and decided three to sixty
            # days later.
            "submitted_at": {"type": "datetime", "relative_to": "admissions.discharge_date",
                             "min_delta_days": 1, "max_delta_days": 31, "delta_shape": "skewed",
                             "latest": DATA_END_INSTANT},
            "decided_at": {"type": "datetime", "after_column": "submitted_at",
                           "min_delta_days": 3, "max_delta_days": 60, "delta_shape": "skewed"},
            # The payer pays or denies; a claim it would decide after the
            # data ends is still pending (see __constraints__).
            "outcome": {"type": "string", "enum": ["paid", "denied", "pending"],
                        "weights": [0.84, 0.16, 0.0]},
            "amount_billed": {"type": "float", "distribution": "lognormal",
                              "mu": round(float(np.log(42_000.0)), 4), "sigma": 0.9,
                              "min": 2_500.0, "max": 1_500_000.0, "decimals": 2},
            # The share of the charges the payer allows: about two fifths.
            "allowed_ratio": {"type": "float", "distribution": "beta", "a": 4.0, "b": 7.0,
                              "min": 0.05, "max": 1.0, "decimals": 4},
            "amount_allowed": {"type": "float", "decimals": 2,
                               "formula": "where(outcome == 'denied', 0.0, "
                                          "round(amount_billed * allowed_ratio, 2))",
                               "null_if": {"column": "outcome", "values": ["pending"]}},
            "__constraints__": [
                {"type": "when_then", "when_column": "decided_at", "when_op": ">",
                 "when_value": DATA_END_INSTANT, "then_column": "outcome", "then": "set",
                 "then_value": "pending"},
                {"type": "when_then", "when_column": "outcome", "when_value": "pending",
                 "then_column": "decided_at", "then": "null"},
            ],
        },
        "diagnoses": {
            "__rows__": int(n_admissions * 1.4),  # some admissions carry >1 diagnosis
            "diagnosis_row_id": {"type": "integer", "primary_key": True},
            "admission_id": {"type": "integer",
                             "foreign_key": {"table": "admissions", "column": "admission_id"}},
            "diagnosis_index": {"type": "integer", "min": 0, "max": N_DIAGNOSES - 1},
            "is_primary": {"type": "boolean"},
        },
        "lab_tests": {
            "__rows__": n_admissions * 3,  # ~3 labs per admission
            "lab_test_id": {"type": "integer", "primary_key": True},
            "admission_id": {"type": "integer",
                             "foreign_key": {"table": "admissions", "column": "admission_id"}},
            "test_name": {"type": "string", "enum": list(LAB_TESTS.keys())},
            # Wider than the reference range on purpose -- real labs have
            # abnormal results. result_flag is derived below, not declared.
            "result_value": {"type": "float", "min": 0, "max": 1, "decimals": 4},
        },
        "__relationships__": [
            # A patient is admitted only once born.
            {"parent_table": "patients", "parent_key": "patient_id", "child_table": "admissions",
             "child_key": "patient_id", "parent_time": "date_of_birth", "child_time": "admit_date"},
            {"parent_table": "doctors", "parent_key": "doctor_id", "child_table": "admissions",
             "child_key": "doctor_id"},
            # A claim bills a finished stay after discharge, and every
            # finished stay is billed at least once.
            {"parent_table": "admissions", "parent_key": "admission_id", "child_table": "claims",
             "child_key": "admission_id", "filters": {"status": FINISHED},
             "parent_time": "discharge_date", "child_time": "submitted_at", "min_children": 1},
            {"parent_table": "admissions", "parent_key": "admission_id",
             "child_table": "diagnoses", "child_key": "admission_id"},
            {"parent_table": "admissions", "parent_key": "admission_id",
             "child_table": "lab_tests", "child_key": "admission_id"},
        ],
        # Every stay heads for discharge (a few for transfer); one still under
        # way when the data ends stops there, so the patient is admitted and
        # has no discharge date.
        "__lifecycles__": [
            {"name": "admission_status", "table": "admissions", "state_column": "status",
             "start_column": "admit_date", "initial": "admitted",
             "states": [{"name": "admitted", "duration": STAY},
                        {"name": "discharged", "timestamp": "discharge_date", "terminal": True},
                        {"name": "transferred", "timestamp": "discharge_date", "terminal": True}],
             "transitions": [["admitted", "discharged"], ["admitted", "transferred"]],
             "weights": {"admitted": 0.0, "discharged": 0.94, "transferred": 0.06},
             "end": DATA_END_INSTANT, "overrun": "stop"},
        ],
        "__rules__": HEALTHCARE_RULES,
    }


def build(n_patients: int = 500, n_doctors: int = 50,
          seed: int = SEED) -> tuple[misata.SchemaConfig, dict[str, pd.DataFrame]]:
    """The hospital's schema and the tables generated from it with ``seed``."""
    config = from_dict_schema(schema_dict(n_patients, n_doctors, seed))
    tables = misata.generate_from_schema(config)
    return config, _derive(tables)


def _derive(tables: dict) -> dict:
    """Columns read off the generated rows: length of stay, diagnosis names, lab
    flags and each doctor's admission count, so each agrees with its source."""

    admissions = tables["admissions"].copy()
    # Midnights between admission and discharge, the way a hospital counts a
    # stay; empty while the patient is still admitted.
    admissions["length_of_stay_days"] = (
        pd.to_datetime(admissions["discharge_date"]).dt.normalize()
        - pd.to_datetime(admissions["admit_date"]).dt.normalize()
    ).dt.days.astype("Int64")
    tables["admissions"] = admissions

    diagnoses = tables["diagnoses"].copy()
    diagnoses["diagnosis_name"] = diagnoses["diagnosis_index"].map(lambda i: DIAGNOSES[i])
    diagnoses["icd_code"] = diagnoses["diagnosis_index"].map(lambda i: ICD_CODES[i])
    diagnoses = diagnoses.drop(columns=["diagnosis_index"])
    tables["diagnoses"] = diagnoses

    labs = tables["lab_tests"].copy()
    lo = labs["test_name"].map(lambda t: LAB_TESTS[t]["lo"])
    hi = labs["test_name"].map(lambda t: LAB_TESTS[t]["hi"])
    span = hi - lo
    # Spread actual values from 50% below the low bound to 50% above the
    # high bound, so most land inside range and a realistic minority don't.
    labs["result_value"] = (lo - 0.5 * span + labs["result_value"] * (span * 2)).round(2)
    labs["unit"] = labs["test_name"].map(lambda t: LAB_TESTS[t]["unit"])
    labs["result_flag"] = np.select(
        [labs["result_value"] < lo, labs["result_value"] > hi],
        ["low", "high"], default="normal",
    )
    tables["lab_tests"] = labs

    doctors = tables["doctors"].copy()
    counts = admissions.groupby("doctor_id").size().rename("total_admissions")
    doctors = doctors.merge(counts, left_on="doctor_id", right_index=True, how="left")
    doctors["total_admissions"] = doctors["total_admissions"].fillna(0).astype(int)
    tables["doctors"] = doctors

    return tables


def verify(tables: dict) -> bool:
    """Every claim in docs/domains/healthcare.md, checked against the
    actual generated tables, not asserted."""

    adm = tables["admissions"]
    claims = tables["claims"]
    diag = tables["diagnoses"]
    labs = tables["lab_tests"]
    doctors = tables["doctors"]
    admitted = adm["status"] == "admitted"
    finished = adm[~admitted]
    admit, discharge = pd.to_datetime(finished["admit_date"]), pd.to_datetime(finished["discharge_date"])
    billed = claims.merge(adm, on="admission_id")

    checks = []

    checks.append(("an admitted patient has no discharge date",
                   adm.loc[admitted, "discharge_date"].isna().all()))
    checks.append(("a discharged or transferred patient has one, after admission",
                   (discharge > admit).all()))
    checks.append(("length of stay reconciles on every finished stay",
                   ((discharge.dt.normalize() - admit.dt.normalize()).dt.days
                    == finished["length_of_stay_days"]).all()))
    checks.append(("every finished stay is billed, and only finished stays are",
                   finished["admission_id"].isin(claims["admission_id"]).all()
                   and billed["status"].isin(FINISHED).all()))
    submitted = pd.to_datetime(billed["submitted_at"])
    checks.append(("every claim is submitted after discharge and by the end of the data",
                   (submitted >= pd.to_datetime(billed["discharge_date"])).all()
                   and (submitted <= pd.Timestamp(DATA_END_INSTANT)).all()))
    decided = claims["outcome"] != "pending"
    checks.append(("a decided claim is decided after submission; a pending one is not decided",
                   (pd.to_datetime(claims.loc[decided, "decided_at"])
                    >= pd.to_datetime(claims.loc[decided, "submitted_at"])).all()
                   and claims.loc[~decided, "decided_at"].isna().all()))
    checks.append(("the payer allows no more than was billed, and nothing on a denial",
                   (claims.loc[decided, "amount_allowed"] <= claims.loc[decided, "amount_billed"]).all()
                   and claims.loc[claims["outcome"] == "denied", "amount_allowed"].eq(0).all()))

    valid_pairs = set(zip(DIAGNOSES, ICD_CODES))
    checks.append(("every diagnosis/icd_code pair is a real, matched pair",
                   diag[["diagnosis_name", "icd_code"]]
                   .apply(tuple, axis=1).isin(valid_pairs).all()))

    real_count = adm.groupby("doctor_id").size()
    stated = doctors.set_index("doctor_id")["total_admissions"]
    checks.append(("a doctor's total_admissions equals its actual admission row count",
                   (stated.reindex(real_count.index).fillna(0).astype(int) == real_count).all()))

    for test, bounds in LAB_TESTS.items():
        sub = labs[labs["test_name"] == test]
        lo_ok = ((sub["result_flag"] != "low") | (sub["result_value"] < bounds["lo"])).all()
        hi_ok = ((sub["result_flag"] != "high") | (sub["result_value"] > bounds["hi"])).all()
        checks.append((f"{test}: result_flag matches the stated reference range", lo_ok and hi_ok))

    checks.append(("admissions.patient_id has zero orphans",
                   adm["patient_id"].isin(tables["patients"]["patient_id"]).all()))
    checks.append(("claims.admission_id has zero orphans",
                   claims["admission_id"].isin(adm["admission_id"]).all()))
    checks.append(("diagnoses.admission_id has zero orphans",
                   diag["admission_id"].isin(adm["admission_id"]).all()))
    checks.append(("lab_tests.admission_id has zero orphans",
                   labs["admission_id"].isin(adm["admission_id"]).all()))

    all_ok = True
    for label, ok in checks:
        print(f"  [{'OK' if ok else 'FAIL'}] {label}")
        all_ok &= bool(ok)

    print()
    print("ALL CHECKS PASSED" if all_ok else "SOME CHECKS FAILED")
    return all_ok


def _attest(config: misata.SchemaConfig, tables: dict[str, pd.DataFrame]):
    """Write the tables to a scratch folder under the working directory and attest them."""
    with tempfile.TemporaryDirectory(dir=os.getcwd()) as folder:
        for name, frame in tables.items():
            frame.to_parquet(os.path.join(folder, f"{name}.parquet"), index=False)
        return attest(folder, config, write=False)


def main() -> int:
    config, tables = build()
    print("tables:", {k: len(v) for k, v in tables.items()})
    adm = tables["admissions"]
    print("admissions:", adm["status"].value_counts().to_dict())
    print("claims:", tables["claims"]["outcome"].value_counts().to_dict())
    print()

    # ── Certificate: every declaration and healthcare rule, re-checked on disk ──
    result = _attest(config, tables)
    held = len(result.invariants) - len(result.failures)
    print(f"Attestation: {result.statement['predicate']['result']}"
          f"  ({held} of {len(result.invariants)} invariants hold on the written files)")
    print(f"  {'Rule':<42} {'Status':<8} {'Rows':>6}")
    for rule in result.rules:
        print(f"  {rule['rule']:<42} {rule['status']:<8} {int(rule['exercised']['observed']):>6,}")
    print()

    ok = verify(tables)
    return 0 if ok and result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
