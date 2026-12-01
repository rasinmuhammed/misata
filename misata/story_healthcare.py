"""The hospital template: encounters, the claims billed for them and the payers' decisions.

A patient is seen as an outpatient, in the emergency department or as an
inpatient, and stays as long as that kind of encounter lasts: an hour or two
for a clinic visit, a few hours in the emergency department, days on a ward.
Patients still in the hospital when the data ends are admitted, with no
discharge time. Each claim is billed for a discharged encounter, submitted
days after discharge, and decided by the payer days to weeks later; a claim
whose decision would fall after the data ends is still pending. Charges and
the share the payer allows follow the encounter type, every inpatient stay is
billed, and the healthcare rules the template satisfies are bound by name so
the attestation certificate lists each one.
"""

from __future__ import annotations

import math
from typing import Any

from misata.schema import Column, Constraint, Lifecycle, LifecycleState, Relationship, RuleBinding

#: The first and last day of encounters; no encounter changes state after the last.
DATA_START = "2022-01-01"
DATA_END = "2024-12-31"
#: The last instant of the data, when routes still under way stop.
DATA_END_INSTANT = f"{DATA_END}T23:59:59"

ENCOUNTER_TYPES = ["outpatient", "emergency", "inpatient"]
OUTCOMES = ["paid", "denied", "pending"]


def _lognormal(median: float, sigma: float, low: float, high: float) -> dict[str, Any]:
    return {"distribution": "lognormal", "mu": round(math.log(median), 4), "sigma": sigma,
            "min": low, "max": high}


def _by_type(default: dict[str, Any], **per_type: dict[str, Any]) -> dict[str, Any]:
    """``default`` with one profile per encounter type that differs from it."""
    return {**default, "profiles": [{"when": f"encounter_type == '{kind}'", **params}
                                    for kind, params in per_type.items()]}


#: Hours an encounter lasts from admission to discharge, by type: a clinic
#: visit about an hour and a half, an emergency visit four to five hours, an
#: inpatient stay a median of three and a half days with a long tail.
STAY_HOURS = {**_by_type(_lognormal(1.5, 0.5, 0.25, 10.0),
                         emergency=_lognormal(4.5, 0.55, 0.5, 72.0),
                         inpatient=_lognormal(84.0, 0.7, 12.0, 2160.0)),
              "unit": "hours"}


#: When patients arrive, by hour of day: clinics see them in office hours,
#: the emergency department round the clock with an afternoon and evening
#: peak, and wards admit mostly from mid-morning (elective) into the evening
#: (from the emergency department).
CLINIC_HOURS = [0, 0, 0, 0, 0, 0, 0, 1, 7, 9, 9, 8, 4, 7, 8, 8, 6, 2, 1, 0, 0, 0, 0, 0]
EMERGENCY_HOURS = [2.4, 1.9, 1.6, 1.3, 1.2, 1.2, 1.5, 2.2, 3.1, 3.7, 4.0, 4.1,
                   4.1, 4.0, 3.9, 3.9, 4.0, 4.1, 4.1, 4.0, 3.7, 3.3, 2.9, 2.6]
ADMISSION_HOURS = [1.5, 1.2, 1.0, 0.9, 0.9, 1.0, 1.6, 3.0, 4.8, 5.2, 5.0, 4.6,
                   4.2, 4.1, 4.0, 4.0, 3.9, 3.7, 3.5, 3.2, 2.9, 2.5, 2.1, 1.8]
#: Clinics are open on weekdays and a little on Saturday; hospitals every day.
CLINIC_DAYS = [1.0, 1.0, 1.0, 1.0, 1.0, 0.15, 0.03]
EVERY_DAY = [1.0, 1.0, 1.0, 1.0, 1.0, 0.95, 0.95]


def encounter_columns(num_encounters: int) -> list[Column]:
    """Encounters: a patient seen by a doctor, the kind of encounter, and its lifecycle.

    An encounter arrives at the hours and on the days its kind of care is
    given: a clinic visit in office hours on a weekday, an emergency or an
    admission at any hour on any day.
    """
    return [
        Column(name="encounter_id", type="int", unique=True,
               distribution_params={"min": 1, "max": num_encounters + 1}),
        Column(name="patient_id", type="foreign_key"),
        Column(name="doctor_id", type="foreign_key"),
        Column(name="encounter_type", type="categorical", distribution_params={
            "choices": ENCOUNTER_TYPES, "probabilities": [0.62, 0.23, 0.15]}),
        Column(name="admitted_at", type="datetime", distribution_params=_by_type(
            {"start": DATA_START, "end": DATA_END, "hour_weights": CLINIC_HOURS,
             "weekday_weights": CLINIC_DAYS},
            emergency={"hour_weights": EMERGENCY_HOURS, "weekday_weights": EVERY_DAY},
            inpatient={"hour_weights": ADMISSION_HOURS, "weekday_weights": EVERY_DAY})),
        Column(name="status", type="categorical", distribution_params={
            "choices": ["admitted", "discharged"]}),
        Column(name="discharged_at", type="datetime", nullable=True),
    ]


def encounter_lifecycle() -> Lifecycle:
    """An encounter is admitted and discharged once its stay is over.

    Every encounter heads for discharge; one still under way when the data
    ends stays admitted, so only the patients in the hospital at the end
    are admitted, and they carry no discharge time.
    """
    return Lifecycle(
        name="encounter_status", table="encounters", state_column="status",
        start_column="admitted_at", initial="admitted",
        states=[LifecycleState(name="admitted", duration=STAY_HOURS),
                LifecycleState(name="discharged", timestamp="discharged_at", terminal=True)],
        transitions=[("admitted", "discharged")],
        weights={"admitted": 0.0, "discharged": 1.0},
        end=DATA_END_INSTANT, overrun="stop")


def claim_columns(num_claims: int) -> list[Column]:
    """Claims: billed after discharge, decided by the payer, priced by encounter type.

    A claim is submitted one to thirty days after its encounter's
    discharge, most within a week and never after the data ends (a stay
    discharged within a day of the end is billed before it), and decided
    three to sixty days later,
    most within three weeks. Charges run from hundreds of dollars for a
    clinic visit to tens of thousands for a stay; the payer allows a share
    of them that is smaller for a stay, whose charges carry the largest
    markup, and denies inpatient claims most often. A denied claim is
    allowed nothing, and a pending one has no allowed amount yet.
    """
    return [
        Column(name="claim_id", type="int", unique=True,
               distribution_params={"min": 1, "max": num_claims + 1}),
        Column(name="encounter_id", type="foreign_key",
               distribution_params={"popularity_sigma": 0.2}),
        Column(name="encounter_type", type="categorical", distribution_params={
            "choices": ENCOUNTER_TYPES, "depends_on": "encounter_id.encounter_type",
            "mapping": {kind: [kind] for kind in ENCOUNTER_TYPES}}),
        Column(name="submitted_at", type="datetime", distribution_params={
            "relative_to": "encounters.discharged_at", "min_delta_days": 1,
            "max_delta_days": 30, "delta_shape": "skewed", "latest": DATA_END_INSTANT}),
        Column(name="decided_at", type="datetime", nullable=True, distribution_params={
            "after_column": "submitted_at", "min_delta_days": 3, "max_delta_days": 60,
            "delta_shape": "skewed"}),
        Column(name="outcome", type="categorical", distribution_params=_by_type(
            {"choices": OUTCOMES, "probabilities": [0.9, 0.1, 0.0]},
            emergency={"probabilities": [0.86, 0.14, 0.0]},
            inpatient={"probabilities": [0.83, 0.17, 0.0]})),
        Column(name="amount_billed", type="float", distribution_params={
            **_by_type(_lognormal(300.0, 0.9, 40.0, 20_000.0),
                       emergency=_lognormal(3_200.0, 0.9, 150.0, 80_000.0),
                       inpatient=_lognormal(42_000.0, 0.9, 2_500.0, 1_500_000.0)),
            "decimals": 2}),
        Column(name="allowed_ratio", type="float", distribution_params=_by_type(
            {"distribution": "beta", "a": 6.0, "b": 5.0, "min": 0.05, "max": 1.0, "decimals": 4},
            emergency={"a": 4.0, "b": 5.0},
            inpatient={"a": 4.0, "b": 7.0})),
        Column(name="amount_allowed", type="float", nullable=True, distribution_params={
            "formula": "where(outcome == 'denied', 0.0, round(amount_billed * allowed_ratio, 2))",
            "null_if": {"column": "outcome", "values": ["pending"]}}),
    ]


def claim_constraints() -> list[Constraint]:
    """A claim the payer would decide after the data ends is still pending.

    A pending claim has no decision date yet, and a decision is never dated
    before its claim was submitted.
    """
    def when(name: str, column: str, op: str, value: Any, then_column: str, then: str,
             then_value: Any = None) -> Constraint:
        return Constraint(name=name, type="when_then", when_column=column, when_op=op,
                          when_value=value, then_column=then_column, then=then,
                          then_value=then_value)

    return [
        when("undecided_at_the_end_is_pending", "decided_at", ">", DATA_END_INSTANT,
             "outcome", "set", "pending"),
        when("pending_has_no_decision", "outcome", "==", "pending", "decided_at", "null"),
        Constraint(name="decided_after_submitted", type="inequality", column_a="decided_at",
                   operator=">=", column_b="submitted_at", action="cap"),
    ]


def relationships() -> list[Relationship]:
    """A patient is seen once registered; a claim bills a discharged encounter after discharge.

    Every discharged encounter is billed at least once, and about one in
    five a second time.
    """
    return [
        Relationship(parent_table="patients", child_table="appointments",
                     parent_key="patient_id", child_key="patient_id"),
        Relationship(parent_table="doctors", child_table="appointments",
                     parent_key="doctor_id", child_key="doctor_id"),
        Relationship(parent_table="patients", child_table="encounters",
                     parent_key="patient_id", child_key="patient_id",
                     parent_time="registered_at", child_time="admitted_at"),
        Relationship(parent_table="doctors", child_table="encounters",
                     parent_key="doctor_id", child_key="doctor_id"),
        Relationship(parent_table="encounters", child_table="claims",
                     parent_key="encounter_id", child_key="encounter_id",
                     filters={"status": "discharged"}, parent_time="discharged_at",
                     child_time="submitted_at", min_children=1),
    ]


def rule_bindings() -> list[RuleBinding]:
    """Every healthcare rule the template satisfies, bound to its columns.

    Claims of every encounter type are billed after discharge, so the
    discharge rule is bound for all of them, not only inpatient stays.
    """
    return [
        RuleBinding(rule="healthcare.claim_after_discharge", source="template",
                    roles={"claims": "claims", "submitted": "submitted_at",
                           "encounters": "encounters", "type": "encounter_type",
                           "discharged": "discharged_at"},
                    params={"types": ENCOUNTER_TYPES}),
        RuleBinding(rule="healthcare.outcome_after_submission", source="template",
                    roles={"claims": "claims", "submitted": "submitted_at",
                           "decided": "decided_at"}),
        RuleBinding(rule="healthcare.admitted_has_no_discharge", source="template",
                    roles={"encounters": "encounters", "status": "status",
                           "discharged": "discharged_at"}),
    ]
