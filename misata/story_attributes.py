"""Choice labels a sentence names, and the columns they restrict.

A choice label is a value of a categorical column ("monthly" for
``subscriptions.billing_cycle``). A label binds when it sits among the few
words that modify a table's noun ("monthly subscriptions", "auto and home
policies"): the column is restricted to the labels named there, keeping
their template weights. Every other occurrence of a label is reported as
unbound or ambiguous, so no recognised word goes unaccounted for.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from itertools import islice, pairwise
from typing import Any

from misata.interpretation import Claim
from misata.schema import Column, SchemaConfig
from misata.story_claims import NUMBER_TOKEN, lowered

Span = tuple[int, int]
Target = tuple[str, str]

#: How many words, labels and adjectives together, may modify a noun; the connectors between them do not count.
WINDOW_WORDS = 4

#: Words that end the run modifying a noun: determiners, prepositions,
#: relative words and the verbs a sentence uses to attach a phrase to a noun.
#: A label before one of them modifies something else ("monthly revenue from
#: subscriptions").
BREAKERS = frozenset({
    "a", "an", "the", "this", "that", "these", "those", "each", "every", "some", "any", "all",
    "no", "our", "their", "its", "his", "her", "my", "your", "from", "of", "with", "by", "for",
    "to", "in", "on", "at", "per", "over", "under", "into", "about", "across", "after", "before",
    "between", "during", "within", "without", "via", "than", "as", "like", "which", "who",
    "whose", "where", "when", "while", "but", "nor", "if", "because", "is", "are", "was", "were",
    "be", "been", "being", "has", "have", "had", "billed", "bill", "bills", "renew", "renews",
    "renewed", "renewing", "pay", "pays", "paying", "charge", "charges", "charged", "cost",
    "costs", "generate", "generates", "generated", "produce", "produces", "get", "gets", "got",
    "buy", "buys", "bought", "sell", "sells", "sold", "make", "makes", "made", "use", "uses",
    "used", "include", "includes", "including", "grow", "grows", "grew",
})

#: Why a label carrying its own count ("300 monthly and 200 annual") is refused.
COUNT_PER_LABEL_REASON = ("a count per label needs an exact category split, which the sentence "
                          "path cannot express; declare the counts in a schema")

#: Labels that are also everyday function words ("a", "in", "us", "other").
#: Written in lower case they almost never name a choice, so they are read as
#: labels only when the sentence capitalises them ("US", "IN"). Single
#: characters and purely numeric labels are never read: a lone letter is an
#: initial, and a figure belongs to the number ledger.
FUNCTION_WORDS = frozenset({
    "a", "an", "and", "as", "at", "be", "by", "do", "for", "he", "i", "if", "in", "is", "it",
    "me", "my", "no", "none", "not", "of", "on", "or", "other", "so", "the", "to", "up", "us",
    "we",
})

#: Nouns naming the business a sentence describes. A label modifying one
#: ("a mobile game", "an enterprise SaaS platform") or being one ("a crypto
#: exchange") describes the business, not a column of its data.
BUSINESS_NOUNS = frozenset({
    "company", "startup", "business", "platform", "app", "service", "exchange", "game", "store",
    "site", "marketplace", "network", "provider", "firm",
})

#: Why a label describing the business restricts no column.
BUSINESS_REASON = "describes the business, not a column"

_CONNECTORS = frozenset({"and", "or"})
_TOKEN = re.compile(r"[a-z][a-z_]*")
_LAST_WORD = re.compile(r"(\w+)$")



@dataclass(frozen=True)
class Choice:
    """A categorical column one of whose values a label names."""

    table: str
    column: str
    value: Any

    @property
    def target(self) -> Target:
        return self.table, self.column

    @property
    def qualified(self) -> str:
        return f"{self.table}.{self.column}"


@dataclass(frozen=True)
class _Occurrence:
    """A label in the sentence; ``counted_from`` is where a count written before it starts."""

    label: str
    span: Span
    counted_from: int | None = None


@dataclass
class AttributeBinding:
    """The choices the sentence's labels restrict, and a claim for each label."""

    restricted: dict[Target, list[Any]] = field(default_factory=dict)
    claims: list[Claim] = field(default_factory=list)


#: Why a restriction is refused when it leaves a ledger no rows to post.
POSTING_REASON = ("{table}.{column} would hold no {values} rows, which {ledgers} post from, "
                  "so those tables would be empty")


def posted_values(schema: SchemaConfig) -> dict[Target, tuple[frozenset[Any], tuple[str, ...]]]:
    """The values each ledger posts on, by column, with the ledger tables that post them.

    A stock flow's source posts only rows holding its ``where`` values, so a
    column left without any of them leaves the flow, and its fees, empty.
    """
    posted: dict[Target, tuple[frozenset[Any], tuple[str, ...]]] = {}
    for flow in schema.stock_flows:
        ledgers = (flow.table, *((flow.fee.table,) if flow.fee is not None else ()))
        for source in flow.sources:
            for column, value in (source.where or {}).items():
                values, known = posted.get((source.table, column), (frozenset(), ()))
                values |= frozenset(value if isinstance(value, list) else [value])
                posted[(source.table, column)] = (values, tuple(dict.fromkeys(known + ledgers)))
    return posted


def starved_reason(posted: dict[Target, tuple[frozenset[Any], tuple[str, ...]]], target: Target,
                   kept: Iterable[Any]) -> str | None:
    """Why keeping only ``kept`` on ``target`` would leave a ledger nothing to post, if it would."""
    if target not in posted or set(kept) & posted[target][0]:
        return None
    values, ledgers = posted[target]
    names = list(ledgers)
    listed = ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]
    return POSTING_REASON.format(table=target[0], column=target[1], ledgers=listed,
                                 values=" or ".join(sorted(str(v) for v in values)))


def normalise(label: Any) -> str:
    """``label`` as a sentence would write it: lower case, ``_`` and ``-`` as spaces."""
    return " ".join(re.sub(r"[_-]", " ", str(label).lower()).split())


#: How many of a column's values a reason lists before eliding the rest.
_VALUES_SHOWN = 8


def _readable(label: str) -> bool:
    return len(label) > 1 and any(ch.isalpha() for ch in label)


def choice_labels(schema: SchemaConfig) -> dict[str, list[Choice]]:
    """Every readable label of the schema's categorical columns and the columns it names."""
    labels: dict[str, list[Choice]] = {}
    for table in schema.tables:
        for col in schema.get_columns(table.name):
            if col.type != "categorical":
                continue
            for value in (col.distribution_params or {}).get("choices") or []:
                label = normalise(value)
                choices = labels.setdefault(label, []) if _readable(label) else None
                if choices is not None and all(c.target != (table.name, col.name) for c in choices):
                    choices.append(Choice(table.name, col.name, value))
    return labels


def _label_pattern(label: str) -> re.Pattern[str]:
    words = r"[\s_-]+".join(re.escape(w) for w in label.split())
    return re.compile(rf"(?<!\w){words}(?!\w)")


def _occurrences(story: str, text: str, labels: Iterable[str],
                 excluded: Sequence[Span]) -> list[_Occurrence]:
    """Each label occurrence in ``text``, longest label first, none overlapping.

    A function-word label counts only where ``story`` does not write it in
    lower case: "US" names a country, "us" does not.
    """
    taken: list[Span] = list(excluded)
    found: list[_Occurrence] = []
    for label in sorted(labels, key=lambda lab: (-len(lab), lab)):
        for match in _label_pattern(label).finditer(text):
            start, end = match.span()
            if any(s < end and start < e for s, e in taken):
                continue
            if label in FUNCTION_WORDS and story[start:end].islower():
                continue
            taken.append((start, end))
            found.append(_Occurrence(label, (start, end)))
    return sorted(found, key=lambda o: o.span)


def _nouns(text: str, noun_table: Callable[[str], str | None]) -> list[tuple[str, int]]:
    """Each table noun in ``text``: its table and where the noun starts.

    A two-word noun ("order items") is tried before its first word, and its
    second word is not read as a noun of its own.
    """
    tokens = list(_TOKEN.finditer(text))
    nouns: list[tuple[str, int]] = []
    skip = False
    for i, token in enumerate(tokens):
        if skip:
            skip = False
            continue
        following = tokens[i + 1] if i + 1 < len(tokens) else None
        if following is not None and text[token.end():following.start()] == " ":
            table = noun_table(f"{token.group(0)}_{following.group(0)}")
            if table is not None:
                nouns.append((table, token.start()))
                skip = True
                continue
        table = noun_table(token.group(0))
        if table is not None:
            nouns.append((table, token.start()))
    return nouns


def _step_back(text: str, pos: int) -> tuple[int, bool]:
    """Where the word before ``pos`` ends, and whether a comma lies between.

    A hyphen joining a modifier to the next word ("monthly-subscriptions")
    counts as a space.
    """
    end = len(text[:pos].rstrip())
    if end and text[end - 1] == "-":
        return len(text[:end - 1].rstrip()), False
    if end and text[end - 1] == ",":
        return len(text[:end - 1].rstrip()), True
    return end, False


#: Words that qualify a list rather than belong to it: "mostly US and UK users".
LIST_QUALIFIERS = frozenset({
    "mostly", "mainly", "largely", "primarily", "chiefly", "predominantly", "partly", "only",
    "also", "plus", "especially", "either", "both", "many", "few", "several", "most", "mixed",
})


def _ends_run(word: str, noun_table: Callable[[str], str | None]) -> bool:
    return word in BREAKERS or word[0].isdigit() or noun_table(word) is not None


@dataclass(frozen=True)
class _Context:
    """What a run of modifiers cannot cross: table nouns, other claims' words and counted nouns."""

    noun_table: Callable[[str], str | None]
    claimed: Sequence[Span]
    figure_ends: frozenset[int]

    def stops(self, text: str, word: re.Match[str]) -> bool:
        """Whether ``word`` ends the run instead of joining it.

        A word another claim read ("12% churn"), a word written right after a
        figure ("500 accounts") and a list qualifier ("mostly") are not
        modifiers of the noun the run walks back from.
        """
        token, (start, end) = word.group(1), word.span(1)
        if _ends_run(token, self.noun_table) or token in LIST_QUALIFIERS:
            return True
        if any(s < end and start < e for s, e in self.claimed):
            return True
        return len(text[:start].rstrip()) in self.figure_ends


@dataclass
class _Run:
    """The words modifying one noun: its labels, and list members that are not labels."""

    members: list[_Occurrence] = field(default_factory=list)
    strays: list[tuple[Span, str]] = field(default_factory=list)


def _modifiers(text: str, noun_start: int, by_end: dict[int, _Occurrence], context: _Context) -> _Run:
    """The labels among the words directly modifying a noun.

    Walking back from the noun, the run takes at most ``WINDOW_WORDS`` words,
    labels and other modifiers ("monthly paid subscriptions"), joined by the
    connectors "and", "or" and commas, which do not count. The words on either side of a
    connector are a list ("monthly and annual subscriptions"); a list member
    that is not a label ("motor and home policies") is kept as a stray. A
    determiner, preposition, relative word or verb, a figure or another
    table's noun ends the run.
    """
    run = _Run()
    words, pos, joined = 0, noun_start, False
    last_plain: tuple[Span, str] | None = None
    while words < WINDOW_WORDS:
        end, comma = _step_back(text, pos)
        if comma and not words:
            break
        if comma and last_plain is not None:
            run.strays.append(last_plain)
        joined = joined or comma
        occurrence = by_end.get(end)
        if occurrence is not None:
            words += len(occurrence.label.split())
            if words > WINDOW_WORDS:
                break
            run.members.append(occurrence)
            pos, joined, last_plain = occurrence.span[0], False, None
            continue
        word = _LAST_WORD.search(text, 0, end)
        if word is None or context.stops(text, word):
            break
        if word.group(1) in _CONNECTORS:
            if not words:
                break
            if last_plain is not None:
                run.strays.append(last_plain)
            joined, last_plain = True, None
        else:
            last_plain = (word.span(1), word.group(1))
            if joined:
                run.strays.append(last_plain)
                joined = False
            words += 1
        pos = word.start(1)
    run.strays = list(dict.fromkeys(run.strays))
    return run


@dataclass(frozen=True)
class _List:
    """The labels modifying one table's noun, and the list members that are not labels."""

    table: str
    members: tuple[_Occurrence, ...]
    strays: tuple[tuple[Span, str], ...]


def _windows(text: str, occurrences: list[_Occurrence], noun_table: Callable[[str], str | None],
             claimed: Sequence[Span] = ()) -> tuple[dict[Span, tuple[str, str]], list[_List]]:
    """For each occurrence that modifies a noun, the noun's table and the noun; and each noun's list."""
    by_end = {o.span[1]: o for o in occurrences}
    context = _Context(noun_table, claimed, frozenset(m.end() for m in NUMBER_TOKEN.finditer(text)))
    windows: dict[Span, tuple[str, str]] = {}
    lists: list[_List] = []
    for table, start in _nouns(text, noun_table):
        noun = _TOKEN.match(text, start)
        run = _modifiers(text, start, by_end, context)
        for occurrence in run.members:
            windows.setdefault(occurrence.span, (table, noun.group(0) if noun else table))
        if run.members:
            lists.append(_List(table, tuple(run.members), tuple(run.strays)))
    return windows, lists


def _with_counts(text: str, occurrences: list[_Occurrence]) -> list[_Occurrence]:
    """Mark each occurrence written right after a count ("300 monthly").

    A percentage, a money amount, a multiplier or a bare year is not a count.
    """
    figures = {m.end(): m for m in NUMBER_TOKEN.finditer(text)}
    marked = []
    for occurrence in occurrences:
        figure = figures.get(len(text[:occurrence.span[0]].rstrip()))
        token = figure.group(0) if figure is not None else ""
        is_count = (figure is not None and not any(ch in token for ch in "%$x-/")
                    and not (len(token) == 4 and token.isdigit() and 1900 <= int(token) <= 2100))
        marked.append(_Occurrence(occurrence.label, occurrence.span, figure.start())
                      if is_count and figure is not None else occurrence)
    return marked


def _counted_targets(occurrences: Iterable[_Occurrence], labels: dict[str, list[Choice]]) -> dict[Target, int]:
    counted: dict[Target, int] = {}
    for occurrence in occurrences:
        if occurrence.counted_from is not None:
            for target in {c.target for c in labels.get(occurrence.label, [])}:
                counted[target] = counted.get(target, 0) + 1
    return counted


_COUNTED_WORD = r"(?<![\w$.,])\d[\d,]*(?:\.\d+)?k?\s+[a-z][a-z-]*"
_LIST_JOIN = r"(?:\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+)"
_COUNTED_LIST = re.compile(rf"{_COUNTED_WORD}(?:{_LIST_JOIN}{_COUNTED_WORD})+")
_ONE_COUNTED_WORD = re.compile(_COUNTED_WORD)


def _split_pairs(text: str, labels: dict[str, list[Choice]],
                 noun_table: Callable[[str], str | None]) -> list[tuple[Span, str]]:
    """Each "N word" of a list asking for a split by category: "500 US and 300 UK users".

    A list asks for a split when two or more of its counted words are not
    table nouns and at least one is a label. Its other words ("UK" where
    the column holds "GB") are part of the same request.
    """
    pairs: list[tuple[Span, str]] = []
    for match in _COUNTED_LIST.finditer(text):
        found = [(m.span(), m.group(0).split()[-1])
                 for m in _ONE_COUNTED_WORD.finditer(text, match.start(), match.end())]
        words = [(span, w) for span, w in found if noun_table(w) is None]
        if len(words) > 1 and any(normalise(w) in labels for _, w in words):
            pairs.extend(words)
    return pairs


def _single_counts_cleared(occurrences: list[_Occurrence], labels: dict[str, list[Choice]],
                           split: Sequence[tuple[Span, str]]) -> list[_Occurrence]:
    """The occurrences with a count kept only where the sentence asks for a split by category.

    "500 US users" counts the table and names its label; "300 monthly and
    200 annual subscriptions" and "500 US and 300 UK users" ask for a split.
    """
    counted = _counted_targets(occurrences, labels)

    def splits(o: _Occurrence) -> bool:
        return (any(s <= o.span[0] and o.span[1] <= e for (s, e), _ in split)
                or any(counted.get(c.target, 0) > 1 for c in labels.get(o.label, [])))

    return [o if o.counted_from is None or splits(o) else _Occurrence(o.label, o.span) for o in occurrences]


def split_columns(story: str, schema: SchemaConfig,
                  noun_table: Callable[[str], str | None] = lambda _: None) -> set[Target]:
    """The columns the sentence asks to split by category with a count per label."""
    labels = choice_labels(schema)
    text = lowered(story)
    occurrences = _with_counts(text, _occurrences(story, text, labels, ()))
    split = _split_pairs(text, labels, noun_table)
    kept = _single_counts_cleared(occurrences, labels, split)
    return {c.target for o in kept if o.counted_from is not None for c in labels.get(o.label, [])}


#: Why a share of a label ("30% premium players") is refused when no exact rate can carry it.
SHARE_REASON = ("a share of a label needs an exact category split, which the sentence path "
                "cannot declare here; declare the split in a schema")


@dataclass(frozen=True)
class LabelShare:
    """A percentage written directly before a label that modifies a table's noun.

    "30% premium players" states the share of ``players`` rows whose
    ``account_type`` is "premium", not that every player is premium.
    ``choice`` is the column and value the label names in the noun's table,
    or None with ``reason`` when the label names no single one.
    """

    span: Span
    rate: float
    label: str
    choice: Choice | None
    reason: str | None = None


def _modifier_shares(story: str, schema: SchemaConfig, noun_table: Callable[[str], str | None],
                     excluded: Sequence[Span]) -> list[LabelShare]:
    """Every label written directly after a percentage and modifying a table's noun: "30% premium players"."""
    labels = choice_labels(schema)
    text = lowered(story)
    occurrences = _occurrences(story, text, labels, excluded)
    windows, _ = _windows(text, occurrences, noun_table, excluded)
    figures = {m.end(): m for m in NUMBER_TOKEN.finditer(text)}
    shares = []
    for occurrence in occurrences:
        figure = figures.get(len(text[:occurrence.span[0]].rstrip()))
        window = windows.get(occurrence.span)
        if figure is None or window is None or not figure.group(0).endswith("%"):
            continue
        rate = _share_rate(figure.group(0))
        span = (figure.start(), occurrence.span[1])
        in_table = [c for c in labels[occurrence.label] if c.table == window[0]]
        if len(in_table) == 1 and 0.0 <= rate <= 1.0:
            shares.append(LabelShare(span, rate, occurrence.label, in_table[0]))
        else:
            shares.append(LabelShare(span, rate, occurrence.label, None, SHARE_REASON))
    return shares


def _share_rate(figure: str) -> float:
    return float(figure.rstrip("%").strip().replace(",", "")) / 100.0


#: What may stand between a percentage and the label it shares out: "of
#: matches are", "paid with", "pay via", "on the", or a bare "by" or "with"
#: inside a list of shares ("60% paid by card and 40% by PayPal").
_SHARE_LINK = re.compile(
    r"\s+(?:(?:of\s+(?:the\s+)?(?P<noun>[a-z][a-z_]*)\s+(?:are|is|were|was|on)"
    r"|(?:paid|pay|pays|paying)\s+(?P<paid>by|with|via|using)"
    r"|(?P<plan>on\s+the)"
    r"|(?P<bare>by|with|via))\s+)?(?=[a-z])")
_SHARE_OBJECT = re.compile(r"[a-z][a-z-]*")
_PLAN_NOUN = re.compile(r"\s+plans?\b")
_PAYMENT_COLUMN_WORDS = ("method", "payment")


@dataclass(frozen=True)
class _ShareItem:
    """A percentage and the word or label it shares out, as the sentence links them."""

    span: Span
    rate: float
    label: str | None
    link: str
    noun: str | None


def _share_item(text: str, figure: re.Match[str], by_start: dict[int, _Occurrence]) -> _ShareItem | None:
    """The share written from ``figure``: the link words and the label or word after them."""
    link = _SHARE_LINK.match(text, figure.end())
    if link is None:
        return None
    kind = next((k for k in ("noun", "paid", "plan", "bare") if link.group(k)), "modifier")
    occurrence = by_start.get(link.end())
    word = _SHARE_OBJECT.match(text, link.end())
    end = occurrence.span[1] if occurrence is not None else (word.end() if word else link.end())
    if kind == "plan":
        plan = _PLAN_NOUN.match(text, end)
        if occurrence is None or plan is None:
            return None
        end = plan.end()
    return _ShareItem((figure.start(), end), _share_rate(figure.group(0)),
                      occurrence.label if occurrence is not None else None, kind, link.group("noun"))


def _share_items(story: str, labels: dict[str, list[Choice]], excluded: Sequence[Span]) -> list[_ShareItem]:
    """Every percentage written before a label, or before a word it is paid with, outside ``excluded``."""
    text = lowered(story)
    by_start = {o.span[0]: o for o in _occurrences(story, text, labels, excluded)}
    items = []
    for figure in NUMBER_TOKEN.finditer(text):
        if not figure.group(0).endswith("%") or any(s <= figure.start() < e for s, e in excluded):
            continue
        item = _share_item(text, figure, by_start)
        if item is not None and (item.label is not None or item.link in ("paid", "bare")):
            items.append(item)
    return items


def _split_spans(text: str, items: list[_ShareItem]) -> set[Span]:
    """The spans of shares listed together ("60% monthly and 40% annual"), which split a column."""
    spans: set[Span] = set()
    for first, second in pairwise(items):
        if _LIST_JOINER.fullmatch(text, first.span[1], second.span[0]):
            spans |= {first.span, second.span}
    return spans


_LIST_JOINER = re.compile(_LIST_JOIN)


def _phrased_choice(item: _ShareItem, labels: dict[str, list[Choice]],
                    noun_table: Callable[[str], str | None]) -> Choice | None:
    """The one column value a linked share names: in the noun's table, or on a payment or plan column."""
    choices = labels.get(item.label or "", [])
    if item.link == "noun":
        table = noun_table(item.noun or "")
        choices = [c for c in choices if c.table == table]
    elif item.link in ("paid", "bare"):
        choices = [c for c in choices if any(w in c.column for w in _PAYMENT_COLUMN_WORDS)]
    elif item.link == "plan":
        choices = [c for c in choices if "plan" in c.column]
    return choices[0] if len(choices) == 1 else None


def label_shares(story: str, schema: SchemaConfig, noun_table: Callable[[str], str | None],
                 excluded: Sequence[Span]) -> list[LabelShare]:
    """Every label stated as a share of its table's rows.

    A share is a percentage, then the label modifying a table's noun ("30%
    premium players"), or a percentage linked to its label: "40% of matches
    are ranked", "35% paid with PayPal", "40% on the pro plan". Shares listed
    together ("60% monthly and 40% annual subscriptions", "60% paid by card
    and 40% by PayPal") split a column by category, so each is refused. A
    label after a percentage that modifies no noun and has no link ("grows
    50% monthly") is left to the attribute rules.
    """
    labels = choice_labels(schema)
    items = _share_items(story, labels, excluded)
    split = _split_spans(lowered(story), items)
    shares = {share.span[0]: share for share in _modifier_shares(story, schema, noun_table, excluded)}
    for item in items:
        if item.span in split:
            shares[item.span[0]] = LabelShare(item.span, item.rate, item.label or "", None, SHARE_REASON)
        elif item.link != "modifier" and item.label is not None and item.span[0] not in shares:
            choice = _phrased_choice(item, labels, noun_table)
            if choice is not None and 0.0 <= item.rate <= 1.0:
                shares[item.span[0]] = LabelShare(item.span, item.rate, item.label, choice)
    return [shares[start] for start in sorted(shares)]


def _split_word_claims(story: str, labels: dict[str, list[Choice]],
                       split: Sequence[tuple[Span, str]]) -> list[Claim]:
    """A claim for each counted word of a split request that is not a label."""
    return [Claim(text=story[s:e], span=(s, e), kind="attribute", status="not_honored",
                  reason=COUNT_PER_LABEL_REASON)
            for (s, e), word in split if normalise(word) not in labels]


def _names(choices: Iterable[Choice]) -> str:
    return " and ".join(c.qualified for c in choices)


def _decide(label: str, choices: list[Choice], window: tuple[str, str] | None,
            locked: dict[Target, str]) -> tuple[Choice | None, str | None]:
    """The choice a label sets, or why it sets none."""
    if window is not None:
        in_table = [c for c in choices if c.table == window[0]]
        if len(in_table) > 1:
            return None, f"ambiguous: {label!r} is a choice of {_names(in_table)}"
        if len(in_table) == 1:
            choice = in_table[0]
            if choice.target in locked:
                return None, (f"{choice.qualified} already carries the rate in "
                              f"{locked[choice.target]!r}, so the label cannot restrict it")
            return choice, None
    if len({c.table for c in choices}) > 1:
        return None, (f"ambiguous: {label!r} is a choice of {_names(choices)}, and it does not "
                      f"modify a noun of just one of their tables")
    if len(choices) > 1:
        return None, f"ambiguous: {label!r} is a choice of {_names(choices)}"
    choice = choices[0]
    where = f"it modifies {window[1]!r}" if window else "no table noun follows it"
    return None, (f"unbound: {label!r} would set {choice.qualified}, but {where}; write it "
                  f"directly before the noun, as in '{label} {choice.table}'")


def _declaration(target: Target, values: list[Any]) -> str:
    table, column = target
    if len(values) == 1:
        return f"{table}.{column} = {values[0]}"
    return f"{table}.{column} in {{{', '.join(str(v) for v in values)}}}"


def bind_attributes(story: str, schema: SchemaConfig, noun_table: Callable[[str], str | None],
                    excluded: Sequence[Span], locked: dict[Target, str],
                    domain_words: Iterable[str] = ()) -> AttributeBinding:
    """Read every choice label in ``story`` and decide which columns it restricts.

    ``excluded`` are spans other claims already read; labels inside them are
    not read again. ``locked`` maps each column a rate declares to the rate's
    words; a label cannot restrict such a column. A label among
    ``domain_words`` that modifies no noun was read as naming the domain
    ("an HR dataset"), so it is not reported. A label written after its own
    count ("300 monthly") asks for an exact split by category and restricts
    nothing. Labels of one column named in separate places ("monthly
    subscriptions and annual subscriptions") restrict it to all of them. A
    list that mixes labels with words that are not values of their column
    ("motor and home policies") restricts nothing, and each of its members
    is reported. A restriction that keeps none of the values a ledger posts
    on is refused, since the ledger's tables would be empty.
    """
    labels = choice_labels(schema)
    text = lowered(story)
    split = _split_pairs(text, labels, noun_table)
    occurrences = _single_counts_cleared(
        _with_counts(text, _occurrences(story, text, labels, excluded)), labels, split)
    windows, lists = _windows(text, occurrences, noun_table, excluded)
    business = [o for o in occurrences
                if o.span not in windows and o.counted_from is None and _describes_business(text, o, noun_table)]
    occurrences = [o for o in occurrences if o not in business]
    unlisted, stray_claims = _mixed_list_claims(story, schema, labels, lists)
    decided = _decisions(occurrences, labels, windows, unlisted, locked,
                         {normalise(w) for w in domain_words})
    decided = _ambiguous_lists_unbound(story, decided, lists)
    decided = _posting_kept(decided, posted_values(schema))
    binding = AttributeBinding()
    for _, choice, _ in decided:
        if choice is not None:
            named = binding.restricted.setdefault(choice.target, [])
            if choice.value not in named:
                named.append(choice.value)
    for target, named in binding.restricted.items():
        binding.restricted[target] = _in_template_order(schema, target, named)
    context = _Context(noun_table, excluded, frozenset(m.end() for m in NUMBER_TOKEN.finditer(text)))
    binding.claims = ([_claim(story, occurrence, choice, reason, binding.restricted)
                       for occurrence, choice, reason in decided]
                      + [Claim(text=story[o.span[0]:o.span[1]], span=o.span, kind="attribute",
                               status="interpreted", reason=BUSINESS_REASON) for o in business]
                      + stray_claims
                      + _split_word_claims(story, labels, split)
                      + _unbound_neighbour_claims(story, text, schema, labels, decided, context))
    return binding


_Decision = tuple[_Occurrence, "Choice | None", "str | None"]


def _describes_business(text: str, occurrence: _Occurrence, noun_table: Callable[[str], str | None]) -> bool:
    """Whether the label is, or modifies, the noun naming the business: "mobile" in "a mobile game".

    Walking forward from the label, up to ``WINDOW_WORDS`` words may stand
    before the business noun ("an enterprise SaaS platform"); a breaker, a
    figure or a table's noun ends the walk.
    """
    if occurrence.label.split()[-1] in BUSINESS_NOUNS:
        return True
    pos = occurrence.span[1]
    for word in islice(_TOKEN.finditer(text, pos), WINDOW_WORDS):
        if any(ch.isdigit() or ch in ",.;" for ch in text[pos:word.start()]):
            return False
        token = word.group(0)
        if token in BUSINESS_NOUNS or (token.endswith("s") and token[:-1] in BUSINESS_NOUNS):
            return True
        if token in BREAKERS or noun_table(token) is not None:
            return False
        pos = word.end()
    return False


def _decisions(occurrences: list[_Occurrence], labels: dict[str, list[Choice]],
               windows: dict[Span, tuple[str, str]], unlisted: dict[Span, str],
               locked: dict[Target, str], domain: set[str]) -> list[_Decision]:
    """The choice each occurrence sets, or why it sets none."""
    decided: list[_Decision] = []
    for occurrence in occurrences:
        window = windows.get(occurrence.span)
        if window is None and occurrence.label in domain and occurrence.counted_from is None:
            continue
        if occurrence.counted_from is not None:
            decided.append((occurrence, None, COUNT_PER_LABEL_REASON))
        elif occurrence.span in unlisted:
            decided.append((occurrence, None, unlisted[occurrence.span]))
        else:
            decided.append((occurrence, *_decide(occurrence.label, labels[occurrence.label], window, locked)))
    return decided


def _posting_kept(decided: list[_Decision], posted: dict[Target, tuple[frozenset[Any], tuple[str, ...]]],
                  ) -> list[_Decision]:
    """The decisions with every restriction that would leave a ledger nothing to post unbound."""
    named: dict[Target, list[Any]] = {}
    for _, choice, _ in decided:
        if choice is not None:
            named.setdefault(choice.target, []).append(choice.value)
    starved = {target: reason for target, values in named.items()
               if (reason := starved_reason(posted, target, values)) is not None}
    return [(o, None, starved[choice.target]) if choice is not None and choice.target in starved
            else (o, choice, reason) for o, choice, reason in decided]


def _ambiguous_lists_unbound(story: str, decided: list[_Decision], lists: list[_List]) -> list[_Decision]:
    """A list with an ambiguous member binds none of its members.

    "drama, comedy and documentary content", where "documentary" is a value
    of two columns, cannot say which column the list restricts.
    """
    reasons = {o.span: reason for o, _, reason in decided}
    unbound: dict[Span, str] = {}
    for run in lists:
        ambiguous = [o for o in run.members if (reasons.get(o.span) or "").startswith("ambiguous")]
        if not ambiguous or len(run.members) < 2:
            continue
        first = story[ambiguous[0].span[0]:ambiguous[0].span[1]]
        for o in run.members:
            if o not in ambiguous:
                unbound[o.span] = f"not bound: listed with {first!r}, which names more than one column"
    return [(o, None, unbound[o.span]) if o.span in unbound else (o, choice, reason)
            for o, choice, reason in decided]


_JOINED_BEFORE = re.compile(r"([a-z][a-z-]*)(?:\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+)(?:the\s+)?$")
_JOINED_AFTER = re.compile(r"(?:\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+)(?:the\s+)?([a-z][a-z-]*)")


def _unbound_neighbour_claims(story: str, text: str, schema: SchemaConfig, labels: dict[str, list[Choice]],
                              decided: list[_Decision], context: _Context) -> list[Claim]:
    """A claim for each word listed with an unbound label that is not a value of its column.

    "customers in the US and Germany": "Germany" is reported unbound, and
    "US", listed with it, is not a value of ``customers.country``.
    """
    spans = [o.span for o, _, _ in decided]
    claims: dict[Span, Claim] = {}
    for occurrence, choice, reason in decided:
        targets = {c.target for c in labels.get(occurrence.label, [])}
        if choice is not None or not (reason or "").startswith("unbound") or len(targets) != 1:
            continue
        [target] = targets
        neighbours = [_JOINED_BEFORE.search(text, 0, occurrence.span[0]),
                      _JOINED_AFTER.match(text, occurrence.span[1])]
        for word in neighbours:
            if word is None or context.stops(text, word):
                continue
            start, end = word.span(1)
            if any(s < end and start < e for s, e in spans):
                continue
            claims[(start, end)] = Claim(
                text=story[start:end], span=(start, end), kind="attribute", status="not_honored",
                reason=f"not a value of {target[0]}.{target[1]} (values: {_values_text(schema, target)})")
    return list(claims.values())


def _values_text(schema: SchemaConfig, target: Target) -> str:
    values = [str(v) for v in _column(schema, target).distribution_params.get("choices") or []]
    shown = ", ".join(values[:_VALUES_SHOWN])
    return shown + (", …" if len(values) > _VALUES_SHOWN else "")


def _mixed_list_claims(story: str, schema: SchemaConfig, labels: dict[str, list[Choice]],
                       mixed: list[_List]) -> tuple[dict[Span, str], list[Claim]]:
    """Why each label of a mixed list binds nothing, and a claim for each word that is not a value.

    The list's column is the one its labels name in the noun's table; a list
    whose labels name no column of that table is not a list of choices.
    """
    unlisted: dict[Span, str] = {}
    claims: list[Claim] = []
    for run in mixed:
        if not run.strays:
            continue
        named = [(o, c) for o in run.members for c in labels.get(o.label, []) if c.table == run.table]
        if not named:
            continue
        target = named[0][1].target
        where = f"{target[0]}.{target[1]}"
        first_stray = story[run.strays[0][0][0]:run.strays[0][0][1]]
        for occurrence, choice in named:
            if choice.target == target:
                unlisted[occurrence.span] = (f"not bound: listed with {first_stray!r}, which is not "
                                             f"a value of {where}")
        for (start, end), _ in run.strays:
            claims.append(Claim(text=story[start:end], span=(start, end), kind="attribute",
                                status="not_honored",
                                reason=f"not a value of {where} (values: {_values_text(schema, target)})"))
    return unlisted, claims


def _claim(story: str, occurrence: _Occurrence, choice: Choice | None, reason: str | None,
           restricted: dict[Target, list[Any]]) -> Claim:
    start, end = occurrence.span
    if occurrence.counted_from is not None:
        start = occurrence.counted_from
    if choice is None:
        return Claim(text=story[start:end], span=(start, end), kind="attribute",
                     status="not_honored", reason=reason)
    return Claim(text=story[start:end], span=occurrence.span, kind="attribute", status="honored",
                 declaration=_declaration(choice.target, restricted[choice.target]),
                 table=choice.table, column=choice.column, stated=str(choice.value),
                 params={"labels": tuple(restricted[choice.target])})


def _column(schema: SchemaConfig, target: Target) -> Column:
    table, name = target
    return next(c for c in schema.get_columns(table) if c.name == name)


def _in_template_order(schema: SchemaConfig, target: Target, named: list[Any]) -> list[Any]:
    choices = _column(schema, target).distribution_params.get("choices") or []
    return [c for c in choices if c in named]


def apply_bindings(schema: SchemaConfig, restricted: dict[Target, list[Any]]) -> None:
    """Restrict each bound column to its named choices, renormalising their weights."""
    for target, named in restricted.items():
        col = _column(schema, target)
        params = dict(col.distribution_params or {})
        choices = list(params.get("choices") or [])
        keep = [i for i, c in enumerate(choices) if c in named]
        params["choices"] = [choices[i] for i in keep]
        weights = params.get("probabilities")
        if weights:
            total = sum(float(weights[i]) for i in keep)
            params["probabilities"] = ([float(weights[i]) / total for i in keep] if total > 0
                                       else [1.0 / len(keep)] * len(keep))
        col.distribution_params = params


def exclude_label(schema: SchemaConfig, target: Target, label: Any) -> list[Any]:
    """Remove ``label`` from the column's choices, renormalising the weights of the rest.

    Returns the labels that remain, in template order.
    """
    choices = list(_column(schema, target).distribution_params.get("choices") or [])
    apply_bindings(schema, {target: [c for c in choices if c != label]})
    return list(_column(schema, target).distribution_params.get("choices") or [])
