"""A declared text generator wins over a guess from the column's name.

A ``*_id`` column reads like a surrogate key, and the name alone suggests a
uuid. A ``pattern``, ``semantic`` or ``template`` declared on it says what
the column holds, and that declaration is what generates it. Emirates IDs
have their own generator with the real check digit, and person names
agree with a declared nationality.
"""

from __future__ import annotations

import re
import warnings

import pytest

import misata
from misata.people import CULTURE_POOLS, lookup_nationality_culture

_EMIRATES_ID = re.compile(r"784-(\d{4})-\d{7}-\d")


def _luhn_valid(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _customers(columns: dict, rows: int = 2000) -> "misata.pd.DataFrame":
    schema = {"seed": 42, "tables": {"customers": {"rows": rows, "columns": {
        "customer_id": {"type": "int", "unique": True}, **columns}}}}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return misata.generate_from_schema(schema)["customers"]


def test_a_pattern_on_an_id_column_is_honoured():
    df = _customers({"emirates_id": {"type": "string", "pattern": "784-\\d{4}-\\d{7}-\\d"},
                     "ticket_id": {"type": "string", "pattern": "TCK-[A-Z]{2}\\d{4}"}})
    assert df["emirates_id"].str.fullmatch(r"784-\d{4}-\d{7}-\d").all()
    assert df["ticket_id"].str.fullmatch(r"TCK-[A-Z]{2}\d{4}").all()


def test_a_semantic_on_an_id_column_is_honoured():
    df = _customers({"holder_id": {"type": "string", "semantic": "person_name"},
                     "citizen_id": {"type": "string", "text_type": "national_id"}})
    assert df["holder_id"].str.fullmatch(r"[^\d-]+ [^\d-]+.*").all()
    assert df["citizen_id"].str.fullmatch(r"[1-8]\d{2}-[1-9]\d-[1-9]\d{3}").all()


def test_an_undeclared_id_column_is_still_a_uuid():
    df = _customers({"device_id": {"type": "string"}})
    assert df["device_id"].str.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-"
                                         r"[0-9a-f]{12}").all()


@pytest.mark.parametrize("declaration", [{"text_type": "emirates_id"}, {}])
def test_emirates_ids_carry_a_valid_check_digit(declaration: dict):
    df = _customers({"emirates_id": {"type": "string", **declaration}})
    ids = df["emirates_id"]
    match = ids.str.fullmatch(_EMIRATES_ID.pattern)
    assert match.all()
    assert ids.str.replace("-", "").map(_luhn_valid).all()
    years = ids.str.extract(_EMIRATES_ID)[0].astype(int)
    assert years.between(1940, 2010).all()


def test_names_agree_with_nationality():
    nationalities = ["India", "UAE", "Pakistan", "Philippines", "Egypt", "Bangladesh",
                     "United Kingdom", "Jordan"]
    df = _customers({"full_name": {"type": "string", "text_type": "person_name"},
                     "nationality": {"type": "string", "enum": nationalities}})
    targets = df["nationality"].map(lookup_nationality_culture)
    parts = df["full_name"].str.split()
    agree = [first in CULTURE_POOLS[t]["male"] + CULTURE_POOLS[t]["female"]
             and last in CULTURE_POOLS[t]["last"]
             for first, last, t in zip(parts.str[0], parts.str[-1], targets, strict=True)]
    assert all(agree), df[[not a for a in agree]].head().to_string()
