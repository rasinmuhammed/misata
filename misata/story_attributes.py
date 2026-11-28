"""Choice labels a sentence names, and the template choices it leaves alone.

A choice label is a value of a categorical column ("monthly" for
``subscriptions.billing_cycle``). A label binds when it sits among the few
words that modify a table's noun ("monthly subscriptions", "auto and home
policies"): the column is restricted to the labels named there, keeping
their template weights. Every other occurrence of a label is reported as
unbound or ambiguous, so no recognised word goes unaccounted for.

Whatever the sentence did not state is listed as a :class:`Default`: row
counts, choice and boolean shares, numeric distributions and date windows.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from misata.interpretation import Claim, Default
from misata.schema import Column, SchemaConfig
from misata.story_claims import NUMBER_TOKEN, lowered

Span = tuple[int, int]
Target = tuple[str, str]

#: How many words, labels, adjectives and connectors together, may modify a noun.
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
#: As words in a sentence they almost never name a choice, so they are not
#: read as labels. Single characters and purely numeric labels are skipped
#: for the same reason: a lone letter is an initial, and a figure belongs to
#: the number ledger.
FUNCTION_WORDS = frozenset({
    "a", "an", "and", "as", "at", "be", "by", "do", "for", "he", "i", "if", "in", "is", "it",
    "me", "my", "no", "none", "not", "of", "on", "or", "other", "so", "the", "to", "up", "us",
    "we",
})

_CONNECTORS = frozenset({"and", "or"})
_TOKEN = re.compile(r"[a-z][a-z_]*")
_LAST_WORD = re.compile(r"(\w+)$")

# Parameters that describe a distribution's bounds, shape or derivation rather
# than its named parameters.
_NON_PARAMETERS = frozenset({
    "distribution", "min", "max", "decimals", "_distribution_is_default", "null_if",
    "depends_on", "mapping", "default", "sampling", "choices", "probabilities",
})
# A column whose values follow from other columns, not from a template choice.
_DERIVED = ("formula", "rollup", "date_diff_to")
_STRUCTURAL_TYPES = frozenset({"foreign_key", "text", "json", "array"})
# The parameters each common family reads; a prior laid under a declaration
# can leave another family's parameters behind, which the draw ignores.
_FAMILY_PARAMETERS: dict[str, tuple[str, ...]] = {
    "normal": ("mean", "std"), "lognormal": ("mu", "sigma"), "beta": ("a", "b"), "uniform": (),
}
# Parameters that give a numeric column a shape of its own.
_SHAPE_PARAMETERS = ("mean", "std", "mu", "sigma", "choices")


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


def normalise(label: Any) -> str:
    """``label`` as a sentence would write it: lower case, ``_`` and ``-`` as spaces."""
    return " ".join(re.sub(r"[_-]", " ", str(label).lower()).split())


def _readable(label: str) -> bool:
    return len(label) > 1 and label not in FUNCTION_WORDS and any(ch.isalpha() for ch in label)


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


def _occurrences(text: str, labels: Iterable[str], excluded: Sequence[Span]) -> list[_Occurrence]:
    """Each label occurrence in ``text``, longest label first, none overlapping."""
    taken: list[Span] = list(excluded)
    found: list[_Occurrence] = []
    for label in sorted(labels, key=lambda lab: (-len(lab), lab)):
        for match in _label_pattern(label).finditer(text):
            start, end = match.span()
            if any(s < end and start < e for s, e in taken):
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


def _ends_run(word: str, noun_table: Callable[[str], str | None]) -> bool:
    return word in BREAKERS or word[0].isdigit() or noun_table(word) is not None


def _modifiers(text: str, noun_start: int, by_end: dict[int, _Occurrence],
               noun_table: Callable[[str], str | None]) -> list[_Occurrence]:
    """The labels among the words directly modifying a noun.

    Walking back from the noun, the run takes at most ``WINDOW_WORDS`` words:
    labels, other modifiers ("monthly paid subscriptions") and the
    connectors "and", "or" and commas, after each of which the next word must
    be a label ("monthly and annual subscriptions"). A determiner,
    preposition, relative word or verb, a figure or another table's noun ends
    the run.
    """
    members: list[_Occurrence] = []
    words, pos, joined = 0, noun_start, False
    while words < WINDOW_WORDS:
        end, comma = _step_back(text, pos)
        if comma and not words:
            break
        joined = joined or comma
        occurrence = by_end.get(end)
        if occurrence is not None:
            words += len(occurrence.label.split())
            if words > WINDOW_WORDS:
                break
            members.append(occurrence)
            pos, joined = occurrence.span[0], False
            continue
        word = _LAST_WORD.search(text, 0, end)
        if word is None or joined or _ends_run(word.group(1), noun_table):
            break
        if word.group(1) in _CONNECTORS:
            if not words:
                break
            joined = True
        words += 1
        pos = word.start(1)
    return members


def _windows(text: str, occurrences: list[_Occurrence],
             noun_table: Callable[[str], str | None]) -> dict[Span, tuple[str, str]]:
    """For each occurrence that modifies a noun: the noun's table and the noun."""
    by_end = {o.span[1]: o for o in occurrences}
    windows: dict[Span, tuple[str, str]] = {}
    for table, start in _nouns(text, noun_table):
        noun = _TOKEN.match(text, start)
        for occurrence in _modifiers(text, start, by_end, noun_table):
            windows.setdefault(occurrence.span, (table, noun.group(0) if noun else table))
    return windows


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
    subscriptions and annual subscriptions") restrict it to all of them.
    """
    domain = {normalise(w) for w in domain_words}
    labels = choice_labels(schema)
    text = lowered(story)
    occurrences = _with_counts(text, _occurrences(text, labels, excluded))
    windows = _windows(text, occurrences, noun_table)
    binding = AttributeBinding()
    decided: list[tuple[_Occurrence, Choice | None, str | None]] = []
    for occurrence in occurrences:
        window = windows.get(occurrence.span)
        if window is None and occurrence.label in domain and occurrence.counted_from is None:
            continue
        choice, reason = (None, COUNT_PER_LABEL_REASON) if occurrence.counted_from is not None \
            else _decide(occurrence.label, labels[occurrence.label], window, locked)
        decided.append((occurrence, choice, reason))
        if choice is not None:
            named = binding.restricted.setdefault(choice.target, [])
            if choice.value not in named:
                named.append(choice.value)
    for target, named in binding.restricted.items():
        binding.restricted[target] = _in_template_order(schema, target, named)
    binding.claims = [_claim(story, occurrence, choice, reason, binding.restricted)
                      for occurrence, choice, reason in decided]
    return binding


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
                 table=choice.table, column=choice.column, stated=str(choice.value))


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


# ── defaults ──────────────────────────────────────────────────────────────

def _number(value: Any) -> str:
    return f"{value:g}" if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)


def _percent(share: Any) -> str:
    return f"{round(float(share) * 100, 2):g}%"


def _describe_choices(params: dict[str, Any]) -> str:
    choices = params.get("choices") or []
    weights = params.get("probabilities")
    if weights and len(weights) == len(choices):
        return " / ".join(f"{c} {_percent(w)}" for c, w in zip(choices, weights, strict=True))
    how = params.get("sampling") or "uniform"
    return f"{how} over " + ", ".join(str(c) for c in choices)


def _describe_distribution(params: dict[str, Any]) -> str | None:
    """``lognormal mu=4.6 sigma=0.9, min 0``, or a bare constant for ``{"value": x}``."""
    if "value" in params and "distribution" not in params:
        return _number(params["value"])
    name = params.get("distribution")
    if not name:
        return None
    named = _FAMILY_PARAMETERS.get(str(name))
    shape = " ".join(f"{k}={_number(v)}" for k, v in params.items()
                     if (k in named if named is not None else k not in _NON_PARAMETERS)
                     and isinstance(v, (int, float)) and not isinstance(v, bool))
    text = f"{name} {shape}".rstrip()
    bounds = [f"{k} {_number(params[k])}" for k in ("min", "max") if k in params]
    return ", ".join([text, *bounds])


def _describe_mapping(params: dict[str, Any]) -> str:
    parts = [f"{key} {_describe_distribution(spec) or spec}"
             for key, spec in params["mapping"].items() if isinstance(spec, dict)]
    if isinstance(params.get("default"), dict):
        parts.append(f"otherwise {_describe_distribution(params['default'])}")
    text = f"by {params['depends_on']}: " + "; ".join(parts)
    return text + (f"; min {_number(params['min'])}" if "min" in params else "")


def _describe_date(params: dict[str, Any]) -> str | None:
    window = f"{params['start']} to {params['end']}" if "start" in params and "end" in params else None
    anchor = params.get("after_column") or params.get("relative_to")
    if anchor is None:
        return window
    lag = f"{params.get('min_delta_days', 0)} to {params.get('max_delta_days', '?')} days after {anchor}"
    return f"{lag}, within {window}" if window else lag


def _structural(col: Column) -> bool:
    name = col.name.lower()
    return (col.unique or col.type in _STRUCTURAL_TYPES or name == "id" or name.endswith("_id")
            or any(k in (col.distribution_params or {}) for k in _DERIVED))


def _describe_numeric(col: Column, params: dict[str, Any], domain: str | None,
                      locale: str | None) -> str | None:
    """The distribution the generator draws a numeric column from.

    The generator lays the domain's prior for the column's name under the
    declared parameters, and a column declaring no shape of its own takes
    that prior's shape. Without a domain prior, such a column draws from the
    semantic profile its name matches.
    """
    from misata.domain_priors import apply_domain_priors, apply_locale_priors, get_column_prior

    resolved = apply_domain_priors(domain, col.name, params) if domain else params
    if locale and locale != "en_US":
        resolved = apply_locale_priors(col.name, resolved, locale)
    if not params.get("_distribution_is_default"):
        return _describe_distribution(resolved)
    if domain and get_column_prior(domain, col.name) is not None:
        return f"domain prior for {col.name!r}: {_describe_distribution(resolved)}"
    if any(k in params for k in _SHAPE_PARAMETERS):
        return _describe_distribution(params)
    from misata.profiles import match_profile

    profile = match_profile(col.name)
    source = f"domain prior for {col.name!r} ({profile})" if profile else \
        f"generator default for {col.name!r}"
    bounds = [f"{k} {_number(params[k])}" for k in ("min", "max") if k in params]
    return ", ".join([source, *bounds])


def describe_default(col: Column, domain: str | None = None, locale: str | None = None) -> str | None:
    """How the generator fills ``col``, or ``None`` for a structural column.

    ``domain`` and ``locale`` select the priors the generator applies to
    numeric columns.
    """
    params = col.distribution_params or {}
    if _structural(col):
        return None
    if col.type in ("date", "datetime", "time"):
        return _describe_date(params)
    if col.type == "boolean":
        return f"true {_percent(params['probability'])}" if "probability" in params else None
    if params.get("choices"):
        return _describe_choices(params)
    if "depends_on" in params and isinstance(params.get("mapping"), dict):
        return _describe_mapping(params)
    if col.type in ("int", "float"):
        return _describe_numeric(col, params, domain, locale)
    return _describe_distribution(params)


def collect_defaults(schema: SchemaConfig, claims: Iterable[Claim]) -> tuple[Default, ...]:
    """Every template choice no claim set, in table order then column order.

    A table's row count is a default unless a stated count was honoured; a
    column is a default unless a claim that took effect names it.
    """
    claims = list(claims)
    realism = schema.realism
    domain = schema.domain or getattr(realism, "domain_hint", None)
    locale = getattr(realism, "locale", None)
    counted = {c.table for c in claims if c.kind == "count" and c.status == "honored"}
    claimed = {(c.table, c.column) for c in claims if c.column and c.status != "not_honored"}
    defaults: list[Default] = []
    for table in schema.tables:
        if table.name not in counted:
            defaults.append(Default(table.name, None, f"rows = {table.row_count}"))
        for col in schema.get_columns(table.name):
            if (table.name, col.name) in claimed:
                continue
            value = describe_default(col, domain, locale)
            if value is not None:
                defaults.append(Default(table.name, col.name, value))
    return tuple(defaults)
