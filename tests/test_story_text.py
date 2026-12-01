"""Text that fits its table: sentence-built titles, names, reviews and comments.

A sentence names its domain, so its tables carry text types of their own: a
course catalogue gets course titles, a hotel gets a lodging name and stay
reviews, a social feed gets comments drawn from a grammar large enough not
to repeat. Dict and YAML schemas never see these types unless they declare
them.
"""

from __future__ import annotations

import re
import warnings

import numpy as np
import pytest

import misata
from misata.microtext import MicrotextGenerator, detect_sentiment
from misata.realism import RealisticTextGenerator
from misata.story_parser import StoryParser
from misata.story_text import STORY_TEXT_TYPES, story_text_type

SOCIAL = "A social media app with 400 users and posts"
HOTEL = "A hotel chain with 20 hotels and 600 bookings"
EDTECH = "An edtech platform with 300 students and 30 courses"
STREAMING = "A streaming service with 500 subscribers"


def _generate(sentence: str, rows: int = 300, seed: int = 42):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return misata.generate(sentence, rows=rows, seed=seed)


def _text_type(sentence: str, table: str, column: str):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        schema = StoryParser().parse(sentence, default_rows=300)
    col = next(c for c in schema.columns[table] if c.name == column)
    return (col.distribution_params or {}).get("text_type")


def test_social_comments_do_not_repeat():
    body = _generate(SOCIAL)["comments"]["body"]
    assert len(body) >= 1000
    assert body.nunique() / len(body) >= 0.6


def test_hotel_text_reads_as_lodging():
    assert _text_type(HOTEL, "hotels", "name") == "lodging_name"
    assert _text_type(HOTEL, "reviews", "body") == "lodging_review"
    assert _text_type(HOTEL, "reviews", "title") == "lodging_review_title"


def test_lodging_reviews_carry_no_product_grammar():
    reviews = _generate(HOTEL)["reviews"]
    text = " ".join(reviews["body"]).lower() + " " + " ".join(reviews["title"]).lower()
    for word in ("product", "unboxing", "delivery", "battery", "the listing", "this item"):
        assert word not in text, word


def test_lodging_review_tone_follows_rating():
    reviews = _generate(HOTEL)["reviews"]
    tone = reviews["body"].map(detect_sentiment)
    assert (tone[reviews["rating"] >= 4] == "negative").mean() < 0.05
    assert (tone[reviews["rating"] <= 2] == "positive").mean() < 0.05
    assert (tone[reviews["rating"] >= 4] == "positive").mean() > 0.4
    assert (tone[reviews["rating"] <= 2] == "negative").mean() > 0.4


def test_lodging_review_body_is_about_its_title():
    gen = MicrotextGenerator(np.random.default_rng(3))
    titles = gen.lodging_review_titles(400, ratings=[5] * 400)
    bodies = gen.lodging_reviews(400, ratings=[5] * 400, context={"title": titles})

    def words(s: str) -> set:
        return {w for w in re.findall(r"[a-z]+", s.lower()) if len(w) > 3}
    paired = np.mean([len(words(t) & words(b)) > 0 for t, b in zip(titles, bodies, strict=True)])
    shuffled = np.mean([len(words(t) & words(b)) > 0
                        for t, b in zip(titles, np.roll(bodies, 7), strict=True)])
    assert paired >= 1.5 * shuffled


def test_course_titles_are_not_product_names():
    assert _text_type(EDTECH, "courses", "title") == "course_title"
    titles = set(_generate(EDTECH)["courses"]["title"])
    products = set(RealisticTextGenerator(rng=np.random.default_rng(0)).generate(
        "title", "products", 5000, "product_name"))
    assert not titles & products


def test_course_titles_follow_their_category():
    courses = _generate(EDTECH, rows=600)["courses"]
    programming = courses.loc[courses["category"] == "programming", "title"]
    assert len(programming) > 0
    assert not programming.str.contains("Watercolor|Portrait|Guitar|Spanish").any()


def test_streaming_titles_are_show_titles():
    assert _text_type(STREAMING, "content", "title") == "show_title"
    titles = _generate(STREAMING)["content"]["title"]
    assert titles.nunique() / len(titles) > 0.9
    assert not titles.str.contains(r"\d+ml|Charger|Conditioner| - ").any()


def test_composed_people_have_names():
    t = _generate("A law firm with 50 lawyers, 400 clients and 900 cases")
    assert {"first_name", "last_name"} <= set(t["lawyers"].columns)


def test_composed_vehicles_have_makes_and_models():
    cars = _generate("A car rental company with 100 cars and 800 rentals")["cars"]
    assert {"make", "model"} <= set(cars.columns)
    assert not cars["model"].str.match(r"^Car ").any()
    assert cars["model"].nunique() >= 10


def test_composed_assets_do_not_repeat_their_noun_as_model():
    sensors = _generate("An IoT platform with 50 sensors and 2000 sensor readings")["sensors"]
    assert not sensors["model"].str.contains("Sensor").any()


def test_generic_readings_carry_real_units():
    readings = _generate("An IoT platform with 50 sensors and 2000 sensor readings")["sensor_readings"]
    assert "unit" not in set(readings["unit"])
    for unit, values in readings.groupby("unit")["value"]:
        assert values.between(*_UNIT_RANGES[unit]).all(), unit


_UNIT_RANGES = {"celsius": (-10.0, 120.0), "percent": (0.0, 100.0), "kpa": (80.0, 120.0)}


def test_wallet_addresses_are_evm_hex():
    a = _generate("A crypto exchange with 300 wallets")["wallets"]["address"]
    assert a.str.fullmatch(r"0x[0-9a-f]{40}").all()
    assert a.is_unique
    b = _generate("A crypto exchange with 300 wallets")["wallets"]["address"]
    assert a.tolist() == b.tolist()


@pytest.mark.parametrize("sentence", [SOCIAL, HOTEL, EDTECH, STREAMING])
def test_realism_report_passes_text_checks(sentence):
    r = misata.realism_report(_generate(sentence, rows=600))
    failing = [(c.table, c.column, c.message) for c in r.checks
               if c.check in ("value_diversity", "text_templates", "text_diversity")
               and c.status != "pass"]
    assert not failing, failing


TRAVEL = "A travel platform with flights and hotels"


@pytest.mark.parametrize("rows, seed", [(2000, 1), (2000, 7), (2000, 42), (10000, 3)])
def test_travel_reviews_pass_text_checks_at_scale(rows, seed):
    """At 2,250 and 11,250 reviews, titles and bodies repeat no more than real text does."""
    r = misata.realism_report(_generate(TRAVEL, rows=rows, seed=seed))
    checks = [c for c in r.checks if c.table == "reviews"
              and c.check in ("text_templates", "text_diversity", "text_context")]
    assert {(c.column, c.check) for c in checks} >= {("title", "text_diversity"),
                                                     ("body", "text_diversity")}
    failing = [(c.column, c.check, c.message) for c in checks if c.status != "pass"]
    assert not failing, failing


@pytest.mark.parametrize("method", ["course_titles", "show_titles", "lodging_names",
                                    "lodging_reviews", "lodging_review_titles",
                                    "social_comments"])
def test_grammars_are_large_enough(method):
    values = getattr(MicrotextGenerator(np.random.default_rng(11)), method)(6400)
    assert len(values) == 6400
    assert len(set(values)) / 6400 >= 0.6, method


_PAIRS = [("name", "hotels"), ("title", "courses"), ("title", "content"), ("body", "comments"),
          ("body", "reviews"), ("title", "reviews"), ("full_name", "t"), ("email", "customers"),
          ("city", "customers"), ("address", "wallets"), ("title", "products"), ("name", "regions")]


@pytest.mark.parametrize("column,table", _PAIRS)
def test_infer_semantic_without_domain_is_unchanged(column, table):
    gen = RealisticTextGenerator(rng=np.random.default_rng(0))
    assert gen._infer_semantic(column, table, domain=None) == gen._infer_semantic(column, table)


def test_infer_semantic_reads_the_domain():
    gen = RealisticTextGenerator(rng=np.random.default_rng(0))
    assert gen._infer_semantic("name", "hotels", domain="travel") == "lodging_name"
    assert gen._infer_semantic("email", "customers", domain="travel") == "email"


def test_story_text_types_are_published():
    enum = set(misata.experimental.json_schema()["$defs"]["column"]["properties"]
               ["text_type"]["enum"])
    assert set(STORY_TEXT_TYPES.values()) | {"wallet_address"} <= enum
    assert story_text_type(None, "hotels", "name") is None
    assert story_text_type("travel", "hotels", "name") == "lodging_name"


@pytest.mark.parametrize("method", ["course_titles", "show_titles", "lodging_names",
                                    "lodging_reviews", "lodging_review_titles",
                                    "social_comments"])
def test_grammars_leave_no_markup(method):
    values = getattr(MicrotextGenerator(np.random.default_rng(4)), method)(2000)
    leaks = [v for v in values if re.search(r"\(\(|\)\)|\[\[|\]\]|[{}]|  ", v)]
    assert not leaks, leaks[:3]


def test_reviews_name_no_city_or_hotel():
    from misata.domain_text import _cities
    t = _generate(HOTEL)
    text = " ".join(t["reviews"]["body"]) + " " + " ".join(t["reviews"]["title"])
    text = re.sub(r"\b[A-Z]\w+ (?:Street|Road|Lane|Avenue)\b", "", text)  # street names are not cities
    from misata.vocab_seeds import FIRST_NAMES
    words = {"Nice"} | set(FIRST_NAMES)  # staff names and adjectives that are also cities
    named = {c for c in _cities() if c not in words and re.search(rf"\b{re.escape(c)}\b", text)}
    assert not named, sorted(named)[:5]
    hotel_names = re.findall(r"\b[A-Z][a-z]+ (?:Hotel|Inn|Lodge|Suites|Arms|House|Residences|Retreat)\b", text)
    assert not hotel_names, hotel_names[:5]


def test_reviews_follow_stays_only():
    t = _generate(HOTEL)
    kinds = t["reviews"]["booking_id"].map(t["bookings"].set_index("booking_id")["booking_type"])
    assert set(kinds) <= {"hotel", "package"}


def test_reviews_quote_no_prices():
    t = _generate(HOTEL)
    texts = list(t["reviews"]["body"]) + list(t["reviews"]["title"])
    quoted = [x for x in texts if re.search(r"[£$€¥]|\d+\s*a night", x)]
    assert not quoted, quoted[:3]
