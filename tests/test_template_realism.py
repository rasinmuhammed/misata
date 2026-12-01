"""Sentence templates whose columns agree with each other and with their parents.

Each check reads generated rows: a payroll run never predates the hire it
pays, a flight never sells more seats than it has, a reply belongs to an
earlier comment on its own post, a delivery takes time, a certificate
follows a completed course, a vehicle carries what its type can carry, a
token's name matches its symbol and a deal belongs to its contact's company.
"""

from __future__ import annotations

import importlib.util
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import misata

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("snapshot_goldens", ROOT / "tools" / "snapshot_goldens.py")
_SNAPSHOT = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_SNAPSHOT)
SENTENCES = _SNAPSHOT.SENTENCES
SEEDS = (42, 7)


def _tables(domain: str, seed: int, rows: int = 1000) -> dict[str, pd.DataFrame]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return misata.generate(SENTENCES[domain], rows=rows, seed=seed)


def _at(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series)


# --------------------------------------------------------------------- HR

@pytest.mark.parametrize("seed", SEEDS)
def test_payroll_starts_at_hire_and_covers_every_employee(seed):
    t = _tables("hr", seed)
    employees, payroll = t["employees"], t["payroll"]
    paid = payroll.merge(employees[["employee_id", "hire_date"]], on="employee_id")
    assert len(paid) == len(payroll)
    assert not (_at(paid["period_start"]) < _at(paid["hire_date"])).any()
    assert employees["employee_id"].isin(payroll["employee_id"]).all()


@pytest.mark.parametrize("sentence", ["An HR system with 500 employees and payroll in 2023",
                                      "A company with 800 employees and payroll during Q3 2024"])
def test_payroll_in_a_window_still_covers_every_hire(sentence):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        t = misata.generate(sentence, seed=3)
    employees, payroll = t["employees"], t["payroll"]
    assert employees["employee_id"].isin(payroll["employee_id"]).all()
    assert _at(employees["hire_date"]).max() <= _at(payroll["period_start"]).max()


@pytest.mark.parametrize("seed", SEEDS)
def test_tax_withheld_is_an_amount_of_the_gross(seed):
    p = _tables("hr", seed)["payroll"]
    assert ((p["tax_rate"] >= 0.18) & (p["tax_rate"] <= 0.40)).all()
    assert np.allclose(p["tax_withheld"], (p["gross_pay"] * p["tax_rate"]).round(2), atol=0.005)
    assert ((p["tax_withheld"] > 0) & (p["tax_withheld"] < p["gross_pay"])).all()
    assert np.allclose(p["net_pay"], p["gross_pay"] - p["tax_withheld"], atol=0.005)


# ----------------------------------------------------------------- travel

@pytest.mark.parametrize("seed", SEEDS)
def test_flights_sell_at_most_their_seats_between_two_airports(seed):
    f = _tables("travel", seed)["flights"]
    assert (f["seats_booked"] <= f["seats_total"]).all()
    assert 0.6 < (f["seats_booked"] / f["seats_total"]).median() < 0.95
    assert (f["origin"] != f["destination"]).all()


@pytest.mark.parametrize("seed", SEEDS)
def test_only_cancelled_bookings_carry_a_reason(seed):
    b = _tables("travel", seed)["bookings"]
    assert (b["cancellation_reason"].notna() == (b["status"] == "cancelled")).all()


@pytest.mark.parametrize("seed", SEEDS)
def test_reviews_follow_stays_that_happened(seed):
    t = _tables("travel", seed)
    reviewed = t["reviews"].merge(t["bookings"], on="booking_id", suffixes=("", "_booking"))
    assert len(reviewed) == len(t["reviews"]) > 0
    assert reviewed["status"].isin(["confirmed", "completed"]).all()
    assert reviewed["booking_type"].isin(["hotel", "package"]).all()


# ----------------------------------------------------------------- social

@pytest.mark.parametrize("seed", SEEDS)
def test_replies_answer_an_earlier_comment_on_their_post(seed):
    c = _tables("social", seed)["comments"]
    assert (c["parent_comment_id"].notna() == c["is_reply"].astype(bool)).all()
    replies = c[c["parent_comment_id"].notna()]
    assert 0.2 < len(replies) / len(c) < 0.85
    parents = replies.merge(c[["comment_id", "post_id", "commented_at"]],
                            left_on="parent_comment_id", right_on="comment_id",
                            suffixes=("", "_parent"))
    assert len(parents) == len(replies)
    assert (parents["post_id"] == parents["post_id_parent"]).all()
    assert (_at(parents["commented_at"]) >= _at(parents["commented_at_parent"])).all()


@pytest.mark.parametrize("seed", SEEDS)
def test_social_people_columns_name_existing_users(seed):
    t = _tables("social", seed)
    users = t["users"]["user_id"]
    for table, column in (("follows", "follower_id"), ("follows", "followee_id"),
                          ("reactions", "user_id"), ("comments", "user_id")):
        assert t[table][column].isin(users).all(), (table, column)


# ----------------------------------------------------------- food delivery

@pytest.mark.parametrize("seed", SEEDS)
def test_a_delivery_takes_its_delivery_minutes(seed):
    o = _tables("fooddelivery", seed)["orders"]
    delivered = o[o["status"] == "delivered"]
    took = (_at(delivered["delivered_at"]) - _at(delivered["placed_at"])).dt.total_seconds() / 60
    assert (took > 0).all()
    assert np.allclose(took, delivered["delivery_minutes"], atol=1)
    rest = o[o["status"] != "delivered"]
    assert rest["delivered_at"].isna().all() and rest["delivery_minutes"].isna().all()


# ------------------------------------------------------------------ edtech

@pytest.mark.parametrize("seed", SEEDS)
def test_certificates_and_progress_follow_completion(seed):
    e = _tables("edtech", seed)["enrollments"]
    completed = e["status"] == "completed"
    assert (e.loc[completed, "progress_pct"] == 100).all()
    assert (e.loc[~completed, "progress_pct"] < 100).all()
    assert not e.loc[~completed, "certificate_issued"].astype(bool).any()
    assert e.loc[completed, "certificate_issued"].astype(bool).mean() > 0.5


# --------------------------------------------------------------- logistics

#: What each kind of vehicle carries, in kilograms.
_PAYLOAD = {"cargo_bike": (50, 300), "motorcycle": (20, 200), "van": (500, 4_000),
            "truck": (3_000, 20_000), "semi": (15_000, 40_000)}


@pytest.mark.parametrize("seed", SEEDS)
def test_vehicle_capacity_follows_its_type(seed):
    v = _tables("logistics", seed)["vehicles"]
    for kind, (low, high) in _PAYLOAD.items():
        cap = v.loc[v["vehicle_type"] == kind, "capacity_kg"]
        assert cap.between(low, high).all(), (kind, cap.min(), cap.max())


# ------------------------------------------------------------------ crypto

@pytest.mark.parametrize("seed", SEEDS)
def test_token_name_and_category_follow_the_symbol(seed):
    tokens = _tables("crypto", seed)["tokens"]
    names = {"ETH": "Ethereum", "BTC": "Bitcoin", "USDC": "USD Coin", "SOL": "Solana"}
    for symbol, name in names.items():
        assert (tokens.loc[tokens["symbol"] == symbol, "name"] == name).all()
    assert tokens.groupby("symbol")["name"].nunique().max() == 1
    assert tokens.groupby("symbol")["category"].nunique().max() == 1
    assert (tokens.loc[tokens["symbol"].isin(["USDC", "USDT"]), "category"] == "stablecoin").all()


# --------------------------------------------------------------------- CRM

@pytest.mark.parametrize("seed", SEEDS)
def test_a_deal_belongs_to_its_contacts_company(seed):
    t = _tables("crm", seed)
    deals = t["deals"].merge(t["contacts"][["contact_id", "company_id"]], on="contact_id",
                             suffixes=("", "_contact"))
    assert len(deals) == len(t["deals"])
    assert (deals["company_id"] == deals["company_id_contact"]).all()
