"""Time windows a sentence states, and the date every sentence-built table ends by.

"in 2022", "from Jan 2023 to June 2024", "during Q3 2024", "between March
and September 2023", "since 2023", "over the last 18 months", "last year"
and "this year" each name one window of calendar days. :func:`find_windows`
reads them; relative ones end at ``today``, the reference date, which is
:data:`REFERENCE_DATE` unless the caller names another, so a seed gives the
same rows on any calendar day.

:func:`bound_dates` holds every event date of a schema inside a window, or
by the reference date when the sentence states none. A date that is not an
event (a birth date, an expiry, a maturity, a due date, a term's end) keeps
its range, and an event date that follows one (a hire date its birth date)
is held only by a window on its own event ("hired in 2022").
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from misata.clock import REFERENCE_DATE
from misata.errors import MisataError
from misata.interpretation import Claim
from misata.story_numbers import canonical_sentence

if TYPE_CHECKING:
    from typing_extensions import Self

    from misata.schema import Column, SchemaConfig

Span = tuple[int, int]


#: Words in the name of a date column that records something other than an event:
#: a birth, an expiry, a maturity, a due date or the end of a term.
EXEMPT_DATE_WORDS: tuple[str, ...] = ("birth", "dob", "expir", "valid_until", "maturity", "due_date",
                                      "end_date")

#: The column-name words of the date an event verb records, where the verb's own stem is not enough.
_EVENT_COLUMN_WORDS: dict[str, tuple[str, ...]] = {"joined": ("join", "hire")}

MANY_WINDOWS_REASON = "the sentence states more than one time window"
NO_DATE_REASON = "no event date of the sentence's tables can be held in it"
CURVE_OUTSIDE_WINDOW_REASON = "the outcome or rate curve's periods fall outside {start}..{end}"

FIRST_YEAR, LAST_YEAR = 1990, 2099


@dataclass(frozen=True)
class Window:
    """Calendar days a sentence names, both ends inclusive.

    ``span`` is in the coordinates of the text :func:`find_windows` read.
    ``relative`` marks a window measured back from today ("the last 18
    months", "since 2023", "this year", "last year"). ``event`` is the verb
    that dates the rows the window holds ("hired", "signed up"), or None
    when the window stands on its own ("payroll in 2022").
    """

    start: date
    end: date
    span: Span
    relative: bool
    event: str | None = None


def parse_today(value: date | str | None) -> date:
    """The reference date: :data:`REFERENCE_DATE` for ``None``, a date as given, or an ISO ``YYYY-MM-DD`` string."""
    if value is None:
        return REFERENCE_DATE
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            pass
    raise MisataError(f"today must be a date or an ISO date such as '2024-12-31', not {value!r}")


# --- reading windows ---------------------------------------------------------------

_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9,
           "oct": 10, "nov": 11, "dec": 12}
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
          r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_YEAR = r"(?:19|20)\d\d(?![\w%]|[.,/-]\d)"
# A verb dating the rows the window holds ("users who signed up in 2023").
_EVENT = (r"(?:(?P<event>(?:signed|sign)\s+up|joined|registered|enrolled|subscribed|hired|opened"
          r"|placed|booked|created|filed|made)\s+)")
_PREP = r"(?:in|during|throughout|for|within|across|over)\s+"

_SPAN = re.compile(
    rf"\b(?:{_EVENT})?(?:from|between)\s+(?:(?P<m1>{_MONTH})(?:\s+(?P<y1>{_YEAR}))?|(?P<y0>{_YEAR}))"
    rf"\s*(?:to|and|through|until|till|-)\s*(?:(?P<m2>{_MONTH})\s+)?(?P<y2>{_YEAR})", re.IGNORECASE)
_POINT = re.compile(
    rf"\b(?:{_EVENT})?{_PREP}(?:(?:the\s+)?(?P<q>q[1-4])\s+(?:of\s+)?(?P<qy>{_YEAR})"
    rf"|(?P<m>{_MONTH})\s+(?:of\s+)?(?P<my>{_YEAR})|(?P<y>{_YEAR}))", re.IGNORECASE)
_SINCE = re.compile(rf"\b(?:{_EVENT})?since\s+(?:(?P<m>{_MONTH})\s+)?(?P<y>{_YEAR})", re.IGNORECASE)
_RECENT = re.compile(
    rf"\b(?:{_EVENT})?(?:{_PREP})?the\s+(?:last|past|previous|prior)\s+(?:(?P<n>\d+)\s+)?"
    r"(?P<unit>day|week|month|quarter|year)(?P<plural>s)?\b", re.IGNORECASE)
_CALENDAR = re.compile(
    rf"\b(?:{_EVENT})?(?:(?:from|in|during|for|over|throughout)\s+)?(?P<which>last|this)\s+"
    r"(?P<unit>month|quarter|year)\b", re.IGNORECASE)
# A year followed by a plural noun counts things ("2023 orders"); these words do not.
_NOT_COUNTED = frozenset({"was", "is", "has", "as", "its", "this", "thus", "plus", "us", "years"})
_PLURAL_AFTER = re.compile(r"\s+([a-z]+s)\b", re.IGNORECASE)


def _month(word: str) -> int:
    return _MONTHS[word.lower()[:3]]


def _month_end(year: int, month: int) -> date:
    following = date(year + month // 12, month % 12 + 1, 1)
    return following - timedelta(days=1)


def _months_back(day: date, months: int) -> date:
    """The first day of the month ``months`` calendar months before ``day``'s."""
    index = day.year * 12 + day.month - 1 - months
    return date(index // 12, index % 12 + 1, 1)


def _year(text: str | None) -> int | None:
    return int(text) if text else None


def _span_window(m: re.Match[str], today: date) -> tuple[date, date, bool] | None:
    """"from Jan 2023 to June 2024", "between March and September 2023", "from 2021 to 2023"."""
    last_year = int(m["y2"])
    last_month = _month(m["m2"]) if m["m2"] else 12
    first_month = _month(m["m1"]) if m["m1"] else 1
    first_year = _year(m["y1"]) or _year(m["y0"])
    if first_year is None:
        first_year = last_year if first_month <= last_month else last_year - 1
    return date(first_year, first_month, 1), _month_end(last_year, last_month), False


def _point_window(m: re.Match[str], today: date) -> tuple[date, date, bool] | None:
    """"in 2022", "during Q3 2024", "in March 2024"."""
    if m["q"]:
        year, first = int(m["qy"]), 3 * (int(m["q"][1]) - 1) + 1
        return date(year, first, 1), _month_end(year, first + 2), False
    if m["m"]:
        year, month = int(m["my"]), _month(m["m"])
        return date(year, month, 1), _month_end(year, month), False
    year = int(m["y"])
    return date(year, 1, 1), date(year, 12, 31), False


def _since_window(m: re.Match[str], today: date) -> tuple[date, date, bool] | None:
    """"since 2023", "since March 2024": from then until today."""
    start = date(int(m["y"]), _month(m["m"]) if m["m"] else 1, 1)
    return start, today, True


def _recent_window(m: re.Match[str], today: date) -> tuple[date, date, bool] | None:
    """"over the last 18 months", "in the past two years", "the last 30 days": periods ending today."""
    if m["n"] is None and m["plural"]:
        return None
    n = int(m["n"] or 1)
    if n < 1:
        return None
    unit = m["unit"].lower()
    if unit in ("day", "week"):
        return today - timedelta(days=n * (7 if unit == "week" else 1) - 1), today, True
    if unit == "year":
        return date(today.year - n + 1, 1, 1), today, True
    span = 3 if unit == "quarter" else 1
    current = (today.month - 1) // span * span + 1
    return _months_back(date(today.year, current, 1), span * (n - 1)), today, True


def _calendar_window(m: re.Match[str], today: date) -> tuple[date, date, bool] | None:
    """"this year" until today; "last year", "last quarter", "last month" in full."""
    unit = m["unit"].lower()
    span = {"month": 1, "quarter": 3, "year": 12}[unit]
    current = date(today.year, (today.month - 1) // span * span + 1, 1)
    if m["which"].lower() == "this":
        return current, today, True
    start = _months_back(current, span)
    return start, current - timedelta(days=1), True


_READERS = ((_SPAN, _span_window), (_RECENT, _recent_window), (_CALENDAR, _calendar_window),
            (_SINCE, _since_window), (_POINT, _point_window))


def _years_in_range(m: re.Match[str]) -> bool:
    years = [int(y) for y in re.findall(r"(?:19|20)\d\d", m.group(0))]
    return all(FIRST_YEAR <= y <= LAST_YEAR for y in years)


def _counts_things(text: str, end: int) -> bool:
    """Whether a plural noun follows, making the figure before it a count ("in 2023 orders")."""
    after = _PLURAL_AFTER.match(text, end)
    return after is not None and after.group(1).lower() not in _NOT_COUNTED


def _event(m: re.Match[str]) -> str | None:
    """The verb dating the window's rows, lowercased with single spaces, or None."""
    return " ".join(m["event"].lower().split()) if m["event"] else None


def _candidates(text: str, today: date) -> Iterator[tuple[Span, date, date, bool, str | None]]:
    for pattern, read in _READERS:
        for m in pattern.finditer(text):
            if not _years_in_range(m) or _counts_things(text, m.end()):
                continue
            read_as = read(m, today)
            if read_as is not None and read_as[0] <= read_as[1]:
                yield (m.span(), *read_as, _event(m))


def _overlaps(span: Span, others: Sequence[Span]) -> bool:
    return any(span[0] < end and start < span[1] for start, end in others)


def find_windows(text: str, today: date, excluded: Sequence[Span] = ()) -> tuple[Window, ...]:
    """Every time window ``text`` states, in order, none overlapping another or ``excluded``.

    Figures written in words ("the past two years") are read as digits.
    Where two readings overlap, the earlier-starting and then the longer is
    kept. A year outside 1990..2099, a window that ends before it starts and
    a figure that counts things ("in 2023 orders") are not windows.
    """
    canonical = canonical_sentence(text)
    found: list[Window] = []
    taken: list[Span] = list(excluded)
    ordered = sorted(_candidates(canonical.text, today), key=lambda c: (c[0][0], c[0][0] - c[0][1]))
    for span, start, end, relative, event in ordered:
        written = canonical.written_span(span)
        if _overlaps(written, taken):
            continue
        taken.append(written)
        found.append(Window(start=start, end=end, span=written, relative=relative, event=event))
    return tuple(sorted(found, key=lambda w: w.span))


# --- bounding a schema -------------------------------------------------------------

_DATE_TYPES = ("date", "datetime")


def _instant(value: Any) -> datetime | None:
    """``value`` as a datetime when it is an ISO date or timestamp, else None."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", ""))
    except ValueError:
        return None


def _day(value: Any) -> date:
    return datetime.fromisoformat(str(value).replace("Z", "")).date()


def _end_of(day: date) -> datetime:
    return datetime.combine(day, datetime.max.time()).replace(microsecond=0)


def is_exempt(column_name: str) -> bool:
    """Whether a date column records something other than an event (see :data:`EXEMPT_DATE_WORDS`)."""
    name = column_name.lower()
    return any(word in name for word in EXEMPT_DATE_WORDS)


def _bound_lifecycles(schema: SchemaConfig, end: date) -> set[tuple[str, str]]:
    """End every lifecycle by ``end``; returns the timestamps they write."""
    owned: set[tuple[str, str]] = set()
    for lifecycle in getattr(schema, "lifecycles", None) or []:
        current = _instant(lifecycle.end) if lifecycle.end else None
        limit = _end_of(end)
        if current is None or current > limit:
            date_only = bool(lifecycle.end) and "T" not in str(lifecycle.end)
            lifecycle.end = end.isoformat() if date_only else limit.isoformat()
        owned.update((lifecycle.table, column) for column in lifecycle.timestamp_columns())
    return owned


def _bound_rules(schema: SchemaConfig, end: date) -> set[tuple[str, str]]:
    """Move each rule that reads a time past an instant as not yet happened back to ``end``.

    A ``when_then`` rule comparing a date column with ``>`` or ``>=`` against
    an instant ("decided after the data ends is still pending") bounds that
    column itself; returns the columns such rules bound.
    """
    owned: set[tuple[str, str]] = set()
    limit = _end_of(end)
    for table in schema.tables:
        for rule in table.constraints or []:
            if rule.type != "when_then" or rule.when_op not in (">", ">=") or not isinstance(rule.when_value, str):
                continue
            moment = _instant(rule.when_value)
            if moment is None:
                continue
            if moment > limit:
                rule.when_value = limit.isoformat() if "T" in rule.when_value else end.isoformat()
            owned.add((table.name, str(rule.when_column)))
    return owned


def _base_column(table: str, params: dict[str, Any]) -> tuple[str, str] | None:
    """The column a derived time follows, as ``(table, column)``."""
    if params.get("after_column"):
        return table, str(params["after_column"])
    if params.get("relative_to"):
        parent, _, column = str(params["relative_to"]).partition(".")
        return parent, column
    return None


def _clamp_range(where: str, params: dict[str, Any], end: date, start: date | None) -> None:
    """Hold a literal ``start``..``end`` range inside the window, or end it by ``end``."""
    if "start" not in params or "end" not in params:
        return
    if start is not None:
        params["start"], params["end"] = start.isoformat(), end.isoformat()
        return
    if _day(params["end"]) > end:
        params["end"] = end.isoformat()
    if _day(params["start"]) > end:
        raise MisataError(f"{where} starts on {params['start']}, after the reference date {end}; "
                          f"pass a later today= or state a window")


def _bound_column(table: str, column: Column, end: date, start: date | None) -> bool:
    """Bound one event date; returns whether all its values lie inside the window."""
    params = column.distribution_params
    _clamp_range(f"{table}.{column.name}", params, end, start)
    base = _base_column(table, params)
    if base is None:
        return "start" in params
    latest = _instant(params.get("latest"))
    if latest is None or latest > _end_of(end):
        params["latest"] = _end_of(end).isoformat()
    if params.get("max_date") == "today":
        del params["max_date"]
    return not is_exempt(base[1])


def records(event: str | None, column: str) -> bool:
    """Whether the date column ``column`` records the event the verb ``event`` names.

    A column records its verb's event when its name starts with the verb's
    stem ("hired" and ``hire_date``, "signed up" and ``signup_at``);
    "joined" also names a hire.
    """
    if event is None:
        return False
    name = column.lower()
    return any(name.startswith(word)
               for word in _EVENT_COLUMN_WORDS.get(event, (event.replace(" ", "")[:4],)))


def _follows_non_event(params: dict[str, Any]) -> bool:
    """Whether a date follows a same-row date that is not an event (a hire date its birth date)."""
    return bool(params.get("after_column")) and is_exempt(str(params["after_column"]))


def _draw_in_window(schema: SchemaConfig, table: str, column: Column, start: date, end: date) -> None:
    """Draw an event date that follows a non-event inside the window, and derive its base from it.

    A hire date follows the birth date by an age at hire. Held in a window,
    the hire date is drawn from the window and the birth date goes back from
    it by the same gap, so every age at hire stays inside the declared one.
    The base moves after the event in the table's columns, so it is drawn
    once the event exists.
    """
    params = column.distribution_params
    base_name = str(params["after_column"])
    low, high = int(params.get("min_delta_days", 1)), int(params.get("max_delta_days", 30))
    for key in ("after_column", "min_delta_days", "max_delta_days", "delta_shape", "latest", "max_date"):
        params.pop(key, None)
    params["start"], params["end"] = start.isoformat(), end.isoformat()
    columns = schema.columns[table]
    base = next(c for c in columns if c.name == base_name)
    base.distribution_params.update(after_column=column.name, min_delta_days=-high, max_delta_days=-low)
    columns.remove(base)
    columns.insert(columns.index(column) + 1, base)


def _leave_room_for_gaps(schema: SchemaConfig) -> None:
    """End each base column early enough that the time following it keeps its minimum gap."""
    columns = {(t, c.name): c for t, cols in (schema.columns or {}).items() for c in cols}
    for (table, _), column in columns.items():
        params = column.distribution_params
        base = _base_column(table, params)
        gap = int(params.get("min_delta_days") or 0)
        if base is None or gap <= 0 or params.get("latest") is None or base not in columns:
            continue
        base_params = columns[base].distribution_params
        if "start" not in base_params or "end" not in base_params:
            continue
        last = _day(params["latest"]) - timedelta(days=gap)
        if _day(base_params["end"]) > last >= _day(base_params["start"]):
            base_params["end"] = last.isoformat()


def _literal_ranges(schema: SchemaConfig, table: str) -> list[dict[str, Any]]:
    """The params of ``table``'s event dates drawn from a literal ``start``..``end`` range."""
    return [c.distribution_params for c in schema.get_columns(table)
            if c.type in _DATE_TYPES and not is_exempt(c.name) and _base_column(table, c.distribution_params) is None
            and "start" in c.distribution_params and "end" in c.distribution_params]


def _end_parents_first(schema: SchemaConfig) -> None:
    """End each parent's event dates a day before its children's, so a child that must follow fits.

    A child row comes after its parent; a parent drawn on the last day would
    push its children past their end. A parent time a relationship's
    ``parent_time`` reads, derived from another column, ends by that day as
    well, so every parent has children dated on or after it. Repeats until
    no range moves, so a grandparent ends before its child's parent.
    """
    for _ in range(len(schema.tables)):
        moved = False
        for rel in schema.relationships or []:
            children = _literal_ranges(schema, rel.child_table)
            if rel.parent_table == rel.child_table or not children:
                continue
            last = min(_day(p["end"]) for p in children) - timedelta(days=1)
            for params in _literal_ranges(schema, rel.parent_table):
                if _day(params["end"]) > last >= _day(params["start"]):
                    params["end"] = last.isoformat()
                    moved = True
            if rel.parent_time:
                moved = _end_derived_by(schema, rel.parent_table, rel.parent_time, last) or moved
        if not moved:
            return


def _end_derived_by(schema: SchemaConfig, table: str, column: str, last: date) -> bool:
    """Bring a derived time's ``latest`` back to the end of ``last``; True when it moved."""
    params = next((c.distribution_params for c in schema.get_columns(table)
                   if c.name == column and c.type in _DATE_TYPES), None)
    latest = _instant((params or {}).get("latest"))
    if params is None or latest is None or _base_column(table, params) is None:
        return False
    if latest <= _end_of(last):
        return False
    params["latest"] = _end_of(last).isoformat()
    return True


class HeldDates(tuple[tuple[str, str], ...]):
    """The ``(table, column)`` dates a window holds, as a tuple.

    ``left`` lists the event dates it leaves to their base: a date that
    follows a same-row date which is not an event (a hire date its birth
    date) is held only by a window on its own event ("hired in 2023").
    """

    left: tuple[tuple[str, str], ...]

    def __new__(cls, held: Sequence[tuple[str, str]],
                left: Sequence[tuple[str, str]] = ()) -> Self:
        dates = super().__new__(cls, held)
        dates.left = tuple(left)
        return dates


def bound_dates(schema: SchemaConfig, end: date, start: date | None = None, *,
                event: str | None = None) -> HeldDates:
    """Hold every event date of ``schema`` in ``start``..``end``, or by ``end`` when no start is given.

    A literal range becomes the window, or ends by ``end``; a time derived
    from another (``after_column``, ``relative_to``) gains ``latest`` at the
    end of ``end``; a lifecycle ends by it, and a rule that reads a later
    time as not yet happened reads from it. A column ``date_diff_to`` a date
    measures to ``end`` (``as_of``). Columns named for something other than
    an event keep their range. Raises :class:`MisataError` naming a column
    whose range starts after ``end``.

    ``event`` is the verb the window dates (:attr:`Window.event`). A date
    that follows a non-event (a hire date its birth date) is drawn in the
    window only when it records that event (see :func:`records`); staff on
    a 2022 payroll may have been hired years before, while staff hired in
    2022 were not. Otherwise it keeps following its base, ends by ``end``,
    and is listed in the result's ``left``. Returns the ``(table, column)``
    pairs whose every value then lies in the window.
    """
    owned = _bound_lifecycles(schema, end) | _bound_rules(schema, end)
    held: list[tuple[str, str]] = []
    left: list[tuple[str, str]] = []
    for table, columns in (schema.columns or {}).items():
        for column in list(columns):
            params = column.distribution_params
            if column.type == "float" and "date_diff_to" in params:
                params["as_of"] = end.isoformat()
            if column.type not in _DATE_TYPES or is_exempt(column.name):
                continue
            if (table, column.name) in owned:
                _clamp_range(f"{table}.{column.name}", params, end, start)
                held.append((table, column.name))
            elif start is not None and _follows_non_event(params) and records(event, column.name):
                _draw_in_window(schema, table, column, start, end)
                held.append((table, column.name))
            elif _bound_column(table, column, end, start):
                held.append((table, column.name))
            elif _follows_non_event(params):
                left.append((table, column.name))
    _leave_room_for_gaps(schema)
    _end_parents_first(schema)
    return HeldDates(held, left)


# --- curves and claims ---------------------------------------------------------------

def _curve_months(schema: SchemaConfig, window: Window) -> Iterator[date]:
    """The first day of every month an outcome curve or a dated rate covers."""
    for curve in schema.outcome_curves or []:
        if curve.time_unit != "month" or not curve.curve_points:
            continue
        first = _day(curve.start_date) if curve.start_date else window.start
        months = max(int(p.get("month", 1)) for p in curve.curve_points)
        yield date(first.year, first.month, 1)
        yield _months_back(date(first.year, first.month, 1), -(months - 1))
    for rate in schema.rate_curves or []:
        for point in rate.rate_points or []:
            period = str(point.get("period", ""))
            if re.fullmatch(r"\d{4}-\d{2}", period):
                yield date(int(period[:4]), int(period[5:]), 1)


def curve_outside(schema: SchemaConfig, window: Window) -> bool:
    """Whether a curve's or a dated rate's months reach outside ``window``."""
    first = date(window.start.year, window.start.month, 1)
    return any(month < first or month > window.end for month in _curve_months(schema, window))


def window_claim(text: str, window: Window, held: Sequence[tuple[str, str]], today: date,
                 today_given: bool) -> Claim:
    """The claim for a window bounding the dates in ``held``, named in its declaration.

    A relative window measured from the default reference date is
    interpreted, since the sentence did not say which day is today. A window
    on an event ("hired over the last 18 months") whose own date ``held``
    leaves to its base (see :class:`HeldDates`) is interpreted too, with the
    dates it does not hold named in the reason. A window that holds no date
    is not honoured.
    """
    if not held:
        return refused_window(text, window, NO_DATE_REASON)
    start, end = window.start.isoformat(), window.end.isoformat()
    columns = [f"{t}.{c}" for t, c in held]
    declaration = f"{', '.join(columns)} in {start}..{end}"
    guessed_today = window.relative and not today_given
    if guessed_today:
        declaration += f" (today taken as {today.isoformat()})"
    unheld = [f"{t}.{c}" for t, c in getattr(held, "left", ()) if records(window.event, c)]
    reason = (f"{', '.join(unheld)} follows a date that is not an event and is not held in the window"
              if unheld else None)
    return Claim(text=text, span=window.span, kind="window",
                 status="interpreted" if guessed_today or unheld else "honored",
                 declaration=declaration, reason=reason,
                 params={"start": start, "end": end, "columns": columns})


def refused_window(text: str, window: Window, reason: str) -> Claim:
    """A window that bounds nothing, with why."""
    return Claim(text=text, span=window.span, kind="window", status="not_honored", reason=reason,
                 params={"start": window.start.isoformat(), "end": window.end.isoformat()})
