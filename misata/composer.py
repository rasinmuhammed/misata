"""
Compositional schema synthesis: structural schemas for domains Misata has
never seen — without an LLM and without making things up.

The keyword→template path fails two ways on an unknown story: it either
confabulates (matching "clinic" and dealing out human psychiatrists for a
veterinary practice) or collapses to one generic table. This module is the
honest third way, built on a distinction that holds up:

    STRUCTURE is derivable from the sentence.   SEMANTICS are not.

"A drone delivery startup tracking flights, battery swaps, and delivery
zones" mechanically yields entities (plural noun phrases), row counts
("200 patients" binds a count), and — via a small archetype lattice —
structure: *people* have names and emails, *assets* have models and
maintenance states, *places* have geography, *events* have timestamps,
statuses and foreign keys to the actors involved, *documents* have authors
and free text. None of that pretends to know what a drone is.

What this module will NOT do is invent domain semantics: no fabricated
column meanings, no guessed vocabularies. Unknown entities get honest
structural columns (reference codes, statuses, timestamps). The detection
report says exactly that, and points to the two upgrade paths: a schema
dict, or an LLM (BYO key / MCP caller) for domain-specific columns.

Composed columns deliberately reuse Misata's realism core: person columns
flow through joint name sampling, timestamps through temporal profiles,
statuses through Zipfian categoricals, free text through the microtext
grammar. Structure from the sentence, realism from the engine.
"""

from __future__ import annotations

import re
import zlib
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from misata.schema import Column, Relationship, SchemaConfig, Table

# ---------------------------------------------------------------------------
# Lexicons — archetype membership for common business-English entity heads.
# A lexicon hit beats morphology; morphology beats nothing; the fallback is
# an honest "record" archetype, never a guess.
# ---------------------------------------------------------------------------

PERSON_WORDS = {
    "user", "customer", "employee", "patient", "doctor", "nurse", "driver",
    "owner", "member", "student", "teacher", "instructor", "agent", "client",
    "technician", "rider", "courier", "host", "guest", "player", "subscriber",
    "contractor", "volunteer", "donor", "tenant", "landlord", "passenger",
    "attendee", "applicant", "recruiter", "manager", "freelancer", "vendor",
    "supplier", "operator", "engineer", "developer", "designer", "analyst",
    "consultant", "therapist", "trainer", "coach", "pilot", "mechanic",
    "farmer", "worker", "staff", "resident", "visitor", "buyer", "seller",
    "author", "artist", "musician", "speaker", "mentor", "mentee", "patron",
    "lawyer", "attorney", "solicitor", "paralegal", "physician", "surgeon",
    "dentist", "pharmacist", "veterinarian", "vet", "professor", "lecturer",
    "tutor", "pupil", "learner", "congregant", "parishioner", "worshipper",
    "athlete", "caregiver", "nanny", "cleaner", "chef", "waiter", "cashier",
    "clerk", "officer", "inspector", "investor", "borrower", "lender",
    "homeowner", "renter", "traveler", "traveller", "shopper",
}

ASSET_WORDS = {
    "drone", "vehicle", "truck", "car", "van", "machine", "device", "product",
    "item", "robot", "sensor", "server", "tool", "asset", "battery",
    "aircraft", "ship", "container", "printer", "turbine", "panel",
    "instrument", "scooter", "bike", "bicycle", "camera", "laptop", "phone",
    "tablet", "appliance", "generator", "pump", "valve", "motor", "engine",
    "trailer", "forklift", "crane", "tractor", "satellite", "antenna",
    "router", "terminal", "kiosk", "meter", "charger", "lock", "monitor",
    "animal", "horse", "cow", "dog", "cat", "plant", "tree", "crop", "pet",
}

PLACE_WORDS = {
    "zone", "warehouse", "site", "region", "location", "hub", "store",
    "branch", "facility", "depot", "station", "office", "plant", "port",
    "campus", "venue", "district", "area", "lot", "yard", "field", "farm",
    "kitchen", "garage", "dock", "floor", "room", "building", "outlet",
    "stand", "market", "garden", "greenhouse", "lab", "laboratory",
}

EVENT_WORDS = {
    "order", "payment", "transaction", "delivery", "flight", "trip", "visit",
    "appointment", "swap", "repair", "inspection", "booking", "session",
    "shipment", "ride", "claim", "donation", "rental", "sale", "purchase",
    "return", "exchange", "transfer", "deposit", "withdrawal", "login",
    "signup", "click", "view", "match", "lesson", "consultation", "surgery",
    "treatment", "test", "scan", "audit", "incident", "outage", "alert",
    "checkup", "pickup", "dropoff", "stop", "call", "meeting", "interview",
    "enrollment", "reservation", "checkout", "refund", "renewal", "upgrade",
    "installation", "calibration", "harvest", "batch", "run", "job", "task",
    "shift", "race", "tournament", "workout", "class", "walk", "vaccination",
    "case",
}

DOCUMENT_WORDS = {
    "note", "report", "log", "ticket", "review", "record", "invoice",
    "receipt", "contract", "certificate", "prescription", "message", "post",
    "comment", "article", "entry", "form", "survey", "complaint", "quote",
    "estimate", "proposal", "memo", "manifest", "statement", "summary",
}

# Events that plausibly carry a monetary amount.
MONETARY_EVENTS = {
    "order", "payment", "transaction", "sale", "purchase", "donation",
    "rental", "deposit", "withdrawal", "transfer", "refund", "claim",
    "booking", "invoice", "checkout", "renewal",
}

# Events whose whole purpose is to record a measured quantity. Without a
# value column these tables are meaningless (a sensor_reading with no reading).
MEASURED_EVENTS = {
    "reading", "measurement", "sample", "observation", "scan", "datapoint",
    "metric", "signal", "recording", "capture", "telemetry", "reading",
}

# Events that produce a score / grade / result rather than money or a sensor value.
SCORED_EVENTS = {
    "test", "exam", "quiz", "assessment", "inspection", "evaluation",
    "audit", "survey", "screening", "grade", "checkup",
}

# Measurable quantities → (unit, (low, high)). When a story names these near a
# reading/measurement entity, they become *named* numeric columns (temperature,
# vibration) instead of a single generic "value" — closing the "the prompt said
# temperature and vibration but the table has neither" gap.
MEASURABLE_QUANTITIES: Dict[str, "tuple"] = {
    "temperature": ("celsius", (-10.0, 120.0)),
    "humidity": ("percent", (0.0, 100.0)),
    "pressure": ("kpa", (80.0, 120.0)),
    "vibration": ("mm_s", (0.0, 50.0)),
    "voltage": ("volts", (0.0, 480.0)),
    "current": ("amps", (0.0, 100.0)),
    "power": ("kw", (0.0, 500.0)),
    "speed": ("km_h", (0.0, 200.0)),
    "velocity": ("m_s", (0.0, 100.0)),
    "weight": ("kg", (0.0, 1000.0)),
    "mass": ("kg", (0.0, 1000.0)),
    "distance": ("m", (0.0, 10000.0)),
    "volume": ("liters", (0.0, 1000.0)),
    "flow": ("l_min", (0.0, 500.0)),
    "level": ("percent", (0.0, 100.0)),
    "ph": ("ph", (0.0, 14.0)),
    "latency": ("ms", (1.0, 2000.0)),
    "throughput": ("req_s", (0.0, 10000.0)),
    "altitude": ("m", (0.0, 12000.0)),
    "depth": ("m", (0.0, 500.0)),
    "frequency": ("hz", (0.0, 1000.0)),
    "rpm": ("rpm", (0.0, 8000.0)),
    "torque": ("nm", (0.0, 1000.0)),
    "force": ("newtons", (0.0, 5000.0)),
    "brightness": ("lux", (0.0, 100000.0)),
    "noise": ("db", (20.0, 120.0)),
    "glucose": ("mg_dl", (50.0, 300.0)),
    "oxygen": ("percent", (80.0, 100.0)),
    "co2": ("ppm", (300.0, 5000.0)),
}


def extract_measures(story: str) -> List["tuple"]:
    """Named measurable quantities mentioned in the story, in order.

    Returns ``[(name, unit, low, high), ...]`` for any quantity in
    ``MEASURABLE_QUANTITIES`` whose word appears in the story. Lets explicit
    attributes ("temperature and vibration readings") become real columns.
    """
    text = re.sub(r"[^a-z0-9\s]", " ", story.lower())
    tokens = set(text.split())
    out: List["tuple"] = []
    for name, (unit, (lo, hi)) in MEASURABLE_QUANTITIES.items():
        if name in tokens:
            out.append((name, unit, lo, hi))
    return out

# Words that are never entities: the organisation itself, metrics, units.
NON_ENTITY_WORDS = {
    # organisation / story scaffolding
    "startup", "company", "business", "platform", "system", "app", "service",
    "agency", "firm", "team", "organization", "organisation", "enterprise",
    "shop", "clinic", "hospital", "practice", "studio", "brand", "chain",
    # metrics & abstractions (these become curves/columns, not tables)
    "revenue", "sales", "growth", "churn", "rate", "rates", "fee", "fees",
    "cost", "costs", "profit", "margin", "percent", "percentage", "average",
    "total", "volume", "capacity", "price", "prices", "amount", "amounts",
    # time units
    "year", "years", "month", "months", "week", "weeks", "day", "days",
    "hour", "hours", "minute", "minutes", "quarter", "quarters",
    # currencies / quantities
    "dollar", "dollars", "euro", "euros", "unit", "units", "piece", "pieces",
}

# Copulas and auxiliaries. Grammatically incapable of modifying a noun, so
# "12% of admissions are readmissions" must not compose the table name
# `are_readmissions`. Kept separate from VERB_S_BLACKLIST because most of these
# do not end in -s and so never reach the plural detector at all; the modifier
# check is where they did damage.
COPULAS = {
    "are", "is", "was", "were", "be", "been", "being", "am",
    "has", "have", "had", "do", "does", "did",
    "will", "would", "can", "could", "should", "may", "might", "must",
    "become", "becomes", "became", "remain", "remains", "stay", "stays",
}

# Common verbs ending in -s that a plural detector would misread.
VERB_S_BLACKLIST = {
    "tracks", "manages", "includes", "handles", "has", "contains", "sells",
    "ships", "runs", "monitors", "records", "stores", "supports", "serves",
    "offers", "provides", "needs", "wants", "uses", "creates", "generates",
    "processes", "is", "was", "does", "gets", "makes", "takes", "gives",
    "operates", "delivers", "schedules", "assigns", "owns", "rents",
}

STOPWORDS = {
    "a", "an", "the", "and", "or", "with", "of", "for", "to", "in", "on",
    "at", "by", "from", "per", "each", "every", "their", "its", "our",
    "that", "this", "these", "those", "across", "around", "about", "plus",
    "via", "through", "using", "into", "onto", "over", "under", "between",
    "during", "without", "within", "against", "towards", "among",
    "tracking", "managing", "including", "handling", "covering", "running",
    "selling", "serving", "offering", "providing", "monitoring", "logging",
    "new", "active", "monthly", "daily", "weekly", "annual", "recurring",
    "small", "large", "big", "local", "global", "online", "digital",
}

IRREGULAR_PLURALS = {
    "people": "person", "children": "child", "men": "man", "women": "woman",
    "mice": "mouse", "geese": "goose", "feet": "foot", "teeth": "tooth",
    "staff": "staff", "sheep": "sheep", "cattle": "cattle", "oxen": "ox",
}

_NUMBER_ENTITY = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)\s*(k|m)?\s+([a-z][a-z-]*(?:\s+[a-z][a-z-]*)?)", re.I
)


def singularize(word: str) -> str:
    word = word.lower()
    if word in IRREGULAR_PLURALS:
        return IRREGULAR_PLURALS[word]
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    # -es stripping only where the stem demands it: classes/boxes/churches.
    # Plain -ses with a vowel stem (horses, nurses, purchases) just drops -s.
    if word.endswith(("sses", "xes", "zes", "ches", "shes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _is_plural_noun(token: str) -> bool:
    if token in VERB_S_BLACKLIST or token in STOPWORDS or token in NON_ENTITY_WORDS:
        return False
    if token in IRREGULAR_PLURALS:
        return True
    if len(token) < 3 or not token.isalpha():
        return False
    if not token.endswith("s") or token.endswith(("ss", "us", "is")):
        return False
    return singularize(token) not in NON_ENTITY_WORDS


#: Plurals that read as a verb or a metric alone but name things when counted: "12 stores", "50000 sales".
COUNTED_ONLY_NOUNS = frozenset((VERB_S_BLACKLIST - COPULAS) | {"sales"})
_FIGURE = re.compile(r"\d[\d,.]*[km]?")


def _is_counted_noun(previous: str, token: str) -> bool:
    """Whether ``token`` is a plural noun because a figure counts it."""
    return token in COUNTED_ONLY_NOUNS and _FIGURE.fullmatch(previous) is not None


def archetype_of(singular_head: str) -> str:
    """Lexicon first, morphology second, honest 'record' fallback last."""
    if singular_head in PERSON_WORDS:
        return "person"
    if singular_head in ASSET_WORDS:
        return "asset"
    if singular_head in PLACE_WORDS:
        return "place"
    if singular_head in EVENT_WORDS:
        return "event"
    if singular_head in DOCUMENT_WORDS:
        return "document"
    # Deverbal suffixes mark processes/events (inspection, shipment, crossing)
    if singular_head.endswith(("tion", "sion", "ment", "ance", "ence", "ing")):
        return "event"
    # Safe agentive suffixes mark people (chemist, librarian, attendee,
    # beekeeper). Bare -er/-or is NOT safe (printer, sensor) and is left to
    # the lexicons above.
    if singular_head.endswith(("ist", "ian", "ee", "eer", "keeper", "smith")):
        return "person"
    return "record"


@dataclass
class ComposedEntity:
    phrase: str            # "battery swap"
    table_name: str        # "battery_swaps"
    singular: str          # "battery_swap" (snake, used for PK naming)
    archetype: str
    row_count: Optional[int] = None
    monetary: bool = False


def _pluralize_snake(singular_snake: str) -> str:
    head = singular_snake.rsplit("_", 1)[-1]
    if head.endswith("y") and head[-2] not in "aeiou":
        plural_head = head[:-1] + "ies"
    elif head.endswith(("s", "x", "z", "ch", "sh")):
        plural_head = head + "es"
    else:
        plural_head = head + "s"
    return singular_snake[: len(singular_snake) - len(head)] + plural_head


def extract_entities(story: str) -> List[ComposedEntity]:
    """Plural noun phrases → entities; '200 patients' binds row counts."""
    text = re.sub(r"[^a-z0-9\s,;.-]", " ", story.lower())
    text = re.sub(r"[,;.]", " , ", text)
    tokens = text.split()

    entities: Dict[str, ComposedEntity] = {}

    def _add(phrase_tokens: List[str]) -> Optional[ComposedEntity]:
        head_singular = singularize(phrase_tokens[-1])
        singular_snake = "_".join(phrase_tokens[:-1] + [head_singular])
        if singular_snake in entities:
            return entities[singular_snake]
        arche = archetype_of(head_singular)
        entity = ComposedEntity(
            phrase=" ".join(phrase_tokens),
            table_name=_pluralize_snake(singular_snake),
            singular=singular_snake,
            archetype=arche,
            monetary=head_singular in MONETARY_EVENTS,
        )
        entities[singular_snake] = entity
        return entity

    for i, token in enumerate(tokens):
        if not (_is_plural_noun(token) or (i > 0 and _is_counted_noun(tokens[i - 1], token))):
            continue
        # "12% of admissions are readmissions" says something about admissions.
        # The noun after the copula is a predicate nominative, classifying the
        # subject, and building a table for it invents a collection the story
        # never asked for. English introduces entities with "with 5000 invoices"
        # or "1500 patients", never with "X are Y".
        if i > 0 and tokens[i - 1] in COPULAS:
            continue
        phrase = [token]
        # one noun-ish modifier may precede: "battery swaps", "treatment notes"
        if i > 0:
            prev = tokens[i - 1]
            if (
                prev.isalpha()
                and prev not in STOPWORDS
                and prev not in RELATING_VERBS
                and prev not in NON_ENTITY_WORDS
                and prev not in VERB_S_BLACKLIST
                and prev not in COPULAS
                and prev != ","
                and not _is_plural_noun(prev)
                and not prev.isdigit()
            ):
                phrase = [singularize(prev) if prev.endswith("s") else prev, token]
        _add(phrase)

    # Known asset words appearing only as singular modifiers ("drone delivery
    # startup") still earn a table — events will reference them.
    for token in tokens:
        if token in ASSET_WORDS and singularize(token) not in entities:
            _add([token])

    # Bind explicit counts: "200 patients", "50 battery swaps", "5k users"
    for match in _NUMBER_ENTITY.finditer(story.lower()):
        number, suffix, words = match.groups()
        count = float(number.replace(",", ""))
        if suffix == "k":
            count *= 1_000
        elif suffix == "m":
            count *= 1_000_000
        for n_words in (2, 1):
            phrase_tokens = words.split()[:n_words]
            if not phrase_tokens:
                continue
            head_singular = singularize(phrase_tokens[-1])
            key = "_".join(phrase_tokens[:-1] + [head_singular])
            if key in entities:
                entities[key].row_count = int(count)
                break
            if head_singular in entities and n_words == 1:
                entities[head_singular].row_count = int(count)
                break

    # Persons/assets/places first (parents), then events, then documents.
    order = {"person": 0, "asset": 1, "place": 2, "record": 3, "event": 4, "document": 5}
    result = sorted(entities.values(), key=lambda e: order[e.archetype])
    return result[:6]


# ---------------------------------------------------------------------------
# Column synthesis per archetype
# ---------------------------------------------------------------------------

_DATE_RANGE = {"start": "2022-01-01", "end": "2024-12-31"}


def _default_rows(entity: ComposedEntity, base: int) -> int:
    if entity.row_count:
        return entity.row_count
    return {
        "person": base,
        "asset": max(base // 5, 10),
        "place": max(min(base // 50, 20), 4),
        "event": base * 3,
        "document": base,
        "record": base,
    }[entity.archetype]


def _pk(entity: ComposedEntity, rows: int) -> Column:
    return Column(
        name=f"{entity.singular}_id",
        type="int",
        unique=True,
        distribution_params={"min": 1, "max": rows * 2},
    )


def _measure_column(name: str, unit: str, lo: float, hi: float) -> Column:
    """A bounded normal numeric column for a measured quantity."""
    mean = (lo + hi) / 2.0
    return Column(
        name=name if unit in ("ph", "rpm") else f"{name}_{unit}",
        type="float",
        distribution_params={
            "distribution": "normal", "mean": mean, "std": (hi - lo) / 6.0,
            "min": lo, "max": hi, "decimals": 2,
        },
    )


#: Assets that are road vehicles: they carry a make and a model of that make.
VEHICLE_WORDS = frozenset({"car", "vehicle", "truck", "van", "taxi", "suv", "cab", "minivan"})

#: Product-line names a composed asset's models are drawn from.
_MODEL_LINES = ("Atlas", "Vega", "Orion", "Kestrel", "Nova", "Helix", "Summit", "Apex", "Falcon",
                "Pulse", "Vertex", "Aurora", "Titan", "Zephyr", "Nimbus", "Quanta", "Sierra", "Ember")
_MODEL_TIERS = ("100", "200", "300", "S", "X", "Pro", "Lite", "Max")

#: What a reading measures when the sentence names no quantity.
_DEFAULT_READINGS = ("temperature", "humidity", "pressure")


def _model_columns(head: str) -> List[Column]:
    """An asset's make and model: a real make and one of its models for vehicles,
    otherwise models from two product lines of the asset's own."""
    if head in VEHICLE_WORDS:
        return [Column(name="make", type="text", distribution_params={"text_type": "vehicle_make"}),
                Column(name="model", type="text", distribution_params={"text_type": "vehicle_model"})]
    start = zlib.crc32(head.encode("utf-8")) % len(_MODEL_LINES)
    lines = (_MODEL_LINES[start], _MODEL_LINES[(start + 7) % len(_MODEL_LINES)])
    models = [f"{line} {tier}" for line in lines for tier in _MODEL_TIERS[:5]]
    return [Column(name="model", type="categorical", distribution_params={"choices": models})]


def _reading_columns() -> List[Column]:
    """A reading's value and the unit it is in, each value within its unit's range."""
    quantities = [(MEASURABLE_QUANTITIES[q][0], MEASURABLE_QUANTITIES[q][1]) for q in _DEFAULT_READINGS]
    mapping = {unit: {"distribution": "normal", "mean": (lo + hi) / 2.0, "std": (hi - lo) / 6.0,
                      "min": lo, "max": hi, "decimals": 2}
               for unit, (lo, hi) in quantities}
    return [
        Column(name="value", type="float", distribution_params={"depends_on": "unit", "mapping": mapping}),
        Column(name="unit", type="categorical",
               distribution_params={"choices": [unit for unit, _ in quantities]}),
    ]


def _columns_for(
    entity: ComposedEntity,
    rows: int,
    parents: List[ComposedEntity],
    measures: Optional[List["tuple"]] = None,
) -> List[Column]:
    head = entity.singular.rsplit("_", 1)[-1]
    cols: List[Column] = [_pk(entity, rows)]
    cols.extend(
        Column(name=f"{p.singular}_id", type="foreign_key") for p in parents
    )

    if entity.archetype == "person":
        cols += [
            Column(name="first_name", type="text", distribution_params={"text_type": "first_name"}),
            Column(name="last_name", type="text", distribution_params={"text_type": "last_name"}),
            Column(name="email", type="text", distribution_params={"text_type": "email"}),
            Column(name="joined_at", type="datetime", distribution_params=dict(_DATE_RANGE)),
            Column(name="status", type="categorical", distribution_params={
                "choices": ["active", "inactive", "pending"],
            }),
        ]
    elif entity.archetype == "asset":
        cols += _model_columns(head) + [
            Column(name="status", type="categorical", distribution_params={
                "choices": ["available", "in_use", "maintenance", "retired"],
            }),
            Column(name="acquired_date", type="date", distribution_params={"start": "2019-01-01", "end": "2024-06-30"}),
        ]
    elif entity.archetype == "place":
        names = [f"{direction} {head.title()}" for direction in
                 ("North", "South", "East", "West", "Central", "Harbor",
                  "Airport", "Downtown", "Riverside", "Hillside", "Lakeview", "Midtown")]
        cols += [
            Column(name="name", type="categorical", distribution_params={"choices": names}),
            Column(name="city", type="text", distribution_params={"text_type": "city"}),
            Column(name="is_active", type="boolean", distribution_params={"probability": 0.85}),
        ]
    elif entity.archetype == "event":
        cols += [
            Column(name=f"{head}_date", type="date", distribution_params=dict(_DATE_RANGE)),
            Column(name="status", type="categorical", distribution_params={
                "choices": ["completed", "scheduled", "in_progress", "cancelled"],
            }),
        ]
        if entity.monetary:
            cols.append(Column(name="amount", type="float", distribution_params={
                "distribution": "lognormal", "mean": 120.0, "std": 80.0,
                "min": 1.0, "decimals": 2,
            }))
        # Measured events (sensor readings, lab samples) must carry a value.
        # Prefer the quantities the story actually named; otherwise a generic
        # value + unit so the table is never an empty measurement.
        if head in MEASURED_EVENTS:
            cols += [_measure_column(*m) for m in measures] if measures else _reading_columns()
        elif head in SCORED_EVENTS:
            cols.append(Column(name="score", type="float", distribution_params={
                "distribution": "normal", "mean": 72.0, "std": 15.0,
                "min": 0.0, "max": 100.0, "decimals": 1,
            }))
    elif entity.archetype == "document":
        cols += [
            Column(name="content", type="text", distribution_params={"text_type": "sentence"}),
            Column(name="created_at", type="datetime", distribution_params=dict(_DATE_RANGE)),
        ]
    else:  # "record": honest structure, no invented semantics
        prefix = re.sub(r"[^A-Z]", "", head.upper())[:3] or "REC"
        cols += [
            Column(name="reference_code", type="text", distribution_params={
                "pattern": prefix + r"-\d{5}",
            }),
            Column(name="status", type="categorical", distribution_params={
                "choices": ["open", "active", "closed", "archived"],
            }),
            Column(name="created_at", type="datetime", distribution_params=dict(_DATE_RANGE)),
            Column(name="value", type="float", distribution_params={
                "distribution": "lognormal", "mean": 100.0, "std": 60.0,
                "min": 0.0, "decimals": 2,
            }),
        ]
    return cols


# ---------------------------------------------------------------------------
# Links the sentence states between entities
# ---------------------------------------------------------------------------

#: Verbs whose subject holds many of their object: "couriers making deliveries".
RELATING_VERBS: frozenset[str] = frozenset({
    "making", "make", "makes", "placing", "booking", "owning", "own", "owns",
    "writing", "write", "writes", "running", "managing", "manage", "manages",
    "handling", "handle", "handles", "teaching", "teach", "teaches", "treating",
    "treat", "driving", "drive", "submitting", "submit", "submits", "filing",
    "hosting", "completing", "complete", "completes", "taking", "take", "takes",
    "renting", "operating", "operate", "operates",
})

#: Verbs whose subject belongs to one of their object: "students enrolled in courses".
BELONGING_VERBS: frozenset[str] = frozenset({
    "enrolled in", "assigned to", "belonging to", "registered with", "registered at",
    "registered for", "attached to", "linked to", "housed in", "stationed at", "based at",
})

_COUNT = r"(?:\d[\d,.]*[km]?\s+)?"
_NOUN = r"([a-z]+(?:-[a-z]+)?)"
_RELATIONS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("their", re.compile(rf"{_NOUN}\s+and\s+their\s+{_COUNT}{_NOUN}")),
    ("of", re.compile(rf"{_NOUN}\s+of\s+(?:the\s+|their\s+|its\s+)?{_COUNT}{_NOUN}")),
    ("matching", re.compile(rf"matching\s+{_COUNT}{_NOUN}\s+(?:to|with)\s+{_COUNT}{_NOUN}")),
    ("belongs", re.compile(rf"{_NOUN}\s+(?:{'|'.join(sorted(BELONGING_VERBS))})\s+"
                           rf"(?:the\s+|a\s+)?{_COUNT}{_NOUN}")),
    ("holds", re.compile(rf"{_NOUN}\s+(?:{'|'.join(sorted(RELATING_VERBS))})\s+"
                         rf"(?:the\s+|their\s+)?{_COUNT}{_NOUN}")),
)
_HOLDERS = ("person", "place")


def _entity_for(word: str, entities: Sequence[ComposedEntity]) -> Optional[ComposedEntity]:
    """The entity a plural noun of the sentence names, by its head word."""
    if not _is_plural_noun(word):
        return None
    head = singularize(word)
    return next((e for e in entities if e.singular.rsplit("_", 1)[-1] == head), None)


def _parent_first(kind: str, first: ComposedEntity, second: ComposedEntity) -> Tuple[ComposedEntity, ComposedEntity]:
    """The (parent, child) a pattern of kind ``kind`` states between the entities it names, in order.

    A verb fixes the direction. Otherwise the person or place holds the
    other entity; between two of them, or two of neither, the grammar
    decides: the first named for "and their", the possessor for "of".
    """
    if kind in ("holds", "matching"):
        return first, second
    if kind == "belongs":
        return second, first
    first_holds, second_holds = first.archetype in _HOLDERS, second.archetype in _HOLDERS
    if first_holds != second_holds:
        return (first, second) if first_holds else (second, first)
    return (first, second) if kind == "their" else (second, first)


def relate_entities(story: str, entities: Sequence[ComposedEntity]) -> List[Tuple[str, str]]:
    """Every (parent singular, child singular) link the sentence states between its entities.

    Reads "<A> and their <B>", "<B> of <A>", "<A> <relating verb> <B>" and
    "matching <A> to <B>". A pair is reported once, and never in both directions.
    """
    text = re.sub(r"[^a-z0-9\s,.-]", " ", story.lower())
    links: List[Tuple[str, str]] = []
    for kind, pattern in _RELATIONS:
        for match in pattern.finditer(text):
            first, second = (_entity_for(w, entities) for w in match.groups())
            if first is None or second is None or first is second:
                continue
            parent, child = _parent_first(kind, first, second)
            pair = (parent.singular, child.singular)
            if pair not in links and pair[::-1] not in links:
                links.append(pair)
    return links


def compose_schema(story: str, default_rows: int = 1000) -> Optional[SchemaConfig]:
    """Compose a structural multi-table schema from story entities.

    Returns None when the story yields no usable entities — the caller
    should fall back to its generic single-table schema (curve extraction
    still works there).
    """
    entities = extract_entities(story)
    if not entities:
        return None

    measures = extract_measures(story)

    # Events reference the domain's nouns whatever their archetype: an
    # unknown noun ("hives") still anchors FK structure — that's structure,
    # not semantics. Known archetypes are preferred parents.
    archetype_rank = {"person": 0, "asset": 1, "place": 2, "record": 3}
    parents_pool = sorted(
        (e for e in entities if e.archetype in archetype_rank),
        key=lambda e: archetype_rank[e.archetype],
    )
    events = [e for e in entities if e.archetype == "event"]

    # ── Cardinality realism (M3) ─────────────────────────────────────────────
    # The base for *unstated* entities tracks the largest stated count, so a
    # "200 legal cases" story can't spawn 10,000 attorneys. Events scale off
    # their parents' counts, not a flat global default, so child volume stays
    # proportional (a 50-machine fleet yields readings ∝ machines, not 30,000).
    stated = [e.row_count for e in entities if e.row_count]
    eff_base = max(stated) if stated else default_rows
    EVENTS_PER_PARENT = 5
    EVENT_HARD_CAP = max(eff_base * 20, 50_000)

    def _parent_count(e: ComposedEntity) -> int:
        if e.row_count:
            return e.row_count
        if e.archetype == "place":
            return max(min(eff_base // 50, 20), 4)
        if e.archetype == "asset":
            return max(int(eff_base * 0.5), 5)
        return max(int(eff_base), 5)  # person, record

    counts: Dict[str, int] = {
        e.singular: _parent_count(e)
        for e in entities
        if e.archetype in ("person", "asset", "place", "record")
    }

    by_singular = {e.singular: e for e in entities}
    related: Dict[str, List[ComposedEntity]] = {}
    for parent, child in relate_entities(story, entities):
        # Events and documents hang off the entities they involve; they hold nothing.
        if by_singular[parent].archetype not in ("event", "document"):
            related.setdefault(child, []).append(by_singular[parent])

    tables: List[Table] = []
    columns: Dict[str, List[Column]] = {}
    relationships: List[Relationship] = []

    for entity in entities:
        if entity.archetype in ("person", "asset", "place", "record"):
            parents: List[ComposedEntity] = []
            rows = counts[entity.singular]
        elif entity.archetype == "event":
            # events reference the actors/assets/places involved (max 3)
            parents = parents_pool[:3]
            if entity.row_count:
                rows = entity.row_count
            else:
                parent_rows = max((counts.get(p.singular, eff_base) for p in parents), default=eff_base)
                rows = min(int(parent_rows * EVENTS_PER_PARENT), EVENT_HARD_CAP)
        else:  # document: authored by a person, attached to an event
            parents = [e for e in entities if e.archetype == "person"][:1]
            parents += events[:1]
            parent_rows = max((counts.get(p.singular, eff_base) for p in parents), default=eff_base)
            rows = entity.row_count or min(int(parent_rows * 2), EVENT_HARD_CAP)
        counts[entity.singular] = rows
        parents = parents + [p for p in related.get(entity.singular, []) if p not in parents]

        tables.append(Table(name=entity.table_name, row_count=rows))
        columns[entity.table_name] = _columns_for(entity, rows, parents, measures)
        relationships.extend(
            Relationship(
                parent_table=p.table_name,
                child_table=entity.table_name,
                parent_key=f"{p.singular}_id",
                child_key=f"{p.singular}_id",
            )
            for p in parents
        )

    entity_summary = ", ".join(
        f"{e.table_name} ({e.archetype})" for e in entities
    )
    measure_note = (
        f" Detected measured quantities: {', '.join(m[0] for m in measures)}."
        if measures else ""
    )
    return SchemaConfig(
        name="Composed Dataset",
        description=(
            f"Structurally composed from story entities: {entity_summary}.{measure_note} "
            "Columns are archetype-inferred (ids, names, dates, statuses, FKs, "
            "measured values) with realistic cardinality, but are not "
            "domain-specific. For domain-recognisable values (species, drug "
            "names, case types) attach a capsule or a sample CSV."
        ),
        tables=tables,
        columns=columns,
        relationships=relationships,
        events=[],
        outcome_curves=[],
    )
