"""Domain and locale detection read whole words, and a generic word alone picks no template."""

from __future__ import annotations

import warnings

import pytest

from misata.composer import relate_entities, extract_entities
from misata.locales.detector import detect_locale_from_story
from misata.story_lexicon import WEAK_KEYWORDS
from misata.story_parser import StoryParser


def _parse(story: str) -> tuple[StoryParser, object]:
    parser = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        schema = parser.parse(story, default_rows=1000)
    return parser, schema


@pytest.mark.parametrize("story,expected", [
    ("A SaaS company with two thousand users", None),
    ("A wind farm with 40 turbines", None),
    ("A gaming cafe in Indiana with 300 customers", None),
    ("A crypto exchange with Arbitrum wallets", None),
    ("A Latin American marketplace with 500 sellers", None),
    ("Users who try the app", None),
    ("A UK online shop with 3k customers", "en_GB"),
    ("A German SaaS with 500 users in Berlin", "de_DE"),
    ("Indian fintech startup with ₹ payments", "hi_IN"),
    ("Brazilian fintech with R$ transactions", "pt_BR"),
    ("A shop in Kraków", "pl_PL"),
])
def test_locale_keywords_are_whole_words(story, expected):
    assert detect_locale_from_story(story) == expected


@pytest.mark.parametrize("story,not_domain", [
    ("A parking garage with 500 spots and 20000 parking sessions", "gaming"),
    ("A drone fleet with 30 drones making deliveries", "logistics"),
    ("A coffee shop chain with 12 stores and 50000 sales", "ecommerce"),
    ("A yoga studio with 200 members and 1500 sessions", "gaming"),
])
def test_weak_keywords_do_not_choose_a_template(story, not_domain):
    parser, _ = _parse(story)
    assert parser.detected_domain != not_domain


def test_weak_keywords_cover_the_generic_nouns():
    assert {"sessions", "delivery", "store", "shop", "fleet", "drivers", "orders"} <= WEAK_KEYWORDS


@pytest.mark.parametrize("story,domain", [
    ("A food delivery app with 120 restaurants, 40 couriers and 15,000 orders", "fooddelivery"),
    ("A hospital with 300 patients, 40 physicians and 2000 visits", "healthcare"),
    ("A webshop with 1000 clients", "ecommerce"),
    ("A UK online shop with 3k customers", "ecommerce"),
])
def test_strong_phrases_keep_their_template(story, domain):
    parser, _ = _parse(story)
    assert parser.detected_domain == domain


@pytest.mark.parametrize("story,table,n", [
    ("A webshop with 1000 clients", "customers", 1000),
    ("An HR system with 600 staff", "employees", 600),
    ("A subscription business with 800 accounts", "users", 800),
    ("A school with 1200 pupils and 60 teachers", "pupils", 1200),
    ("A hospital with 300 patients, 40 physicians and 2000 visits", "doctors", 40),
    ("A hospital with 300 patients, 40 physicians and 2000 visits", "appointments", 2000),
])
def test_entity_synonyms(story, table, n):
    _, schema = _parse(story)
    assert schema.get_table(table).row_count == n


@pytest.mark.parametrize("word", ["lawyer", "congregant", "professor", "pupil"])
def test_people_words_compose_as_people(word):
    [entity] = extract_entities(f"A place with 40 {word}s")
    assert entity.archetype == "person"


def _links(story: str) -> set[tuple[str, str]]:
    _, schema = _parse(story)
    return {(r.parent_table, r.child_table) for r in schema.relationships}


def test_composer_links_related_entities():
    assert ("owners", "pets") in _links("A veterinary practice with 600 pets and their owners")


def test_composer_links_cases_to_lawyers_and_clients():
    links = _links("A law firm with 50 lawyers, 400 clients and 900 cases")
    assert {("lawyers", "cases"), ("clients", "cases")} <= links


def test_composer_links_a_belonging_verb_to_its_object():
    assert ("trainers", "members") in _links("A gym with 300 members assigned to 20 trainers")


def test_composer_keeps_every_table_it_links():
    _, schema = _parse("A veterinary practice with 600 pets and their owners")
    names = {t.name for t in schema.tables}
    assert {"pets", "owners"} <= names
    assert any(c.name == "owner_id" for c in schema.columns["pets"])


@pytest.mark.parametrize("story,expected", [
    ("600 pets and their owners", [("owner", "pet")]),
    ("the vehicles of 40 drivers", [("driver", "vehicle")]),
    ("an agency matching 300 tutors to 900 pupils", [("tutor", "pupil")]),
    ("200 couriers making 9000 deliveries", [("courier", "delivery")]),
    ("3000 students enrolled in 40 courses", [("course", "student")]),
    ("40 kennels and 600 pets", []),
])
def test_relate_entities_reads_its_patterns(story, expected):
    assert relate_entities(story, extract_entities(story)) == expected
