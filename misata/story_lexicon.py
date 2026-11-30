"""The coverage pass: every content word of a sentence is accounted for.

A word is accounted for when a recorded claim covers it, when it is a
function word or a framing word, or when it names something the schema
holds: a table, a column, a choice label, the detected domain or locale, a
rate noun or a period. Any other run of words had no effect on the data, so
it is recorded as a claim that was not honoured and reported with its span.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from functools import lru_cache
from typing import TYPE_CHECKING

from misata.composer import singularize
from misata.interpretation import Claim
from misata.story_claims import ClaimLedger, Span, lowered

if TYPE_CHECKING:
    from misata.schema import SchemaConfig

#: Why a run of words no reader used is reported.
NOT_UNDERSTOOD_REASON = "not understood: no reader turned it into a declaration, so it had no effect on the data"

#: Closed-class English words: articles, determiners, prepositions, pronouns,
#: auxiliaries and conjunctions. Negation ("no", "not", "without", "never")
#: states a fact and is deliberately absent.
FUNCTION_WORDS: frozenset[str] = frozenset("""
a an the this that these those some any each every all both either other another such own same
of in on at by for with from to into onto over under across between among through during after
before about around within upon via per than as like up down out off along against toward towards
beyond near inside outside behind above below throughout
i me my mine we us our ours you your yours he him his she her hers it its they them their theirs
who whom whose which what where when why how whoever whatever there here
is are was were be been being am has have had having do does did done will would shall should
can could may might must
and or but nor so yet while whereas if because plus also then too just only even very really quite
""".split())

#: Words that frame a request and state nothing about the data: what is
#: being asked for, generic names for a business or a dataset, verbs that
#: only link one noun to another, and adjectives of scope or variety.
FRAMING_WORDS: frozenset[str] = frozenset("""
generate create build make produce simulate model give show need want get seed populate mock
please let lets
data dataset datasets database table tables record records row rows entry entries sample samples
example examples demo test testing fixture fixtures scenario
synthetic fake realistic typical
company companies business businesses startup startups firm enterprise organisation organization
platform app application service site website store shop marketplace provider network product
agency studio system systems software solution tool tools management team teams
online digital
track tracks tracking manage manages managing place places placing run runs running sell sells
selling offer offers offering serve serves serving lend lends lending match matches matching
use uses using include includes including handle handles handling connect connects connecting
contain contains operate operates operating owns process processes processing
log logs logging recording report reporting emit emits emitting
small large big local global international worldwide full major mixed diverse popular various
""".split())

#: Words the readers of rates, measures, periods and growth take as cues.
#: They state facts, so they are vocabulary rather than framing.
READER_WORDS: frozenset[str] = frozenset("""
rate rates ratio share shares percentage percent proportion
revenue revenues sales gmv mrr arr volume traffic demand spend spending usage activity bookings
signups sign-ups income turnover
grow grows grew growing growth rise rises rising rose steady steadily increase increases
increasing decrease decreases decreasing go goes going went curve
exactly precisely roughly approximately nearly almost
billed billing renew renews renewal charged
day days week weeks month months quarter quarters year years daily weekly monthly quarterly yearly
annual annually start end beginning season seasons hour hours hourly minute minutes
""".split())

#: Regions and places that put the business in a market. Like the opening
#: phrase, they describe the business rather than a column.
MARKET_WORDS: frozenset[str] = frozenset("""
eu europe european asia asian southeast latin america uk bangkok bali
""".split())

#: The data a locale shapes: currencies, payment rails, national identifiers,
#: salaries and prices. They are read when the sentence sets a locale.
LOCALE_TERMS: frozenset[str] = frozenset("""
eur euro euros usd gbp inr brl jpy cny sepa upi iban kyc cpf aadhaar verification
salary salaries band bands price prices pricing
""".split())

#: The terms of each domain's trade: they name the domain's own concepts.
DOMAIN_TERMS: dict[str, frozenset[str]] = {
    "fintech": frozenset("sepa upi iban kyc fico scoring verification neo-bank neobank lending detection"
                         .split()),
    "crypto": frozenset({"detection"}),
    "edtech": frozenset({"coding"}),
    "pharma": frozenset({"oncology", "rare", "disease"}),
    "social": frozenset({"viral"}),
    "saas": frozenset({"pivot"}),
    "hr": frozenset({"bands"}),
}

#: Words that close the phrase naming the business a sentence opens with.
_CLAUSE_STARTS = frozenset({"with", "that", "which", "where", "whose", "who", "having", "has", "have",
                            "and", "tracking", "selling", "offering", "serving", "lending", "matching",
                            "running", "managing", "handling", "connecting", "using"})

#: Punctuation that closes the opening phrase.
_CLAUSE_MARK = re.compile(r"[,:;.!?]")

#: The most words the opening phrase may hold and still name the business.
_PHRASE_WORDS = 8

# A word starts with a letter and runs through letters and digits; an
# apostrophe or hyphen joins two such parts ("e-commerce", "don't").
_WORD = re.compile(r"(?<![^\W_])[^\W\d_][^\W_]*(?:['’-][^\W_]+)*")
_POSSESSIVE = re.compile(r"['’]s$", re.IGNORECASE)
_JOINER = re.compile(r"[\s-]*")


def words(sentence: str) -> tuple[tuple[str, Span], ...]:
    """Each word of ``sentence`` in lower case with its span; a possessive ``'s`` is dropped."""
    found = []
    for match in _WORD.finditer(sentence):
        start, end = match.span()
        possessive = _POSSESSIVE.search(match.group(0))
        if possessive is not None:
            end -= len(possessive.group(0))
        found.append((lowered(sentence[start:end]), (start, end)))
    return tuple(found)


def _known(word: str, vocabulary: frozenset[str]) -> bool:
    """Whether ``word``, its singular, or every part of a hyphenated word is in the lexicon."""
    def single(token: str) -> bool:
        return any(form in lexicon for form in (token, singularize(token))
                   for lexicon in (FUNCTION_WORDS, FRAMING_WORDS, MARKET_WORDS, vocabulary))

    return single(word) or ("-" in word and all(single(part) for part in word.split("-") if part))


@lru_cache(maxsize=4096)
def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)" + r"[\s-]+".join(re.escape(w) for w in phrase.split()) + r"(?!\w)")


def _phrase_spans(sentence: str, vocabulary: frozenset[str]) -> list[Span]:
    """Where a vocabulary entry of several words or with punctuation ("black friday", "u.s.") occurs."""
    text = lowered(sentence)
    return [m.span() for phrase in vocabulary if not phrase.replace("-", "").isalnum()
            for m in _phrase_pattern(phrase).finditer(text)]


def _closes(sentence: str, found: tuple[tuple[str, Span], ...], index: int) -> bool:
    """Whether the opening phrase ends before word ``index``."""
    if index >= len(found):
        return False
    gap = sentence[found[index - 1][1][1]:found[index][1][0]] if index else ""
    return found[index][0] in _CLAUSE_STARTS or bool(_CLAUSE_MARK.search(gap))


def _opening_phrase(sentence: str, found: tuple[tuple[str, Span], ...]) -> range:
    """Indexes of the words describing the business a sentence opens with ("A law firm in Ohio with ...").

    The phrase runs from the first word after any leading function or
    framing words ("Generate data for a ...") to the first clause start or
    punctuation mark. It describes the business only when one closes it
    within a few words; a sentence with no such close describes no business.
    """
    leading = (FUNCTION_WORDS | FRAMING_WORDS) - _CLAUSE_STARTS
    first = 0
    while first < len(found) and found[first][0] in leading and not _closes(sentence, found, first + 1):
        first += 1
    if first >= len(found) or found[first][0] in _CLAUSE_STARTS:
        return range(0)
    stop = first + 1
    while stop < len(found) and stop - first < _PHRASE_WORDS and not _closes(sentence, found, stop):
        stop += 1
    return range(first, stop) if _closes(sentence, found, stop) else range(0)


def _unread_words(sentence: str, ledger: ClaimLedger, vocabulary: frozenset[str]) -> Iterator[Span]:
    found = words(sentence)
    phrases = _phrase_spans(sentence, vocabulary)
    named = _opening_phrase(sentence, found)
    for index, (word, span) in enumerate(found):
        if index in named or _known(word, vocabulary) or ledger.overlaps(span):
            continue
        if any(s <= span[0] and span[1] <= e for s, e in phrases):
            continue
        yield span


def _runs(sentence: str, spans: Iterable[Span]) -> tuple[Span, ...]:
    """Adjacent spans joined into one when only spaces or hyphens separate them."""
    runs: list[Span] = []
    for start, end in spans:
        if runs and _JOINER.fullmatch(sentence, runs[-1][1], start):
            runs[-1] = (runs[-1][0], end)
        else:
            runs.append((start, end))
    return tuple(runs)


def unread_runs(sentence: str, ledger: ClaimLedger, vocabulary: frozenset[str]) -> tuple[Span, ...]:
    """The spans of ``sentence`` whose words no claim covers and no lexicon holds."""
    return _runs(sentence, _unread_words(sentence, ledger, vocabulary))


def record_unread_words(sentence: str, ledger: ClaimLedger, vocabulary: frozenset[str]) -> None:
    """Record each unread run of ``sentence`` as a claim that was not honoured."""
    for start, end in unread_runs(sentence, ledger, vocabulary):
        ledger.record(Claim(text=sentence[start:end], span=(start, end), kind="unrecognized",
                            status="not_honored", reason=NOT_UNDERSTOOD_REASON))


def _name_words(name: str) -> set[str]:
    parts = {p for p in re.split(r"[_\s]+", name.lower()) if p}
    return parts | {singularize(p) for p in parts} | {name.lower()}


def _schema_names(schema: SchemaConfig) -> set[str]:
    """Table names, the parts of column names and the choice labels, with their singulars."""
    from misata.story_attributes import choice_labels

    names: set[str] = set()
    for table in schema.tables:
        names |= _name_words(table.name)
        for column in schema.get_columns(table.name):
            names |= _name_words(column.name)
    for label in choice_labels(schema):
        names.add(label)
        names |= set(label.split())
    return names


@lru_cache(maxsize=1)
def _parser_words() -> frozenset[str]:
    """The words the readers of a sentence weigh: domain and locale keywords, nouns, periods and events.

    Every domain's and every locale's keywords count, because the detectors
    weigh each of them when they choose the template and the locale.
    """
    from misata.locales.detector import _LOCALE_SIGNALS
    from misata.story_parser import StoryParser

    known: set[str] = {k for keywords in StoryParser.DOMAIN_KEYWORDS.values() for k in keywords}
    known |= {keyword for _, _, keywords in _LOCALE_SIGNALS for keyword in keywords}
    known |= set(StoryParser._COUNT_SYNONYMS)
    known |= set(StoryParser.MONTHS) | set(StoryParser.QUARTER_MONTHS)
    known |= {form for spec in StoryParser.RATE_NOUN_MAP.values() for form in spec["forms"]}
    known |= set(StoryParser.QUALITATIVE_MONTH_FACTORS) | set(StoryParser.NAMED_EVENT_MODIFIERS)
    known |= READER_WORDS
    return frozenset(known | {singularize(word) for word in known if word.isalpha()})


def schema_vocabulary(schema: SchemaConfig, domain: str | None, locale: str | None) -> frozenset[str]:
    """Every word and phrase that names something in ``schema`` or that a reader of the sentence knows.

    ``domain`` adds the terms of the detected template's trade, and a
    detected ``locale`` adds the words for the data a locale shapes.
    """
    known = _parser_words() | _schema_names(schema) | DOMAIN_TERMS.get(domain or "", frozenset())
    return (known | LOCALE_TERMS) if locale else known
