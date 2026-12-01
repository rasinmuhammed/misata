"""
Story parser for converting natural language descriptions to SchemaConfig.

This module provides rule-based pattern matching to extract:
- Business domain (SaaS, E-commerce, Pharma, etc.)
- Scale parameters (number of users, transactions, etc.)
- Temporal patterns (growth, churn, seasonality, crashes)
- Data relationships
"""

import re
import warnings
from dataclasses import dataclass, field, replace
from functools import lru_cache
from datetime import date
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import numpy as np

from misata.schema import Column, Constraint, OutcomeCurve, RateCurve, Relationship, RuleBinding, ScenarioEvent, SchemaConfig, Table
from misata.exceptions import MisataInterpretationWarning, warn
from misata.interpretation import Claim, ClaimKind, ClaimStatus, Default, Interpretation
from misata.story_attributes import (
    SHARE_REASON, apply_bindings, bind_attributes, choice_labels, exclude_label, label_shares, normalise,
    posted_values, split_columns, starved_reason,
)
from misata.story_trends import (
    MULTIPLIER_RE, comparison, frequency, level_with_subject, multiplier_factor, subject_of,
    through_measures_before, through_trend_word, trend_spans,
)
from misata.story_curve_claims import (
    CurveAnchor, CurveMultiplier, CurveReading, CurveShape, aligned, curve_claims, month_name, months_period,
)
from misata.story_defaults import cascade_clause, collect_defaults
from misata.story_lexicon import WEAK_KEYWORDS, record_unread_words, schema_vocabulary
from misata.story_numbers import PARTIAL_REASON, Canonical, canonical_sentence
from misata.story_negation import (
    CONFLICT_REASON, NEGATED_TABLE_REASON, NegatedFact, NegationContext, find_negations, read_negation, word_forms,
)
from misata.story_relationships import (
    EACH_FIGURE_REASON, PerParent, declare_per_parent, find_per_parent, is_growth_note, resize_table,
    unread_each_figures, within,
)
from misata.story_windows import (
    CURVE_OUTSIDE_WINDOW_REASON,
    MANY_WINDOWS_REASON,
    REFERENCE_DATE,
    bound_dates,
    curve_outside,
    find_windows,
    parse_today,
    refused_window,
    window_claim,
)
from misata.story_claims import (
    NUMBER_TOKEN,
    UNRECOGNISED_REASON,
    ClaimLedger,
    clause_bounds,
    locate,
    lowered,
    record_unrecognised_numbers,
    spec_claims,
)

Span = Tuple[int, int]
# A rate pattern's reading: whether to interpolate, a description, the rate
# points and the span of the words it read.
_RatePoints = Optional[Tuple[bool, str, List[Dict[str, Any]], Span]]

# A period unit next to a rate makes it a per-period hazard ("20% monthly
# churn", "churn of 5% a week"), not a share of the table's rows.
# A period qualifier binds to a rate only when it touches the rate's words:
# an adjective just before or among them ("monthly churn of 3%", "20% monthly
# churn"), or a unit phrase right after them ("20% churn per month", "churn of
# 5% a week", "2% fraud rate per day"). "12% churn on annual plans", "a 2%
# fraud rate on 100K payments per month" and "12% churn in a year" stay
# overall rates.
_PERIOD_UNIT = r"(?:day|week|month|quarter|year)"
_PER_PERIOD_ADJECTIVE = r"\b(?:monthly|weekly|daily|quarterly|annual(?:ly)?|yearly)\b"
_PER_PERIOD_AFTER_RE = re.compile(
    rf"\s*(?:rate\b\s*)?(?:(?:per|a|an|each|every)\s+{_PERIOD_UNIT}\b|/\s*{_PERIOD_UNIT}\b"
    rf"|{_PER_PERIOD_ADJECTIVE})",
    re.IGNORECASE,
)
#: A growth verb and its percentage: "grew 300%", "MRR grows by 50%". Above 100% it is an
#: overall multiplier ("grew 300%" ends at four times the start).
_GROWTH_PERCENT_RE = re.compile(
    r"\b(?:grows?|grew|grown|growing|increases?|increased|rises?|rose|climbs?|climbed|jumps?|jumped"
    r"|surges?|surged)\s+(?:by\s+)?(\d+(?:\.\d+)?)\s?%", re.IGNORECASE)
#: The most rows a count stated in a sentence may give one table, a size only
#: ``generate_stream`` holds; a larger table is declared in a schema.
MAX_SENTENCE_ROWS = 1_000_000_000
COUNT_ABOVE_CAP_REASON = (f"a sentence sizes a table at no more than {MAX_SENTENCE_ROWS:,} rows; declare a "
                          "larger table in a schema and stream it with generate_stream")
ZERO_COUNT_REASON = ("a count of 0 would leave the table empty, and a table cannot be declared empty "
                     "from a sentence")
DECIMAL_COUNT_REASON = ("a count written with a decimal point is not a whole number of rows; write "
                        "thousands as 1000 or 1,000")
_COUNT_FIGURE_RE = re.compile(r"(?<![\w.$,])(\d[\d,]*(?:\.\d+)?)\s+([a-z][a-z_]+)")
#: Why a multiplier relating two things ("Q4 revenue is double Q3") is not applied.
_COMPARISON_REASON = ("a multiplier between two periods or measures is not something the sentence "
                      "path declares; state each period's value (\"$100k in Q3, $200k in Q4\") or "
                      "declare outcome_curves in a schema")
_PER_PERIOD_BEFORE_RE = re.compile(rf"{_PER_PERIOD_ADJECTIVE}\s*$", re.IGNORECASE)
_PER_PERIOD_WITHIN_RE = re.compile(_PER_PERIOD_ADJECTIVE, re.IGNORECASE)
_PER_PERIOD_REASON = ("a per-period rate needs a hazard declaration, which the sentence path "
                      "cannot express; state an overall rate or declare rate_curves")


@dataclass
class _RateResolution:
    """The declarations the stated rates produce and a claim for each statement."""

    curves: list[RateCurve] = field(default_factory=list)
    exact: dict[tuple[str, str], float] = field(default_factory=dict)
    claims: list[Claim] = field(default_factory=list)
    # The words that declared each column, for statements refused in its favour.
    declared: dict[tuple[str, str], str] = field(default_factory=dict)
    # Labels the sentence states never occur, each to be removed from its column.
    exclusions: list[NegatedFact] = field(default_factory=list)


@dataclass
class DetectionReport:
    """Structured account of what the StoryParser understood from a story.

    Returned by :meth:`StoryParser.detection_report` after :meth:`StoryParser.parse`.
    Use this to show a confirmation/preview step before generating data — the
    no-code studio surfaces it as a "did we understand you correctly?" panel,
    and the CLI prints it before any rows are written.

    Attributes:
        domain: Detected domain code (e.g. "saas") or None if no domain matched.
        domain_confidence: ``"high"`` (multiple keywords matched in the same domain),
            ``"low"`` (single keyword), or ``"none"`` (no domain detected).
        matched_keywords: Keywords from the detected domain that appeared in the story.
        near_misses: ``{domain: [keywords]}`` for *other* domains whose keywords also
            appeared. Useful for ambiguous stories ("a fintech with crypto wallets"
            could match both fintech and crypto).
        scale_params: Parsed scale signals (``{"users": 5000, "orders": 10000, ...}``).
        temporal_events: Detected events (``[{type, value}, ...]``).
        locale: Auto-detected locale code (e.g. "de_DE") or None.
        table_preview: ``[{name, rows, columns}]`` for every table that will be generated.
        total_rows: Sum of all ``table_preview`` row counts.
        warnings: Human-readable warnings (fallback to generic, ambiguous domain, etc.).
    """

    domain: Optional[str] = None
    domain_confidence: str = "none"
    matched_keywords: List[str] = field(default_factory=list)
    near_misses: Dict[str, List[str]] = field(default_factory=dict)
    scale_params: Dict[str, int] = field(default_factory=dict)
    temporal_events: List[Dict[str, Any]] = field(default_factory=list)
    locale: Optional[str] = None
    table_preview: List[Dict[str, Any]] = field(default_factory=list)
    total_rows: int = 0
    warnings: List[str] = field(default_factory=list)

    def summary(self) -> str:
        """Render a concise multi-line summary suitable for CLI / notebook output."""
        lines: List[str] = []
        if self.domain:
            confidence_marker = {"high": "✓", "low": "?", "none": "✗"}.get(
                self.domain_confidence, "?"
            )
            kw_str = ", ".join(self.matched_keywords[:3])
            if len(self.matched_keywords) > 3:
                kw_str += f" (+{len(self.matched_keywords) - 3})"
            lines.append(
                f"{confidence_marker} Domain: {self.domain}  [{self.domain_confidence}]"
                + (f"  matched: {kw_str}" if kw_str else "")
            )
        else:
            lines.append("✗ Domain: not detected (using generic single-table fallback)")

        if self.near_misses:
            other = ", ".join(
                f"{d}({', '.join(kws[:2])})" for d, kws in self.near_misses.items()
            )
            lines.append(f"  Other matches considered: {other}")

        if self.locale:
            lines.append(f"✓ Locale: {self.locale}")

        if self.scale_params:
            scale_str = ", ".join(f"{k}={v:,}" for k, v in self.scale_params.items())
            lines.append(f"✓ Scale: {scale_str}")

        if self.temporal_events:
            lines.append(f"✓ Events: {len(self.temporal_events)} detected")

        if self.table_preview:
            lines.append("")
            lines.append(f"  Will generate {len(self.table_preview)} table(s), "
                         f"{self.total_rows:,} total rows:")
            col_w = max(len(t["name"]) for t in self.table_preview) + 2
            for t in self.table_preview:
                lines.append(
                    f"    {t['name']:<{col_w}} {t['rows']:>10,} rows  "
                    f"({t['columns']} columns)"
                )

        for w in self.warnings:
            lines.append(f"⚠ {w}")

        return "\n".join(lines)


def _mentions(text: str, phrase: str) -> bool:
    """Whether `text` names `phrase`, anchored to a word start.

    This was `phrase in text`, and the HR domain has the keyword "hr". The word
    **through** contains "hr", so "an e-commerce store, revenue rising through
    2025" was detected as HR and generated departments, employees and payroll.
    So did "three", "throughout", "shrinking" and "chrome".

    Column-name inference was made token-aware for exactly this reason. Domain
    detection was still doing a raw substring scan, and a two-letter keyword
    makes that catastrophic rather than merely sloppy.

    The left edge is always a word boundary, which is what kills those matches:
    the "hr" inside "through" is preceded by a letter. The right edge is looser
    for keywords of more than three characters, so "pharma" still finds
    "pharmaceutical" and "employee" still finds "employees". Short keywords get
    both edges anchored, because a three-letter prefix match is how "cro" would
    start claiming "crowdfunding".
    """
    left = r"(?<![a-z0-9])"
    right = r"(?![a-z0-9])" if len(phrase) <= 3 else ""
    return re.search(rf"{left}{re.escape(phrase)}{right}", text) is not None


# A money-ish value in a story. Written once because it appeared in three
# regexes and the loose version (`\d[\d,]*(?:\.\d+)?\s*[kmb]?`) swallowed the
# comma that ended the number and then read the next month's initial as a
# magnitude suffix: "Feb 140000, Mar 160000" made February 140,000,000,000.
# The thousands groups must be well formed, and a k/m/b has to be attached to
# the digits and not be the first letter of a longer word.
#: A calendar month as a sentence writes it, as a whole word.
_MONTH_NAMES = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
                r"|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b")
_STORY_VALUE = r"\$?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s?[kmb](?![a-z]))?"


def _is_bare_year(raw_value: str) -> bool:
    """True when a captured ``{_STORY_VALUE}`` match is actually a calendar
    year sitting next to a period token, not a target value.

    "$50,000 in January 2026" must not read the "2026" as a second target
    for a different anchor; the number is a bare 4-digit token in a
    plausible calendar-year range with no currency sign, comma, or k/m/b
    suffix attached, which real dollar/count figures almost always carry.
    Every extractor that captures ``{_STORY_VALUE}`` immediately next to a
    period token (a month name, "Q1", etc.) needs this guard, or a
    year mention corrupts that anchor's value.
    """
    cleaned = raw_value.strip().lower().replace("$", "").replace(",", "")
    return cleaned.isdigit() and len(cleaned) == 4 and 1900 <= int(cleaned) <= 2100


#: Food orders that have not reached the customer, or never will.
_UNDELIVERED = ["in_transit", "preparing", "cancelled", "refunded"]

#: The tokens the crypto template lists: symbol, then name and category.
_TOKENS = {
    "ETH": ("Ethereum", "layer1"), "BTC": ("Bitcoin", "layer1"), "SOL": ("Solana", "layer1"),
    "USDC": ("USD Coin", "stablecoin"), "USDT": ("Tether", "stablecoin"), "BNB": ("BNB", "layer1"),
    "MATIC": ("Polygon", "layer2"), "AVAX": ("Avalanche", "layer1"), "ARB": ("Arbitrum", "layer2"),
    "OP": ("Optimism", "layer2"), "LINK": ("Chainlink", "defi"), "UNI": ("Uniswap", "governance"),
    "AAVE": ("Aave", "defi"), "CRV": ("Curve", "defi"), "SNX": ("Synthetix", "defi"),
    "MKR": ("Maker", "governance"), "COMP": ("Compound", "governance"), "YFI": ("yearn.finance", "governance"),
    "SUSHI": ("SushiSwap", "defi"), "BAL": ("Balancer", "defi"),
}

#: The airports the travel template flies between.
_AIRPORTS = ("JFK", "LAX", "LHR", "CDG", "DXB", "SIN", "HND", "SYD", "ORD", "FRA", "AMS", "BOM")


@lru_cache(maxsize=None)
def _template_tables(domain: str) -> frozenset[str]:
    """The table names the domain's template builds."""
    parser = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        schema: SchemaConfig = getattr(parser, parser._DOMAIN_BUILDERS[domain])(domain, 100)
    return frozenset(t.name.lower() for t in schema.tables)


def _described_growth(defaults: tuple[Default, ...]) -> tuple[Default, ...]:
    """``defaults`` with a grown child's row count given once, by why it grew, at its last size."""
    grown = {d.table: d for d in defaults if d.column is None and is_growth_note(d)}
    kept = [d for d in defaults if d.column is not None or d.table not in grown
            or not (d.value.startswith("rows = ") or is_growth_note(d))]
    return tuple(kept) + tuple(grown.values())


class StoryParser:
    """
    Parses natural language stories into SchemaConfig objects.

    Uses regex patterns and template matching for MVP version.
    Future: Can be enhanced with LLM integration.
    """

    # Pattern definitions
    # Figures arrive in canonical digits; \d[\d,]* still accepts a thousands
    # separator, which _parse_number strips.
    _NUM = r"(?<![\d.])(\d[\d,]*)"
    SCALE_PATTERNS = {
        _NUM + r"\s*users": "users",
        _NUM + r"\s*customers": "users",
        _NUM + r"\s*employees": "users",
        _NUM + r"\s*patients": "users",
        _NUM + r"\s*members": "users",
        _NUM + r"\s*transactions": "transactions",
        _NUM + r"\s*orders": "orders",
        _NUM + r"\s*projects": "projects",
        _NUM + r"\s*properties": "properties",
        _NUM + r"\s*listings": "properties",
        _NUM + r"\s*agents": "agents",
        _NUM + r"\s*drivers": "drivers",
        _NUM + r"\s*sellers": "sellers",
        _NUM + r"\s*doctors": "doctors",
        _NUM + r"\s*subscriptions": "subscriptions",
    }

    TEMPORAL_PATTERNS = {
        r"(\d+(?:\.\d+)?)%\s*growth": ("growth", "rate"),
        r"(\d+(?:\.\d+)?)%\s*churn": ("churn", "rate"),
        r"crash\s*in\s*([QqJjFfMmAaSsOoNnDd]+\s*\d{4})": ("crash", "date"),
        r"seasonality": ("seasonality", None),
        r"seasonal": ("seasonality", None),
    }

    DOMAIN_KEYWORDS = {
        "saas": ["saas", "subscription", "mrr", "arr", "churn"],
        # fooddelivery before ecommerce — "orders" and "courier" appear in both; food signals win
        "fooddelivery": ["food delivery", "ubereats", "doordash", "grubhub", "restaurant delivery", "meal delivery", "takeout", "takeaway", "food app", "restaurants", "menu items"],
        "ecommerce": ["ecommerce", "e-commerce", "online shop", "online store", "webshop", "web shop",
                      "retail store", "orders", "cart", "products", "shop", "store", "retail"],
        "pharma": ["pharma", "research", "timesheet", "clinical", "trials"],
        # crypto before fintech — both have "wallet"; crypto signals are more specific
        "crypto": ["crypto", "blockchain", "web3", "defi", "nft", "ethereum", "bitcoin", "solana", "smart contract", "dex", "dao", "crypto exchange", "token sale", "on-chain"],
        "fintech": ["fintech", "transactions", "payments", "wallet", "banking", "loans", "credit", "fraud"],
        "healthcare": ["healthcare", "health", "patients", "doctors", "hospital", "clinic", "appointments", "medical"],
        # social before marketplace — "platform" alone is too generic; social signals are distinct
        "social": ["social media", "instagram", "tiktok", "twitter", "feed", "followers", "likes", "influencer", "content creator", "creator economy", "reels", "social network"],
        # realestate before marketplace — both have "listings" and "agents" as keywords
        "realestate": ["real estate", "realty", "housing", "mortgage", "homes for sale", "property listing"],
        "marketplace": ["marketplace", "gig", "freelance", "sellers", "buyers", "listings"],
        "logistics": ["logistics", "shipping", "parcel", "last-mile", "freight", "delivery", "fleet", "warehouse",
                      "supply chain", "routes", "drivers"],
        "hr": ["hr", "human resources", "employees", "payroll", "workforce", "hiring", "headcount", "salaries", "onboarding"],
        "edtech": ["edtech", "e-learning", "lms", "courses", "students", "instructors", "lessons", "enrollments", "quizzes", "learning platform", "online learning"],
        "gaming": ["gaming", "game", "players", "leaderboard", "achievements", "quests", "guilds", "matches", "sessions", "levels", "esports", "rpg"],
        # crm before marketplace — "deals" and "contacts" are CRM-specific
        "crm": ["crm", "salesforce", "hubspot", "contacts", "deals", "pipeline", "leads", "opportunities", "sales pipeline", "account management"],
        "insurance": ["insurance", "policy", "claim", "premium", "coverage", "underwriting", "actuary", "insurer", "policyholder", "risk assessment"],
        "travel": ["travel", "hotel", "flights", "bookings", "airline", "airbnb", "booking.com", "expedia", "hospitality", "reservations", "trips", "itinerary", "tourism"],
        "streaming": ["streaming", "netflix", "spotify", "watch history", "content library", "subscribers", "watchlist", "episodes", "series", "vod", "ott", "media platform"],
    }

    MONTHS = {
        "jan": 1, "january": 1,
        "feb": 2, "february": 2,
        "mar": 3, "march": 3,
        "apr": 4, "april": 4,
        "may": 5,
        "jun": 6, "june": 6,
        "jul": 7, "july": 7,
        "aug": 8, "august": 8,
        "sep": 9, "sept": 9, "september": 9,
        "oct": 10, "october": 10,
        "nov": 11, "november": 11,
        "dec": 12, "december": 12,
    }

    QUALITATIVE_MONTH_FACTORS = {
        "dip": 0.7,
        "drop": 0.7,
        "slump": 0.72,
        "crash": 0.5,
        "decline": 0.75,
        "slow": 0.8,
        "low": 0.8,
        "flat": 1.0,
        "strong": 1.15,
        "push": 1.2,
        "high": 1.2,
        "peak": 1.25,
        "boom": 1.3,
        "spike": 1.3,
        "surge": 1.3,
    }

    # Maps quarter labels to their constituent calendar months.
    QUARTER_MONTHS: Dict[str, List[int]] = {
        "q1": [1, 2, 3],
        "q2": [4, 5, 6],
        "q3": [7, 8, 9],
        "q4": [10, 11, 12],
    }

    # Named seasonal/commercial events → (month, relative factor).
    # Multi-month events use None and are handled explicitly.
    NAMED_EVENT_MODIFIERS: Dict[str, Any] = {
        "new year": (1, 1.25),
        "valentine": (2, 1.2),
        "tax season": (4, 1.2),
        "back to school": (8, 1.2),
        "back-to-school": (8, 1.2),
        "black friday": (11, 1.55),
        "cyber monday": (11, 1.45),
        "cyber week": (11, 1.4),
        "christmas": (12, 1.4),
        "xmas": (12, 1.4),
        "holiday season": (12, 1.35),
        "festive season": (12, 1.3),
        "summer slump": None,   # handled below: months 7+8 → 0.75
        "summer lull": None,
        "slow summer": None,
    }

    # Word-form and Nx multipliers that indicate overall growth factor.
    WORD_MULTIPLIERS: Dict[str, float] = {
        "halved": 0.5,
        "doubled": 2.0,
        "tripled": 3.0,
        "quadrupled": 4.0,
        "10x": 10.0,
        "5x": 5.0,
        "3x": 3.0,
        "2x": 2.0,
    }

    def __init__(self):
        """Initialize the story parser."""
        self.detected_domain: Optional[str] = None
        self.scale_params: Dict[str, int] = {}
        self.temporal_events: List[Tuple[str, Any]] = []
        # Populated by parse() — exposed via detection_report()
        self._matched_keywords: List[str] = []
        self._near_misses: Dict[str, List[str]] = {}
        self._detection_warnings: List[str] = []
        # Every claim the most recent parse() read, with what became of it.
        self._story = ""
        self._canonical: Canonical = canonical_sentence("")
        self._ledger = ClaimLedger()
        # Spans of rates stated for a value the schema derives from a parent's
        # flag, with the derivation that carries them.
        self._cascaded_rates: dict[Span, str] = {}
        # Spans of labels stated as a share of their table's rows.
        self._share_spans: set[Span] = set()
        # Claims behind the outcome curve the domain builder asked for; they
        # enter the ledger once the curve is known to be on the schema.
        self._curve_claims: List[Claim] = []
        # Spans of curve claims that name a calendar month or quarter.
        self._calendar_spans: set[Span] = set()
        self._last_schema: Optional[SchemaConfig] = None
        self.detected_locale: Optional[str] = None
        # The reference date relative windows end on, and whether the caller named it.
        self._today: date = REFERENCE_DATE
        self._today_given = False

    def _parse_number(self, num_str: str) -> int:
        """A canonical count such as '2000' or '2,000' as an integer."""
        return int(num_str.strip().replace(",", ""))

    def _parse_numeric_value(self, raw_value: str) -> float:
        """Parse currency-like values such as $50k, 150,000, or 1.5M.

        The magnitude suffix must be attached to the digits. Only thousands
        separators are removed, so a capture that runs into the next value
        ("Feb 140000, Mar 160000") cannot carry a suffix across the gap. A
        value this parser cannot read confidently raises and the caller skips
        the point: a dropped declaration is recoverable, a silent factor of a
        million is not.
        """
        cleaned = raw_value.strip().lower()
        cleaned = cleaned.replace("$", "").replace("usd", "").strip()
        # A capture may include the separator that ended it. Trailing commas and
        # spaces are safe to drop; one sitting *between* the digits and a
        # letter is not, and that case still refuses below.
        cleaned = re.sub(r"[,\s]+$", "", cleaned)
        # Thousands separators only, never a comma that separates two values.
        cleaned = re.sub(r"(?<=\d),(?=\d\d\d(?!\d))", "", cleaned)

        match = re.fullmatch(r"(\d+(?:\.\d+)?)\s?([kmb])?", cleaned)
        if match is None:
            raise ValueError(f"could not read a number from {raw_value!r}")

        multiplier = {"k": 1_000.0, "m": 1_000_000.0,
                      "b": 1_000_000_000.0}.get(match.group(2), 1.0)
        return float(match.group(1)) * multiplier

    def _detect_domain(self, story: str) -> Optional[str]:
        """Detect business domain from story text.

        Scoring (highest score wins; dict order is the tiebreaker):
          • +5  if the literal domain name appears in the story
                ("fintech" → fintech, "crypto" → crypto). This is the
                user's strongest explicit signal and beats any generic
                keyword hit.
          • +1  per matched keyword.

        A domain is a candidate only when its name appears or at least one
        of its hits is outside ``WEAK_KEYWORDS``: a generic noun alone
        ("sessions", "stores", "fleet") does not choose a template.

        Records every domain that matched into ``self._matched_keywords``
        (winning domain) and ``self._near_misses`` (every other domain
        with at least one keyword hit) for the DetectionReport.
        """
        story_lower = story.lower()
        all_matches: Dict[str, List[str]] = {}
        scores: Dict[str, int] = {}

        for domain, keywords in self.DOMAIN_KEYWORDS.items():
            hits = [kw for kw in keywords if _mentions(story_lower, kw)]
            if not hits:
                continue
            all_matches[domain] = hits
            literal = _mentions(story_lower, domain)
            if literal or not WEAK_KEYWORDS.issuperset(hits):
                scores[domain] = len(hits) + (5 if literal else 0)

        if not scores:
            self._matched_keywords = []
            self._near_misses = all_matches
            return None

        # Highest score wins; ties broken by DOMAIN_KEYWORDS order (precedence).
        domain_order = list(self.DOMAIN_KEYWORDS.keys())
        winner = max(scores, key=lambda d: (scores[d], -domain_order.index(d)))
        self._matched_keywords = all_matches[winner]
        self._near_misses = {d: kws for d, kws in all_matches.items() if d != winner}
        return winner

    def _compose_when_template_misses(self, story: str) -> None:
        """Set the detected domain aside when its template misses what the story names.

        A non-literal match of one or two keywords ("flights" in a drone
        startup's story) loses to composition when three or more of the
        story's entities are tables the template does not build, by name, head
        noun or synonym. A template that builds what the story names keeps
        it, however few its hits.
        """
        domain = self.detected_domain
        if domain is None or len(self._matched_keywords) > 2 or _mentions(story.lower(), domain):
            return
        from misata.composer import extract_entities

        built = {name: Table(name=name, row_count=1) for name in _template_tables(domain)}
        missed = [e for e in extract_entities(story)
                  if not any(self._noun_table(noun, built) for noun in (e.table_name, e.table_name.rsplit("_", 1)[-1]))]
        if len(missed) >= 3:
            self._near_misses = {domain: self._matched_keywords, **self._near_misses}
            self.detected_domain = None
            self._matched_keywords = []

    def _scale_matches(self, story: str) -> List[Tuple[str, int, "re.Match[str]"]]:
        """The first match of each scale pattern outside a per-parent figure: entity, count and the match."""
        found = []
        per_parent = getattr(self, "_per_parent_spans", ())
        for pattern, entity_type in self.SCALE_PATTERNS.items():
            match = next((m for m in re.finditer(pattern, story, re.IGNORECASE)
                          if not within(m.start(), per_parent)
                          and 0 < self._parse_number(m.group(1)) <= MAX_SENTENCE_ROWS), None)
            if match:
                found.append((entity_type, self._parse_number(match.group(1)), match))
        return found

    def _extract_scale(self, story: str) -> Dict[str, int]:
        """Extract scale parameters (number of records) from story."""
        return {entity: count for entity, count, _ in self._scale_matches(story)}

    def _temporal_matches(self, story: str) -> List[Tuple[str, Any, "re.Match[str]"]]:
        """Every temporal pattern match: event type, its value and the match."""
        found: List[Tuple[str, Any, "re.Match[str]"]] = []
        for pattern, (event_type, param_type) in self.TEMPORAL_PATTERNS.items():
            for match in re.finditer(pattern, story, re.IGNORECASE):
                if param_type == "rate":
                    value: Any = float(match.group(1)) / 100  # a percentage
                elif param_type == "date":
                    value = match.group(1)
                else:
                    value = None
                found.append((event_type, value, match))
        return found

    def _extract_temporal_events(self, story: str) -> List[Tuple[str, Any]]:
        """Extract temporal patterns (growth, churn, crashes, etc.)."""
        return [(event_type, value) for event_type, value, _ in self._temporal_matches(story)]

    _PERIOD_COUNT_RE = re.compile(r"over\s+(\d+)\s+months?", re.IGNORECASE)

    def _extract_period_count(self, story: str) -> int:
        """Infer how many monthly buckets the user is asking for."""
        match = self._PERIOD_COUNT_RE.search(story)
        if match:
            return max(2, int(match.group(1)))

        if re.search(r"\b(jan|january)\b", story, re.IGNORECASE) and re.search(r"\b(dec|december)\b", story, re.IGNORECASE):
            return 12

        return 12

    def _extract_target_month_points(self, story: str, period_count: int) -> Dict[int, float]:
        """Extract explicit numeric control points such as 50k in Jan."""
        return {m: a.value for m, a in self._month_point_sources(story, period_count).items()}

    def _month_point_sources(self, story: str, period_count: int) -> Dict[int, CurveAnchor]:
        """Each month's explicit target value and the span of the words stating it.

        ``from $50k to $200k`` states two values with no month named, so each
        is its own anchor on the curve's first and last month.
        """
        anchors: Dict[int, CurveAnchor] = {}

        value_then_month = re.finditer(
            rf"(?P<value>{_STORY_VALUE})\s+(?:in|for|by|at)\s+\b(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b",
            story,
            re.IGNORECASE,
        )
        month_then_value = re.finditer(
            rf"\b(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\s*(?:at|=|:)?\s*(?P<value>{_STORY_VALUE})",
            story,
            re.IGNORECASE,
        )

        # Process month-then-value first, then value-then-month — so the more
        # explicit "$50k in Jan" form overwrites the looser "Jan 50k" form when
        # both match the same month.
        for match in list(month_then_value) + list(value_then_month):
            month_token = match.group("month").lower()
            month_number = self.MONTHS.get(month_token[:3], self.MONTHS.get(month_token))
            if month_number is None:
                continue
            # Skip "January 2023" — when the value is a bare 4-digit number in
            # the year range, it's a calendar year, not a target value.
            if _is_bare_year(match.group("value")):
                continue
            anchors[month_number] = CurveAnchor(self._parse_numeric_value(match.group("value")),
                                                match.span(), calendar=True)

        range_match = re.search(
            rf"from\s+(?P<start>{_STORY_VALUE})\s+(?P<to>to)\s+(?P<end>{_STORY_VALUE})(?:\s+over\s+(?P<months>\d+)\s+months?)?",
            story,
            re.IGNORECASE,
        )
        # "from 2021 to 2023" names a span of years, not two target values.
        if range_match and _is_bare_year(range_match.group("start")) and _is_bare_year(range_match.group("end")):
            range_match = None
        if range_match and len(anchors) < 2:
            start = CurveAnchor(self._parse_numeric_value(range_match.group("start")),
                                (range_match.start(), range_match.end("start")), calendar=False)
            end = CurveAnchor(self._parse_numeric_value(range_match.group("end")),
                              (range_match.start("to"), range_match.end("end")), calendar=False)
            anchors.setdefault(1, start)
            anchors.setdefault(int(range_match.group("months") or period_count), end)

        return anchors

    _MONTH_RE = (
        r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?"
        r"|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
    )

    def _extract_qualitative_month_modifiers(self, story: str) -> Dict[int, float]:
        """Extract qualitative modifiers — months, quarters, and named events.

        Handles three pattern families:
        * ``"dip in September"`` / ``"peak in Q4"`` — explicit keyword + period
        * ``"Q3 slump"`` / ``"strong Q4"`` — qualifier before or after a quarter
        * Named events: ``"Black Friday"`` → Nov ×1.55, ``"summer slump"`` → Jul+Aug ×0.75
        """
        return self._qualitative_month_sources(story)[0]

    def _qualitative_month_sources(self, story: str) -> Tuple[Dict[int, float], List[CurveReading]]:
        """The month modifiers and the reading behind each phrase that set one.

        Month-level words are applied first, then quarter-level words, which
        replace a month's factor; a named event raises a month to its factor
        or, for a slump, lowers it.
        """
        readings = self._on_curve([*self._month_readings(story), *self._quarter_readings(story)], story)
        modifiers: Dict[int, float] = {}
        for reading in readings:
            for m in reading.months:
                modifiers[m] = reading.factor
        events = self._on_curve(self._event_readings(story), story)
        for reading in events:
            keep = min if reading.factor < 1.0 else max
            for m in reading.months:
                modifiers[m] = keep(modifiers.get(m, 1.0), reading.factor)
        return modifiers, readings + events

    def _trend_subjects(self) -> frozenset[str]:
        """Rate nouns a trend phrase can be about instead of the curve's measure."""
        forms = {form for spec in self.RATE_NOUN_MAP.values() for form in spec["forms"]}
        return frozenset(forms | {f"{form}s" for form in forms if not form.endswith("s")})

    def _on_curve(self, readings: list[CurveReading], story: str) -> list[CurveReading]:
        """The readings about the curve's measure; "churn spikes in Q3" is about churn."""
        text, subjects = lowered(story), self._trend_subjects()
        return [r for r in readings if subject_of(text, r.span, subjects) is None]

    # A month written before its word ("January dip"); "may" is left out, as
    # "sales may peak" is a verb, not a month.
    _MONTH_BEFORE_RE = _MONTH_NAMES.replace("|may|", "|")

    def _month_readings(self, story: str) -> List[CurveReading]:
        """``dip in September``, ``peak in Dec``, ``January dip``: a word applied to one month."""
        readings = []
        for keyword, factor in self.QUALITATIVE_MONTH_FACTORS.items():
            for pattern in (rf"\b{keyword}\s+in\s+\b({self._MONTH_RE})\b",
                            rf"\b({self._MONTH_BEFORE_RE})\s+{keyword}\b"):
                for match in re.finditer(pattern, story, re.IGNORECASE):
                    month_token = match.group(1).lower()
                    m = self.MONTHS.get(month_token[:3], self.MONTHS.get(month_token))
                    if m is not None:
                        readings.append(CurveReading(match.span(), factor, (m,), month_name(m)))
        return readings

    def _quarter_readings(self, story: str) -> List[CurveReading]:
        """``strong Q4``, ``Q3 slump``, ``peaks in Q4``: a word applied to a quarter's months."""
        readings = []
        for keyword, factor in self.QUALITATIVE_MONTH_FACTORS.items():
            for pattern in (
                rf"\b{keyword}\s+in\s+(q[1-4])\b",   # "dip in Q3"
                rf"\b(q[1-4])\s+{keyword}\b",         # "Q3 dip"
                rf"\b(q[1-4])\s+(?:was\s+(?:a\s+)?)?{keyword}\b",  # "Q3 was a peak"
                rf"\b{keyword}(?:s)?\s+(?:in|during|through)\s+(q[1-4])\b",  # "peaks in Q4"
                rf"\b{keyword}\s+(q[1-4])\b",         # "strong Q4", "slow Q1"
            ):
                for match in re.finditer(pattern, story, re.IGNORECASE):
                    quarter = match.group(1).lower()
                    months = tuple(self.QUARTER_MONTHS[quarter])
                    readings.append(CurveReading(match.span(), factor, months, quarter.upper()))
        return readings

    def _event_readings(self, story: str) -> List[CurveReading]:
        """Named commercial and seasonal events: ``Black Friday``, ``summer slump``."""
        readings = []
        story_lower = lowered(story)
        for event, effect in self.NAMED_EVENT_MODIFIERS.items():
            if event not in story_lower:
                continue
            start = story_lower.index(event)
            # A summer slump lowers July and August; every other event raises one month.
            month, factor = effect if effect is not None else (None, 0.75)
            months = (month,) if month is not None else (7, 8)
            span = through_trend_word(story_lower, (start, start + len(event)))
            readings.append(CurveReading(span, factor, months, months_period(months)))
        return readings

    def _extract_multiplier_growth(self, story: str) -> Optional[float]:
        """Return the overall end-of-period multiplier implied by the story.

        Recognises:
        * Word forms: ``"doubled"``, ``"doubles"``, ``"will triple"``, ``"halved"``,
          ``"twice"``; a word comparing two things (``"double Q3"``) is not one
        * Nx notation: ``"10x growth"``, ``"5x increase"``, ``"2x"``, ``"3x jump"``
        * Percentage: ``"grew 300%"`` (300% = 4× starting value, i.e. 3× *increase*)

        Returns ``None`` when no multiplier pattern is detected.
        """
        source = self._multiplier_source(story)
        return source[0] if source else None

    def _multiplier_source(self, story: str) -> Optional[Tuple[float, Span]]:
        """The overall growth multiplier and the span of the words stating it."""
        story_lower = lowered(story)

        # Word forms: "doubled", "revenue doubles by December", "will triple"; not "double Q3"
        for word_match in MULTIPLIER_RE.finditer(story_lower):
            span = word_match.span()
            if comparison(story_lower, span) is None and frequency(story_lower, span) is None:
                return multiplier_factor(word_match.group(0)), self._through_period(story_lower, word_match.span())

        # Nx patterns (e.g. "10x growth", "3x increase", "5x in Q4")
        nx_match = re.search(
            r"\b(\d+(?:\.\d+)?)x\b(?:\s+(?:growth|increase|jump|surge|rise|gain))?",
            story_lower,
        )
        if nx_match:
            return float(nx_match.group(1)), self._through_period(story_lower, nx_match.span())

        # "grew / increased / jumped N%" where N > 100 implies multiplicative factor
        for pct_match in _GROWTH_PERCENT_RE.finditer(story_lower):
            pct = float(pct_match.group(1))
            if pct > 100:
                return 1.0 + pct / 100.0, pct_match.span()  # 300% growth → 4× total

        return None

    _MULTIPLIER_PERIOD = re.compile(
        rf"\s+(?:by|in|over|within|through)\s+(?:the\s+)?(?:{_MONTH_NAMES}|q[1-4]\b|year[- ]end\b"
        rf"|end\s+of\s+(?:the\s+)?year\b|(?:one|a|the)\s+year\b|year\b)",
    )

    def _through_period(self, story_lower: str, span: Span) -> Span:
        """``span`` widened over the period a multiplier names: "doubled by December"."""
        match = self._MULTIPLIER_PERIOD.match(story_lower, span[1])
        return (span[0], match.end()) if match is not None else span

    def _extract_quarter_anchors(self, story: str) -> Dict[int, float]:
        """Extract quarter-level numeric anchors like ``"$100k in Q2"`` or ``"Q3: $150k"``.

        Expands each quarter anchor to its three constituent months, filling any
        gaps that ``_extract_target_month_points`` couldn't find.
        """
        return {m: a.value for m, a in self._quarter_anchor_sources(story).items()}

    def _quarter_anchor_sources(self, story: str) -> Dict[int, CurveAnchor]:
        """Each month's quarter-level target and the span of the words stating it."""
        anchors: Dict[int, CurveAnchor] = {}

        # "$50k in Q2", "Q1: $30k", "Q3 = $200k", "$100k for Q4"
        for pattern in (
            rf"(?P<value>{_STORY_VALUE})\s+(?:in|for|by|at)\s+(?P<q>q[1-4])\b",
            rf"\b(?P<q>q[1-4])\b\s*(?::|=|at|was|is|=)?\s*(?P<value>{_STORY_VALUE})",
        ):
            for match in re.finditer(pattern, story, re.IGNORECASE):
                # Skip "Q1 2026" / "2026 Q1" — the year sitting next to the
                # quarter token is not a target value. Same gap this had as
                # _extract_target_month_points did for "January 2023" before
                # it got this guard.
                if _is_bare_year(match.group("value")):
                    continue
                quarter = match.group("q").lower()
                months = self.QUARTER_MONTHS.get(quarter, [])
                val = self._parse_numeric_value(match.group("value"))
                for m in months:
                    anchors.setdefault(m, CurveAnchor(val, match.span(), calendar=True))

        return anchors

    def _extract_explicit_year(self, story: str) -> Optional[int]:
        """Return a year only if the story literally names a plausible calendar year.

        A four-digit ``20xx`` is only a year when it is not immediately a count of
        something: "2000 customers" / "2015 orders" are scale figures, not years, and must
        never silently date a dataset to the year 2000. Returns ``None`` when no real year
        is present, so callers can fall back to a column's own date range.
        """
        match = self._explicit_year_match(story)
        return int(match.group(1)) if match else None

    _YEAR_COUNT_NOUN = re.compile(
        r"\s+(?:customers?|users?|orders?|rows?|records?|transactions?|"
        r"subscribers?|patients?|employees?|items?|products?|sessions?|"
        r"players?|accounts?|clients?|people|listings?|deals?|policies|"
        r"claims?|trips?|bookings?|shipments?|drivers?|sellers?|buyers?|"
        r"students?|courses?|instructors?|enrollments?|compan(?:y|ies)|contacts?|"
        r"activities|restaurants?|couriers?|wallets?|tokens?|merchants?|hotels?|"
        r"flights?|match(?:es)?|achievements?|propert(?:y|ies)|agents?|doctors?|"
        r"appointments?|departments?|vehicles?|routes?|posts?|comments?|"
        r"subscriptions?|payments?|invoices?|tickets?|reviews?)\b",
        re.IGNORECASE,
    )

    def _explicit_year_match(self, story: str) -> Optional["re.Match[str]"]:
        """The first calendar year in 1990..2099 the story names, as a match."""
        for m in re.finditer(r"\b((?:19|20)\d{2})\b", story):
            if self._YEAR_COUNT_NOUN.match(story, m.end()) or self._rewritten_figure(story, m.span()):
                continue
            if 1990 <= int(m.group(1)) <= 2099:
                return m
        return None

    def _rewritten_figure(self, story: str, span: Span) -> bool:
        """Whether ``span`` of the canonical sentence holds a figure written in another form.

        "two thousand" reads as ``2000`` in the canonical sentence, but its
        writer named a quantity, not a year.
        """
        if story != self._canonical.text:
            return False
        return any(n.canonical and n.span[0] <= span[0] and span[1] <= n.span[1]
                   for n in self._canonical.numbers)

    def _as_written(self, story: str, span: Span) -> str:
        """The words of ``story[span]`` as the sentence wrote them, for quoting in a reason."""
        if story != self._canonical.text:
            return story[span[0]:span[1]]
        start, end = self._canonical.written_span(span)
        written: str = self._story
        return written[start:end]

    def _extract_intra_period_pattern(self, story: str) -> str:
        """Detect sub-bucket patterns like weekday_heavy or end_heavy."""
        story_lower = story.lower()
        if re.search(r"\bslow\s+(on\s+)?weekends?\b", story_lower):
            return "weekday_heavy"
        if re.search(r"\bslow\s+(on\s+)?weekdays?\b", story_lower):
            return "weekend_heavy"
        if re.search(r"\bweekdays?\b", story_lower):
            return "weekday_heavy"
        if re.search(r"\bweekends?\b", story_lower):
            return "weekend_heavy"
        if re.search(r"\b(end\s+of|late\b)", story_lower):
            return "end_heavy"
        if re.search(r"\b(start\s+of|beginning\s+of|early\b)", story_lower):
            return "start_heavy"
        return "uniform"

    # Trigger tokens that signal a monetary/metric curve is requested
    CURVE_SIGNAL_TOKENS = [
        "revenue", "sales", "mrr", "arr", "gmv", "amount",
        "orders", "bookings", "transactions", "volume", "churn",
        "growth", "peak", "dip", "spike", "surge", "drop", "decline",
        "slump", "boom", "doubled", "tripled", "halved",
        "black friday", "christmas", "summer slump",
        "q1", "q2", "q3", "q4",
    ]

    def _build_absolute_monthly_curve(
        self,
        story: str,
        *,
        table: str,
        column: str,
        time_column: str,
        avg_transaction_value: Optional[float],
    ) -> Optional[OutcomeCurve]:
        """Create an exact monthly outcome curve from story anchors.

        Works with:
        - Fully numeric:  "revenue from $50k in Jan to $200k in Dec"
        - Mixed:          "$50k in Jan, peak in November"
        - Qualitative:    "sales peak in November, dip in March"
        """
        self._curve_target: tuple[str, str] | None = (table, column)
        story_lower = story.lower()
        # Extend the trigger set with multiplier + quarter + named event signals
        extended_signals = list(self.CURVE_SIGNAL_TOKENS) + list(self.WORD_MULTIPLIERS) + [
            "q1", "q2", "q3", "q4",
            "black friday", "christmas", "summer slump", "doubled", "tripled",
        ]
        if not any(token in story_lower for token in extended_signals) and not MULTIPLIER_RE.search(story_lower):
            return None

        period_count = self._extract_period_count(story)
        sources = self._month_point_sources(story, period_count)
        modifiers, readings = self._qualitative_month_sources(story)
        multiplier_source = self._multiplier_source(story)
        if multiplier_source is not None and subject_of(
                lowered(story), multiplier_source[1], self._trend_subjects()) is not None:
            multiplier_source = None

        # Merge in quarter-level anchors (lower priority than explicit month anchors)
        for m, source in self._quarter_anchor_sources(story).items():
            sources.setdefault(m, source)
        anchors = {m: a.value for m, a in sources.items()}
        multiplier: Optional[CurveMultiplier] = None
        multiplier_applied = len(anchors) < 2

        # Convert a multiplier into endpoint anchors so everything flows through
        # the same linear-interpolation path.
        if multiplier_source is not None:
            factor, span = multiplier_source
            anchors, (start_month, end_month) = self._multiplied_anchors(
                anchors, factor, period_count, avg_transaction_value)
            multiplier = CurveMultiplier(factor, span, start_month, end_month)

        # If we still have no anchors and no modifiers, nothing to shape
        if len(anchors) < 2 and not modifiers:
            return None

        months = np.arange(1, period_count + 1)

        if len(anchors) >= 2:
            x_known = np.array(sorted(anchors.keys()), dtype=float)
            y_known = np.array([anchors[int(m)] for m in x_known], dtype=float)
            interpolated = np.interp(months, x_known, y_known)
        elif len(anchors) == 1:
            # One anchor + qualitative modifiers: use the anchor as a flat baseline
            baseline_val = next(iter(anchors.values()))
            interpolated = np.full(period_count, baseline_val, dtype=float)
        else:
            # Pure qualitative: derive a flat baseline from avg_transaction_value
            baseline_val = (avg_transaction_value or 1.0) * max(
                self.scale_params.get("orders", self.scale_params.get("users", 1000)) / period_count,
                1.0,
            )
            interpolated = np.full(period_count, baseline_val, dtype=float)

        # Ensure interpolated is always a plain float64 ndarray.
        interpolated = np.asarray(interpolated, dtype=float)

        # Apply qualitative modifiers (dip, peak, spike, quarter patterns, named events)
        for month_number, factor in modifiers.items():
            if 1 <= month_number <= period_count:
                interpolated[month_number - 1] *= factor

        # Re-pin explicit numeric anchors so they are exact
        for month_number, exact_value in anchors.items():
            if 1 <= month_number <= period_count:
                interpolated[month_number - 1] = exact_value

        curve_points = [
            {"month": int(m), "target_value": round(max(float(v), 0.0), 2)}
            for m, v in zip(months, interpolated, strict=True)
        ]

        # Only pin an explicit start_date when the story actually named a year. Otherwise
        # leave it unset so the FactEngine aligns the curve to the metric column's own date
        # range (e.g. an orders table dated 2022-2024), keeping child dates coherent with
        # their parents instead of defaulting to an unrelated year.
        explicit_year = self._extract_explicit_year(story)
        intra_pattern = self._extract_intra_period_pattern(story)

        # An average transaction value is this parser's guess at how many rows
        # a period needs, and the FactEngine sizes the table from it and never
        # looks at the declared row count. So "4000 orders" plus a revenue
        # curve produced 24,797 orders, silently, because the guess said each
        # one was worth 75. When the story states a count for this table, the
        # count is the declaration and the average simply falls out of it.
        #
        # Only this table's own count, though. A count stated for a different
        # table leaves this one's row count derived rather than declared, and a
        # derived count is a guess like the average is, so the average keeps
        # its say: see tests/test_declared_row_count_wins.py, which pins that
        # "1200 customers" plus a revenue curve still sizes orders from the
        # average rather than from 1200 x 3.
        if self.scale_params.get(table) or self.scale_params.get(f"{table}s"):
            avg_transaction_value = None

        pinned = {m: (self._as_written(story, a.span), a.value) for m, a in sources.items()}
        if multiplier is not None and multiplier_applied:
            for m in (multiplier.start, multiplier.end):
                pinned.setdefault(m, (self._as_written(story, multiplier.span), anchors[m]))
        shape = CurveShape(sources, readings, multiplier, multiplier_applied, modifiers, pinned)
        self._curve_claims = self._curve_sources_as_claims(story, (table, column), shape)
        return OutcomeCurve(
            table=table,
            column=column,
            time_column=time_column,
            time_unit="month",
            pattern_type="growth",
            value_mode="absolute",
            intra_period_pattern=intra_pattern,
            description=story,
            avg_transaction_value=avg_transaction_value,
            start_date=f"{explicit_year}-01-01" if explicit_year else None,
            curve_points=curve_points,
        )

    def _multiplied_anchors(
        self,
        anchors: Dict[int, float],
        factor: float,
        period_count: int,
        avg_transaction_value: Optional[float],
    ) -> Tuple[Dict[int, float], Tuple[int, int]]:
        """The anchors a growth multiplier implies, and the start and end months it relates.

        With no stated value the multiplier runs from a derived baseline in the
        first month to the last; with one stated value that value is the start
        when it falls in the first half of the curve and the end otherwise.
        Two or more stated values already fix the curve and are kept as they
        are.
        """
        if not anchors:
            baseline = (avg_transaction_value or 1.0) * max(
                self.scale_params.get("orders", self.scale_params.get("users", 1000)) / period_count,
                1.0,
            )
            return {1: baseline, period_count: baseline * factor}, (1, period_count)
        if len(anchors) == 1:
            pivot_month, pivot_val = next(iter(anchors.items()))
            if pivot_month <= period_count // 2:
                return {pivot_month: pivot_val, period_count: pivot_val * factor}, (pivot_month, period_count)
            return {1: pivot_val / factor, pivot_month: pivot_val}, (1, pivot_month)
        months = sorted(anchors)
        return anchors, (months[0], months[-1])

    def _curve_sources_as_claims(self, story: str, where: Tuple[str, str], shape: CurveShape) -> List[Claim]:
        """The claims behind a monthly outcome curve on ``where``.

        Records which of them name calendar periods, so they can be checked
        against the curve's start once the curve is on the schema; a
        multiplier counts as one when a calendar-named value fixes either of
        its months. The period count is honoured exactly; a single month is
        widened to two, which is a reading rather than the words.
        """
        calendar = {m for m, a in shape.anchors.items() if a.calendar}
        self._calendar_spans = {shape.anchors[m].span for m in calendar} | {r.span for r in shape.readings}
        multiplier = shape.multiplier
        if multiplier is not None and calendar & {multiplier.start, multiplier.end}:
            self._calendar_spans.add(multiplier.span)
        claims = curve_claims(story, where, shape, quote=lambda span: self._as_written(story, span))
        period = self._PERIOD_COUNT_RE.search(story)
        if period:
            exact = int(period.group(1)) >= 2
            claims.append(Claim(text=period.group(0), span=period.span(), kind="period",
                                status="honored" if exact else "interpreted",
                                declaration=f"outcome curve on {where[0]}.{where[1]}",
                                table=where[0], column=where[1]))
        return claims

    # ── Rate-noun → (candidate column names, true_value) ──────────────────
    # Each entry maps a natural-language rate CONCEPT to the boolean column
    # names that domain templates may produce, plus the value that
    # represents the positive class.  The simulator's _enforce_rate_curve
    # picks the first candidate column name that actually exists in the
    # generated table.
    #
    # "forms" lists every realistic word a person would actually type for
    # that concept — noun, verb, adjective, gerund — not just the one form
    # that happened to get tested first. Adding one-off string variants by
    # hand as they're found (the state this was in before) means every
    # untested phrasing silently fails to extract at all: "cancellation"
    # never matched a map keyed only on "cancelled". Extend "forms" rather
    # than adding a new top-level key when a new phrasing turns up — a new
    # key needs its own true_value/columns decision, a new form doesn't.
    RATE_NOUN_MAP: Dict[str, Dict[str, Any]] = {
        "fraud": {
            "forms": ["fraud", "fraudulent", "fraudulently"],
            "columns": ["is_fraud", "is_fraudulent", "fraud"], "true_value": True,
        },
        "churn": {
            "forms": ["churn", "churned", "churning"],
            "columns": ["is_churned", "churned"], "true_value": True,
        },
        "defect": {
            "forms": ["defect", "defects", "defective"],
            "columns": ["is_defective", "defective"], "true_value": True,
        },
        # Late and delayed collapse into one concept: both phrasings target
        # the same candidate columns, and keeping them separate is exactly
        # how "cancelled" without "cancellation" happened in the first
        # place — a form gets added to one entry and not its sibling.
        "delayed": {
            "forms": ["late", "delayed", "delay", "delays"],
            "columns": ["is_late", "is_delayed", "late", "delayed"], "true_value": True,
        },
        "default": {
            "forms": ["default", "defaulted", "defaulting", "defaults"],
            "columns": ["is_defaulted", "defaulted"], "true_value": True,
        },
        "cancelled": {
            "forms": ["cancelled", "canceled", "cancellation", "cancellations", "cancelling", "canceling"],
            "columns": ["is_cancelled", "cancelled", "status"], "true_value": True,
            # "status" is a categorical column (active/cancelled/paused/
            # trialing on the SaaS template), not a boolean one like the
            # other two candidates — true_value has to be the string
            # "cancelled" there, or the enforcement would overwrite every
            # real status value with a plain True/False, destroying the
            # column's actual categories.
            "column_true_values": {"status": "cancelled"},
        },
        "returned": {
            "forms": ["returned", "return", "returns"],
            # No domain template has an is_returned/returned boolean column
            # today; "status" is the only real home for this concept
            # (ecommerce orders and logistics shipments both carry
            # "returned" as one of their status categories).
            "columns": ["is_returned", "returned", "status"], "true_value": True,
            "column_true_values": {"status": "returned"},
        },
        "refunded": {
            "forms": ["refunded", "refund", "refunds"],
            "columns": ["is_refunded", "refunded", "status"], "true_value": True,
            "column_true_values": {"status": "refunded"},
        },
        "active": {
            "forms": ["active"],
            # "status" candidate is guarded by the choices check below: it
            # only matches a table whose status column actually declares
            # "active" as one of its real categories (logistics drivers,
            # not logistics vehicles, whose status choices are
            # available/in_use/maintenance).
            "columns": ["is_active", "active", "status"], "true_value": True,
            "column_true_values": {"status": "active"},
        },
        "inactive": {
            "forms": ["inactive"],
            "columns": ["is_active", "active", "status"], "true_value": False,
            "column_true_values": {"status": "inactive"},
        },
    }

    # Column names considered as the "time" axis, in priority order.
    _TIME_COLUMN_CANDIDATES = ["date", "created_at", "transaction_date", "order_date",
                                "event_date", "signup_date", "timestamp", "payment_date"]

    def _resolve_rate_time_column(self, schema: SchemaConfig, table_name: str) -> str:
        """Return the most plausible time column for a given table in the schema."""
        cols = {c.name for c in schema.get_columns(table_name)}
        for candidate in self._TIME_COLUMN_CANDIDATES:
            if candidate in cols:
                return candidate
        # Fallback: the first date or datetime column
        for col in schema.get_columns(table_name):
            if col.type in ("date", "datetime"):
                return col.name
        return "date"

    def _extract_rate_curves(self, story: str, schema: SchemaConfig) -> List[RateCurve]:
        """Extract RateCurve constraints from natural-language stories.

        Recognises three pattern families:

        1. **Flat rate**: ``"2% fraud rate"`` → single anchor covering all periods.
           On a boolean column it is declared as ``exact_incidence`` instead
           and is not returned here.
        2. **Period-specific**: ``"3% fraud in January"`` → one anchor at month 1;
           ``"3% fraud in Q1"`` → one anchor in each of months 1-3.
        3. **Rising / falling range**: ``"3% fraud in Q1 rising to 8% by Q4"`` →
           two anchor points with ``interpolate=True``.

        A curve is only emitted when the rate noun maps to a candidate column
        that exists in the schema and the detected rate is in (0, 1]. Per-period
        and contradictory rates produce no curve; :meth:`parse` reports them.

        Args:
            story:  Raw user story text.
            schema: The SchemaConfig already built by the domain builder.

        Returns:
            List of ``RateCurve`` objects to attach to ``schema.rate_curves``.
        """
        return self._resolve_story_rates(story, schema).curves

    def _resolve_story_rates(self, story: str, schema: SchemaConfig) -> _RateResolution:
        """Every rate the story states, label shares and negations included, resolved into declarations.

        A negated flag is a flat rate of 0 and is resolved with the stated
        rates, so "5% churn and no churn" refuses both. A negated label that a
        stated rate or share also counts is refused together with it.
        """
        candidates = self._rate_curve_candidates(story, schema)
        shares, refused = self._label_share_candidates(story, schema, candidates)
        self._share_spans = {span for _, span in shares}
        negated = self._negated_facts(story, schema)
        stated, exclusions, conflicts = self._negation_conflicts(story, candidates + shares, negated)
        zero = [(self._zero_rate_curve(schema, fact), fact.span) for fact in negated if fact.flag]
        resolution = self._resolve_rates(story, schema, stated + zero)
        resolution.claims.extend(refused + conflicts + self._negation_claims(story, schema, negated, exclusions))
        resolution.exclusions = exclusions
        return resolution

    def _negated_facts(self, story: str, schema: SchemaConfig) -> list[NegatedFact]:
        """What each negation in the story states about ``schema``."""
        by_name = {t.name.lower(): t for t in schema.tables}

        def noun_table(noun: str) -> str | None:
            table = self._noun_table(noun, by_name)
            return table.name if table is not None else None

        posted = posted_values(schema)
        labels = choice_labels(schema)

        def starved_by(table: str, column: str, value: Any) -> str | None:
            kept = [c for c in self._choices_of(schema, table, column) if c != value]
            return starved_reason(posted, (table, column), kept)

        context = NegationContext(
            sentence=story, noun_table=noun_table, rate_spec=self._rate_spec,
            rate_target=lambda spec, prefer: self._rate_target(spec, schema, prefer),
            derived_by=lambda table, column, value: self._derived_by(schema, table, column, value),
            starved_by=starved_by)
        return [read_negation(n, schema, context)
                for n in find_negations(lowered(story), lambda word: normalise(word) in labels)]

    @staticmethod
    def _choices_of(schema: SchemaConfig, table: str, column: str) -> list[Any]:
        col = next(c for c in schema.get_columns(table) if c.name == column)
        return list((col.distribution_params or {}).get("choices") or [])

    @classmethod
    def _rate_spec(cls, word: str) -> Optional[Dict[str, Any]]:
        """The rate concept ``word`` is a form of: "churns" and "churned" are forms of churn."""
        forms = set(word_forms(word))
        return next((spec for spec in cls.RATE_NOUN_MAP.values() if forms & set(spec["forms"])), None)

    def _derived_by(self, schema: SchemaConfig, table: str, column: str, value: Any) -> str | None:
        """What sets ``table.column`` to ``value``: a parent's flag or a lifecycle, if either does."""
        event = self._cascade_event(schema, table, column, value)
        if event is not None:
            return f"{event.table}.{event.column}"
        if any(lc.table == table and lc.state_column == column for lc in schema.lifecycles or []):
            return f"the lifecycle of {table}.{column}"
        return None

    def _zero_rate_curve(self, schema: SchemaConfig, fact: NegatedFact) -> RateCurve:
        """A flat rate of 0 for a negated flag, resolved like any stated rate."""
        table, column = fact.target
        return RateCurve(table=table, column=column, time_column=self._resolve_rate_time_column(schema, table),
                         true_value=fact.value, interpolate=False,
                         description=f"NL-extracted: no {column}", rate_points=[{"period": "all", "rate": 0.0}])

    def _negation_conflicts(self, story: str, stated: list[tuple[RateCurve, Span]], negated: list[NegatedFact],
                            ) -> tuple[list[tuple[RateCurve, Span]], list[NegatedFact], list[Claim]]:
        """The stated rates and the label removals that hold together, and a claim for each that clashes.

        A label the sentence both counts ("8% refunded orders") and negates
        ("no refunds") cannot hold either way, so both are refused.
        """
        kept: list[NegatedFact] = []
        conflicts: list[Claim] = []
        for fact in (f for f in negated if f.reason is None and not f.flag):
            clashing = [(c, s) for c, s in stated if (c.table, c.column, c.true_value) == (*fact.target, fact.value)]
            if not clashing:
                kept.append(fact)
                continue
            stated = [m for m in stated if m not in clashing]
            words = story[fact.span[0]:fact.span[1]]
            where = {"table": fact.table, "column": fact.column, "value": fact.value}
            conflicts.append(Claim(text=words, span=fact.span, kind="attribute", status="not_honored",
                                   table=fact.table, column=fact.column,
                                   reason=CONFLICT_REASON.format(**where, other=story[clashing[0][1][0]:clashing[0][1][1]])))
            conflicts.extend(self._rate_claim(story, span, curve, "not_honored",
                                              reason=CONFLICT_REASON.format(**where, other=words))
                             for curve, span in clashing)
        return stated, kept, conflicts

    @staticmethod
    def _negation_claims(story: str, schema: SchemaConfig, negated: list[NegatedFact],
                         exclusions: list[NegatedFact]) -> list[Claim]:
        """A claim for each label removal, with the labels its column keeps, and for each refused negation."""
        removed: dict[tuple[str, str], set[Any]] = {}
        for fact in exclusions:
            removed.setdefault(fact.target, set()).add(fact.value)
        claims = []
        for fact in exclusions:
            column = next(c for c in schema.get_columns(fact.table or "") if c.name == fact.column)
            remaining = tuple(c for c in column.distribution_params.get("choices") or [] if c not in removed[fact.target])
            claims.append(Claim(
                text=story[fact.span[0]:fact.span[1]], span=fact.span, kind="attribute", status="honored",
                declaration=f"{fact.table}.{fact.column} in {{{', '.join(str(v) for v in remaining)}}}",
                table=fact.table, column=fact.column, params={"labels": remaining}))
        for fact in negated:
            if fact.reason is not None:
                kind: ClaimKind = "count" if fact.reason == NEGATED_TABLE_REASON else "rate"
                claims.append(Claim(text=story[fact.span[0]:fact.span[1]], span=fact.span, kind=kind,
                                    status="not_honored", reason=fact.reason))
        return claims

    @staticmethod
    def _apply_exclusions(schema: SchemaConfig, exclusions: list[NegatedFact]) -> None:
        """Remove each negated label from its column."""
        for fact in exclusions:
            exclude_label(schema, fact.target, fact.value)

    def _label_share_candidates(self, story: str, schema: SchemaConfig,
                                candidates: list[tuple[RateCurve, Span]],
                                ) -> tuple[list[tuple[RateCurve, Span]], list[Claim]]:
        """Rate curves for labels stated as a share ("30% premium players"), and the shares refused.

        A share becomes a flat rate curve counting the label on its column, so
        exactly ``round_half_up(rows × rate)`` rows carry it, as "8% cancelled
        orders" does. A share is refused when its table has no time column to
        place the rows in, or when the sentence gives shares of two labels of
        one column, which is a category split.
        """
        by_name = {t.name.lower(): t for t in schema.tables}

        def noun_table(noun: str) -> str | None:
            table = self._noun_table(noun, by_name)
            return table.name if table is not None else None

        shares = label_shares(story, schema, noun_table, [span for _, span in candidates])
        named: dict[tuple[str, str], set[Any]] = {}
        for share in shares:
            if share.choice is not None:
                named.setdefault(share.choice.target, set()).add(share.choice.value)
        curves: list[tuple[RateCurve, Span]] = []
        refused: list[Claim] = []
        for share in shares:
            choice = share.choice
            time_column = self._resolve_rate_time_column(schema, choice.table) if choice else ""
            usable = (choice is not None and len(named[choice.target]) == 1
                      and any(c.name == time_column for c in schema.get_columns(choice.table)))
            if not usable or choice is None:
                refused.append(Claim(
                    text=story[share.span[0]:share.span[1]], span=share.span, kind="rate",
                    status="not_honored", table=choice.table if choice else None,
                    column=choice.column if choice else None, stated=share.rate,
                    reason=share.reason or SHARE_REASON))
                continue
            curves.append((RateCurve(
                table=choice.table, column=choice.column, time_column=time_column,
                true_value=choice.value, interpolate=False,
                description=f"NL-extracted: {share.rate * 100:g}% {share.label}",
                rate_points=[{"period": "all", "rate": round(share.rate, 6)}]), share.span))
        return curves, refused

    # Quarter → representative month index for rate anchor points.
    _RATE_Q_MID = {"q1": 2, "q2": 5, "q3": 8, "q4": 11}
    _RATE_Q_LAST = {"q1": 3, "q2": 6, "q3": 9, "q4": 12}
    _RATE_MONTH_RE = (
        r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?"
        r"|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?"
        r"|nov(?:ember)?|dec(?:ember)?"
    )
    # Whole words only, so "markets" is not March and "decline" not December.
    _RATE_PERIOD_RE = rf"\b(?:{_RATE_MONTH_RE}|q[1-4])\b"

    def _rate_period_to_month(self, tok: str) -> int:
        """The month a start period stands for; a quarter is its middle month."""
        tok = tok.lower()
        if tok in self._RATE_Q_MID:
            return self._RATE_Q_MID[tok]
        return self.MONTHS.get(tok[:3], self.MONTHS.get(tok, 1))

    def _rate_end_period_to_month(self, tok: str) -> int:
        """The month an end period stands for; a quarter is its last month."""
        tok = tok.lower()
        if tok in self._RATE_Q_LAST:
            return self._RATE_Q_LAST[tok]
        return self.MONTHS.get(tok[:3], self.MONTHS.get(tok, 12))

    def _rate_curve_candidates(self, story: str, schema: SchemaConfig) -> List[Tuple[RateCurve, Span]]:
        """Every rate curve the story states, with the span it read.

        A concept stated with a range or a period anchor gives one curve. A
        concept stated as flat rates gives one curve per statement, so a
        sentence that states the same rate twice with different values can be
        reported as a conflict.
        """
        story_lower = lowered(story)
        # Only attach a real calendar year when the story literally names
        # one ("churn rises... in 2024"), the same "only when explicit,
        # never invented" rule _extract_explicit_year already documents for
        # outcome curves. A bare "Q1"/"January" with no year named is a
        # recurring calendar pattern, not a pin to one specific absent
        # year — _enforce_rate_curve applies a bare-month anchor to every
        # year actually present in the data for exactly this reason, so
        # inventing a year here (e.g. defaulting to "now") would instead
        # pin the curve to a year that may not intersect the data at all.
        explicit_year = self._extract_explicit_year(story)
        candidates: list[tuple[RateCurve, Span]] = []
        for noun, spec in self.RATE_NOUN_MAP.items():
            candidates.extend(self._rate_curve_for_noun(noun, spec, story_lower, schema, explicit_year))
        return candidates

    def _rate_target(self, spec: Mapping[str, Any], schema: SchemaConfig,
                     prefer: Optional[str] = None) -> Optional[Tuple[str, str]]:
        """The first table and candidate column in the schema that can carry the rate.

        The table named ``prefer`` is tried first.

        A candidate with a column_true_values override (a shared categorical
        column like "status") only matches a column whose declared choices
        include the override value. A column name alone is not enough:
        fintech ``accounts.status`` (active/frozen/closed) cannot carry a
        cancellation rate, and matching it would add a category the column
        never declared.
        """
        column_overrides = spec.get("column_true_values", {})
        for table in sorted(schema.tables, key=lambda t: t.name != prefer):
            cols_by_name = {c.name: c for c in schema.get_columns(table.name)}
            for cand in spec["columns"]:
                col = cols_by_name.get(cand)
                if col is None:
                    continue
                if cand in column_overrides:
                    value = column_overrides[cand]
                    choices = (col.distribution_params or {}).get("choices") or []
                    if value not in choices and self._cascade_event(schema, table.name, cand, value) is None:
                        continue
                return table.name, cand
        return None

    @staticmethod
    def _cascade_event(schema: SchemaConfig, table: str, column: str, value: Any) -> ScenarioEvent | None:
        """The event that sets ``table.column`` to ``value`` for the children of flagged parent rows."""
        for event in schema.events or []:
            if (event.modifier_type == "set" and event.modifier_value is True
                    and (event.propagate_to or {}).get(table, {}).get(column) == value):
                return event
        return None

    def _rate_curve_for_noun(
        self,
        noun: str,
        spec: Dict[str, Any],
        story_lower: str,
        schema: SchemaConfig,
        explicit_year: Optional[int],
    ) -> list[tuple[RateCurve, Span]]:
        """The rate curves the story states for one rate concept.

        A range or a period anchor wins over flat statements of the same
        concept, which may then be read from the same words.
        """
        forms = spec.get("forms", [noun])
        # The concept counts as stated when any of its word forms appears
        # ("cancellation" states the "cancelled" concept).
        if not any(re.search(rf"\b{re.escape(f)}\b", story_lower) for f in forms):
            return []
        target = self._rate_target(spec, schema)
        if target is None:
            return []  # noun present but column not in schema — skip
        target_table, target_col = target
        # Alternation of every form, for the proximity regexes below
        # that need to match whichever form actually appeared. It starts at
        # a word boundary, so "inactive" is not read as "active".
        # Longest form first, so "refunds" is read whole rather than as "refund".
        noun_alt = r"\b(?:" + "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)) + ")"

        def period_str(month: int) -> str:
            if explicit_year is not None:
                return f"{explicit_year}-{month:02d}"
            return str(month)

        readings: list[tuple[bool, str, list[dict[str, Any]], Span]] = []
        for build in (self._rate_range_points, self._rate_period_points):
            found = build(noun, noun_alt, story_lower, period_str)
            if found is not None:
                readings = [found]
                break
        else:
            readings = self._rate_flat_points(noun, noun_alt, story_lower)
        # Most candidate columns are genuinely boolean (is_cancelled,
        # is_churned, ...) and share the concept's one true_value. A
        # categorical fallback like "status" needs its OWN true_value
        # (the actual category string, e.g. "cancelled") or enforcement
        # would overwrite every real category with a bare True/False.
        true_value = spec.get("column_true_values", {}).get(target_col, spec["true_value"])
        # A value the schema derives from a parent's flag is stated through
        # that flag: the rate lands on the parent's column and the value
        # follows it.
        cascade = self._cascade_event(schema, target_table, target_col, true_value)
        derivation = None
        if cascade is not None:
            derivation = f"{target_table} {true_value} when {cascade_clause(cascade)}"
            target_table, target_col, true_value = cascade.table, cascade.column, True
        time_column = self._resolve_rate_time_column(schema, target_table)
        curves = [
            (RateCurve(table=target_table, column=target_col, time_column=time_column,
                       true_value=true_value, interpolate=interpolate, description=description,
                       rate_points=rate_points), span)
            for interpolate, description, rate_points, span in readings
        ]
        if derivation is not None:
            for _, span in curves:
                self._cascaded_rates[span] = derivation
        return curves

    def _rate_range_points(self, noun: str, noun_alt: str, story_lower: str,
                           period_str: Callable[[int], str]) -> _RatePoints:
        """A rising or falling range: "3% fraud in Q1 rising to 8% by Q4"."""
        period = self._RATE_PERIOD_RE
        match = re.search(
            rf"(\d+(?:\.\d+)?)%\s*(?:[\w\s]{{0,12}})?{noun_alt}[\w\s]{{0,30}}?"
            rf"(?:in|during|at)?\s*({period})\s*"
            rf"(?:rising|climbing|growing|increasing|falling|dropping|declining)\s*to\s*"
            rf"(\d+(?:\.\d+)?)%\s*(?:by|in|at)?\s*({period})",
            story_lower,
            re.IGNORECASE,
        ) or re.search(
            # The noun-first form: "fraud rising from 3% in Q1 to 8% by Q4"
            rf"{noun_alt}[\w\s]{{0,40}}?"
            rf"(?:from)?\s*(\d+(?:\.\d+)?)%\s*(?:in|at)?\s*({period})\s*"
            rf"(?:to|through|until)\s*(\d+(?:\.\d+)?)%\s*(?:by|in|at)?\s*({period})",
            story_lower,
            re.IGNORECASE,
        )
        if not match:
            return None
        r1 = float(match.group(1)) / 100.0
        p1 = self._rate_period_to_month(match.group(2))
        r2 = float(match.group(3)) / 100.0
        p2 = self._rate_end_period_to_month(match.group(4))
        if not (0 < r1 <= 1 and 0 < r2 <= 1 and p1 != p2):
            return None
        points = [
            {"period": period_str(p1), "rate": round(r1, 6)},
            {"period": period_str(p2), "rate": round(r2, 6)},
        ]
        return True, f"NL-extracted: {noun} {r1*100:.1f}%→{r2*100:.1f}%", points, match.span()

    def _rate_period_points(self, noun: str, noun_alt: str, story_lower: str,
                           period_str: Callable[[int], str]) -> _RatePoints:
        """A single period anchor: "3% fraud in Q1" / "fraud rate of 5% in January"."""
        period = self._RATE_PERIOD_RE
        match = re.search(
            rf"(\d+(?:\.\d+)?)%\s*(?:[\w\s]{{0,12}})?{noun_alt}[\w\s]{{0,20}}?"
            rf"\b(?:in|during|at|for)\s+({period})",
            story_lower,
            re.IGNORECASE,
        ) or re.search(
            rf"{noun_alt}[\w\s]{{0,40}}?"
            rf"(?:of|at|=)?\s*(\d+(?:\.\d+)?)%\s*(?:in|during|at)?\s*({period})",
            story_lower,
            re.IGNORECASE,
        )
        if not match:
            return None
        r = float(match.group(1)) / 100.0
        if not 0 <= r <= 1:
            return None
        # A quarter holds the rate in each of its three months, each exact on its own.
        token = match.group(2).lower()
        months = self.QUARTER_MONTHS.get(token) or [self._rate_period_to_month(token)]
        points = [{"period": period_str(m), "rate": round(r, 6)} for m in months]
        where = token.upper() if token in self.QUARTER_MONTHS else f"period {months[0]}"
        return False, f"NL-extracted: {noun} {r*100:.1f}% in {where}", points, match.span()

    def _rate_flat_points(self, noun: str, noun_alt: str,
                          story_lower: str) -> list[tuple[bool, str, list[dict[str, Any]], Span]]:
        """Every flat rate with no period: "2% fraud rate", "fraud rate of 2%", "churn is 8%".

        The noun-first phrasing may link the noun to its figure with "is",
        "was" or "stands at", so a rate stated as its own clause ("Our churn
        rate is 6%.") reads like any other; a linked figure that is a share of
        something else ("the return is 20% of revenue") is not a rate. The
        phrasings can read the same figure; it is one statement.
        """
        patterns = (
            rf"(\d+(?:\.\d+)?)%\s*(?:[\w]{{0,15}}\s*){{0,3}}?{noun_alt}",
            rf"{noun_alt}\s+(?:rate\s+)?(?:of\s+)?(\d+(?:\.\d+)?)%",
            rf"{noun_alt}\s+(?:rate\s+)?(?:is|was|stands\s+at|stood\s+at)\s+(\d+(?:\.\d+)?)%(?!\s*of\b)",
        )
        by_figure: dict[int, tuple[bool, str, list[dict[str, Any]], Span]] = {}
        for pattern in patterns:
            for match in re.finditer(pattern, story_lower, re.IGNORECASE):
                r = float(match.group(1)) / 100.0
                if not 0 <= r <= 1 and not self._inside_larger_figure(story_lower, match.start(1)):
                    continue
                if match.start(1) in by_figure:
                    continue
                points = [{"period": "all", "rate": round(r, 6)}]
                by_figure[match.start(1)] = (False, f"NL-extracted: flat {noun} rate {r*100:.1f}%",
                                             points, match.span())
        return [by_figure[at] for at in sorted(by_figure)]

    def _resolve_rates(self, story: str, schema: SchemaConfig,
                       candidates: list[tuple[RateCurve, Span]]) -> _RateResolution:
        """Turn the stated rates into declarations and a claim for each statement.

        A flat rate on a boolean column becomes ``exact_incidence``, so the
        table holds exactly ``round_half_up(rows × rate)`` true rows; any other
        rate stays a rate curve. A flat rate qualified by a period unit is a
        per-period hazard, which no declaration expresses, and statements of
        one quantity with different values contradict each other; both are
        refused and the column keeps its template distribution. A share of
        one label on a column an event rewrites for other rows is refused too,
        since the rewrite changes the share.
        """
        resolution = _RateResolution()
        groups: dict[tuple[str, str, Any], list[tuple[RateCurve, Span]]] = {}
        for curve, span in candidates:
            figure = self._enclosing_figure(story, span[0])
            if figure is not None and figure.start() < span[0]:
                read = story[span[0]:story.index("%", span[0]) + 1]
                resolution.claims.append(self._rate_claim(
                    story, (figure.start(), span[1]), curve, "not_honored",
                    reason=f"the figure was read as {read} rather than {figure.group(0)}"))
                continue
            # A label stated as a share may itself be a period word ("40% annual subscriptions").
            flat = self._is_flat(curve) and span not in self._share_spans
            per_period = self._per_period_span(story, span) if flat else None
            if per_period is not None:
                resolution.claims.append(self._rate_claim(
                    story, per_period, curve, "not_honored", reason=_PER_PERIOD_REASON))
                continue
            category = None if self._is_boolean(schema, curve) else curve.true_value
            rewriting = self._rewriting_event(schema, curve) if category is not None else None
            if rewriting is not None:
                resolution.claims.append(self._rate_claim(story, span, curve, "not_honored", reason=rewriting))
                continue
            groups.setdefault((curve.table, curve.column, category), []).append((curve, span))
        for members in groups.values():
            members = self._defer_to_stated(story, schema, members, resolution)
            self._resolve_rate_group(story, schema, members, resolution)
        return resolution

    @staticmethod
    def _rewriting_event(schema: SchemaConfig, curve: RateCurve) -> str | None:
        """Why an event that sets ``curve``'s column to another value keeps its share from holding, if one does."""
        for event in schema.events or []:
            value = (event.propagate_to or {}).get(curve.table, {}).get(curve.column)
            if event.modifier_type == "set" and value is not None and value != curve.true_value:
                return (f"the {curve.table} of rows flagged by {event.table}.{event.column} have "
                        f"{curve.column} set to {value}, which changes the share of {curve.true_value}")
        return None

    def _defer_to_stated(self, story: str, schema: SchemaConfig,
                         members: list[tuple[RateCurve, Span]], resolution: _RateResolution,
                         ) -> list[tuple[RateCurve, Span]]:
        """A rate stated for a derived value yields to the rate of the column that derives it.

        "12% churn and 15% cancellations" cannot both hold when cancellations
        follow churn: the derived statement is refused, naming the stated rate
        it conflicts with. Equal rates are one declaration.
        """
        derived = [m for m in members if m[1] in self._cascaded_rates]
        direct = [m for m in members if m[1] not in self._cascaded_rates]
        if not derived or not direct:
            return members
        stated = {self._rate_value(schema, curve) for curve, _ in direct}
        for curve, span in derived:
            if self._rate_value(schema, curve) in stated:
                continue
            resolution.claims.append(self._rate_claim(
                story, span, curve, "not_honored",
                reason=f"{self._cascaded_rates[span]}, which the sentence's "
                       f"{story[direct[0][1][0]:direct[0][1][1]]!r} already determines"))
        return direct + [m for m in derived if self._rate_value(schema, m[0]) in stated]

    def _resolve_rate_group(self, story: str, schema: SchemaConfig,
                            members: list[tuple[RateCurve, Span]], resolution: _RateResolution) -> None:
        """Declare one stated quantity, or refuse every statement of it."""
        values = [self._rate_value(schema, curve) for curve, _ in members]
        first = members[0][0]
        key = (first.table, first.column)
        if len(set(values)) > 1:
            for (curve, span), value in zip(members, values, strict=True):
                others = [story[s[0]:s[1]] for (_, s), v in zip(members, values, strict=True) if v != value]
                resolution.claims.append(self._rate_claim(
                    story, span, curve, "not_honored",
                    reason=f"the sentence also gives {curve.table}.{curve.column} as "
                           + " and ".join(repr(o) for o in others)))
            return
        if key in resolution.declared:
            for curve, span in members:
                resolution.claims.append(self._rate_claim(
                    story, span, curve, "not_honored",
                    reason=f"{curve.table}.{curve.column} already carries the rate in "
                           f"{resolution.declared[key]!r}"))
            return
        resolution.declared[key] = story[members[0][1][0]:members[0][1][1]]
        kind, rate = values[0][0], values[0][1]
        params: dict[str, Any]
        if kind == "exact":
            resolution.exact[key] = rate
            declaration = f"{first.table}.{first.column} exact_incidence rate={rate:g}"
            params = {"exact_rate": rate}
        else:
            resolution.curves.append(first)
            declaration = f"{first.table}.{first.column} rate_curve " + ", ".join(
                f"{p['period']}={p['rate']:g}" for p in first.rate_points or [])
            params = {"rate_points": [(str(p["period"]), float(p["rate"])) for p in first.rate_points or []],
                      "true_value": first.true_value}
        stated_directly = any(span not in self._cascaded_rates for _, span in members)
        for curve, span in members:
            how = declaration
            if not stated_directly:
                how = f"{declaration}; {self._cascaded_rates[span]}"
            resolution.claims.append(self._rate_claim(story, span, curve, "honored",
                                                      declaration=how, params=params))

    def _inside_larger_figure(self, story: str, position: int) -> bool:
        """Whether the figure read at ``position`` is the tail of a larger one ("1,500%")."""
        figure = self._enclosing_figure(story, position)
        return figure is not None and figure.start() < position

    @staticmethod
    def _is_flat(curve: RateCurve) -> bool:
        points = curve.rate_points or []
        return len(points) == 1 and points[0].get("period") == "all"

    @staticmethod
    def _is_boolean(schema: SchemaConfig, curve: RateCurve) -> bool:
        return any(c.name == curve.column and c.type == "boolean" for c in schema.get_columns(curve.table))

    def _rate_value(self, schema: SchemaConfig, curve: RateCurve) -> tuple[Any, ...]:
        """What a statement asks of its column, comparable across statements.

        A flat rate on a boolean column is the share of true rows, so "20%
        inactive" and "80% active" ask the same of ``is_active``.
        """
        points = curve.rate_points or []
        if self._is_flat(curve) and self._is_boolean(schema, curve):
            rate = float(points[0]["rate"])
            return ("exact", rate if curve.true_value else round(1.0 - rate, 6))
        return ("curve", curve.true_value, tuple((str(p["period"]), float(p["rate"])) for p in points))

    @staticmethod
    def _per_period_span(story: str, span: Span) -> Span | None:
        """The rate and its period qualifier, when the rate is stated per period.

        The qualifier must touch the rate's words, within the rate's clause:
        an adjective just before or among them, or a unit phrase directly
        after them, optionally after "rate".
        """
        clause_start, clause_end = clause_bounds(story, *span)
        start, end = span
        if _PER_PERIOD_WITHIN_RE.search(story, start, end):
            return span
        before = _PER_PERIOD_BEFORE_RE.search(story, clause_start, start)
        if before is not None:
            start = before.start()
        after = _PER_PERIOD_AFTER_RE.match(story, end, clause_end)
        if after is not None:
            end = after.end()
        return (start, end) if (start, end) != span else None

    @staticmethod
    def _rate_claim(story: str, span: Span, curve: RateCurve, status: ClaimStatus,
                    declaration: str | None = None, reason: str | None = None,
                    params: dict[str, Any] | None = None) -> Claim:
        rates = {float(p["rate"]) for p in curve.rate_points or []}
        return Claim(text=story[span[0]:span[1]], span=span, kind="rate", status=status,
                     declaration=declaration, table=curve.table, column=curve.column,
                     stated=rates.pop() if len(rates) == 1 else None, reason=reason, params=params or {})

    @staticmethod
    def _apply_exact_rates(schema: SchemaConfig, exact: dict[tuple[str, str], float]) -> None:
        """Declare each exact rate on its boolean column, replacing the template's probability."""
        for (table, column), rate in exact.items():
            col = next(c for c in schema.get_columns(table) if c.name == column)
            params = {k: v for k, v in (col.distribution_params or {}).items() if k != "probability"}
            params["exact_incidence"] = {"mode": "exact", "rate": rate}
            col.distribution_params = params

    # The template builder for each domain this parser recognises.
    _DOMAIN_BUILDERS: Dict[str, str] = {
        domain: f"_build_{domain}_schema"
        for domain in ("saas", "ecommerce", "pharma", "fintech", "healthcare", "marketplace",
                       "logistics", "hr", "social", "realestate", "fooddelivery", "edtech",
                       "gaming", "crm", "crypto", "insurance", "travel", "streaming")
    }

    def parse(self, story: str, default_rows: int = 10000, today: "date | str | None" = None) -> SchemaConfig:
        """
        Parse a natural language story into a SchemaConfig.

        Args:
            story: Natural language description of the data to generate
            default_rows: Default number of rows if not specified in story
            today: The reference date: relative windows ("over the last 18
                months", "since 2023") end on it, and every template date
                ends by it when the story states no window. A date or an ISO
                ``YYYY-MM-DD`` string; 2024-12-31 when omitted, so the
                schema never depends on the clock.

        Returns:
            SchemaConfig object ready for data generation

        Example:
            >>> parser = StoryParser()
            >>> config = parser.parse(
            ...     "A SaaS company with 50K users, 20% churn in Q3 2023"
            ... )
        """
        # A structured spec (explicit tables, rows, columns, FK rules) is
        # parsed deterministically, so "exactly 500 rows" means exactly 500.
        from misata.spec_prompt import looks_like_spec, parse_spec
        self._story = story
        self._today = parse_today(today)
        self._today_given = today is not None
        self._ledger = ClaimLedger()
        self._cascaded_rates = {}
        self._share_spans = set()
        self._curve_claims = []
        self._curve_target = None
        self._calendar_spans = set()
        self._defaults: tuple[Default, ...] = ()
        self._per_parent: tuple[PerParent, ...] = ()
        self._per_parent_spans: list[Span] = []
        self._each_figures: tuple[Span, ...] = ()
        self._relationship_claims: list[Claim] = []
        self._relationship_defaults: list[Default] = []
        self._resize_defaults: list[Default] = []
        if looks_like_spec(story):
            schema, report = parse_spec(story, default_rows=default_rows)
            # Untranslated rules are claims of their own and warn below, once each.
            report.emit(warn_untranslated=False)
            for claim in spec_claims(story, schema, report):
                self._ledger.record(claim)
            self._warn_not_honoured()
            return schema

        # Figures are read in canonical digits ("two thousand" as "2000", "12 percent"
        # as "12%"); claims are moved back onto the sentence as written.
        written = story
        self._canonical = canonical_sentence(written)
        story = self._canonical.text
        origin = list(self._canonical.origin)
        # Children-per-parent figures are found first: none of them is a table total.
        self._per_parent = find_per_parent(story, self._canonical.numbers)
        self._each_figures = unread_each_figures(story, self._canonical.numbers, self._per_parent)
        self._per_parent_spans = [statement.span for statement in self._per_parent] + list(self._each_figures)

        # Extract information from story
        self.detected_domain = self._detect_domain(story)
        self._compose_when_template_misses(story)

        self.scale_params = self._extract_scale(story)
        self.temporal_events = self._extract_temporal_events(story)

        # Detect locale from story text
        try:
            from misata.locales.detector import detect_locale_from_story
            self.detected_locale = detect_locale_from_story(story)
        except Exception:  # noqa: BLE001 - locale detection is advisory and never blocks parsing
            self.detected_locale = None

        schema = self._build_domain_schema(story, default_rows)

        # Inject detected locale into realism config
        if self.detected_locale:
            if schema.realism is None:
                from misata.schema import RealismConfig
                object.__setattr__(schema, "realism", RealismConfig())
            object.__setattr__(schema.realism, "locale", self.detected_locale)

        self._detection_warnings = self._domain_warnings(schema)

        # Extract RateCurve constraints from the story and attach them to the
        # schema. This runs AFTER the domain builder so it can resolve
        # column names against the produced table definitions.
        rates = self._resolve_story_rates(story, schema)
        self._apply_exact_rates(schema, rates.exact)
        self._apply_exclusions(schema, rates.exclusions)
        detected_rate_curves = rates.curves
        if detected_rate_curves:
            existing = list(getattr(schema, "rate_curves", []) or [])
            # Use model_copy to stay immutable; fall back to object.__setattr__
            try:
                schema = schema.model_copy(update={"rate_curves": existing + detected_rate_curves})
            except AttributeError:
                object.__setattr__(schema, "rate_curves", existing + detected_rate_curves)

        schema = self._enrich_schema_text_types(schema)
        self._apply_explicit_counts(story, schema)
        self._relationship_claims, self._relationship_defaults = self._declare_per_parent(story, schema)
        self._timestamps_for_moments(schema)
        attributes = self._bind_attributes(story, schema, rates.claims)
        windows = self._bound_to_window(story, schema, rates.claims)

        # Account for every claim, so a story whose counts, splits or rates
        # produced no declaration never looks like a complete success.
        self._account_for_claims(story, schema, rates.claims + attributes + windows)
        if story != written:
            self._ledger.relocate(written, origin)
        self._defaults = self._collect_defaults(schema) + tuple(self._relationship_defaults)
        self._defaults = _described_growth(self._defaults + tuple(self._resize_defaults))
        self._warn_not_honoured()

        # Cache the produced schema so detection_report() can preview tables
        self._last_schema = schema
        return schema

    def _bound_to_window(self, story: str, schema: SchemaConfig, rate_claims: list[Claim]) -> list[Claim]:
        """Hold every event date inside the one window the story states, or by the reference date.

        A month or quarter a rate or curve already reads is not a window.
        Two windows, or one that would leave a curve's months outside it,
        are refused and the dates end by the reference date instead.
        """
        excluded = [c.span for c in rate_claims + self._curve_claims] + self._per_parent_spans
        windows = find_windows(story, self._today, excluded)
        if len(windows) == 1 and not curve_outside(schema, windows[0]):
            [window] = windows
            held = bound_dates(schema, window.end, window.start, event=window.event)
            return [window_claim(self._text(story, window.span), window, held, self._today, self._today_given)]
        bound_dates(schema, self._today)
        if len(windows) > 1:
            return [refused_window(self._text(story, w.span), w, MANY_WINDOWS_REASON) for w in windows]
        return [refused_window(self._text(story, w.span), w, CURVE_OUTSIDE_WINDOW_REASON.format(
            start=w.start.isoformat(), end=w.end.isoformat())) for w in windows]

    @staticmethod
    def _text(story: str, span: Span) -> str:
        return story[span[0]:span[1]]

    def _build_domain_schema(self, story: str, default_rows: int) -> SchemaConfig:
        """The detected domain's template, or a schema composed from the story."""
        builder = self._DOMAIN_BUILDERS.get(self.detected_domain or "")
        if builder is not None:
            schema: SchemaConfig = getattr(self, builder)(story, default_rows)
            return schema
        # No built-in domain matched. Before collapsing to a single
        # generic table, try compositional synthesis: plural noun phrases
        # become tables, archetypes (person/asset/place/event/document)
        # provide honest structural columns and FK wiring. It never
        # invents domain semantics — the warning says exactly what it did.
        from misata.composer import compose_schema
        composed = compose_schema(story, default_rows)
        if composed is not None and len(composed.tables) >= 2:
            self._composed_structurally = True
            warn(
                "StoryParser could not match a built-in domain, so it composed a "
                "structural schema from the story's entities: "
                f"{', '.join(t.name for t in composed.tables)}. "
                "Columns are structural (ids, names, dates, statuses, FKs), not "
                "domain-specific. For domain-specific columns, pass a schema dict "
                "to from_dict_schema or use LLMSchemaGenerator.",
            )
            return composed
        self._composed_structurally = False
        return self._build_generic_schema(story, default_rows)

    def _domain_warnings(self, schema: SchemaConfig) -> List[str]:
        """Detection warnings for detection_report(): fallbacks and near misses."""
        warnings: List[str] = []
        if self.detected_domain is None:
            if getattr(self, "_composed_structurally", False):
                warnings.append(
                    "No built-in domain matched; composed a structural schema from the "
                    f"story's entities ({', '.join(t.name for t in schema.tables)}). "
                    "Columns are structural, not domain-specific — pass a schema dict "
                    "or use LLMSchemaGenerator for domain-specific columns."
                )
            else:
                warnings.append(
                    "No domain detected. Falling back to a generic single-table schema. "
                    "Add a domain keyword (e.g. 'saas', 'fintech', 'ecommerce') for a richer schema."
                )
        if self._near_misses:
            other_domains = ", ".join(self._near_misses.keys())
            warnings.append(
                f"Story also matched: {other_domains}. The highest-scoring domain won; "
                "name the desired domain literally (e.g. 'fintech') if you want a different one."
            )
        return warnings

    # Sub-entities people name in a story and expect as their own table.
    _ENTITY_WORDS = {
        "order items": ("item", "line"), "line items": ("item", "line"),
        "order lines": ("item", "line"), "invoices": ("invoice",),
        "payments": ("payment",), "reviews": ("review",), "shipments": ("shipment",),
        "refunds": ("refund",), "tickets": ("ticket",), "subscriptions": ("subscription",),
        "transactions": ("transaction",), "sessions": ("session",),
        "appointments": ("appointment",), "claims": ("claim",),
    }

    def _missing_entities(self, story: str, schema: "SchemaConfig") -> List[str]:
        """Entities the story names that no table represents.

        "...12000 orders and order items" names two entities; if only an orders
        table was built, "order items" is reported. Matching is by the table-name stem (``order_items`` covers "order
        items", ``payments`` covers "payments") and ignores phrases already
        reported as unhandled counts.
        """
        low = (story or "").lower()
        names = [t.name.lower() for t in (schema.tables or [])]
        missing = []
        for phrase, stems in self._ENTITY_WORDS.items():
            if not re.search(rf"\b{re.escape(phrase)}\b", low):
                continue
            if any(st in n for st in stems for n in names):
                continue
            # A column standing in for the entity (payment_method, ticket_id)
            # is not a table, but a count on the phrase is already reported.
            if re.search(rf"\d[\d,]*\s*k?\s+{re.escape(phrase)}", low):
                continue
            missing.append(phrase)
        # "line items" and "order items" name the same table: report once.
        if "order items" in missing and "line items" in missing:
            missing.remove("line items")
        return missing

    # ── What the story asked for that this parser did not deliver ──────────
    #
    # This is a recogniser, not a language model. It handles a fixed set of
    # phrasings well and returns nothing at all for the rest. Without a report,
    # "8% of invoices unpaid" and "plans split 55% Starter" would produce no
    # declaration and no complaint, and a schema missing half the brief would
    # look identical to one that honoured it.
    #
    # A declaration is honoured or refused, never ignored. When this parser
    # cannot express something, it says which words it could not use, so
    # the caller can set it on the canvas or hand the story to an LLM instead.

    _CLAIM_SPLIT = re.compile(r"[.;]|,(?=\s*(?:and\s+)?[a-z]{3,}\s)", re.IGNORECASE)

    #: Nouns that follow a number as a unit rather than as a thing to build.
    #: "200000 dollars" is the size of a declared curve; "5000 invoices" is a
    #: table that was asked for. Only the second kind is a dropped promise.
    _MAGNITUDE_NOUNS = frozenset({
        "dollars", "dollar", "usd", "eur", "gbp", "euros", "pounds", "cents",
        "revenue", "sales", "mrr", "arr", "spend", "value", "percent",
        "days", "day", "weeks", "week", "months", "month", "years", "year",
        "hours", "hour", "minutes", "minute", "seconds",
    })

    @staticmethod
    def _timestamps_for_moments(schema: "SchemaConfig") -> None:
        """A column named ``*_at`` records a moment, so it is a timestamp.

        The domain templates and the composer declare their moments as
        ``datetime`` themselves; this keeps the rule for any other source of
        tables a sentence reaches, so no order lands at midnight with none of
        the hour-of-day profile real orders have. Columns named as dates
        (``order_date``, ``signup_date``) stay dates.
        """
        for table, cols in (schema.columns or {}).items():
            for i, col in enumerate(cols):
                if col.type == "date" and col.name.lower().endswith("_at"):
                    params = {k: v for k, v in (col.distribution_params or {}).items()}
                    cols[i] = col.model_copy(update={"type": "datetime",
                                                     "distribution_params": params})

    # Story nouns that name a table under another name.
    _COUNT_SYNONYMS = {
        "receipt": ("orders", "transactions", "sales"),
        "purchase": ("orders", "transactions"),
        "sale": ("orders", "transactions"),
        "client": ("customers", "users"),
        "account": ("users", "customers"),
        "staff": ("employees",),
        "physician": ("doctors",),
        "professor": ("instructors",),
        "buyer": ("customers", "users"),
        "shopper": ("customers", "users"),
        "member": ("users", "customers"),
        "sku": ("products",),
        "item": ("products",),
        "visit": ("appointments",),
    }

    def _apply_explicit_counts(self, story: str, schema: "SchemaConfig") -> None:
        """An explicit "N <things>" sets the row count of the table built for
        <things>.

        Domain builders size tables from their own defaults, but "500
        products" is the user's count, so it wins over the builder's. Unique integer key ranges sized for the old
        count are widened to fit the new one.
        """
        matches = self._explicit_count_matches(story, schema)
        stated = {table.name for table, _, _ in matches}
        for table, n, _ in matches:
            if table.row_count != n:
                self._resize_defaults += resize_table(schema, table, n, stated)

    def _declare_per_parent(self, story: str, schema: "SchemaConfig") -> tuple[list[Claim], list[Default]]:
        """Declare the sentence's children-per-parent figures; return their claims and defaults."""
        by_name = {t.name.lower(): t for t in schema.tables}

        def noun_table(noun: str) -> str | None:
            table = self._noun_table(noun, by_name)
            return table.name if table is not None else None

        stated = {table.name: n for table, n, _ in self._explicit_count_matches(story, schema)}
        claims, defaults = declare_per_parent(schema, self._per_parent, noun_table, stated, story)
        claims += [Claim(text=story[start:end], span=(start, end), kind="relationship", status="not_honored",
                         reason=EACH_FIGURE_REASON) for start, end in self._each_figures]
        return claims, defaults

    _EXPLICIT_COUNT_RE = re.compile(r"(?<![\d.])(\d[\d,]*)\s+([a-z][a-z_]+(?:-[a-z]+)*)(?:\s+([a-z][a-z_]+))?")

    def _noun_table(self, noun: str, by_name: Dict[str, Table]) -> Optional[Table]:
        """The table a story noun names, by its plural, singular or a synonym."""
        stem = noun[:-3] + "y" if noun.endswith("ies") else noun.rstrip("s")
        for cand in (noun, stem, stem + "s", stem + "es",
                     (stem[:-1] + "ies") if stem.endswith("y") else None,
                     *self._COUNT_SYNONYMS.get(stem, ())):
            if cand and cand in by_name:
                return by_name[cand]
        return None

    def _explicit_count_matches(self, story: str, schema: "SchemaConfig") -> List[Tuple[Table, int, Span]]:
        """Every "N <things>" that names a table: the table, N and the span read.

        A two-word noun ("order items") is tried before its first word, and
        the span ends at whichever word named the table. A choice label
        between the count and the noun ("500 US users", "3000 follow-up
        appointments"), or a list opening with one ("500 free and premium
        users"), is skipped, unless two or more labels of its column carry
        their own counts, which asks for a split by category instead. A
        four-digit number in the calendar range followed by a table's noun
        ("2000 students") is a count like any other. A figure inside a
        children-per-parent statement is not a count.
        """
        if not story or not schema.tables:
            return []
        per_parent = getattr(self, "_per_parent_spans", ())
        by_name = {t.name.lower(): t for t in schema.tables}
        labels = choice_labels(schema)

        def noun_table(noun: str) -> str | None:
            table = self._noun_table(noun, by_name)
            return table.name if table is not None else None

        split = split_columns(story, schema, noun_table)
        found: List[Tuple[Table, int, Span]] = []
        for m in self._EXPLICIT_COUNT_RE.finditer(lowered(story)):
            raw, w1, w2 = m.groups()
            n = int(raw.replace(",", ""))
            if not 0 < n <= MAX_SENTENCE_ROWS or within(m.start(), per_parent):
                continue
            nouns = ([(f"{w1}_{w2}", m.end(3))] if w2 else []) + [(w1, m.end(2))]
            choices = labels.get(normalise(w1), [])
            if choices and not any(c.target in split for c in choices):
                nouns += [(w2, m.end(3))] if w2 else []
                nouns += self._noun_after_label_list(story, m.start(2))
            for noun, end in nouns:
                table = self._noun_table(noun, by_name)
                if table is not None:
                    found.append((table, n, (m.start(), end)))
                    break
        return found

    _LABEL_LIST_RE = re.compile(r"[a-z][a-z-]*(?:(?:\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+)[a-z][a-z-]*)+"
                                r"\s+([a-z][a-z_]+)")

    def _noun_after_label_list(self, story: str, start: int) -> list[tuple[str, int]]:
        """The noun after a list of words that opens with a label: "users" in "500 free and premium users".

        The list's words are read by the attribute rules; the count sizes the
        noun's table.
        """
        m = self._LABEL_LIST_RE.match(lowered(story), start)
        return [(m.group(1), m.end(1))] if m is not None else []

    def unhandled_claims(self, story: str, schema: "SchemaConfig") -> List[str]:
        """Fragments of the story carrying a number that reached no declaration."""
        if not story:
            return []

        {t.name.lower() for t in (schema.tables or [])}
        {c.name.lower()
                        for cols in (schema.columns or {}).values() for c in cols}
        has_curve = bool(schema.outcome_curves)
        has_rates = bool(schema.rate_curves)
        has_shares = bool(getattr(schema, "group_shares", None))

        # Row counts the parser actually honoured, so "1,500 customers" is not
        # reported when customers really did come back with 1,500 rows.
        honoured_counts = {int(t.row_count) for t in (schema.tables or [])}

        unhandled: List[str] = []
        for raw in self._CLAIM_SPLIT.split(story):
            fragment = raw.strip(" ,")
            if not fragment or not any(ch.isdigit() for ch in fragment):
                continue
            low = fragment.lower()

            # Report the part that failed, not the sentence around it. A
            # fragment often carries several count-and-noun pairs and only one
            # of them was dropped; naming the whole sentence makes the caller
            # hunt for which.
            pairs = re.findall(r"(?<![\w.$])(\d[\d,]*)\s+([a-z_]{3,})", low)

            # A coverage signal excuses the fragment, not everything inside it.
            # "800 customers and 5000 invoices where revenue grows from ..." is
            # one fragment, and the word "revenue" must not excuse 5,000
            # invoices that produced no table. Counts are judged one at a time
            # below, and the fragment-level excuse only applies when there are
            # no counts to judge.
            covered_fragment = (
                (has_curve and re.search(
                    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b|"
                    r"\brevenue\b|\bcurve\b", low))
                or (has_rates and "churn" in low)
                or (has_shares and re.search(r"\bsplit\b|\bshare\b|\bmix\b", low))
            )
            if covered_fragment and not pairs:
                continue

            if pairs:
                def _handled(raw_n: str, noun: str) -> bool:
                    n = int(raw_n.replace(",", ""))
                    # A calendar year is context, not a quantity to honour.
                    if 1900 <= n <= 2100 and "," not in raw_n:
                        return True
                    # A money or duration word is a magnitude, not a request for
                    # rows, so "grows to 200000 dollars" is the curve speaking
                    # and not a table nobody built.
                    if noun in self._MAGNITUDE_NOUNS:
                        return True
                    # Match on the count alone: this parser renames as it maps
                    # ("1,500 customers" becomes the users table), so requiring
                    # the noun to survive reports work it actually did.
                    return n in honoured_counts

                missed = [f"{n} {noun}" for n, noun in pairs if not _handled(n, noun)]
                if not missed:
                    continue
                unhandled.extend(missed)
                continue

            unhandled.append(fragment)

        return unhandled

    # ── Declaration types this parser cannot extract from plain English ────
    #
    # `docs/reference/declarations.md` documents 29 declaration types.
    # Outcome curves, rate curves, and group-share splits each get (or, for
    # shares, get a loud refusal for) a real extraction pass. The rest --
    # correlations, waterfalls, joint distributions, graph motifs, and
    # anomaly/outlier injection below -- have no extractor at all, and
    # unlike `unhandled_claims` above, the story fragments that ask for them
    # usually carry no digit ("age correlates with salary"), so they were
    # invisible to that check too: not just unhandled, but undetectable as
    # unhandled. Each entry is a (declaration attribute, regex, human label)
    # triple; a keyword hit with an empty result on that attribute is
    # reported the same way a dropped count or split is. Deliberately
    # limited to jargon-specific phrasing (kept literally as it is,
    # correlates with, joint distribution, ...) rather than generic verbs
    # like "depends on" or "cannot" -- those read as ordinary business
    # language far too often to gate a warning on without flooding
    # unrelated stories with false positives.
    _UNSUPPORTED_DECLARATION_SIGNALS: List[tuple] = [
        ("correlations", re.compile(r"\bcorrelat(?:es?|ion|ing)\b.{0,20}\b(?:with|between)\b", re.IGNORECASE),
         "a correlation between two columns"),
        ("waterfalls", re.compile(r"\bwaterfall\b|\bopening balance\b.{0,60}\bclosing balance\b", re.IGNORECASE),
         "a waterfall of balance movements"),
        ("joint_distributions", re.compile(r"\bjoint distribution\b", re.IGNORECASE),
         "a joint distribution across columns"),
        ("graph_motifs", re.compile(r"\bgraph motifs?\b", re.IGNORECASE),
         "a declared graph motif"),
        ("outliers", re.compile(r"\banomal(?:y|ies)\b.{0,20}\binject", re.IGNORECASE),
         "injected anomalies/outliers"),
    ]

    def _unsupported_declaration_mentions(self, story: str, schema: "SchemaConfig") -> List[str]:
        """Jargon naming a declaration type this parser cannot extract at
        all, reported the same way unhandled_claims reports a dropped count
        -- loud, not silent, until real extraction exists for each."""
        return [f"{label} ({m.group(0)!r})"
                for label, m in self._unsupported_declaration_matches(story, schema)]

    def _unsupported_declaration_matches(
        self, story: str, schema: "SchemaConfig",
    ) -> List[Tuple[str, "re.Match[str]"]]:
        """Each unsupported declaration the story names: its label and the match."""
        if not story:
            return []
        found: List[Tuple[str, "re.Match[str]"]] = []
        for attr, pattern, label in self._UNSUPPORTED_DECLARATION_SIGNALS:
            m = pattern.search(story)
            if not m:
                continue
            if getattr(schema, attr, None):
                continue  # a real extractor for this landed after all -- nothing to report
            found.append((label, m))
        return found

    # ── The claim ledger ───────────────────────────────────────────────────
    #
    # Every phrase parse() consumed is recorded with its span and what became
    # of it. Figures no extractor consumed are recorded last, as unrecognised,
    # so nothing the sentence states goes unaccounted for.

    def interpretation(self) -> Interpretation:
        """How the most recent :meth:`parse` read its sentence.

        ``actual`` is unset on every claim: it is measured from generated rows,
        which parsing does not produce.
        """
        return Interpretation(sentence=self._story, claims=self._ledger.claims(),
                              defaults=self._defaults)

    def _bind_attributes(self, story: str, schema: "SchemaConfig", rate_claims: list[Claim]) -> list[Claim]:
        """Restrict each column whose choice labels modify its table's noun.

        Labels inside words another extractor read (a rate, a count, a curve)
        are not read again, and a column a rate declares is not restricted.
        Returns a claim for every label occurrence, bound or not.
        """
        by_name = {t.name.lower(): t for t in schema.tables}

        def noun_table(noun: str) -> str | None:
            table = self._noun_table(noun, by_name)
            return table.name if table is not None else None

        excluded = [c.span for c in rate_claims + self._curve_claims] + self._per_parent_spans
        # A count's figure and the noun naming its table ("600 staff"); a label
        # between them ("500 US users") is still read.
        for *_, span in self._explicit_count_matches(story, schema):
            if (raw := NUMBER_TOKEN.match(story, span[0])) is not None:
                excluded += [(span[0], span[0] + len(raw.group(0))),
                             (story.rfind(" ", span[0], span[1]) + 1, span[1])]
        excluded += [m.span() for *_, m in (*self._scale_matches(story), *self._temporal_matches(story))]
        locked = {(c.table, c.column): c.text for c in rate_claims
                  if c.kind == "rate" and c.table and c.column and c.status != "not_honored"}
        binding = bind_attributes(story, schema, noun_table, excluded, locked,
                                  domain_words=getattr(self, "_matched_keywords", ()))
        apply_bindings(schema, binding.restricted)
        return binding.claims

    def _collect_defaults(self, schema: "SchemaConfig") -> tuple[Default, ...]:
        """The template choices the sentence left alone, for the report."""
        return collect_defaults(schema, self._ledger.claims())

    def _account_for_claims(
        self,
        story: str,
        schema: "SchemaConfig",
        rate_claims: list[Claim],
    ) -> None:
        """Record every claim the story makes, honoured or not."""
        self._record_count_claims(story, schema)
        for claim in self._relationship_claims + rate_claims:
            self._ledger.record(self._through_rate_word(story, claim))
        self._record_temporal_claims(story)
        self._record_curve_claims(story, schema)
        self._record_trend_claims(story, schema)
        self._record_year_claim(story, schema)
        self._record_growth_percentages(story)
        self._record_unsupported_mentions(story, schema)
        self._record_missing_entities(story, schema)
        for number in self._canonical.numbers:
            if number.kind == "partial":
                self._ledger.record(Claim(text=story[number.span[0]:number.span[1]], span=number.span,
                                          kind="count", status="not_honored",
                                          reason=PARTIAL_REASON.format(value=number.value)))
        record_unrecognised_numbers(story, self._ledger)
        self._record_unhandled_fragments(story, schema)
        record_unread_words(story, self._ledger,
                            schema_vocabulary(schema, self.detected_domain, self.detected_locale))

    _RATE_WORD = re.compile(r"\s+rates?\b", re.IGNORECASE)

    @classmethod
    def _through_rate_word(cls, story: str, claim: Claim) -> Claim:
        """``claim`` widened over the word "rate" that heads its phrase: "7% return rate"."""
        word = cls._RATE_WORD.match(story, claim.span[1]) if claim.kind == "rate" else None
        if word is None:
            return claim
        return replace(claim, span=(claim.span[0], word.end()), text=story[claim.span[0]:word.end()])

    def _warn_not_honoured(self) -> None:
        """One warning per claim that had no effect on the data."""
        for claim in self._ledger.claims():
            if claim.status != "not_honored":
                continue
            warn(
                f"The sentence claim {claim.text!r} was not honoured: {claim.reason}. "
                f"Declare it in a misata.yaml schema, where a declaration holds exactly.",
                MisataInterpretationWarning,
            )

    def _record_count_claims(self, story: str, schema: "SchemaConfig") -> None:
        """A stated count is honoured when the table its noun names has exactly that many rows.

        A count whose noun names no table ("400 patients" on a template that
        builds ``employees``) sized whichever table the template built from
        it; when exactly one table has that many rows, the count is
        interpreted as that table's, and otherwise it is not honoured.
        """
        by_name = {t.name.lower(): t for t in schema.tables}
        self._record_refused_counts(story, by_name)
        counts: Dict[int, Tuple[Optional[Table], int, Span, bool]] = {
            span[0]: (table, n, span, False) for table, n, span in self._explicit_count_matches(story, schema)
        }
        for entity, n, match in self._scale_matches(story):
            if match.start() in counts:
                continue
            noun = match.group(0)[len(match.group(1)):].strip().lower()
            named = self._noun_table(noun, by_name) or by_name.get(entity)
            if named is not None:
                counts[match.start()] = (named, n, match.span(), False)
                continue
            sized = [t for t in schema.tables if t.row_count == n]
            counts[match.start()] = (sized[0] if len(sized) == 1 else None, n, match.span(), True)
        vague = [n.span for n in self._canonical.numbers if not n.exact]
        for table, n, span, read_as in counts.values():
            exact = not any(span[0] <= s and e <= span[1] for s, e in vague)
            self._ledger.record(self._count_claim(story, table, n, span, read_as, exact=exact))

    def _record_refused_counts(self, story: str, by_name: Dict[str, Table]) -> None:
        """A count before a table's noun that no table can take: 0, above the cap, or with a decimal point."""
        for m in _COUNT_FIGURE_RE.finditer(lowered(story)):
            raw = m.group(1)
            if within(m.start(), self._per_parent_spans) or self._noun_table(m.group(2), by_name) is None:
                continue
            n = float(raw.replace(",", ""))
            reason = (DECIMAL_COUNT_REASON if "." in raw else ZERO_COUNT_REASON if n == 0
                      else COUNT_ABOVE_CAP_REASON if n > MAX_SENTENCE_ROWS else None)
            if reason is not None:
                self._ledger.record(Claim(text=story[m.start():m.end()], span=m.span(), kind="count",
                                          status="not_honored", reason=reason))

    @staticmethod
    def _count_claim(story: str, table: Optional[Table], n: int, span: Span, read_as: bool = False,
                     *, exact: bool = True) -> Claim:
        """The claim for a stated count of ``n`` rows over ``span``.

        A count read from a vague quantity ("a few hundred users") holds only
        at the value it was read as, so when honoured it is interpreted.
        """
        text = story[span[0]:span[1]]
        if table is not None and table.row_count == n:
            reasons = ([f"read as the {table.name} table"] if read_as else []) + \
                      ([f"a vague quantity read as {n}"] if not exact else [])
            return Claim(text=text, span=span, kind="count",
                         status="interpreted" if reasons else "honored",
                         declaration=f"{table.name}.row_count = {n}", table=table.name, stated=n,
                         reason="; ".join(reasons) or None)
        reason = (f"the {table.name} table has {table.row_count} rows" if table is not None
                  else "no table was built for it")
        return Claim(text=text, span=span, kind="count", status="not_honored",
                     table=table.name if table is not None else None, stated=n, reason=reason)

    # What the SaaS builder declares from each temporal rate it reads. Churn
    # is a rate on users.churned and is declared with the other rates.
    _TEMPORAL_DECLARATIONS = {
        "growth": ("subscriptions", "mrr", "growth event on subscriptions.mrr"),
    }

    def _record_temporal_claims(self, story: str) -> None:
        """"N% growth", which only the SaaS builder declares.

        A match that starts inside a larger figure ("1,500% growth" read as
        500%) was applied at the wrong value, so it is recorded over the whole
        figure as not honoured.
        """
        if self.detected_domain != "saas":
            return
        for event_type, value, match in self._temporal_matches(story):
            if event_type not in self._TEMPORAL_DECLARATIONS:
                continue
            start, end = match.span()
            if self._ledger.covers((start, end)):
                continue
            table, column, declaration = self._TEMPORAL_DECLARATIONS[event_type]
            figure = self._enclosing_figure(story, start)
            if figure is not None and figure.start() < start:
                self._ledger.record(Claim(
                    text=story[figure.start():end], span=(figure.start(), end), kind="rate",
                    status="not_honored", table=table, column=column,
                    reason=f"the figure was read as {match.group(1)}% rather than {figure.group(0)}",
                ))
                continue
            self._ledger.record(Claim(text=story[start:end], span=(start, end), kind="rate",
                                      status="honored", declaration=declaration,
                                      table=table, column=column, stated=value))

    @staticmethod
    def _enclosing_figure(story: str, position: int) -> Optional["re.Match[str]"]:
        """The figure in ``story`` that contains ``position``, if any."""
        for figure in NUMBER_TOKEN.finditer(story):
            if figure.start() <= position < figure.end():
                return figure
        return None

    _FROM_BEFORE = re.compile(r"\b(?:from|of)\s+$")

    def _record_curve_claims(self, story: str, schema: "SchemaConfig") -> None:
        """The words behind the outcome curve, once the curve is on the schema.

        The measure nouns directly before a claim, or before the "from" or
        "of" that opens it ("revenue" in "revenue from $80k in Jan"), name the
        curve it shapes, so they belong to its words.
        """
        curves = {(c.table, c.column) for c in schema.outcome_curves or []}
        built = [c for c in self._curve_claims if (c.table, c.column) in curves]
        text = lowered(story)
        for claim in aligned(built, sorted(self._calendar_spans), schema):
            opening = self._FROM_BEFORE.search(text, 0, claim.span[0])
            lead = opening.start() if opening is not None else claim.span[0]
            start = through_measures_before(text, (lead, claim.span[1]))[0]
            if start < lead and not self._ledger.overlaps((start, claim.span[0])):
                claim = replace(claim, span=(start, claim.span[1]), text=story[start:claim.span[1]])
            self._ledger.record(claim)

    def _record_trend_claims(self, story: str, schema: "SchemaConfig") -> None:
        """Trend phrases the data cannot carry, each reported as not honoured.

        Runs after every other claim is recorded, so a trend phrase inside a
        recorded claim is accounted for. Without an outcome curve no trend
        phrase has anything to shape. With one, a phrase about a rate noun
        ("churn spikes in Q3") is about a different measure and was kept off
        the curve, and any other trend phrase no reading covers ("winter
        slump") had no effect on it.
        """
        text, subjects = lowered(story), self._trend_subjects()
        known = [r.span for r in (*self._month_readings(story), *self._quarter_readings(story),
                                  *self._event_readings(story))]
        multiplier = self._multiplier_source(story)
        known += [multiplier[1]] if multiplier is not None else []
        known += level_with_subject(text, subjects)
        built = bool(schema.outcome_curves)
        for found in trend_spans(text, known):
            if self._ledger.overlaps(found):
                continue
            compared = self._unapplied_multiplier(text, found)
            if compared is not None:
                found = compared[0]
            # "sales spike": the measure nouns before the word belong to the phrase.
            widened = through_measures_before(text, found)
            span = found if self._ledger.overlaps(widened) else widened
            phrase = story[span[0]:span[1]]
            subject = subject_of(text, span, subjects) if built else None
            reason = compared[1] if compared is not None else self._trend_reason(phrase, subject, built)
            self._ledger.record(Claim(text=phrase, span=span, kind="qualitative", status="not_honored",
                                      reason=reason))

    @staticmethod
    def _unapplied_multiplier(text: str, span: Span) -> tuple[Span, str] | None:
        """A multiplier word in ``span`` that is not overall growth, widened over what follows it, and why.

        "double Q3" compares two periods, "twice a week" is how often
        something happens, and "doubling every quarter" compounds per period.
        """
        for word in MULTIPLIER_RE.finditer(text, span[0], span[1]):
            compared = comparison(text, word.span())
            if compared is not None:
                return (min(span[0], compared[0]), max(span[1], compared[1])), _COMPARISON_REASON
            per = frequency(text, word.span())
            if per is not None:
                (_, end), unit = per
                reason = (f"a frequency per {unit} is not a growth multiplier; the sentence path does "
                          f"not model activity frequency") if word.group(0) == "twice" else (
                          f"a multiplier per {unit} compounds every period, which the sentence path "
                          f"cannot declare; state the start and end values or declare outcome_curves "
                          f"in a schema")
                return (span[0], max(span[1], end)), reason
        return None

    def _trend_reason(self, phrase: str, subject: str | None, built: bool) -> str:
        """Why a trend phrase was not applied."""
        target = getattr(self, "_curve_target", None)
        domain = self.detected_domain or "generic"
        if not built:
            made = "builds none" if target is None else "built none from this sentence"
            return (f"a trend needs an outcome curve, and the {domain} template {made}; "
                    f"declare outcome_curves in a schema")
        where = f"{target[0]}.{target[1]}" if target is not None else "the outcome curve"
        if subject is not None:
            return f"{subject!r} is not {where}, the only curve this template builds"
        return f"no reading for {phrase!r}"

    _GROWTH_PERCENT_REASON = (
        "a growth percentage of 100% or less may be per period or overall, so the sentence path "
        "does not apply it; state the start and end values (\"from $50k in January to $75k in "
        "December\"), a multiplier (\"grows 1.5x\"), or declare outcome_curves in a schema")

    _PERIOD = r"(?:day|week|month|quarter|year)"
    _CADENCE_AFTER = re.compile(rf"\s+(?:(?:per|a|an|each|every)\s+{_PERIOD}|{_PERIOD}[\s-]+over[\s-]+{_PERIOD}"
                                rf"|daily|weekly|monthly|quarterly|yearly|annually)\b")

    def _record_growth_percentages(self, story: str) -> None:
        """"MRR grows 50%": a growth percentage no other claim applied, with why it was not.

        The cadence after the percentage ("each month", "month over month")
        is part of the refused phrase.
        """
        text = lowered(story)
        for match in _GROWTH_PERCENT_RE.finditer(text):
            if self._ledger.overlaps(match.span()):
                continue
            cadence = self._CADENCE_AFTER.match(text, match.end())
            end = cadence.end() if cadence is not None and not self._ledger.overlaps(cadence.span()) else match.end()
            span = through_measures_before(text, (match.start(), end))
            self._ledger.record(Claim(text=story[span[0]:span[1]], span=span, kind="target",
                                      status="not_honored", reason=self._GROWTH_PERCENT_REASON))

    def _record_year_claim(self, story: str, schema: "SchemaConfig") -> None:
        """A named year is honoured when a curve or a rate anchor is dated by it."""
        match = self._explicit_year_match(story)
        if match is None or self._ledger.overlaps(match.span()):
            return
        year = match.group(1)
        # A date written as 2024-01 or 2024/01/15 is one period claim.
        figure = self._enclosing_figure(story, match.start())
        span = figure.span() if figure is not None and figure.start() == match.start() else match.span()
        used = any((c.start_date or "").startswith(f"{year}-") for c in schema.outcome_curves or []) or any(
            str(p.get("period", "")).startswith(f"{year}-")
            for rc in schema.rate_curves or [] for p in rc.rate_points or [])
        self._ledger.record(Claim(
            text=story[span[0]:span[1]], span=span, kind="period",
            status="honored" if used else "not_honored",
            declaration=f"curves dated {year}" if used else None, stated=int(year),
            reason=None if used else "no declaration is dated by the year, so table dates keep "
                                     "their template ranges",
        ))

    def _record_unsupported_mentions(self, story: str, schema: "SchemaConfig") -> None:
        for label, match in self._unsupported_declaration_matches(story, schema):
            self._ledger.record(Claim(
                text=match.group(0), span=match.span(), kind="unrecognized", status="not_honored",
                reason=f"the parser cannot declare {label} from a sentence",
            ))

    def _record_missing_entities(self, story: str, schema: "SchemaConfig") -> None:
        built = ", ".join(t.name for t in schema.tables)
        for entity in self._missing_entities(story, schema):
            span = locate(story, entity) or (0, 0)
            if span[1] > span[0] and self._ledger.covers(span):
                continue
            self._ledger.record(Claim(
                text=story[span[0]:span[1]] or entity, span=span, kind="unrecognized",
                status="not_honored", reason=f"no table was built for it (built: {built})",
            ))

    def _record_unhandled_fragments(self, story: str, schema: "SchemaConfig") -> None:
        """Fragments unhandled_claims reports that no claim already explains.

        A fragment that cannot be found in the sentence as written is left
        out: every figure in it is already an unrecognised claim of its own.
        """
        for fragment in self.unhandled_claims(story, schema):
            span = locate(story, fragment)
            if span is None or self._ledger.overlaps(span):
                continue
            self._ledger.record(Claim(
                text=story[span[0]:span[1]], span=span, kind="unrecognized",
                status="not_honored", reason=UNRECOGNISED_REASON,
            ))

    def _enrich_schema_text_types(self, schema: "SchemaConfig") -> "SchemaConfig":
        """Set the text type of each text column the domain or the column name settles.

        A column the detected domain gives text of its own (``story_text``)
        takes that type, replacing the template's generic one. Any other text
        column without a ``text_type`` takes the one its name unambiguously
        names; a template's own ``text_type`` is never overridden by a name.
        """
        changed = False
        new_columns: Dict[str, list] = {}

        for table in schema.tables:
            updated: list = []
            for col in schema.columns.get(table.name, []):
                text_type = self._column_text_type(table.name, col)
                if text_type is not None:
                    params = dict(col.distribution_params or {}, text_type=text_type)
                    col = col.model_copy(update={"distribution_params": params})
                    changed = True
                updated.append(col)
            new_columns[table.name] = updated

        if not changed:
            return schema

        # Rebuild columns dict on the schema
        try:
            schema = schema.model_copy(update={"columns": new_columns})
        except AttributeError:
            object.__setattr__(schema, "columns", new_columns)
        return schema

    def _column_text_type(self, table: str, col: Column) -> Optional[str]:
        """The text type to stamp on ``table.col``, or None to leave the column as built."""
        from misata.compat import _TEXT_TYPE_HINTS
        from misata.story_text import story_text_type

        if col.type != "text":
            return None
        params = col.distribution_params or {}
        own = story_text_type(self.detected_domain, table, col.name)
        if own is not None:
            return None if params.get("text_type") == own else own
        if "text_type" in params:
            return None
        hints: Dict[str, str] = _TEXT_TYPE_HINTS  # type: ignore[assignment]
        name = col.name.lower().replace(" ", "_")
        if name in hints:
            return hints[name]
        return next((tt for key, tt in hints.items() if key in name), None)

    def detection_report(self) -> "DetectionReport":
        """Return a structured account of what was detected by the most recent ``parse()``.

        Call this *after* :meth:`parse` to preview detected domain, scale, locale,
        and the tables that will be generated — useful for confirmation flows in
        no-code UIs and for explaining ambiguous stories.

        Example::

            >>> parser = StoryParser()
            >>> parser.parse("A fintech with crypto wallets and 5k users")
            >>> print(parser.detection_report().summary())

        Returns:
            DetectionReport (dataclass) with domain, confidence, near misses,
            scale, events, locale, table preview, and warnings.
        """
        confidence = "none"
        if self.detected_domain:
            confidence = "high" if len(self._matched_keywords) >= 2 else "low"

        events = [
            {"type": ev_type, "value": value}
            for ev_type, value in self.temporal_events
        ]

        table_preview: List[Dict[str, Any]] = []
        total_rows = 0
        if self._last_schema is not None:
            for tbl in self._last_schema.tables:
                rows = tbl.row_count or 0
                total_rows += rows
                table_preview.append(
                    {
                        "name": tbl.name,
                        "rows": rows,
                        "columns": len(self._last_schema.get_columns(tbl.name)),
                    }
                )

        return DetectionReport(
            domain=self.detected_domain,
            domain_confidence=confidence,
            matched_keywords=list(self._matched_keywords),
            near_misses={d: list(kws) for d, kws in self._near_misses.items()},
            scale_params=dict(self.scale_params),
            temporal_events=events,
            locale=self.detected_locale,
            table_preview=table_preview,
            total_rows=total_rows,
            warnings=list(self._detection_warnings) + [
                f"not understood: {c.text}" for c in self._ledger.claims() if c.status == "not_honored"
            ],
        )

    def _build_saas_schema(self, story: str, default_rows: int) -> SchemaConfig:
        """Build a SaaS-specific schema."""
        num_users = self.scale_params.get("users", default_rows)
        # An explicit count wins over the ratio: "1,000 subscriptions" yields
        # 1,000, and only an unstated count falls back to users x 1.2.
        num_subscriptions = self.scale_params.get("subscriptions") or int(num_users * 1.2)

        # Define tables
        tables = [
            Table(name="users", row_count=num_users, description="User accounts"),
            Table(
                name="subscriptions",
                row_count=num_subscriptions,
                description="User subscriptions",
            ),
        ]

        # Define columns
        columns = {
            "users": [
                Column(name="user_id", type="int", unique=True, distribution_params={"min": 1, "max": num_users * 2}),
                Column(name="email", type="text", distribution_params={"text_type": "email"}),
                Column(name="name", type="text", distribution_params={"text_type": "name"}),
                Column(
                    name="signup_date",
                    type="date",
                    distribution_params={"start": "2022-01-01", "end": "2024-12-31"},
                ),
                Column(
                    name="country",
                    type="categorical",
                    distribution_params={
                        "choices": ["United States", "United Kingdom", "Canada", "Germany",
                                    "France", "Australia", "India", "Brazil", "Netherlands",
                                    "Sweden", "Spain", "Japan", "Singapore", "Mexico", "Italy"],
                        "probabilities": [0.32, 0.10, 0.07, 0.07, 0.06, 0.05, 0.07,
                                          0.04, 0.03, 0.03, 0.03, 0.04, 0.03, 0.03, 0.03],
                    },
                ),
                Column(name="churned", type="boolean", distribution_params={"probability": 0.15}),
            ],
            "subscriptions": [
                Column(
                    name="subscription_id",
                    type="int",
                    unique=True,
                    distribution_params={"min": 1, "max": num_subscriptions * 2},
                ),
                Column(name="user_id", type="foreign_key", distribution_params={}),
                Column(
                    name="plan",
                    type="categorical",
                    distribution_params={
                        # Real SaaS freemium: large free tier, tapers up to enterprise
                        "choices": ["free", "starter", "pro", "enterprise"],
                        "probabilities": [0.40, 0.30, 0.25, 0.05],
                    },
                ),
                Column(
                    name="start_date",
                    type="date",
                    distribution_params={"start": "2022-01-01", "end": "2024-12-31"},
                ),
                Column(
                    name="mrr",
                    type="float",
                    # Conditional on plan tier — free=$0, paid tiers follow lognormal
                    # matching real SaaS pricing benchmarks (Starter~$49, Pro~$149, Enterprise~$665)
                    distribution_params={
                        "depends_on": "plan",
                        "mapping": {
                            "free":       {"value": 0.0},
                            "starter":    {"distribution": "lognormal", "mu": 3.9, "sigma": 0.25, "min": 9.0,  "decimals": 2},
                            "pro":        {"distribution": "lognormal", "mu": 5.0, "sigma": 0.30, "min": 49.0, "decimals": 2},
                            "enterprise": {"distribution": "lognormal", "mu": 6.5, "sigma": 0.50, "min": 200.0,"decimals": 2},
                        },
                        "default": {"distribution": "lognormal", "mu": 4.6, "sigma": 0.9},
                        "min": 0.0,
                        "decimals": 2,
                    },
                ),
                Column(
                    name="status",
                    type="categorical",
                    distribution_params={
                        # "cancelled" is not drawn: the churn cascade below sets it
                        # on exactly the subscriptions of churned users.
                        "choices": ["active", "paused", "trialing"],
                        "probabilities": [0.83, 0.10, 0.07],
                    },
                ),
                Column(
                    name="billing_cycle",
                    type="categorical",
                    distribution_params={
                        # Annual contracts dominate in healthy SaaS (lower churn)
                        "choices": ["monthly", "annual"],
                        "probabilities": [0.35, 0.65],
                    },
                ),
            ],
        }

        # Define relationships
        relationships = [
            Relationship(
                parent_table="users",
                child_table="subscriptions",
                parent_key="user_id",
                child_key="user_id",
            ),
        ]

        # Subscription status follows churn whether or not a rate was stated:
        # the cascade runs over the finished tables, so it reaches every
        # subscription of every churned user.
        events = [
            ScenarioEvent(
                name="Churn_Cascade",
                table="users",
                column="churned",
                condition="churned == True",
                modifier_type="set",
                modifier_value=True,
                description="Subscriptions of churned users are cancelled",
                propagate_to={"subscriptions": {"status": "cancelled"}},
            )
        ]
        for event_type, value in self.temporal_events:
            if event_type == "growth":
                events.append(
                    ScenarioEvent(
                        name="MRR_Growth",
                        table="subscriptions",
                        column="mrr",
                        condition="start_date > '2023-06-01'",
                        modifier_type="multiply",
                        modifier_value=1 + value,
                        description=f"Growth rate of {value*100:.0f}%",
                    )
                )

        outcome_curve = self._build_absolute_monthly_curve(
            story,
            table="subscriptions",
            column="mrr",
            time_column="start_date",
            avg_transaction_value=150.0,
        )

        return SchemaConfig(
            name="SaaS Dataset",
            description=f"Generated from story: {story}",
            domain="saas",
            tables=tables,
            columns=columns,
            relationships=relationships,
            events=events,
            outcome_curves=[outcome_curve] if outcome_curve else [],
        )

    def _build_ecommerce_schema(self, story: str, default_rows: int) -> SchemaConfig:
        """Build an E-commerce-specific schema."""
        num_customers = self.scale_params.get("users", default_rows)
        num_products = max(50, num_customers // 5)
        num_orders = self.scale_params.get("orders", int(num_customers * 3))
        # A story that names line items gets an order_items table: each order holds
        # several products, priced from the product, and the order total is their sum.
        with_items = bool(re.search(r"order[ _-]?items?|line[ _-]?items?|order lines?|basket items?|cart items?", story.lower()))
        num_items = self.scale_params.get("order_items", int(num_orders * 2.5))

        tables = [
            Table(name="customers", row_count=num_customers),
            Table(name="products",  row_count=num_products),
            Table(name="orders",    row_count=num_orders),
        ]

        columns = {
            "customers": [
                Column(name="customer_id", type="int", unique=True, distribution_params={"min": 1, "max": num_customers * 2}),
                Column(name="email", type="text", unique=True, distribution_params={"text_type": "email"}),
                Column(name="name", type="text", distribution_params={"text_type": "name"}),
                Column(name="signup_date", type="date", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
                Column(name="country", type="categorical", distribution_params={
                    "choices": ["United States", "United Kingdom", "Canada", "Germany",
                                "France", "Australia", "Ireland", "Brazil", "Netherlands",
                                "Sweden", "Spain", "Japan", "Singapore", "Mexico", "Italy"],
                    "probabilities": [0.32, 0.10, 0.07, 0.07, 0.06, 0.05, 0.07,
                                      0.04, 0.03, 0.03, 0.03, 0.04, 0.03, 0.03, 0.03],
                }),
            ],
            "products": [
                Column(name="product_id", type="int", unique=True, distribution_params={"min": 1, "max": num_products + 1}),
                Column(name="name", type="text", distribution_params={"text_type": "product_name"}),
                Column(name="category", type="categorical", distribution_params={
                    "choices": ["electronics", "clothing", "home & garden", "sports", "books", "beauty"],
                    "sampling": "zipf",
                }),
                Column(name="price", type="float", distribution_params={
                    "distribution": "lognormal", "mu": 4.2, "sigma": 1.2, "min": 0.99, "max": 2000.0, "decimals": 2,
                }),
                Column(name="stock_count", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 4.0, "sigma": 1.0, "min": 0, "max": 5000, "decimals": 0,
                }),
                Column(name="rating", type="float", distribution_params={
                    "distribution": "beta", "a": 6.0, "b": 2.0, "min": 1.0, "max": 5.0, "decimals": 1,
                }),
            ],
            "orders": [
                Column(name="order_id",    type="int", unique=True, distribution_params={"min": 1, "max": num_orders * 2}),
                Column(name="customer_id", type="foreign_key"),
                Column(name="product_id",  type="foreign_key"),
                Column(name="quantity", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 0.5, "sigma": 0.6, "min": 1, "max": 20, "decimals": 0,
                }),
                Column(name="order_date", type="date", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
                Column(name="amount", type="float", distribution_params={"min": 1.0, "decimals": 2}),
                Column(name="status", type="categorical", distribution_params={
                    "choices": ["completed", "shipped", "pending", "returned", "cancelled"],
                    "probabilities": [0.72, 0.12, 0.08, 0.05, 0.03],
                }),
                Column(name="payment_method", type="categorical", distribution_params={
                    "choices": ["credit_card", "debit_card", "paypal", "apple_pay", "bank_transfer"],
                    "probabilities": [0.45, 0.25, 0.15, 0.10, 0.05],
                }),
            ],
        }

        relationships = [
            Relationship(parent_table="customers", child_table="orders", parent_key="customer_id", child_key="customer_id"),
            Relationship(parent_table="products",  child_table="orders", parent_key="product_id",  child_key="product_id"),
        ]

        outcome_curve = self._build_absolute_monthly_curve(
            story,
            table="orders",
            column="amount",
            time_column="order_date",
            avg_transaction_value=75.0,
        )

        if with_items:
            tables.append(Table(name="order_items", row_count=num_items))
            columns["orders"] = [c for c in columns["orders"] if c.name not in ("product_id", "quantity")]
            if outcome_curve is None:  # a requested revenue curve keeps the amount; otherwise the order sums its lines
                columns["orders"] = [
                    Column(name="amount", type="float", distribution_params={
                        "rollup": {"from_table": "order_items", "fk": "order_id", "agg": "sum", "column": "line_total"}})
                    if c.name == "amount" else c for c in columns["orders"]
                ]
            columns["order_items"] = [
                Column(name="order_item_id", type="int", unique=True, distribution_params={"min": 1, "max": num_items + 1}),
                # Baskets vary but stay basket-sized: the default product-like
                # skew (sigma 1.1) put 80 lines on one order of 6,000.
                Column(name="order_id",   type="foreign_key", distribution_params={"popularity_sigma": 0.4}),
                Column(name="product_id", type="foreign_key"),
                Column(name="quantity", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 0.2, "sigma": 0.5, "min": 1, "max": 10, "decimals": 0,
                }),
                Column(name="unit_price", type="float", distribution_params={"formula": "@products.price"}),
                Column(name="line_total", type="float", distribution_params={"formula": "quantity * unit_price"}),
            ]
            relationships = [
                Relationship(parent_table="customers", child_table="orders",      parent_key="customer_id", child_key="customer_id"),
                Relationship(parent_table="orders",    child_table="order_items", parent_key="order_id",    child_key="order_id", min_children=1),
                Relationship(parent_table="products",  child_table="order_items", parent_key="product_id",  child_key="product_id"),
            ]

        return SchemaConfig(
            name="E-commerce Dataset",
            description=f"Generated from story: {story}",
            domain="ecommerce",
            tables=tables,
            columns=columns,
            relationships=relationships,
            events=[],
            outcome_curves=[outcome_curve] if outcome_curve else [],
        )

    def _build_pharma_schema(self, story: str, default_rows: int) -> SchemaConfig:
        """Build a fully interconnected pharma CRO (contract research org).

        This is the flagship enterprise-simulation schema: a complete company whose numbers
        reconcile end to end. ``timesheets.billed_usd = hours * @employees.hourly_rate``
        (cross-table formula), ``projects.revenue_usd = sum(timesheets.billed_usd)`` and
        ``projects.total_hours = sum(timesheets.hours)`` (roll-ups), timesheet dates fall
        within each project's window (``relative_to``), and no employee logs more than 24h
        on a day (capacity ``sum_limit``). Run a JOIN and the totals add up.
        """
        num_timesheets = default_rows
        num_clients = self.scale_params.get("clients", max(3, default_rows // 250))
        num_projects = self.scale_params.get("projects", max(2, default_rows // 100))
        num_employees = self.scale_params.get(
            "employees", self.scale_params.get("users", max(5, default_rows // 40))
        )

        daily_cap = Constraint(
            name="max_daily_hours", type="sum_limit", column="hours",
            group_by=["employee_id", "date"], value=24, action="cap",
        )

        tables = [
            Table(name="clients", row_count=num_clients),
            Table(name="employees", row_count=num_employees),
            Table(name="research_projects", row_count=num_projects),
            Table(name="timesheets", row_count=num_timesheets, constraints=[daily_cap]),
        ]

        columns = {
            "clients": [
                Column(name="client_id", type="int", unique=True,
                       distribution_params={"min": 1, "max": num_clients + 1}),
                Column(name="company", type="text", distribution_params={"text_type": "company"}),
                Column(name="country", type="text", distribution_params={"text_type": "country"}),
            ],
            "employees": [
                Column(name="employee_id", type="int", unique=True,
                       distribution_params={"min": 1, "max": num_employees + 1}),
                Column(name="name", type="text", distribution_params={"text_type": "name"}),
                Column(name="role", type="categorical", distribution_params={
                    "choices": ["Research Associate", "Clinical Scientist",
                                "Biostatistician", "Project Manager", "Regulatory Affairs"],
                    "probabilities": [0.35, 0.25, 0.15, 0.15, 0.10]}),
                Column(name="hire_date", type="date",
                       distribution_params={"start": "2018-01-01", "end": "2023-06-30"}),
                Column(name="hourly_rate", type="float", distribution_params={
                    "distribution": "normal", "mean": 95, "std": 30,
                    "min": 45, "max": 250, "decimals": 2}),
            ],
            "research_projects": [
                Column(name="project_id", type="int", unique=True,
                       distribution_params={"min": 1, "max": num_projects + 1}),
                Column(name="client_id", type="foreign_key", distribution_params={}),
                Column(name="project_name", type="text",
                       distribution_params={"text_type": "research_project_name"}),
                Column(name="phase", type="categorical", distribution_params={
                    "choices": ["Phase I", "Phase II", "Phase III", "Phase IV"],
                    "probabilities": [0.3, 0.3, 0.25, 0.15]}),
                Column(name="start_date", type="date",
                       distribution_params={"start": "2022-01-01", "end": "2024-01-01"}),
                Column(name="status", type="categorical", distribution_params={
                    "choices": ["planning", "active", "completed", "on-hold"],
                    "probabilities": [0.1, 0.5, 0.3, 0.1]}),
                # Roll-ups: project totals derive from the real timesheet rows.
                Column(name="total_hours", type="float", distribution_params={
                    "rollup": {"from_table": "timesheets", "fk": "project_id",
                               "agg": "sum", "column": "hours"}}),
                Column(name="revenue_usd", type="float", distribution_params={
                    "rollup": {"from_table": "timesheets", "fk": "project_id",
                               "agg": "sum", "column": "billed_usd"}}),
            ],
            "timesheets": [
                Column(name="entry_id", type="int", unique=True,
                       distribution_params={"min": 1, "max": num_timesheets + 1}),
                Column(name="employee_id", type="foreign_key", distribution_params={}),
                Column(name="project_id", type="foreign_key", distribution_params={}),
                # Dates fall within the project's window, not an unrelated range.
                Column(name="date", type="date", distribution_params={
                    "relative_to": "research_projects.start_date",
                    "min_delta_days": 0, "max_delta_days": 540}),
                Column(name="hours", type="float", distribution_params={
                    "distribution": "normal", "mean": 7.5, "std": 1.5,
                    "min": 0.5, "max": 12.0, "decimals": 1}),
                # Cross-table formula: what we bill the client for this entry.
                Column(name="billed_usd", type="float", distribution_params={
                    "formula": "hours * @employees.hourly_rate"}),
            ],
        }

        relationships = [
            Relationship(parent_table="clients", child_table="research_projects",
                         parent_key="client_id", child_key="client_id"),
            Relationship(parent_table="employees", child_table="timesheets",
                         parent_key="employee_id", child_key="employee_id"),
            Relationship(parent_table="research_projects", child_table="timesheets",
                         parent_key="project_id", child_key="project_id"),
        ]

        outcome_curve = self._build_absolute_monthly_curve(
            story,
            table="timesheets",
            column="hours",
            time_column="date",
            avg_transaction_value=7.5,
        )

        return SchemaConfig(
            name="Pharma CRO Dataset",
            description=f"Generated from story: {story}",
            domain="pharma",
            tables=tables,
            columns=columns,
            relationships=relationships,
            events=[],
            outcome_curves=[outcome_curve] if outcome_curve else [],
        )

    def _build_fintech_schema(self, story: str, default_rows: int) -> SchemaConfig:
        from misata import story_banking as bank

        num_customers = self.scale_params.get("users", default_rows)
        num_transactions = self.scale_params.get("transactions", int(num_customers * 10))
        num_accounts = int(num_customers * 1.3)

        tables = [
            Table(name="customers", row_count=num_customers),
            Table(name="accounts", row_count=num_accounts),
            Table(name="transactions", row_count=num_transactions),
            *bank.posted_tables(),
        ]
        columns = {
            "customers": [
                Column(name="customer_id", type="int", unique=True, distribution_params={"min": 1, "max": num_customers + 1}),
                Column(name="first_name", type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name", type="text", distribution_params={"text_type": "last_name"}),
                Column(name="email", type="text", distribution_params={"text_type": "email"}),
                Column(name="credit_score", type="int", distribution_params={"distribution": "normal", "mean": 680, "std": 80, "min": 300, "max": 850}),
                Column(name="country", type="text", distribution_params={"text_type": "country"}),
                Column(name="created_at", type="datetime", distribution_params={"start": "2015-01-01", "end": "2024-06-30"}),
            ],
            "accounts": bank.account_columns(num_accounts),
            "transactions": bank.transaction_columns(num_transactions),
            **bank.posted_columns(),
        }
        if re.search(r"\b(cpf|aadhaar|ssn|national id|national_id|kyc)\b", story, re.IGNORECASE):
            columns["customers"].insert(
                4,
                Column(name="national_id", type="text", distribution_params={"text_type": "national_id"}),
            )
        outcome_curve = self._build_absolute_monthly_curve(
            story, table="transactions", column="amount", time_column="transaction_date", avg_transaction_value=250.0,
        )
        return SchemaConfig(
            name="Fintech Dataset", description=f"Generated from story: {story}",
            domain="fintech", tables=tables, columns=columns,
            relationships=bank.relationships(), events=[],
            outcome_curves=[outcome_curve] if outcome_curve else [],
            lifecycles=[bank.account_lifecycle()], stock_flows=bank.ledgers(),
            rules=bank.rule_bindings(),
        )

    def _build_healthcare_schema(self, story: str, default_rows: int) -> SchemaConfig:
        from misata import story_healthcare as hospital

        num_patients = self.scale_params.get("users", default_rows)
        # 1 doctor per ~20 patients; cap to avoid absurd doctor counts
        num_doctors = self.scale_params.get("doctors", min(max(10, num_patients // 20), 500))
        num_appointments = int(num_patients * 3)
        num_encounters = int(num_patients * 2)
        num_claims = int(num_encounters * 1.2)

        tables = [
            Table(name="doctors", row_count=num_doctors),
            Table(name="patients", row_count=num_patients),
            Table(name="appointments", row_count=num_appointments),
            Table(name="encounters", row_count=num_encounters),
            Table(name="claims", row_count=num_claims, constraints=hospital.claim_constraints()),
        ]
        columns = {
            "doctors": [
                Column(name="doctor_id", type="int", unique=True, distribution_params={"min": 1, "max": num_doctors + 1}),
                Column(name="first_name", type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name", type="text", distribution_params={"text_type": "last_name"}),
                Column(name="specialty", type="categorical", distribution_params={
                    "choices": ["General Practice", "Cardiology", "Neurology", "Pediatrics", "Oncology", "Orthopedics", "Dermatology", "Psychiatry"],
                    "sampling": "zipf",
                }),
                Column(name="years_experience", type="int", distribution_params={"distribution": "normal", "mean": 12, "std": 7, "min": 1, "max": 40}),
            ],
            "patients": [
                Column(name="patient_id", type="int", unique=True, distribution_params={"min": 1, "max": num_patients + 1}),
                Column(name="first_name", type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name", type="text", distribution_params={"text_type": "last_name"}),
                Column(name="age", type="int", distribution_params={"distribution": "normal", "mean": 45, "std": 18, "min": 1, "max": 100}),
                Column(name="gender", type="categorical", distribution_params={"choices": ["Male", "Female", "Non-binary"], "probabilities": [0.49, 0.49, 0.02]}),
                Column(name="blood_type", type="categorical", distribution_params={
                    "choices": ["O+", "A+", "B+", "AB+", "O-", "A-", "B-", "AB-"],
                    "probabilities": [0.38, 0.34, 0.09, 0.03, 0.07, 0.06, 0.02, 0.01],
                }),
                Column(name="registered_at", type="datetime", distribution_params={"start": "2018-01-01", "end": "2024-12-31"}),
            ],
            "appointments": [
                Column(name="appointment_id", type="int", unique=True, distribution_params={"min": 1, "max": num_appointments + 1}),
                Column(name="patient_id", type="foreign_key"),
                Column(name="doctor_id", type="foreign_key"),
                Column(name="appointment_date", type="date", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
                Column(name="status", type="categorical", distribution_params={
                    "choices": ["completed", "scheduled", "cancelled", "no_show"],
                    "probabilities": [0.70, 0.15, 0.10, 0.05],
                }),
                Column(name="duration_minutes", type="int", distribution_params={"distribution": "normal", "mean": 25, "std": 10, "min": 5, "max": 90}),
                Column(name="type", type="categorical", distribution_params={
                    "choices": ["in-person", "telehealth", "follow-up", "emergency"],
                    "probabilities": [0.55, 0.25, 0.15, 0.05],
                }),
            ],
            "encounters": hospital.encounter_columns(num_encounters),
            "claims": hospital.claim_columns(num_claims),
        }
        outcome_curve = self._build_absolute_monthly_curve(
            story, table="appointments", column="duration_minutes", time_column="appointment_date", avg_transaction_value=25.0,
        )
        return SchemaConfig(
            name="Healthcare Dataset", description=f"Generated from story: {story}",
            domain="healthcare", tables=tables, columns=columns,
            relationships=hospital.relationships(), events=[],
            outcome_curves=[outcome_curve] if outcome_curve else [],
            lifecycles=[hospital.encounter_lifecycle()], rules=hospital.rule_bindings(),
        )

    def _build_marketplace_schema(self, story: str, default_rows: int) -> SchemaConfig:
        num_users = self.scale_params.get("users", default_rows)
        num_sellers = self.scale_params.get("sellers", max(10, num_users // 5))
        num_listings = int(num_sellers * 8)
        num_orders = int(num_users * 4)

        tables = [
            Table(name="sellers", row_count=num_sellers),
            Table(name="buyers", row_count=num_users),
            Table(name="listings", row_count=num_listings),
            Table(name="orders", row_count=num_orders),
        ]
        columns = {
            "sellers": [
                Column(name="seller_id", type="int", unique=True, distribution_params={"min": 1, "max": num_sellers + 1}),
                Column(name="name", type="text", distribution_params={"text_type": "name"}),
                Column(name="rating", type="float", distribution_params={"distribution": "beta", "a": 8.0, "b": 2.0, "min": 1.0, "max": 5.0, "decimals": 1}),
                Column(name="total_sales", type="int", distribution_params={"distribution": "lognormal", "mu": 3.5, "sigma": 1.2, "min": 0}),
                Column(name="joined_at", type="datetime", distribution_params={"start": "2019-01-01", "end": "2024-12-31"}),
                Column(name="verified", type="boolean", distribution_params={"probability": 0.65}),
            ],
            "buyers": [
                Column(name="buyer_id", type="int", unique=True, distribution_params={"min": 1, "max": num_users + 1}),
                Column(name="name", type="text", distribution_params={"text_type": "name"}),
                Column(name="email", type="text", distribution_params={"text_type": "email"}),
                Column(name="joined_at", type="datetime", distribution_params={"start": "2020-01-01", "end": "2024-12-31"}),
                Column(name="country", type="text", distribution_params={"text_type": "country"}),
            ],
            "listings": [
                Column(name="listing_id", type="int", unique=True, distribution_params={"min": 1, "max": num_listings + 1}),
                Column(name="seller_id", type="foreign_key"),
                Column(name="title", type="text", distribution_params={"text_type": "product_name"}),
                Column(name="category", type="categorical", distribution_params={
                    "choices": ["electronics", "clothing", "home", "sports", "books", "beauty"],
                    "sampling": "zipf",
                }),
                Column(name="price", type="float", distribution_params={
                    "distribution": "lognormal", "mu": 4.5, "sigma": 1.5, "min": 0.99, "max": 50000, "decimals": 2,
                }),
                Column(name="status", type="categorical", distribution_params={
                    "choices": ["active", "sold", "paused", "removed"],
                    "probabilities": [0.60, 0.25, 0.10, 0.05],
                }),
                Column(name="created_at", type="datetime", distribution_params={"start": "2021-01-01", "end": "2024-12-31"}),
            ],
            "orders": [
                Column(name="order_id", type="int", unique=True, distribution_params={"min": 1, "max": num_orders + 1}),
                Column(name="buyer_id", type="foreign_key"),
                Column(name="listing_id", type="foreign_key"),
                Column(name="amount", type="float", distribution_params={
                    "distribution": "lognormal", "mu": 4.5, "sigma": 1.2, "min": 0.99, "max": 50000, "decimals": 2,
                }),
                Column(name="status", type="categorical", distribution_params={
                    "choices": ["completed", "shipped", "pending", "refunded", "cancelled"],
                    "probabilities": [0.65, 0.15, 0.10, 0.06, 0.04],
                }),
                Column(name="ordered_at", type="datetime", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
            ],
        }
        relationships = [
            Relationship(parent_table="sellers", child_table="listings", parent_key="seller_id", child_key="seller_id"),
            Relationship(parent_table="buyers", child_table="orders", parent_key="buyer_id", child_key="buyer_id"),
            Relationship(parent_table="listings", child_table="orders", parent_key="listing_id", child_key="listing_id"),
        ]
        outcome_curve = self._build_absolute_monthly_curve(
            story, table="orders", column="amount", time_column="ordered_at", avg_transaction_value=85.0,
        )
        return SchemaConfig(
            name="Marketplace Dataset", description=f"Generated from story: {story}",
            domain="marketplace", tables=tables, columns=columns,
            relationships=relationships, events=[],
            outcome_curves=[outcome_curve] if outcome_curve else [],
        )

    def _build_logistics_schema(self, story: str, default_rows: int) -> SchemaConfig:
        num_drivers = max(10, self.scale_params.get("users", default_rows // 50))
        num_vehicles = int(num_drivers * 1.2)
        num_shipments = self.scale_params.get("orders", default_rows)
        num_routes = max(5, num_drivers * 3)

        tables = [
            Table(name="drivers", row_count=num_drivers),
            Table(name="vehicles", row_count=num_vehicles),
            Table(name="routes", row_count=num_routes),
            Table(name="shipments", row_count=num_shipments),
        ]
        columns = {
            "drivers": [
                Column(name="driver_id", type="int", unique=True, distribution_params={"min": 1, "max": num_drivers + 1}),
                Column(name="first_name", type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name", type="text", distribution_params={"text_type": "last_name"}),
                Column(name="license_class", type="categorical", distribution_params={
                    "choices": ["A", "B", "C", "CDL"],
                    "probabilities": [0.15, 0.45, 0.30, 0.10],
                }),
                Column(name="years_experience", type="int", distribution_params={"distribution": "lognormal", "mu": 2.0, "sigma": 0.8, "min": 0, "max": 40}),
                Column(name="status", type="categorical", distribution_params={
                    "choices": ["active", "on_leave", "inactive"],
                    "probabilities": [0.80, 0.12, 0.08],
                }),
            ],
            "vehicles": [
                Column(name="vehicle_id", type="int", unique=True, distribution_params={"min": 1, "max": num_vehicles + 1}),
                Column(name="driver_id", type="foreign_key"),
                Column(name="vehicle_type", type="categorical", distribution_params={
                    "choices": ["van", "truck", "semi", "motorcycle", "cargo_bike"],
                    "sampling": "zipf",
                }),
                # Payload follows the vehicle: a cargo bike carries ~150 kg, a
                # van about a tonne, a truck several, a semi over twenty.
                Column(name="capacity_kg", type="float", distribution_params={
                    "depends_on": "vehicle_type",
                    "mapping": {
                        "cargo_bike": {"distribution": "lognormal", "mu": 5.0, "sigma": 0.25, "min": 50, "max": 300, "decimals": 0},
                        "motorcycle": {"distribution": "lognormal", "mu": 4.1, "sigma": 0.4, "min": 20, "max": 200, "decimals": 0},
                        "van": {"distribution": "lognormal", "mu": 7.1, "sigma": 0.35, "min": 500, "max": 4000, "decimals": 0},
                        "truck": {"distribution": "lognormal", "mu": 9.0, "sigma": 0.4, "min": 3000, "max": 20000, "decimals": 0},
                        "semi": {"distribution": "lognormal", "mu": 10.0, "sigma": 0.15, "min": 15000, "max": 40000, "decimals": 0},
                    },
                    "default": {"distribution": "lognormal", "mu": 7.1, "sigma": 0.35, "decimals": 0},
                }),
                Column(name="year", type="int", distribution_params={"distribution": "normal", "mean": 2019, "std": 3, "min": 2010, "max": 2024}),
                Column(name="status", type="categorical", distribution_params={
                    "choices": ["available", "in_use", "maintenance"],
                    "probabilities": [0.50, 0.40, 0.10],
                }),
            ],
            "routes": [
                Column(name="route_id", type="int", unique=True, distribution_params={"min": 1, "max": num_routes + 1}),
                Column(name="origin_city", type="text", distribution_params={"text_type": "city"}),
                Column(name="destination_city", type="text", distribution_params={"text_type": "city"}),
                Column(name="distance_km", type="float", distribution_params={"distribution": "lognormal", "mu": 5.0, "sigma": 1.0, "min": 5, "decimals": 1}),
                Column(name="estimated_hours", type="float", distribution_params={"distribution": "lognormal", "mu": 1.8, "sigma": 0.6, "min": 0.5, "max": 16.0, "decimals": 1}),
            ],
            "shipments": [
                Column(name="shipment_id", type="int", unique=True, distribution_params={"min": 1, "max": num_shipments + 1}),
                Column(name="driver_id", type="foreign_key"),
                Column(name="route_id", type="foreign_key"),
                Column(name="weight_kg", type="float", distribution_params={"distribution": "lognormal", "mu": 3.0, "sigma": 1.0, "min": 0.1, "decimals": 1}),
                Column(name="status", type="categorical", distribution_params={
                    "choices": ["delivered", "in_transit", "pending", "failed", "returned"],
                    "probabilities": [0.70, 0.15, 0.08, 0.04, 0.03],
                }),
                Column(name="shipped_at", type="datetime", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
                Column(name="delivered_at", type="datetime", distribution_params={
                    "after_column": "shipped_at", "min_delta_days": 1, "max_delta_days": 21,
                    "null_if": {"column": "status", "values": ["pending", "in_transit", "failed", "returned"]},
                }),
                Column(name="cost", type="float", distribution_params={"distribution": "lognormal", "mu": 3.5, "sigma": 0.8, "min": 5.0, "decimals": 2}),
            ],
        }
        relationships = [
            Relationship(parent_table="drivers", child_table="vehicles", parent_key="driver_id", child_key="driver_id"),
            Relationship(parent_table="drivers", child_table="shipments", parent_key="driver_id", child_key="driver_id"),
            Relationship(parent_table="routes", child_table="shipments", parent_key="route_id", child_key="route_id"),
        ]
        outcome_curve = self._build_absolute_monthly_curve(
            story, table="shipments", column="cost", time_column="shipped_at", avg_transaction_value=45.0,
        )
        return SchemaConfig(
            name="Logistics Dataset", description=f"Generated from story: {story}",
            domain="logistics", tables=tables, columns=columns,
            relationships=relationships, events=[],
            outcome_curves=[outcome_curve] if outcome_curve else [],
        )

    def _build_hr_schema(self, story: str, default_rows: int) -> SchemaConfig:
        """Build an HR / workforce schema."""
        num_employees   = self.scale_params.get("users", default_rows)
        # Real companies have 5-20 departments regardless of headcount
        num_departments = min(max(5, num_employees // 50), 20)
        num_payroll     = int(num_employees * 12)  # ~12 pay periods per employee

        tables = [
            Table(name="departments", row_count=num_departments),
            Table(name="employees",   row_count=num_employees),
            Table(name="payroll",     row_count=num_payroll),
        ]
        columns = {
            "departments": [
                Column(name="department_id", type="int", unique=True, distribution_params={"min": 1, "max": num_departments + 1}),
                Column(name="name", type="categorical", distribution_params={
                    "choices": ["Engineering", "Product", "Design", "Sales", "Marketing", "HR", "Finance", "Operations", "Legal", "Support"],
                    "sampling": "zipf",
                }),
                Column(name="headcount_budget", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 2.8, "sigma": 0.8, "min": 2, "decimals": 0,
                }),
                Column(name="location", type="categorical", distribution_params={
                    "choices": ["Remote", "New York", "San Francisco", "Austin", "London", "Berlin", "Singapore"],
                    "probabilities": [0.35, 0.18, 0.15, 0.10, 0.10, 0.07, 0.05],
                }),
            ],
            "employees": [
                Column(name="employee_id", type="int", unique=True, distribution_params={"min": 1, "max": num_employees + 1}),
                Column(name="first_name", type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name",  type="text", distribution_params={"text_type": "last_name"}),
                Column(name="email",          type="text", distribution_params={"text_type": "email"}),
                Column(name="date_of_birth", type="date", distribution_params={"start": "1960-01-01", "end": "2000-12-31"}),
                Column(name="department_id", type="foreign_key"),
                Column(name="role", type="categorical", distribution_params={
                    "choices": ["Individual Contributor", "Senior IC", "Staff", "Manager", "Director", "VP", "C-Level"],
                    "probabilities": [0.35, 0.25, 0.15, 0.13, 0.07, 0.04, 0.01],
                }),
                Column(name="salary", type="float", distribution_params={
                    # Conditional on seniority — role drives salary tier
                    "depends_on": "role",
                    "mapping": {
                        "Individual Contributor": {"distribution": "lognormal", "mu": 11.0, "sigma": 0.25, "min": 45000,  "decimals": 0},
                        "Senior IC":              {"distribution": "lognormal", "mu": 11.4, "sigma": 0.20, "min": 90000,  "decimals": 0},
                        "Staff":                  {"distribution": "lognormal", "mu": 11.7, "sigma": 0.20, "min": 130000, "decimals": 0},
                        "Manager":                {"distribution": "lognormal", "mu": 11.6, "sigma": 0.25, "min": 100000, "decimals": 0},
                        "Director":               {"distribution": "lognormal", "mu": 11.9, "sigma": 0.25, "min": 140000, "decimals": 0},
                        "VP":                     {"distribution": "lognormal", "mu": 12.2, "sigma": 0.30, "min": 200000, "decimals": 0},
                        "C-Level":                {"distribution": "lognormal", "mu": 12.7, "sigma": 0.40, "min": 300000, "decimals": 0},
                    },
                    "default": {"distribution": "lognormal", "mu": 11.2, "sigma": 0.30},
                    "decimals": 0,
                }),
                Column(name="hire_date", type="date", distribution_params={
                    "after_column": "date_of_birth", "min_delta_days": 6570, "max_delta_days": 18250,
                }),
                Column(name="tenure_years", type="float", distribution_params={
                    "date_diff_to": "hire_date", "decimals": 1, "max": 40.0,
                }),
                Column(name="status", type="categorical", distribution_params={
                    "choices": ["active", "on_leave", "terminated"],
                    "probabilities": [0.88, 0.05, 0.07],
                }),
                Column(name="performance_score", type="float", distribution_params={
                    # Real performance distributions: most cluster around 3, few at extremes
                    "distribution": "beta", "a": 5.0, "b": 2.0, "min": 1.0, "max": 5.0, "decimals": 1,
                }),
            ],
            "payroll": [
                Column(name="payroll_id",  type="int", unique=True, distribution_params={"min": 1, "max": num_payroll + 1}),
                Column(name="employee_id", type="foreign_key"),
                Column(name="period_start", type="date", distribution_params={"start": "2023-01-01", "end": "2024-12-31"}),
                Column(name="gross_pay", type="float", distribution_params={
                    # Monthly pay: median ~$5k (ln(5000)≈8.5); sigma gives realistic spread
                    "distribution": "lognormal", "mu": 8.5, "sigma": 0.5, "min": 1200.0, "decimals": 2,
                }),
                # The effective rate is 18-40%, most often near 25%; the run
                # withholds that share of its gross pay and pays the rest.
                Column(name="tax_rate", type="float", distribution_params={
                    "distribution": "beta", "a": 3.0, "b": 7.0, "min": 0.18, "max": 0.40, "decimals": 4,
                }),
                Column(name="tax_withheld", type="float", distribution_params={
                    "formula": "round(gross_pay * tax_rate, 2)",
                }),
                Column(name="net_pay", type="float", distribution_params={
                    "formula": "round(gross_pay - tax_withheld, 2)",
                }),
                Column(name="pay_type", type="categorical", distribution_params={
                    "choices": ["regular", "overtime", "bonus", "commission"],
                    "probabilities": [0.78, 0.10, 0.08, 0.04],
                }),
            ],
        }
        relationships = [
            Relationship(parent_table="departments", child_table="employees",
                         parent_key="department_id", child_key="department_id"),
            # An employee is paid from their hire date on, and every
            # employee has at least one payroll run.
            Relationship(parent_table="employees", child_table="payroll",
                         parent_key="employee_id", child_key="employee_id",
                         parent_time="hire_date", child_time="period_start", min_children=1),
        ]
        outcome_curve = self._build_absolute_monthly_curve(
            story, table="payroll", column="gross_pay", time_column="period_start", avg_transaction_value=6000.0,
        )
        return SchemaConfig(
            name="HR Dataset", description=f"Generated from story: {story}",
            domain="hr", tables=tables, columns=columns,
            relationships=relationships, events=[],
            outcome_curves=[outcome_curve] if outcome_curve else [],
        )

    def _build_realestate_schema(self, story: str, default_rows: int) -> SchemaConfig:
        """Build a real estate schema: agents, properties, transactions."""
        num_properties   = self.scale_params.get("properties", self.scale_params.get("users", default_rows))
        # Each agent handles ~15-25 listings; cap agents at a sensible number
        num_agents       = self.scale_params.get("agents", min(max(10, num_properties // 20), 500))
        num_transactions = max(1, int(num_properties * 0.6))  # ~60% of listings close

        tables = [
            Table(name="agents",       row_count=num_agents),
            Table(name="properties",   row_count=num_properties),
            Table(name="transactions", row_count=num_transactions),
        ]
        columns = {
            "agents": [
                Column(name="agent_id",         type="int",  unique=True, distribution_params={"min": 1, "max": num_agents + 1}),
                Column(name="first_name",        type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name",         type="text", distribution_params={"text_type": "last_name"}),
                Column(name="email",             type="text", distribution_params={"text_type": "email"}),
                Column(name="years_experience",  type="int",  distribution_params={
                    "distribution": "lognormal", "mu": 1.8, "sigma": 0.9, "min": 1, "max": 40, "decimals": 0,
                }),
                Column(name="rating",            type="float", distribution_params={
                    # Agents who survive are rated high — right-skewed toward 5
                    "distribution": "beta", "a": 8.0, "b": 2.0, "min": 1.0, "max": 5.0, "decimals": 1,
                }),
                Column(name="total_sales",       type="int", distribution_params={
                    "distribution": "lognormal", "mu": 3.2, "sigma": 1.1, "min": 0, "decimals": 0,
                }),
                Column(name="agency", type="categorical", distribution_params={
                    "choices": ["Coldwell Banker", "RE/MAX", "Keller Williams", "Century 21", "eXp Realty", "Independent"],
                    "probabilities": [0.20, 0.18, 0.17, 0.15, 0.12, 0.18],
                }),
            ],
            "properties": [
                Column(name="property_id",  type="int",  unique=True, distribution_params={"min": 1, "max": num_properties + 1}),
                Column(name="agent_id",     type="foreign_key"),
                Column(name="property_type", type="categorical", distribution_params={
                    "choices": ["single_family", "condo", "townhouse", "multi_family", "land"],
                    "probabilities": [0.52, 0.25, 0.13, 0.07, 0.03],
                }),
                Column(name="bedrooms", type="int", distribution_params={
                    "choices": [1, 2, 3, 4, 5, 6],
                    "probabilities": [0.08, 0.22, 0.38, 0.22, 0.07, 0.03],
                }),
                Column(name="bathrooms", type="float", distribution_params={
                    "choices": [1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0],
                    "probabilities": [0.10, 0.12, 0.35, 0.18, 0.15, 0.06, 0.04],
                }),
                Column(name="sqft", type="int", distribution_params={
                    # Real US home size: median ~1900 sqft, right-skewed
                    "distribution": "lognormal", "mu": 7.6, "sigma": 0.4, "min": 400, "decimals": 0,
                }),
                Column(name="list_price", type="float", distribution_params={
                    # US median home ~$410k, heavy right tail
                    "distribution": "lognormal", "mu": 12.9, "sigma": 0.7, "min": 50000, "decimals": 0,
                }),
                Column(name="city", type="text", distribution_params={"text_type": "city"}),
                Column(name="state", type="categorical", distribution_params={
                    "choices": ["California", "Texas", "Florida", "New York", "Illinois",
                                "Pennsylvania", "Ohio", "Georgia", "North Carolina", "Michigan",
                                "New Jersey", "Virginia", "Washington", "Arizona", "Colorado"],
                    "probabilities": [0.15, 0.12, 0.08, 0.08, 0.06, 0.06, 0.06, 0.06,
                                      0.05, 0.05, 0.05, 0.04, 0.04, 0.03, 0.07],
                }),
                Column(name="listed_date", type="date", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
                Column(name="status", type="categorical", distribution_params={
                    "choices": ["active", "pending", "sold", "withdrawn", "expired"],
                    "probabilities": [0.25, 0.12, 0.48, 0.09, 0.06],
                }),
            ],
            "transactions": [
                Column(name="transaction_id", type="int", unique=True, distribution_params={"min": 1, "max": num_transactions + 1}),
                Column(name="property_id",    type="foreign_key"),
                Column(name="sale_price",     type="float", distribution_params={
                    # Sale price slightly below/above list price — lognormal, median ~$400k
                    "distribution": "lognormal", "mu": 12.9, "sigma": 0.65, "min": 50000, "decimals": 0,
                }),
                Column(name="days_on_market", type="int", distribution_params={
                    # Real US DOM: median ~23 days, right-skewed
                    "distribution": "lognormal", "mu": 3.1, "sigma": 0.9, "min": 1, "max": 500, "decimals": 0,
                }),
                Column(name="close_date", type="date", distribution_params={"start": "2022-01-01", "end": "2025-01-31"}),
                Column(name="commission_pct", type="float", distribution_params={
                    # Typical agent commission: 2.5-3% per side
                    "distribution": "beta", "a": 5.0, "b": 3.0, "min": 0.02, "max": 0.04, "decimals": 4,
                }),
                Column(name="financing_type", type="categorical", distribution_params={
                    "choices": ["conventional", "FHA", "VA", "cash", "jumbo"],
                    "probabilities": [0.48, 0.18, 0.12, 0.15, 0.07],
                }),
            ],
        }
        relationships = [
            Relationship(parent_table="agents",     child_table="properties",   parent_key="agent_id",    child_key="agent_id"),
            Relationship(parent_table="properties", child_table="transactions", parent_key="property_id", child_key="property_id"),
        ]
        outcome_curve = self._build_absolute_monthly_curve(
            story, table="transactions", column="sale_price", time_column="close_date", avg_transaction_value=420000.0,
        )
        return SchemaConfig(
            name="Real Estate Dataset", description=f"Generated from story: {story}",
            domain="realestate", tables=tables, columns=columns,
            relationships=relationships, events=[],
            outcome_curves=[outcome_curve] if outcome_curve else [],
        )

    def _build_social_schema(self, story: str, default_rows: int) -> SchemaConfig:
        """Build a social media / creator-economy schema.

        Tables: users, posts, follows, reactions, comments.
        Follower counts follow a power-law (Pareto) — a small number of
        accounts capture most of the reach, matching real platform data.
        """
        num_users    = self.scale_params.get("users", default_rows)
        # Posts: ~3-5 per active user; reactions: ~20 per post; comments: ~4 per post
        num_posts     = int(num_users * 4)
        num_follows   = int(num_users * 15)   # avg 15 follow edges per account
        num_reactions = int(num_posts * 20)
        num_comments  = int(num_posts * 4)

        tables = [
            Table(name="users",     row_count=num_users),
            Table(name="posts",     row_count=num_posts),
            Table(name="follows",   row_count=num_follows),
            Table(name="reactions", row_count=num_reactions),
            Table(name="comments",  row_count=num_comments),
        ]
        columns = {
            "users": [
                Column(name="user_id",    type="int",  unique=True, distribution_params={"min": 1, "max": num_users + 1}),
                Column(name="username",   type="text", distribution_params={"text_type": "username"}),
                Column(name="display_name", type="text", distribution_params={"text_type": "name"}),
                Column(name="email",      type="text", distribution_params={"text_type": "email"}),
                Column(name="bio",        type="text", distribution_params={"text_type": "bio"}),
                Column(name="account_type", type="categorical", distribution_params={
                    "choices": ["personal", "creator", "brand", "business"],
                    "probabilities": [0.70, 0.18, 0.07, 0.05],
                }),
                Column(name="follower_count", type="int", distribution_params={
                    # Power-law approximated with lognormal: median ~250, tail reaches millions
                    "distribution": "lognormal", "mu": 5.5, "sigma": 2.5, "min": 10, "max": 50_000_000, "decimals": 0,
                }),
                Column(name="following_count", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 5.5, "sigma": 1.2, "min": 0, "max": 5000, "decimals": 0,
                }),
                Column(name="post_count", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 3.5, "sigma": 1.5, "min": 0, "max": 50_000, "decimals": 0,
                }),
                Column(name="verified", type="boolean", distribution_params={"probability": 0.03}),
                Column(name="joined_date", type="date", distribution_params={"start": "2018-01-01", "end": "2024-12-31"}),
                Column(name="is_active", type="boolean", distribution_params={"probability": 0.78}),
            ],
            "posts": [
                Column(name="post_id",    type="int", unique=True, distribution_params={"min": 1, "max": num_posts + 1}),
                Column(name="user_id",    type="foreign_key"),
                Column(name="content_type", type="categorical", distribution_params={
                    "choices": ["photo", "video", "reel", "story", "text", "carousel"],
                    "probabilities": [0.35, 0.25, 0.18, 0.12, 0.06, 0.04],
                }),
                Column(name="caption",    type="text", distribution_params={"text_type": "caption"}),
                Column(name="like_count", type="int", distribution_params={
                    # Engagement follows a power-law relative to account size
                    "distribution": "lognormal", "mu": 3.8, "sigma": 2.0, "min": 0, "decimals": 0,
                }),
                Column(name="comment_count", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 2.0, "sigma": 1.8, "min": 0, "decimals": 0,
                }),
                Column(name="share_count", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 1.2, "sigma": 1.6, "min": 0, "decimals": 0,
                }),
                Column(name="view_count", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 5.5, "sigma": 2.2, "min": 0, "decimals": 0,
                }),
                Column(name="engagement_rate", type="float", distribution_params={
                    # Real average engagement: 1-5% for most creators
                    "distribution": "beta", "a": 1.5, "b": 20.0, "min": 0.001, "max": 0.30, "decimals": 4,
                }),
                Column(name="hashtag_count", type="int", distribution_params={
                    "choices": [0, 1, 2, 3, 5, 8, 10, 15, 20, 30],
                    "probabilities": [0.10, 0.08, 0.10, 0.12, 0.15, 0.15, 0.12, 0.10, 0.05, 0.03],
                }),
                Column(name="posted_at",  type="datetime", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
                Column(name="is_sponsored", type="boolean", distribution_params={"probability": 0.06}),
            ],
            "follows": [
                Column(name="follow_id",   type="int", unique=True, distribution_params={"min": 1, "max": num_follows + 1}),
                Column(name="follower_id", type="foreign_key"),
                Column(name="followee_id", type="foreign_key"),
                Column(name="followed_at", type="datetime", distribution_params={"start": "2018-01-01", "end": "2024-12-31"}),
                Column(name="is_mutual",   type="boolean", distribution_params={"probability": 0.42}),
            ],
            "reactions": [
                Column(name="reaction_id", type="int", unique=True, distribution_params={"min": 1, "max": num_reactions + 1}),
                Column(name="post_id",     type="foreign_key"),
                Column(name="user_id",     type="foreign_key"),
                Column(name="reaction_type", type="categorical", distribution_params={
                    "choices": ["like", "love", "haha", "wow", "sad", "angry"],
                    "probabilities": [0.65, 0.18, 0.07, 0.05, 0.03, 0.02],
                }),
                Column(name="reacted_at",  type="datetime", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
            ],
            "comments": [
                Column(name="comment_id", type="int", unique=True, distribution_params={"min": 1, "max": num_comments + 1}),
                Column(name="post_id",    type="foreign_key"),
                Column(name="user_id",    type="foreign_key"),
                # A comment comes within a month of its post, most within a day or two.
                Column(name="commented_at", type="datetime", distribution_params={
                    "relative_to": "posts.posted_at", "min_delta_days": 0, "max_delta_days": 30,
                    "delta_shape": "skewed"}),
                Column(name="body",       type="text", distribution_params={"text_type": "comment_body"}),
                Column(name="like_count", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 1.0, "sigma": 1.5, "min": 0, "decimals": 0,
                }),
                # A reply answers an earlier comment on the same post; the
                # first comment on a post answers the post itself.
                Column(name="parent_comment_id", type="foreign_key", nullable=True),
                Column(name="is_reply",   type="boolean", distribution_params={"formula": "notnull(parent_comment_id)"}),
            ],
        }
        relationships = [
            Relationship(parent_table="users", child_table="posts",
                         parent_key="user_id", child_key="user_id"),
            Relationship(parent_table="users", child_table="follows",
                         parent_key="user_id", child_key="follower_id"),
            Relationship(parent_table="users", child_table="follows",
                         parent_key="user_id", child_key="followee_id"),
            Relationship(parent_table="users", child_table="reactions",
                         parent_key="user_id", child_key="user_id"),
            Relationship(parent_table="users", child_table="comments",
                         parent_key="user_id", child_key="user_id"),
            Relationship(parent_table="posts", child_table="reactions",
                         parent_key="post_id", child_key="post_id"),
            Relationship(parent_table="posts", child_table="comments",
                         parent_key="post_id", child_key="post_id"),
            Relationship(parent_table="comments", child_table="comments",
                         parent_key="comment_id", child_key="parent_comment_id",
                         partition_by=["post_id"], parent_time="commented_at", child_time="commented_at"),
        ]
        return SchemaConfig(
            name="Social Media Dataset", description=f"Generated from story: {story}",
            domain="social", tables=tables, columns=columns,
            relationships=relationships, events=[],
        )

    def _build_fooddelivery_schema(self, story: str, default_rows: int) -> SchemaConfig:
        num_restaurants = max(20, self.scale_params.get("restaurants", max(50, default_rows // 20)))
        num_customers   = self.scale_params.get("users", default_rows)
        num_couriers    = max(10, num_restaurants // 2)
        num_orders      = self.scale_params.get("orders", default_rows)
        num_items       = self.scale_params.get("order_items", int(num_orders * 2.5))

        tables = [
            Table(name="restaurants",  row_count=num_restaurants),
            Table(name="customers",    row_count=num_customers),
            Table(name="couriers",     row_count=num_couriers),
            # An order that would arrive after the data ends is still on its
            # way, with no delivery time or rating yet.
            Table(name="orders",       row_count=num_orders, constraints=[
                Constraint(name="arriving_after_the_end_is_in_transit", type="when_then",
                           when_column="delivered_at", when_op=">", when_value="2024-12-31T23:59:59",
                           then_column="status", then="set", then_value="in_transit"),
                *[Constraint(name=f"in_transit_has_no_{column}", type="when_then", when_column="status",
                             when_op="==", when_value="in_transit", then_column=column, then="null")
                  for column in ("delivery_minutes", "customer_rating")],
                Constraint(name="delivered_after_placed", type="inequality", column_a="delivered_at",
                           operator=">", column_b="placed_at")]),
            Table(name="order_items",  row_count=num_items),
        ]
        columns = {
            "restaurants": [
                Column(name="restaurant_id", type="int", unique=True, distribution_params={"min": 1, "max": num_restaurants + 1}),
                Column(name="name",          type="text", distribution_params={"text_type": "restaurant_name"}),
                Column(name="cuisine_type",  type="categorical", distribution_params={
                    "choices": ["italian", "chinese", "indian", "mexican", "american", "japanese", "thai", "mediterranean", "korean", "pizza"],
                    "probabilities": [0.13, 0.12, 0.11, 0.10, 0.12, 0.10, 0.09, 0.08, 0.08, 0.07],
                }),
                Column(name="city",          type="text", distribution_params={"text_type": "city"}),
                Column(name="rating",        type="float", distribution_params={"distribution": "beta", "a": 6.0, "b": 2.0, "min": 1.0, "max": 5.0, "decimals": 1}),
                Column(name="delivery_fee",  type="float", distribution_params={"distribution": "lognormal", "mu": 1.5, "sigma": 0.5, "min": 0.99, "max": 9.99, "decimals": 2}),
                Column(name="min_order",     type="float", distribution_params={"distribution": "lognormal", "mu": 2.5, "sigma": 0.4, "min": 5.0, "max": 50.0, "decimals": 2}),
                Column(name="avg_prep_minutes", type="int", distribution_params={"distribution": "normal", "mean": 22, "std": 8, "min": 8, "max": 60}),
                Column(name="is_active",     type="boolean", distribution_params={"probability": 0.90}),
                Column(name="joined_date",   type="date", distribution_params={"start": "2019-01-01", "end": "2024-06-30"}),
            ],
            "customers": [
                Column(name="customer_id",   type="int", unique=True, distribution_params={"min": 1, "max": num_customers + 1}),
                Column(name="first_name",    type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name",     type="text", distribution_params={"text_type": "last_name"}),
                Column(name="email",         type="text", distribution_params={"text_type": "email"}),
                Column(name="city",          type="text", distribution_params={"text_type": "city"}),
                Column(name="signup_date",   type="date", distribution_params={"start": "2020-01-01", "end": "2024-12-31"}),
                Column(name="total_orders",  type="int", distribution_params={"distribution": "lognormal", "mu": 2.5, "sigma": 1.2, "min": 1, "max": 500, "decimals": 0}),
                Column(name="is_premium",    type="boolean", distribution_params={"probability": 0.18}),
            ],
            "couriers": [
                Column(name="courier_id",    type="int", unique=True, distribution_params={"min": 1, "max": num_couriers + 1}),
                Column(name="first_name",    type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name",     type="text", distribution_params={"text_type": "last_name"}),
                Column(name="vehicle_type",  type="categorical", distribution_params={
                    "choices": ["bicycle", "scooter", "motorcycle", "car"],
                    "probabilities": [0.25, 0.35, 0.25, 0.15],
                }),
                Column(name="rating",        type="float", distribution_params={"distribution": "beta", "a": 7.0, "b": 1.5, "min": 1.0, "max": 5.0, "decimals": 2}),
                Column(name="total_deliveries", type="int", distribution_params={"distribution": "lognormal", "mu": 5.5, "sigma": 1.5, "min": 1, "max": 10000, "decimals": 0}),
                Column(name="status",        type="categorical", distribution_params={
                    "choices": ["available", "on_delivery", "offline"],
                    "probabilities": [0.40, 0.45, 0.15],
                }),
                Column(name="joined_date",   type="date", distribution_params={"start": "2020-01-01", "end": "2024-12-31"}),
            ],
            "orders": [
                Column(name="order_id",      type="int", unique=True, distribution_params={"min": 1, "max": num_orders + 1}),
                Column(name="customer_id",   type="foreign_key"),
                Column(name="restaurant_id", type="foreign_key"),
                Column(name="courier_id",    type="foreign_key"),
                Column(name="status",        type="categorical", distribution_params={
                    "choices": ["delivered", "in_transit", "preparing", "cancelled", "refunded"],
                    "probabilities": [0.72, 0.12, 0.08, 0.05, 0.03],
                }),
                # The subtotal is the sum of the order's lines; the tip is a
                # share of it, 0-25% with most tips near 12%.
                Column(name="subtotal",      type="float", distribution_params={"rollup": {
                    "from_table": "order_items", "fk": "order_id", "agg": "sum", "column": "line_total"}}),
                Column(name="delivery_fee",  type="float", distribution_params={"distribution": "lognormal", "mu": 1.5, "sigma": 0.5, "min": 0.99, "max": 9.99, "decimals": 2}),
                Column(name="tip_rate",      type="float", distribution_params={"distribution": "beta", "a": 4.0, "b": 4.0, "min": 0.0, "max": 0.25, "decimals": 3}),
                Column(name="tip_amount",    type="float", distribution_params={"formula": "round(subtotal * tip_rate, 2)"}),
                Column(name="payment_method", type="categorical", distribution_params={
                    "choices": ["credit_card", "debit_card", "paypal", "apple_pay", "google_pay", "cash"],
                    "probabilities": [0.38, 0.25, 0.14, 0.10, 0.09, 0.04],
                }),
                Column(name="placed_at",     type="datetime", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
                # A delivered order arrives its delivery_minutes after it was
                # placed; an order not yet delivered, or never, has neither.
                Column(name="delivery_minutes", type="int", distribution_params={
                    "distribution": "normal", "mean": 38, "std": 12, "min": 15, "max": 120,
                    "null_if": {"column": "status", "values": _UNDELIVERED},
                }),
                Column(name="delivered_at",  type="datetime", distribution_params={
                    "formula": "placed_at + minutes(delivery_minutes)",
                    "null_if": {"column": "status", "values": _UNDELIVERED},
                }),
                # Only an order that reached the customer is rated.
                Column(name="customer_rating", type="float", distribution_params={
                    "distribution": "beta", "a": 5.0, "b": 1.5, "min": 1.0, "max": 5.0, "decimals": 1,
                    "null_if": {"column": "status", "values": _UNDELIVERED},
                }),
            ],
            "order_items": [
                Column(name="item_id",       type="int", unique=True, distribution_params={"min": 1, "max": num_items + 1}),
                # Baskets vary but stay basket-sized.
                Column(name="order_id",      type="foreign_key", distribution_params={"popularity_sigma": 0.4}),
                Column(name="item_name",     type="text", distribution_params={"text_type": "menu_item"}),
                Column(name="category",      type="categorical", distribution_params={
                    "choices": ["main", "side", "drink", "dessert", "starter", "combo"],
                    "probabilities": [0.40, 0.20, 0.18, 0.10, 0.07, 0.05],
                }),
                Column(name="quantity",      type="int", distribution_params={"distribution": "lognormal", "mu": 0.4, "sigma": 0.6, "min": 1, "max": 10, "decimals": 0}),
                Column(name="unit_price",    type="float", distribution_params={"distribution": "lognormal", "mu": 2.3, "sigma": 0.6, "min": 1.5, "max": 60.0, "decimals": 2}),
                Column(name="line_total",    type="float", distribution_params={"formula": "round(quantity * unit_price, 2)"}),
                Column(name="special_instructions", type="boolean", distribution_params={"probability": 0.15}),
            ],
        }
        relationships = [
            Relationship(parent_table="customers",   child_table="orders",      parent_key="customer_id",   child_key="customer_id"),
            Relationship(parent_table="restaurants", child_table="orders",      parent_key="restaurant_id", child_key="restaurant_id"),
            Relationship(parent_table="couriers",    child_table="orders",      parent_key="courier_id",    child_key="courier_id"),
            # Every order has at least one line, so every subtotal is a sum of lines.
            Relationship(parent_table="orders",      child_table="order_items", parent_key="order_id",      child_key="order_id",
                         min_children=1),
        ]
        return SchemaConfig(
            name="Food Delivery Dataset", description=f"Generated from story: {story}",
            domain="fooddelivery", tables=tables, columns=columns,
            relationships=relationships, events=[],
        )

    def _build_edtech_schema(self, story: str, default_rows: int) -> SchemaConfig:
        num_instructors = max(10, self.scale_params.get("instructors", max(20, default_rows // 30)))
        num_courses     = max(20, self.scale_params.get("courses", max(50, default_rows // 10)))
        num_students    = self.scale_params.get("users", default_rows)
        num_enrollments = self.scale_params.get("orders", int(num_students * 2.5))
        num_attempts    = int(num_enrollments * 3)

        tables = [
            Table(name="instructors",  row_count=num_instructors),
            Table(name="courses",      row_count=num_courses),
            Table(name="students",     row_count=num_students),
            Table(name="enrollments",  row_count=num_enrollments),
            Table(name="quiz_attempts", row_count=num_attempts),
        ]
        columns = {
            "instructors": [
                Column(name="instructor_id", type="int", unique=True, distribution_params={"min": 1, "max": num_instructors + 1}),
                Column(name="first_name",    type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name",     type="text", distribution_params={"text_type": "last_name"}),
                Column(name="email",         type="text", distribution_params={"text_type": "email"}),
                Column(name="expertise",     type="categorical", distribution_params={
                    "choices": ["programming", "data_science", "design", "business", "marketing", "photography", "music", "language", "finance", "health"],
                    "probabilities": [0.22, 0.18, 0.12, 0.11, 0.10, 0.07, 0.07, 0.06, 0.05, 0.02],
                }),
                Column(name="rating",        type="float", distribution_params={"distribution": "beta", "a": 7.0, "b": 2.0, "min": 1.0, "max": 5.0, "decimals": 2}),
                Column(name="total_courses",  type="int", distribution_params={"distribution": "lognormal", "mu": 1.8, "sigma": 0.9, "min": 1, "max": 50, "decimals": 0}),
                Column(name="joined_date",    type="date", distribution_params={"start": "2018-01-01", "end": "2023-12-31"}),
            ],
            "courses": [
                Column(name="course_id",    type="int", unique=True, distribution_params={"min": 1, "max": num_courses + 1}),
                Column(name="instructor_id", type="foreign_key"),
                Column(name="title",         type="text", distribution_params={"text_type": "product_name"}),
                Column(name="category",      type="categorical", distribution_params={
                    "choices": ["programming", "data_science", "design", "business", "marketing", "photography", "music", "language", "finance", "health"],
                    "probabilities": [0.22, 0.18, 0.12, 0.11, 0.10, 0.07, 0.07, 0.06, 0.05, 0.02],
                }),
                Column(name="level",         type="categorical", distribution_params={
                    "choices": ["beginner", "intermediate", "advanced", "all_levels"],
                    "probabilities": [0.35, 0.38, 0.18, 0.09],
                }),
                Column(name="price",         type="float", distribution_params={"distribution": "lognormal", "mu": 3.5, "sigma": 0.7, "min": 0.0, "max": 199.99, "decimals": 2}),
                Column(name="duration_hours", type="float", distribution_params={"distribution": "lognormal", "mu": 2.8, "sigma": 0.8, "min": 0.5, "max": 80.0, "decimals": 1}),
                Column(name="num_lessons",    type="int", distribution_params={"distribution": "lognormal", "mu": 2.5, "sigma": 0.7, "min": 3, "max": 200, "decimals": 0}),
                Column(name="rating",         type="float", distribution_params={"distribution": "beta", "a": 6.0, "b": 2.0, "min": 1.0, "max": 5.0, "decimals": 2}),
                Column(name="enrolled_count", type="int", distribution_params={"distribution": "lognormal", "mu": 6.5, "sigma": 2.0, "min": 0, "max": 500_000, "decimals": 0}),
                Column(name="is_free",        type="boolean", distribution_params={"probability": 0.12}),
                # Ends with enrolled_at, which follows it.
                Column(name="published_at",   type="datetime", distribution_params={"start": "2019-01-01", "end": "2024-12-24"}),
            ],
            "students": [
                Column(name="student_id",    type="int", unique=True, distribution_params={"min": 1, "max": num_students + 1}),
                Column(name="first_name",    type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name",     type="text", distribution_params={"text_type": "last_name"}),
                Column(name="email",         type="text", distribution_params={"text_type": "email"}),
                Column(name="country",       type="text", distribution_params={"text_type": "country"}),
                # Ends with enrolled_at, which follows it.
                Column(name="signup_date",   type="date", distribution_params={"start": "2019-01-01", "end": "2024-12-24"}),
                Column(name="is_premium",    type="boolean", distribution_params={"probability": 0.22}),
                Column(name="total_courses_enrolled", type="int", distribution_params={"distribution": "lognormal", "mu": 1.5, "sigma": 1.2, "min": 1, "max": 200, "decimals": 0}),
            ],
            "enrollments": [
                Column(name="enrollment_id", type="int", unique=True, distribution_params={"min": 1, "max": num_enrollments + 1}),
                Column(name="student_id",    type="foreign_key"),
                Column(name="course_id",     type="foreign_key"),
                # Ends completed_at's minimum gap before its latest, so no completion is cut short.
                Column(name="enrolled_at",   type="datetime", distribution_params={"start": "2020-01-01", "end": "2024-12-24"}),
                Column(name="status",        type="categorical", distribution_params={
                    "choices": ["active", "completed", "dropped", "paused"],
                    "probabilities": [0.38, 0.42, 0.12, 0.08],
                }),
                # A completed course is 100% done; a learner still going is
                # anywhere short of it, and one who dropped out usually early.
                Column(name="progress_pct",  type="float", distribution_params={
                    "distribution": "beta", "a": 1.5, "b": 1.2, "min": 0.0, "max": 99.0, "decimals": 1,
                    "profiles": [
                        {"when": "status == 'completed'", "distribution": "uniform", "min": 100.0, "max": 100.0},
                        {"when": "status == 'dropped'", "a": 1.2, "b": 3.0, "max": 95.0},
                    ],
                }),
                Column(name="completed_at",  type="datetime", distribution_params={
                    "after_column": "enrolled_at", "min_delta_days": 7, "max_delta_days": 365, "latest": "2024-12-31T23:59:59",
                    "null_if": {"column": "status", "values": ["active", "dropped", "paused"]},
                }),
                # Most who complete a course take its certificate; nobody else has one.
                Column(name="certificate_issued", type="boolean", distribution_params={
                    "depends_on": "status",
                    "mapping": {"completed": 0.85, "active": 0.0, "dropped": 0.0, "paused": 0.0},
                }),
                Column(name="rating_given",  type="float", distribution_params={
                    "distribution": "beta", "a": 5.0, "b": 1.5, "min": 1.0, "max": 5.0, "decimals": 1,
                    "null_if": {"column": "status", "values": ["active", "dropped", "paused"]},
                }),
            ],
            "quiz_attempts": [
                Column(name="attempt_id",    type="int", unique=True, distribution_params={"min": 1, "max": num_attempts + 1}),
                Column(name="enrollment_id", type="foreign_key"),
                Column(name="quiz_number",   type="int", distribution_params={"distribution": "uniform", "min": 1, "max": 10}),
                Column(name="score_pct",     type="float", distribution_params={"distribution": "beta", "a": 4.0, "b": 2.0, "min": 0.0, "max": 100.0, "decimals": 1}),
                Column(name="passed",        type="boolean", distribution_params={"probability": 0.72}),
                Column(name="time_taken_minutes", type="int", distribution_params={"distribution": "normal", "mean": 18, "std": 8, "min": 2, "max": 90}),
                Column(name="attempted_at",  type="datetime", distribution_params={"start": "2020-01-01", "end": "2024-12-31"}),
            ],
        }
        relationships = [
            Relationship(parent_table="instructors", child_table="courses",      parent_key="instructor_id", child_key="instructor_id"),
            Relationship(parent_table="students",    child_table="enrollments",  parent_key="student_id",    child_key="student_id"),
            Relationship(parent_table="courses",     child_table="enrollments",  parent_key="course_id",     child_key="course_id"),
            Relationship(parent_table="enrollments", child_table="quiz_attempts", parent_key="enrollment_id", child_key="enrollment_id"),
        ]
        return SchemaConfig(
            name="EdTech Dataset", description=f"Generated from story: {story}",
            domain="edtech", tables=tables, columns=columns,
            relationships=relationships, events=[],
        )

    def _build_gaming_schema(self, story: str, default_rows: int) -> SchemaConfig:
        num_players   = self.scale_params.get("users", default_rows)
        num_matches   = self.scale_params.get("orders", int(num_players * 5))
        num_sessions  = int(num_players * 8)
        num_achievements = int(num_players * 4)

        tables = [
            Table(name="players",      row_count=num_players),
            Table(name="matches",      row_count=num_matches),
            Table(name="sessions",     row_count=num_sessions),
            Table(name="achievements", row_count=num_achievements),
        ]
        columns = {
            "players": [
                Column(name="player_id",    type="int", unique=True, distribution_params={"min": 1, "max": num_players + 1}),
                Column(name="username",     type="text", distribution_params={"text_type": "username"}),
                Column(name="email",        type="text", distribution_params={"text_type": "email"}),
                Column(name="country",      type="text", distribution_params={"text_type": "country"}),
                Column(name="level",        type="int", distribution_params={"distribution": "lognormal", "mu": 3.2, "sigma": 1.1, "min": 1, "max": 100, "decimals": 0}),
                Column(name="rank",         type="categorical", distribution_params={
                    "choices": ["bronze", "silver", "gold", "platinum", "diamond", "master", "grandmaster"],
                    "probabilities": [0.30, 0.25, 0.20, 0.12, 0.07, 0.04, 0.02],
                }),
                Column(name="total_matches",   type="int", distribution_params={"distribution": "lognormal", "mu": 5.5, "sigma": 1.5, "min": 1, "max": 50000, "decimals": 0}),
                Column(name="win_rate",        type="float", distribution_params={"distribution": "beta", "a": 5.0, "b": 5.0, "min": 0.0, "max": 1.0, "decimals": 3}),
                Column(name="total_hours_played", type="float", distribution_params={"distribution": "lognormal", "mu": 5.8, "sigma": 1.6, "min": 0.5, "max": 10000.0, "decimals": 1}),
                Column(name="account_type",    type="categorical", distribution_params={
                    "choices": ["free", "premium", "vip"],
                    "probabilities": [0.60, 0.30, 0.10],
                }),
                Column(name="is_banned",       type="boolean", distribution_params={"probability": 0.02}),
                Column(name="registered_at",   type="datetime", distribution_params={"start": "2018-01-01", "end": "2024-12-31"}),
            ],
            "matches": [
                Column(name="match_id",     type="int", unique=True, distribution_params={"min": 1, "max": num_matches + 1}),
                Column(name="player_id",    type="foreign_key"),
                Column(name="game_mode",    type="categorical", distribution_params={
                    "choices": ["ranked", "casual", "tournament", "co-op", "custom"],
                    "probabilities": [0.38, 0.32, 0.12, 0.12, 0.06],
                }),
                Column(name="result",       type="categorical", distribution_params={
                    "choices": ["win", "loss", "draw", "abandoned"],
                    "probabilities": [0.46, 0.46, 0.05, 0.03],
                }),
                Column(name="duration_minutes", type="int", distribution_params={"distribution": "normal", "mean": 28, "std": 12, "min": 3, "max": 120}),
                Column(name="kills",        type="int", distribution_params={"distribution": "lognormal", "mu": 2.0, "sigma": 0.9, "min": 0, "max": 50, "decimals": 0}),
                Column(name="deaths",       type="int", distribution_params={"distribution": "lognormal", "mu": 1.8, "sigma": 0.9, "min": 0, "max": 40, "decimals": 0}),
                Column(name="assists",      type="int", distribution_params={"distribution": "lognormal", "mu": 1.5, "sigma": 1.0, "min": 0, "max": 30, "decimals": 0}),
                Column(name="score",        type="int", distribution_params={"distribution": "lognormal", "mu": 8.0, "sigma": 1.2, "min": 0, "max": 50000, "decimals": 0}),
                Column(name="xp_earned",    type="int", distribution_params={"distribution": "lognormal", "mu": 5.5, "sigma": 0.8, "min": 10, "max": 5000, "decimals": 0}),
                Column(name="played_at",    type="datetime", distribution_params={"start": "2021-01-01", "end": "2024-12-31"}),
            ],
            "sessions": [
                Column(name="session_id",   type="int", unique=True, distribution_params={"min": 1, "max": num_sessions + 1}),
                Column(name="player_id",    type="foreign_key"),
                Column(name="started_at",   type="datetime", distribution_params={"start": "2021-01-01", "end": "2024-12-31"}),
                Column(name="duration_minutes", type="int", distribution_params={"distribution": "lognormal", "mu": 4.2, "sigma": 1.0, "min": 1, "max": 600, "decimals": 0}),
                Column(name="device",       type="categorical", distribution_params={
                    "choices": ["pc", "console", "mobile", "cloud"],
                    "probabilities": [0.52, 0.28, 0.15, 0.05],
                }),
                Column(name="region",       type="categorical", distribution_params={
                    "choices": ["NA", "EU", "APAC", "LATAM", "ME"],
                    "probabilities": [0.35, 0.28, 0.22, 0.10, 0.05],
                }),
            ],
            "achievements": [
                Column(name="achievement_id", type="int", unique=True, distribution_params={"min": 1, "max": num_achievements + 1}),
                Column(name="player_id",    type="foreign_key"),
                Column(name="achievement_name", type="categorical", distribution_params={
                    "choices": [
                        "First Blood", "Hat Trick", "Unstoppable", "Sharpshooter",
                        "Team Player", "Speed Demon", "Survivor", "Legend",
                        "Top Fragger", "Flawless Victory", "Weekend Warrior", "Veteran",
                    ],
                    "probabilities": [0.15, 0.12, 0.10, 0.10, 0.09, 0.09, 0.09, 0.07, 0.07, 0.05, 0.04, 0.03],
                }),
                Column(name="rarity",       type="categorical", distribution_params={
                    "choices": ["common", "rare", "epic", "legendary"],
                    "probabilities": [0.55, 0.28, 0.12, 0.05],
                }),
                Column(name="xp_reward",    type="int", distribution_params={"distribution": "lognormal", "mu": 4.5, "sigma": 1.2, "min": 10, "max": 5000, "decimals": 0}),
                Column(name="unlocked_at",  type="datetime", distribution_params={"start": "2021-01-01", "end": "2024-12-31"}),
            ],
        }
        relationships = [
            Relationship(parent_table="players", child_table="matches",      parent_key="player_id", child_key="player_id"),
            Relationship(parent_table="players", child_table="sessions",     parent_key="player_id", child_key="player_id"),
            Relationship(parent_table="players", child_table="achievements", parent_key="player_id", child_key="player_id"),
        ]
        return SchemaConfig(
            name="Gaming Dataset", description=f"Generated from story: {story}",
            domain="gaming", tables=tables, columns=columns,
            relationships=relationships, events=[],
        )

    def _build_crm_schema(self, story: str, default_rows: int) -> SchemaConfig:
        num_companies  = max(20, self.scale_params.get("companies", max(50, default_rows // 10)))
        num_contacts   = self.scale_params.get("users", default_rows)
        num_deals      = self.scale_params.get("orders", int(num_contacts * 1.5))
        num_activities = int(num_deals * 4)

        tables = [
            Table(name="companies",  row_count=num_companies),
            Table(name="contacts",   row_count=num_contacts),
            Table(name="deals",      row_count=num_deals),
            Table(name="activities", row_count=num_activities),
        ]
        columns = {
            "companies": [
                Column(name="company_id",   type="int", unique=True, distribution_params={"min": 1, "max": num_companies + 1}),
                Column(name="name",         type="text", distribution_params={"text_type": "company"}),
                Column(name="industry",     type="categorical", distribution_params={
                    "choices": ["technology", "finance", "healthcare", "retail", "manufacturing", "media", "education", "real_estate", "consulting", "other"],
                    "probabilities": [0.22, 0.14, 0.12, 0.11, 0.10, 0.08, 0.08, 0.07, 0.06, 0.02],
                }),
                Column(name="size",         type="categorical", distribution_params={
                    "choices": ["1-10", "11-50", "51-200", "201-500", "501-1000", "1000+"],
                    "probabilities": [0.25, 0.28, 0.22, 0.13, 0.07, 0.05],
                }),
                Column(name="country",      type="text", distribution_params={"text_type": "country"}),
                Column(name="website",      type="text", distribution_params={"text_type": "url"}),
                Column(name="annual_revenue", type="float", distribution_params={
                    "distribution": "lognormal", "mu": 13.5, "sigma": 2.0, "min": 50000, "decimals": 0,
                }),
                Column(name="created_at",   type="datetime", distribution_params={"start": "2018-01-01", "end": "2024-12-31"}),
            ],
            "contacts": [
                Column(name="contact_id",   type="int", unique=True, distribution_params={"min": 1, "max": num_contacts + 1}),
                Column(name="company_id",   type="foreign_key"),
                Column(name="first_name",   type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name",    type="text", distribution_params={"text_type": "last_name"}),
                Column(name="email",        type="text", distribution_params={"text_type": "email"}),
                Column(name="job_title",    type="text", distribution_params={"text_type": "job"}),
                Column(name="phone",        type="text", distribution_params={"text_type": "phone"}),
                Column(name="lead_source",  type="categorical", distribution_params={
                    "choices": ["organic_search", "paid_search", "referral", "social", "email", "event", "direct", "partner"],
                    "probabilities": [0.22, 0.18, 0.16, 0.14, 0.12, 0.08, 0.06, 0.04],
                }),
                Column(name="lifecycle_stage", type="categorical", distribution_params={
                    "choices": ["subscriber", "lead", "mql", "sql", "opportunity", "customer", "evangelist"],
                    "probabilities": [0.20, 0.22, 0.18, 0.14, 0.10, 0.12, 0.04],
                }),
                Column(name="created_at",   type="datetime", distribution_params={"start": "2019-01-01", "end": "2024-12-31"}),
                Column(name="last_activity_at", type="datetime", distribution_params={
                    "after_column": "created_at", "min_delta_days": 0, "max_delta_days": 731, "delta_shape": "skewed",
                }),
            ],
            "deals": [
                Column(name="deal_id",      type="int", unique=True, distribution_params={"min": 1, "max": num_deals + 1}),
                Column(name="contact_id",   type="foreign_key"),
                # A deal is with its contact's company.
                Column(name="company_id",   type="int", distribution_params={"formula": "@contacts.company_id"}),
                Column(name="name",         type="text", distribution_params={"text_type": "company"}),
                Column(name="stage",        type="categorical", distribution_params={
                    "choices": ["prospecting", "qualification", "proposal", "negotiation", "closed_won", "closed_lost"],
                    "probabilities": [0.22, 0.18, 0.15, 0.12, 0.20, 0.13],
                }),
                Column(name="amount",       type="float", distribution_params={
                    "distribution": "lognormal", "mu": 9.5, "sigma": 1.8, "min": 500, "decimals": 0,
                }),
                Column(name="probability",  type="float", distribution_params={
                    "distribution": "beta", "a": 2.0, "b": 2.0, "min": 0.0, "max": 1.0, "decimals": 2,
                }),
                Column(name="created_at",   type="datetime", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
                Column(name="close_date",   type="date", distribution_params={
                    "after_column": "created_at", "min_delta_days": 7, "max_delta_days": 181, "delta_shape": "skewed",
                }),
                Column(name="owner",        type="text", distribution_params={"text_type": "name"}),
            ],
            "activities": [
                Column(name="activity_id",  type="int", unique=True, distribution_params={"min": 1, "max": num_activities + 1}),
                Column(name="deal_id",      type="foreign_key"),
                Column(name="type",         type="categorical", distribution_params={
                    "choices": ["call", "email", "meeting", "demo", "proposal_sent", "follow_up", "note"],
                    "probabilities": [0.22, 0.28, 0.16, 0.12, 0.08, 0.10, 0.04],
                }),
                Column(name="outcome",      type="categorical", distribution_params={
                    "choices": ["positive", "neutral", "negative", "no_response"],
                    "probabilities": [0.38, 0.30, 0.12, 0.20],
                }),
                Column(name="duration_minutes", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 3.0, "sigma": 0.8, "min": 5, "max": 180, "decimals": 0,
                }),
                Column(name="notes",        type="text", distribution_params={"text_type": "support_ticket"}),
                Column(name="occurred_at",  type="datetime", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
            ],
        }
        relationships = [
            Relationship(parent_table="companies", child_table="contacts",   parent_key="company_id", child_key="company_id"),
            Relationship(parent_table="contacts",  child_table="deals",      parent_key="contact_id", child_key="contact_id"),
            Relationship(parent_table="companies", child_table="deals",      parent_key="company_id", child_key="company_id"),
            Relationship(parent_table="deals",     child_table="activities", parent_key="deal_id",    child_key="deal_id"),
        ]
        return SchemaConfig(
            name="CRM Dataset", description=f"Generated from story: {story}",
            domain="crm", tables=tables, columns=columns,
            relationships=relationships, events=[],
        )

    def _build_crypto_schema(self, story: str, default_rows: int) -> SchemaConfig:
        num_wallets   = self.scale_params.get("users", default_rows)
        num_tokens    = max(10, self.scale_params.get("tokens", 20))
        num_txns      = self.scale_params.get("orders", int(num_wallets * 8))
        num_prices    = int(num_tokens * 365)

        tables = [
            Table(name="wallets",     row_count=num_wallets),
            Table(name="tokens",      row_count=num_tokens),
            Table(name="transactions", row_count=num_txns),
            Table(name="token_prices", row_count=num_prices),
        ]
        columns = {
            "wallets": [
                Column(name="wallet_id",    type="int", unique=True, distribution_params={"min": 1, "max": num_wallets + 1}),
                Column(name="address",      type="text", distribution_params={"text_type": "wallet_address"}),
                Column(name="chain",        type="categorical", distribution_params={
                    "choices": ["ethereum", "solana", "polygon", "bnb_chain", "avalanche", "arbitrum", "optimism"],
                    "probabilities": [0.35, 0.20, 0.15, 0.12, 0.08, 0.06, 0.04],
                }),
                Column(name="wallet_type",  type="categorical", distribution_params={
                    "choices": ["eoa", "multisig", "smart_contract", "exchange"],
                    "probabilities": [0.65, 0.15, 0.12, 0.08],
                }),
                Column(name="eth_balance",  type="float", distribution_params={
                    "distribution": "lognormal", "mu": 0.5, "sigma": 2.5, "min": 0.0, "max": 50000.0, "decimals": 6,
                }),
                Column(name="usd_balance",  type="float", distribution_params={
                    "distribution": "lognormal", "mu": 7.0, "sigma": 2.5, "min": 0.0, "max": 10_000_000.0, "decimals": 2,
                }),
                Column(name="is_defi_active", type="boolean", distribution_params={"probability": 0.38}),
                Column(name="created_at",   type="datetime", distribution_params={"start": "2018-01-01", "end": "2024-12-31"}),
            ],
            "tokens": [
                Column(name="token_id",     type="int", unique=True, distribution_params={"min": 1, "max": num_tokens + 1}),
                Column(name="symbol",       type="categorical", distribution_params={"choices": list(_TOKENS)}),
                # A token's name and category are the ones its symbol stands for.
                Column(name="name",         type="categorical", distribution_params={
                    "choices": [name for name, _ in _TOKENS.values()], "depends_on": "symbol",
                    "mapping": {symbol: [name] for symbol, (name, _) in _TOKENS.items()},
                }),
                Column(name="category",     type="categorical", distribution_params={
                    "choices": ["layer1", "layer2", "stablecoin", "defi", "governance"], "depends_on": "symbol",
                    "mapping": {symbol: [category] for symbol, (_, category) in _TOKENS.items()},
                }),
                Column(name="market_cap",   type="float", distribution_params={
                    "distribution": "lognormal", "mu": 20.0, "sigma": 3.0, "min": 1_000_000.0, "decimals": 0,
                }),
                Column(name="listed_at",    type="datetime", distribution_params={"start": "2015-01-01", "end": "2023-12-31"}),
            ],
            "transactions": [
                Column(name="txn_id",       type="int", unique=True, distribution_params={"min": 1, "max": num_txns + 1}),
                Column(name="from_wallet",  type="foreign_key"),
                Column(name="token_id",     type="foreign_key"),
                Column(name="txn_type",     type="categorical", distribution_params={
                    "choices": ["transfer", "swap", "stake", "unstake", "bridge", "mint", "burn", "claim"],
                    "probabilities": [0.35, 0.28, 0.12, 0.08, 0.07, 0.04, 0.04, 0.02],
                }),
                Column(name="amount",       type="float", distribution_params={
                    "distribution": "lognormal", "mu": 4.0, "sigma": 2.5, "min": 0.000001, "decimals": 6,
                }),
                Column(name="usd_value",    type="float", distribution_params={
                    "distribution": "lognormal", "mu": 6.5, "sigma": 2.8, "min": 0.01, "decimals": 2,
                }),
                Column(name="gas_fee_usd",  type="float", distribution_params={
                    "distribution": "lognormal", "mu": 1.5, "sigma": 1.2, "min": 0.001, "max": 500.0, "decimals": 4,
                }),
                Column(name="status",       type="categorical", distribution_params={
                    "choices": ["confirmed", "pending", "failed"],
                    "probabilities": [0.92, 0.05, 0.03],
                }),
                Column(name="block_number", type="int", distribution_params={
                    "distribution": "uniform", "min": 17_000_000, "max": 21_000_000,
                }),
                Column(name="txn_at",       type="datetime", distribution_params={"start": "2021-01-01", "end": "2024-12-31"}),
            ],
            "token_prices": [
                Column(name="price_id",     type="int", unique=True, distribution_params={"min": 1, "max": num_prices + 1}),
                Column(name="token_id",     type="foreign_key"),
                Column(name="price_usd",    type="float", distribution_params={
                    "distribution": "lognormal", "mu": 4.0, "sigma": 3.5, "min": 0.000001, "decimals": 6,
                }),
                Column(name="volume_24h",   type="float", distribution_params={
                    "distribution": "lognormal", "mu": 18.0, "sigma": 2.5, "min": 0.0, "decimals": 0,
                }),
                Column(name="market_cap",   type="float", distribution_params={
                    "distribution": "lognormal", "mu": 20.0, "sigma": 3.0, "min": 0.0, "decimals": 0,
                }),
                Column(name="pct_change_24h", type="float", distribution_params={
                    "distribution": "normal", "mean": 0.0, "std": 5.0, "min": -50.0, "max": 100.0, "decimals": 2,
                }),
                Column(name="recorded_at",  type="datetime", distribution_params={"start": "2021-01-01", "end": "2024-12-31"}),
            ],
        }
        relationships = [
            Relationship(parent_table="wallets", child_table="transactions", parent_key="wallet_id", child_key="from_wallet"),
            Relationship(parent_table="tokens",  child_table="transactions", parent_key="token_id",  child_key="token_id"),
            Relationship(parent_table="tokens",  child_table="token_prices", parent_key="token_id",  child_key="token_id"),
        ]
        return SchemaConfig(
            name="Crypto/Web3 Dataset", description=f"Generated from story: {story}",
            domain="crypto", tables=tables, columns=columns,
            relationships=relationships, events=[],
        )

    def _build_insurance_schema(self, story: str, default_rows: int) -> SchemaConfig:
        num_customers = self.scale_params.get("users", default_rows)
        num_policies  = max(1, int(num_customers * 1.3))
        num_claims    = max(1, int(num_policies * 0.18))
        num_payments  = max(1, int(num_policies * 12))

        tables = [
            Table(name="customers", row_count=num_customers),
            Table(name="policies",  row_count=num_policies),
            Table(name="claims",    row_count=num_claims),
            Table(name="payments",  row_count=num_payments),
        ]
        columns = {
            "customers": [
                Column(name="customer_id",   type="int", unique=True, distribution_params={"min": 1, "max": num_customers + 1}),
                Column(name="first_name",    type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name",     type="text", distribution_params={"text_type": "last_name"}),
                Column(name="email",         type="text", distribution_params={"text_type": "email"}),
                Column(name="date_of_birth", type="date", distribution_params={"start": "1950-01-01", "end": "1992-12-31"}),
                Column(name="gender",        type="categorical", distribution_params={
                    "choices": ["male", "female", "non_binary", "prefer_not_to_say"],
                    "probabilities": [0.48, 0.48, 0.02, 0.02],
                }),
                Column(name="credit_score",  type="int", distribution_params={
                    "distribution": "normal", "mean": 680, "std": 80, "min": 300, "max": 850,
                }),
                Column(name="state",         type="categorical", distribution_params={
                    "choices": ["CA", "TX", "FL", "NY", "PA", "IL", "OH", "GA", "NC", "MI",
                                "NJ", "VA", "WA", "AZ", "MA", "TN", "IN", "MO", "MD", "WI"],
                    "probabilities": [0.12, 0.10, 0.08, 0.08, 0.05, 0.05, 0.04, 0.04, 0.04, 0.04,
                                      0.04, 0.04, 0.04, 0.04, 0.04, 0.04, 0.04, 0.03, 0.03, 0.02],
                }),
                # Customers join from 2011, when the youngest are adults, until
                # the end of the data; each policy starts once its holder is a
                # customer.
                Column(name="customer_since", type="date", distribution_params={
                    "start": "2011-01-01", "end": "2024-12-31",
                }),
            ],
            "policies": [
                Column(name="policy_id",     type="int", unique=True, distribution_params={"min": 1, "max": num_policies + 1}),
                Column(name="customer_id",   type="foreign_key"),
                Column(name="policy_type",   type="categorical", distribution_params={
                    "choices": ["auto", "home", "life", "health", "renters", "umbrella", "business"],
                    "probabilities": [0.32, 0.25, 0.18, 0.12, 0.07, 0.04, 0.02],
                }),
                Column(name="status",        type="categorical", distribution_params={
                    "choices": ["active", "expired", "cancelled", "pending", "suspended"],
                    "probabilities": [0.65, 0.18, 0.09, 0.05, 0.03],
                }),
                Column(name="premium_monthly", type="float", distribution_params={
                    "distribution": "lognormal", "mu": 5.2, "sigma": 0.8, "min": 20.0, "max": 2000.0, "decimals": 2,
                }),
                Column(name="coverage_amount", type="float", distribution_params={
                    "distribution": "lognormal", "mu": 12.5, "sigma": 1.5, "min": 10_000.0, "decimals": 0,
                }),
                Column(name="deductible",    type="categorical", distribution_params={
                    "choices": [250, 500, 1000, 2000, 2500, 5000],
                    "probabilities": [0.08, 0.30, 0.35, 0.14, 0.08, 0.05],
                }),
                Column(name="risk_score",    type="float", distribution_params={
                    "distribution": "beta", "a": 2.0, "b": 5.0, "min": 0.0, "max": 1.0, "decimals": 4,
                }),
                Column(name="start_date",    type="date", distribution_params={"start": "2015-01-01", "end": "2024-12-31"}),
                Column(name="end_date",      type="date", distribution_params={
                    "after_column": "start_date", "min_delta_days": 365, "max_delta_days": 1825,
                }),
            ],
            "claims": [
                Column(name="claim_id",      type="int", unique=True, distribution_params={"min": 1, "max": num_claims + 1}),
                Column(name="policy_id",     type="foreign_key"),
                Column(name="claim_type",    type="categorical", distribution_params={
                    "choices": ["collision", "theft", "water_damage", "fire", "medical", "liability", "natural_disaster", "other"],
                    "probabilities": [0.28, 0.12, 0.18, 0.08, 0.14, 0.10, 0.06, 0.04],
                }),
                Column(name="status",        type="categorical", distribution_params={
                    "choices": ["approved", "under_review", "denied", "settled", "withdrawn"],
                    "probabilities": [0.52, 0.18, 0.12, 0.14, 0.04],
                }),
                Column(name="amount_claimed", type="float", distribution_params={
                    "distribution": "lognormal", "mu": 8.5, "sigma": 1.8, "min": 100.0, "decimals": 2,
                }),
                # A settlement pays a share of the claim: most claims are paid
                # most of what was asked, a few far less, none more.
                Column(name="settlement_ratio", type="float", distribution_params={
                    "distribution": "beta", "a": 8.0, "b": 2.0, "min": 0.0, "max": 1.0, "decimals": 4,
                }),
                Column(name="amount_paid",   type="float", distribution_params={
                    "formula": "round(amount_claimed * settlement_ratio, 2)",
                    "null_if": {"column": "status", "values": ["under_review", "denied", "withdrawn"]},
                }),
                Column(name="is_fraudulent", type="boolean", distribution_params={"probability": 0.04}),
                Column(name="filed_at",      type="datetime", distribution_params={"start": "2017-01-01", "end": "2024-12-31"}),
                Column(name="resolved_at",   type="datetime", distribution_params={
                    "after_column": "filed_at", "min_delta_days": 7, "max_delta_days": 180,
                    "null_if": {"column": "status", "values": ["under_review", "withdrawn"]},
                }),
            ],
            "payments": [
                Column(name="payment_id",    type="int", unique=True, distribution_params={"min": 1, "max": num_payments + 1}),
                Column(name="policy_id",     type="foreign_key"),
                Column(name="amount",        type="float", distribution_params={
                    "distribution": "lognormal", "mu": 5.2, "sigma": 0.8, "min": 20.0, "max": 2000.0, "decimals": 2,
                }),
                Column(name="method",        type="categorical", distribution_params={
                    "choices": ["ach", "credit_card", "check", "wire"],
                    "probabilities": [0.52, 0.30, 0.12, 0.06],
                }),
                Column(name="status",        type="categorical", distribution_params={
                    "choices": ["paid", "failed", "pending", "refunded"],
                    "probabilities": [0.88, 0.06, 0.04, 0.02],
                }),
                Column(name="paid_at",       type="datetime", distribution_params={"start": "2015-01-01", "end": "2024-12-31"}),
            ],
        }
        relationships = [
            Relationship(parent_table="customers", child_table="policies",  parent_key="customer_id", child_key="customer_id",
                         parent_time="customer_since", child_time="start_date"),
            # A claim is filed while its policy is in force.
            Relationship(parent_table="policies",  child_table="claims",    parent_key="policy_id",   child_key="policy_id",
                         parent_time="start_date", parent_end="end_date", child_time="filed_at"),
            Relationship(parent_table="policies",  child_table="payments",  parent_key="policy_id",   child_key="policy_id"),
        ]
        claim_roles = {"claims": "claims", "paid": "amount_paid", "claimed": "amount_claimed",
                       "filed": "filed_at", "resolved": "resolved_at", "policies": "policies",
                       "start": "start_date", "end": "end_date"}
        rules = [
            RuleBinding(rule=rule, source="template",
                        roles={role: claim_roles[role] for role in roles})
            for rule, roles in (
                ("insurance.paid_le_claimed", ("claims", "paid", "claimed")),
                ("insurance.resolved_after_filed", ("claims", "filed", "resolved")),
                ("insurance.filed_within_policy", ("claims", "filed", "policies", "start", "end")),
            )
        ]
        return SchemaConfig(
            name="Insurance Dataset", description=f"Generated from story: {story}",
            domain="insurance", tables=tables, columns=columns,
            relationships=relationships, events=[], rules=rules,
        )

    def _build_travel_schema(self, story: str, default_rows: int) -> SchemaConfig:
        num_users     = self.scale_params.get("users", default_rows)
        num_hotels    = max(50, num_users // 20)
        num_flights   = max(200, num_users // 5)
        num_bookings  = max(1, int(num_users * 2.5))
        num_reviews   = max(1, int(num_bookings * 0.45))

        tables = [
            Table(name="users",    row_count=num_users),
            Table(name="hotels",   row_count=num_hotels),
            # A flight sells at most the seats it has.
            Table(name="flights",  row_count=num_flights, constraints=[
                Constraint(name="booked_within_capacity", type="inequality", column_a="seats_booked",
                           operator="<=", column_b="seats_total")]),
            Table(name="bookings", row_count=num_bookings),
            Table(name="reviews",  row_count=num_reviews),
        ]
        columns = {
            "users": [
                Column(name="user_id",       type="int",  unique=True, distribution_params={"min": 1, "max": num_users + 1}),
                Column(name="first_name",    type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name",     type="text", distribution_params={"text_type": "last_name"}),
                Column(name="email",         type="text", distribution_params={"text_type": "email"}),
                Column(name="phone",         type="text", distribution_params={"text_type": "phone_number"}),
                Column(name="country",       type="categorical", distribution_params={
                    "choices": ["US", "GB", "DE", "FR", "IN", "AU", "CA", "JP", "BR", "SG", "AE", "NL"],
                    "probabilities": [0.28, 0.10, 0.08, 0.07, 0.08, 0.06, 0.07, 0.05, 0.05, 0.04, 0.04, 0.08],
                }),
                Column(name="loyalty_tier",  type="categorical", distribution_params={
                    "choices": ["bronze", "silver", "gold", "platinum"],
                    "probabilities": [0.55, 0.28, 0.12, 0.05],
                }),
                Column(name="points_balance", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 7.5, "sigma": 1.5, "min": 0, "decimals": 0,
                }),
                Column(name="signup_at",     type="datetime", distribution_params={"start": "2016-01-01", "end": "2024-12-31"}),
            ],
            "hotels": [
                Column(name="hotel_id",        type="int",  unique=True, distribution_params={"min": 1, "max": num_hotels + 1}),
                Column(name="name",            type="text", distribution_params={"text_type": "company_name"}),
                Column(name="city",            type="text", distribution_params={"text_type": "city"}),
                Column(name="country",         type="categorical", distribution_params={
                    "choices": ["US", "FR", "ES", "IT", "TH", "JP", "AE", "GB", "MX", "GR", "TR", "ID"],
                    "sampling": "zipf",
                }),
                Column(name="star_rating",     type="categorical", distribution_params={
                    "choices": [1, 2, 3, 4, 5],
                    "probabilities": [0.03, 0.07, 0.25, 0.40, 0.25],
                }),
                Column(name="price_per_night", type="float", distribution_params={
                    "distribution": "lognormal", "mu": 4.8, "sigma": 0.9, "min": 30.0, "decimals": 2,
                }),
                Column(name="review_score",    type="float", distribution_params={
                    "distribution": "beta", "a": 8.0, "b": 2.0, "min": 1.0, "max": 10.0, "decimals": 1,
                }),
                Column(name="total_rooms",     type="int", distribution_params={
                    "distribution": "lognormal", "mu": 4.5, "sigma": 0.8, "min": 10, "decimals": 0,
                }),
            ],
            "flights": [
                Column(name="flight_id",       type="int",  unique=True, distribution_params={"min": 1, "max": num_flights + 1}),
                Column(name="origin",          type="categorical", distribution_params={
                    "choices": list(_AIRPORTS), "sampling": "zipf",
                }),
                # A flight lands somewhere other than where it took off.
                Column(name="destination",     type="categorical", distribution_params={
                    "choices": list(_AIRPORTS), "depends_on": "origin",
                    "mapping": {hub: [a for a in _AIRPORTS if a != hub] for hub in _AIRPORTS},
                }),
                Column(name="airline",         type="categorical", distribution_params={
                    "choices": ["Delta", "United", "American", "British Airways", "Lufthansa", "Emirates", "Singapore Airlines", "Qantas", "Air France", "KLM"],
                    "sampling": "zipf",
                }),
                Column(name="cabin",           type="categorical", distribution_params={
                    "choices": ["economy", "premium_economy", "business", "first"],
                    "probabilities": [0.72, 0.14, 0.11, 0.03],
                }),
                Column(name="price",           type="float", distribution_params={
                    "distribution": "lognormal", "mu": 5.8, "sigma": 0.9, "min": 49.0, "decimals": 2,
                }),
                Column(name="duration_minutes", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 5.0, "sigma": 0.7, "min": 60, "max": 900, "decimals": 0,
                }),
                Column(name="departure_at",    type="datetime", distribution_params={"start": "2023-01-01", "end": "2025-12-31"}),
                Column(name="seats_total",     type="int", distribution_params={
                    "choices": [150, 180, 220, 300, 350, 400], "probabilities": [0.15, 0.20, 0.25, 0.20, 0.12, 0.08],
                }),
                # Most flights fly 70-90% full; seats booked are that share of the seats.
                Column(name="load_factor",     type="float", distribution_params={
                    "distribution": "beta", "a": 8.0, "b": 2.0, "min": 0.35, "max": 1.0, "decimals": 3,
                }),
                Column(name="seats_booked",    type="int", distribution_params={
                    "formula": "floor(seats_total * load_factor)",
                }),
            ],
            "bookings": [
                Column(name="booking_id",      type="int",  unique=True, distribution_params={"min": 1, "max": num_bookings + 1}),
                Column(name="user_id",         type="foreign_key"),
                Column(name="booking_type",    type="categorical", distribution_params={
                    "choices": ["hotel", "flight", "package"],
                    "probabilities": [0.42, 0.38, 0.20],
                }),
                Column(name="status",          type="categorical", distribution_params={
                    "choices": ["confirmed", "pending", "cancelled", "completed", "refunded"],
                    "probabilities": [0.55, 0.10, 0.15, 0.18, 0.02],
                }),
                Column(name="total_price",     type="float", distribution_params={
                    "distribution": "lognormal", "mu": 6.2, "sigma": 1.0, "min": 49.0, "decimals": 2,
                }),
                Column(name="currency",        type="categorical", distribution_params={
                    "choices": ["USD", "EUR", "GBP", "AUD", "SGD", "JPY", "INR"],
                    "probabilities": [0.40, 0.25, 0.12, 0.08, 0.05, 0.05, 0.05],
                }),
                Column(name="num_travelers",   type="int", distribution_params={
                    "choices": [1, 2, 3, 4, 5, 6], "probabilities": [0.35, 0.38, 0.12, 0.08, 0.04, 0.03],
                }),
                # Ends travel_date's minimum gap before its latest, so every trip follows its booking.
                Column(name="booked_at",       type="datetime", distribution_params={"start": "2022-01-01", "end": "2024-12-30"}),
                Column(name="travel_date",     type="date", distribution_params={
                    "after_column": "booked_at", "min_delta_days": 1, "max_delta_days": 365, "latest": "2024-12-31T23:59:59",
                }),
                # Every cancelled booking gives a reason; no other booking has one.
                Column(name="cancellation_reason", type="categorical", distribution_params={
                    "choices": ["change_of_plans", "better_price", "emergency", "weather", "airline_issue"],
                    "probabilities": [0.34, 0.22, 0.17, 0.16, 0.11],
                    "null_if": {"column": "status", "values": ["confirmed", "pending", "completed", "refunded"]},
                }),
            ],
            "reviews": [
                Column(name="review_id",       type="int",  unique=True, distribution_params={"min": 1, "max": num_reviews + 1}),
                Column(name="booking_id",      type="foreign_key"),
                Column(name="rating",          type="int", distribution_params={
                    "choices": [1, 2, 3, 4, 5], "probabilities": [0.04, 0.06, 0.13, 0.35, 0.42],
                }),
                Column(name="title",           type="text", distribution_params={"text_type": "short_review_title"}),
                Column(name="body",            type="text", distribution_params={"text_type": "review"}),
                Column(name="helpful_votes",   type="int", distribution_params={
                    "distribution": "lognormal", "mu": 1.5, "sigma": 1.2, "min": 0, "decimals": 0,
                }),
                Column(name="posted_at",       type="datetime", distribution_params={"start": "2022-01-01", "end": "2024-12-31"}),
            ],
        }
        relationships = [
            Relationship(parent_table="users",    child_table="bookings", parent_key="user_id",    child_key="user_id"),
            # A review is of a stay that went ahead: only confirmed and
            # completed hotel and package bookings have one.
            Relationship(parent_table="bookings", child_table="reviews",  parent_key="booking_id", child_key="booking_id",
                         filters={"booking_type": ["hotel", "package"], "status": ["confirmed", "completed"]}),
        ]
        return SchemaConfig(
            name="Travel Dataset", description=f"Generated from story: {story}",
            domain="travel", tables=tables, columns=columns,
            relationships=relationships, events=[],
        )

    def _build_streaming_schema(self, story: str, default_rows: int) -> SchemaConfig:
        num_subscribers  = self.scale_params.get("users", default_rows)
        num_content      = max(500, num_subscribers // 10)
        num_history      = int(num_subscribers * 15)
        num_ratings      = int(num_subscribers * 4)

        tables = [
            Table(name="subscribers",  row_count=num_subscribers),
            Table(name="content",      row_count=num_content),
            Table(name="watch_history", row_count=num_history),
            Table(name="ratings",      row_count=num_ratings),
        ]
        columns = {
            "subscribers": [
                Column(name="subscriber_id",  type="int",  unique=True, distribution_params={"min": 1, "max": num_subscribers + 1}),
                Column(name="first_name",     type="text", distribution_params={"text_type": "first_name"}),
                Column(name="last_name",      type="text", distribution_params={"text_type": "last_name"}),
                Column(name="email",          type="text", distribution_params={"text_type": "email"}),
                Column(name="plan",           type="categorical", distribution_params={
                    "choices": ["basic", "standard", "premium", "family"],
                    "probabilities": [0.22, 0.38, 0.30, 0.10],
                }),
                Column(name="country",        type="categorical", distribution_params={
                    "choices": ["US", "GB", "DE", "IN", "BR", "CA", "FR", "AU", "MX", "JP", "ES", "KR"],
                    "probabilities": [0.30, 0.08, 0.07, 0.08, 0.07, 0.06, 0.06, 0.05, 0.05, 0.04, 0.04, 0.10],
                }),
                # Ends churned_at's minimum gap before its latest, so no churn comes early.
                Column(name="signup_at",      type="datetime", distribution_params={"start": "2018-01-01", "end": "2024-12-01"}),
                Column(name="last_active_at", type="datetime", distribution_params={
                    "after_column": "signup_at", "min_delta_days": 0, "max_delta_days": 730, "latest": "2024-12-31T23:59:59",
                }),
                Column(name="is_churned",     type="boolean", distribution_params={"probability": 0.18}),
                Column(name="churned_at",     type="datetime", distribution_params={
                    "after_column": "signup_at", "min_delta_days": 30, "max_delta_days": 1825, "latest": "2024-12-31T23:59:59",
                    "null_if": {"column": "is_churned", "values": [False]},
                }),
            ],
            "content": [
                Column(name="content_id",     type="int",  unique=True, distribution_params={"min": 1, "max": num_content + 1}),
                Column(name="title",          type="text", distribution_params={"text_type": "product_name"}),
                Column(name="type",           type="categorical", distribution_params={
                    "choices": ["movie", "series", "documentary", "short", "special"],
                    "probabilities": [0.40, 0.35, 0.12, 0.08, 0.05],
                }),
                Column(name="genre",          type="categorical", distribution_params={
                    "choices": ["drama", "comedy", "thriller", "action", "romance", "sci-fi", "horror", "documentary", "animation", "crime"],
                    "probabilities": [0.20, 0.16, 0.14, 0.13, 0.10, 0.09, 0.07, 0.05, 0.04, 0.02],
                }),
                Column(name="language",       type="categorical", distribution_params={
                    "choices": ["en", "es", "fr", "de", "hi", "pt", "ko", "ja", "zh", "ar"],
                    "probabilities": [0.45, 0.12, 0.08, 0.07, 0.06, 0.06, 0.05, 0.04, 0.04, 0.03],
                }),
                Column(name="release_year",   type="int", distribution_params={
                    "distribution": "normal", "mean": 2018, "std": 6, "min": 1990, "max": 2024, "decimals": 0,
                }),
                Column(name="duration_minutes", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 4.5, "sigma": 0.6, "min": 5, "max": 240, "decimals": 0,
                }),
                Column(name="rating_mpaa",    type="categorical", distribution_params={
                    "choices": ["G", "PG", "PG-13", "R", "NC-17", "TV-MA", "TV-14"],
                    "probabilities": [0.05, 0.12, 0.28, 0.30, 0.02, 0.15, 0.08],
                }),
                Column(name="imdb_score",     type="float", distribution_params={
                    "distribution": "beta", "a": 5.0, "b": 2.0, "min": 1.0, "max": 10.0, "decimals": 1,
                }),
                Column(name="added_at",       type="datetime", distribution_params={"start": "2018-01-01", "end": "2024-12-31"}),
            ],
            "watch_history": [
                Column(name="history_id",     type="int",  unique=True, distribution_params={"min": 1, "max": num_history + 1}),
                Column(name="subscriber_id",  type="foreign_key"),
                Column(name="content_id",     type="foreign_key"),
                Column(name="started_at",     type="datetime", distribution_params={"start": "2019-01-01", "end": "2024-12-31"}),
                Column(name="watch_duration_minutes", type="int", distribution_params={
                    "distribution": "lognormal", "mu": 3.8, "sigma": 0.9, "min": 1, "decimals": 0,
                }),
                Column(name="completed",      type="boolean", distribution_params={"probability": 0.62}),
                Column(name="device",         type="categorical", distribution_params={
                    "choices": ["smart_tv", "mobile", "desktop", "tablet", "console"],
                    "probabilities": [0.38, 0.28, 0.18, 0.10, 0.06],
                }),
            ],
            "ratings": [
                Column(name="rating_id",      type="int",  unique=True, distribution_params={"min": 1, "max": num_ratings + 1}),
                Column(name="subscriber_id",  type="foreign_key"),
                Column(name="content_id",     type="foreign_key"),
                Column(name="stars",          type="int", distribution_params={
                    "choices": [1, 2, 3, 4, 5], "probabilities": [0.05, 0.08, 0.16, 0.36, 0.35],
                }),
                Column(name="rated_at",       type="datetime", distribution_params={"start": "2019-01-01", "end": "2024-12-31"}),
            ],
        }
        relationships = [
            Relationship(parent_table="subscribers",  child_table="watch_history", parent_key="subscriber_id", child_key="subscriber_id"),
            Relationship(parent_table="content",      child_table="watch_history", parent_key="content_id",    child_key="content_id"),
            Relationship(parent_table="subscribers",  child_table="ratings",       parent_key="subscriber_id", child_key="subscriber_id"),
            Relationship(parent_table="content",      child_table="ratings",       parent_key="content_id",    child_key="content_id"),
        ]
        return SchemaConfig(
            name="Streaming Dataset", description=f"Generated from story: {story}",
            domain="streaming", tables=tables, columns=columns,
            relationships=relationships, events=[],
        )

    def _build_generic_schema(self, story: str, default_rows: int) -> SchemaConfig:
        """Build a generic schema when domain is not detected.

        Emits a warning so users know the parser fell back to a single generic
        table instead of a rich domain-specific schema.  They should either
        use more explicit keywords (e.g. "SaaS", "ecommerce") or switch to the
        LLM parser for open-ended stories.
        """
        warn(
            "StoryParser could not detect a domain from the story. "
            "Falling back to a single generic table. "
            "Add a domain keyword (saas, ecommerce, fintech, healthcare, marketplace, logistics) "
            "for a richer schema, or use LLMSchemaGenerator for open-ended stories.",
        )
        tables = [
            Table(name="main_table", row_count=default_rows),
        ]

        columns = {
            "main_table": [
                Column(name="id", type="int", distribution_params={"min": 1, "max": default_rows}),
                Column(name="name", type="text", distribution_params={"text_type": "name"}),
                Column(
                    name="value",
                    type="float",
                    distribution_params={
                        "distribution": "normal",
                        "mean": 100.0,
                        "std": 20.0,
                        "decimals": 2,
                    },
                ),
                Column(
                    name="date",
                    type="date",
                    distribution_params={"start": "2022-01-01", "end": "2024-12-31"},
                ),
            ],
        }

        outcome_curve = self._build_absolute_monthly_curve(
            story,
            table="main_table",
            column="value",
            time_column="date",
            avg_transaction_value=100.0,
        )

        return SchemaConfig(
            name="Generic Dataset",
            description=f"Generated from story: {story}",
            tables=tables,
            columns=columns,
            relationships=[],
            events=[],
            outcome_curves=[outcome_curve] if outcome_curve else [],
        )
