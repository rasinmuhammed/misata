"""Domain templates hold the rules of their domain by construction and certify them by name."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import misata
from misata.attestation import attest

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
    df = misata.generate_from_schema(misata.from_dict_schema(_after_only(kind)))["t"]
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
    df = misata.generate_from_schema(misata.from_dict_schema(schema))["t"]
    gap = pd.to_datetime(df.resolved_at) - pd.to_datetime(df.filed_at)
    assert gap.min() >= pd.Timedelta(days=7) and gap.max() <= pd.Timedelta(days=180)


def test_a_derived_timestamp_keeps_a_time_of_day_of_its_own():
    df = misata.generate_from_schema(misata.from_dict_schema(_after_only("datetime")))["t"]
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
