"""The coverage pass: every content word of a sentence is accounted for.

A word is accounted for when a recorded claim covers it, when it is a
function word or a framing word, when it belongs to the phrase naming the
business the sentence opens with, or when it names something the schema or
a reader acts on: a table, a column, a choice label, a keyword of the chosen
domain or locale, a rate noun a column can carry, a measure or a period.
Any other run of words had no effect on the data, so it is recorded as a
claim that was not honoured and reported with its span.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from misata.composer import BELONGING_VERBS, RELATING_VERBS, singularize
from misata.interpretation import Claim
from misata.story_claims import ClaimLedger, Span, lowered

if TYPE_CHECKING:
    from misata.schema import Column, SchemaConfig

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
#: only link one noun to another, and adjectives of size.
FRAMING_WORDS: frozenset[str] = frozenset("""
generate create build make produce simulate model give show need want get seed populate mock
please let lets
data dataset datasets database table tables record records row rows entry entries sample samples
example examples demo test testing fixture fixtures scenario
synthetic fake realistic typical
company companies business businesses startup startups firm enterprise organisation organization
platform app application service site website store shop marketplace provider network product
agency studio system systems software solution tool tools management team teams
online digital small large big
track tracks tracking manage manages managing place places placing run runs running sell sells
selling offer offers offering serve serves serving lend lends lending match matches matching
use uses using include includes including handle handles handling connect connects connecting
contain contains operate operates operating owns process processes processing
log logs logging recording report reporting emit emits emitting
""".split())

#: Words the readers of rates, measures, periods and growth match on, and
#: the verbs the attribute reader attaches a label with. They state facts
#: only as part of what a reader acts on, so each is read only inside a
#: claim, or where it names something in the schema. A cadence ("weekly",
#: "annual") is absent: it is read only when a column's choices carry it, as
#: a billing cycle does, or when a claim covers it.
READER_WORDS: frozenset[str] = frozenset("""
rate rates ratio share shares percentage percent split mix
revenue revenues sales gmv mrr arr volume traffic demand spend spending usage activity bookings
signups sign-ups value
grow grows grew grown growing growth rise rises rose rising increase increases increased climb
climbs climbed jump jumps jumped curve seasonality seasonal
billed bill bills renew renews renewed charge charges charged pay pays
day days week weeks month months quarter quarters year years
start end beginning season seasons hour hours minute minutes
""".split())

#: Quantifiers that state a count per member of something. They are read
#: only inside a claim: "each" no reader acted on is reported.
QUANTIFIER_WORDS: frozenset[str] = frozenset({"each", "every", "apiece"})

#: Regions, and countries without a locale of their own. No reader acts on
#: them, so they are reported even inside the phrase naming the business.
REGION_WORDS: frozenset[str] = frozenset("""
global international worldwide multinational us usa eu europe european asia asian southeast latin africa african nordic scandinavian
australia australian canada canadian mexico mexican singapore singaporean thailand thai
vietnam vietnamese indonesia indonesian philippines filipino nigeria nigerian kenya kenyan
argentina argentinian chile chilean
""".split())

#: Domain keywords that many businesses share. A domain whose only hits are
#: among these is not chosen: "sessions" names a yoga class as readily as a
#: game, and "stores" a coffee chain as readily as a web shop.
WEAK_KEYWORDS: frozenset[str] = frozenset("""
sessions delivery deliveries store stores shop platform app orders products game levels matches
series feed policy claim premium coverage credit research routes drivers listings pipeline leads
contacts fleet
""".split())

#: Words that end the request's framing and close the phrase naming the business.
_CLAUSE_STARTS = frozenset({"with", "that", "which", "where", "whose", "who", "having", "has", "have",
                            "and", "tracking", "selling", "offering", "serving", "lending", "matching",
                            "running", "managing", "handling", "connecting", "using"})

#: Prepositions that close the phrase naming the business: what follows them
#: ("in Ohio", "to Bangkok") is a fact of its own.
_PHRASE_ENDS = _CLAUSE_STARTS | {"in", "across", "to", "from", "near", "based", "for", "of"}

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


def _known(word: str, vocabulary: frozenset[str], *, written: str = "") -> bool:
    """Whether ``word``, its singular, or every part of a hyphenated word is in the lexicon.

    A function word written in capitals ("US", "IN") is a name, not a function word.
    """
    lexicons = (FRAMING_WORDS, vocabulary) if _is_name(word, written) else (FUNCTION_WORDS, FRAMING_WORDS, vocabulary)

    def single(token: str) -> bool:
        return any(form in lexicon for form in (token, singularize(token)) for lexicon in lexicons)

    return single(word) or ("-" in word and all(single(part) for part in word.split("-") if part))


def _is_name(word: str, written: str) -> bool:
    """Whether a function word is written in capitals, as a name is ("US", "IN")."""
    return word in FUNCTION_WORDS and len(written) > 1 and written.isupper()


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
    return found[index][0] in _PHRASE_ENDS or bool(_CLAUSE_MARK.search(gap))


def _opening_phrase(sentence: str, found: tuple[tuple[str, Span], ...]) -> range:
    """Indexes of the words describing the business a sentence opens with ("A law firm in Ohio with ...").

    The phrase runs from the first word after any leading function or
    framing words ("Generate data for a ...") to the first clause start,
    preposition or punctuation mark. It describes the business only when one
    closes it within a few words; a sentence with no such close describes no
    business.
    """
    leading = (FUNCTION_WORDS | FRAMING_WORDS) - _CLAUSE_STARTS
    first = 0
    while first < len(found) and found[first][0] in leading:
        first += 1
    if first >= len(found) or found[first][0] in _CLAUSE_STARTS:
        return range(0)
    stop = first + 1
    while stop < len(found) and stop - first < _PHRASE_WORDS and not _closes(sentence, found, stop):
        stop += 1
    return range(first, stop) if _closes(sentence, found, stop) else range(0)


def _names_business(word: str, written: str) -> bool:
    """Whether a word of the opening phrase may stand for the business it names.

    A region, a name written in capitals, and a keyword of a template or
    locale the detectors did not choose each state a fact of their own; a
    weak keyword ("fleet", "shop") chooses nothing and names the business.
    """
    return not (_is_name(word, written) or {word, singularize(word)} & (REGION_WORDS | _strong_keywords()))


def _unchosen_phrases(sentence: str, vocabulary: frozenset[str]) -> list[Span]:
    """Where a keyword of several words ("food delivery") that the detectors did not choose occurs."""
    return _phrase_spans(sentence, _detector_phrases() - vocabulary)


#: A figure joined to a unit of time ("6am", "10pm", "2h"), which is neither a word nor a plain figure.
_FIGURE_WITH_UNIT = re.compile(r"(?<![\w.$])\d+(?::\d{2})?(?:am|pm|h|hrs?|mins?|secs?)(?![\w%])", re.IGNORECASE)


def _unread_words(sentence: str, ledger: ClaimLedger, vocabulary: frozenset[str]) -> Iterator[Span]:
    for figure in _FIGURE_WITH_UNIT.finditer(sentence):
        if not ledger.overlaps(figure.span()):
            yield figure.span()
    found = words(sentence)
    phrases = _phrase_spans(sentence, vocabulary)
    unchosen = _unchosen_phrases(sentence, vocabulary)
    named = _opening_phrase(sentence, found)
    for index, (word, span) in enumerate(found):
        written = sentence[span[0]:span[1]]
        if (index in named and _names_business(word, written)
                and not any(s <= span[0] and span[1] <= e for s, e in unchosen)):
            continue
        if ledger.overlaps(span) or (word not in QUANTIFIER_WORDS and _known(word, vocabulary, written=written)):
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
    return _runs(sentence, sorted(_unread_words(sentence, ledger, vocabulary)))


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
def _detector_keywords() -> frozenset[str]:
    """Every single-word keyword the domain and locale detectors weigh."""
    from misata.locales.detector import _LOCALE_SIGNALS
    from misata.story_parser import StoryParser

    keywords = {k for words in StoryParser.DOMAIN_KEYWORDS.values() for k in words}
    keywords |= {k for _, _, words in _LOCALE_SIGNALS for k in words}
    return frozenset(keywords | {singularize(k) for k in keywords if k.isalpha()})


@lru_cache(maxsize=1)
def _strong_keywords() -> frozenset[str]:
    """The detector keywords that choose a template or a locale on their own."""
    return _detector_keywords() - WEAK_KEYWORDS - {singularize(k) for k in WEAK_KEYWORDS}


@lru_cache(maxsize=1)
def _detector_phrases() -> frozenset[str]:
    """Every keyword of several words the domain and locale detectors weigh."""
    from misata.locales.detector import _LOCALE_SIGNALS
    from misata.story_parser import StoryParser

    keywords = {k for words in StoryParser.DOMAIN_KEYWORDS.values() for k in words}
    keywords |= {k for _, _, words in _LOCALE_SIGNALS for k in words}
    return frozenset(k for k in keywords if " " in k)


@lru_cache(maxsize=1)
def _reader_words() -> frozenset[str]:
    """The nouns, months, events and linking verbs the readers of a sentence match on, with their singulars."""
    from misata.story_parser import StoryParser

    known = set(StoryParser._COUNT_SYNONYMS) | set(StoryParser.MONTHS) | set(StoryParser.QUARTER_MONTHS)
    known |= set(StoryParser.QUALITATIVE_MONTH_FACTORS) | set(StoryParser.NAMED_EVENT_MODIFIERS)
    known |= RELATING_VERBS | {w for phrase in BELONGING_VERBS for w in phrase.split()}
    return frozenset(known | {singularize(word) for word in known if word.isalpha()})


def _chosen_keywords(domain: str | None, locale: str | None) -> set[str]:
    """The keywords of the template and the locale the detectors chose."""
    from misata.locales.detector import _LOCALE_SIGNALS
    from misata.story_parser import StoryParser

    keywords = set(StoryParser.DOMAIN_KEYWORDS.get(domain or "", ()))
    keywords |= {k for code, _, words in _LOCALE_SIGNALS if code == locale for k in words}
    return keywords | {singularize(k) for k in keywords if k.isalpha()}


def _carried_rate_words(schema: SchemaConfig) -> set[str]:
    """The forms of each rate noun that a column of ``schema`` can carry.

    A boolean column carries its noun by name; a categorical column carries it
    when the noun's value is one of its choices ("cancelled" on a status).
    """
    from misata.story_parser import StoryParser

    carried: set[str] = set()
    for spec in StoryParser.RATE_NOUN_MAP.values():
        values = spec.get("column_true_values", {})
        if any(_carries(column, spec["columns"], values) for table in schema.tables
               for column in schema.get_columns(table.name)):
            carried |= set(spec["forms"])
    return carried


def _carries(column: Column, names: list[str], values: dict[str, Any]) -> bool:
    name = column.name
    if name not in names:
        return False
    if name not in values:
        return True
    choices = (column.distribution_params or {}).get("choices") or []
    return values[name] in choices


def schema_vocabulary(schema: SchemaConfig, domain: str | None, locale: str | None) -> frozenset[str]:
    """Every word and phrase that names something in ``schema`` or that a reader of the sentence acts on.

    ``domain`` and ``locale`` are what the detectors chose: only their
    keywords count, and a rate noun counts only when a column can carry it.
    A word of :data:`READER_WORDS` counts only when it names something in
    the schema; anywhere else it is read only inside a claim.
    """
    read = _reader_words() | _chosen_keywords(domain, locale) | _carried_rate_words(schema)
    return (read - READER_WORDS - {singularize(w) for w in READER_WORDS}) | _schema_names(schema)
