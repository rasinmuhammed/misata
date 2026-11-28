"""Deterministic parsing for structured spec prompts.

Some "stories" are not stories: they are schemas written in prose, with exact
table lists, exact row counts, column lists, FK rules, and enumerations
("Table 1: customers / Rows: exactly 500 / Columns: ... / customer_id must
match values from customers table"). Sending a spec like that through an LLM
and hoping it obeys is fragile, and truncation on token-capped providers makes
it worse. So both story paths check here first: when a prompt looks like a
spec, it is parsed deterministically, and "exactly 500" means exactly 500.

Rules the parser cannot translate are collected in the report and surfaced as
warnings, never guessed at.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

if TYPE_CHECKING:
    from misata.schema import Column, Relationship, SchemaConfig
    from misata.semantic import SemanticInference

_log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------

_TABLE_HEADER_RE = re.compile(r"(?im)^\s*table\s*\d*\s*[:\-]\s*([A-Za-z_][\w]*)\s*$")
_ROWS_RE = re.compile(r"(?i)\brows?\b\s*[:\-]?\s*(?:exactly\s*)?([\d][\d,]*)")
_COLUMNS_MARK_RE = re.compile(r"(?i)^\s*columns?\s*[:\-]?\s*$")
_IDENT_LINE_RE = re.compile(r"^\s*([a-z][a-z0-9_]*)\s*$")
_ARROW_FK_RE = re.compile(r"([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*(?:→|->)\s*([A-Za-z_]\w*)\.([A-Za-z_]\w*)")
_MATCH_FK_RE = re.compile(r"(?i)\b([a-z_]\w*)\b\s+must match values? from\s+(?:the\s+)?([a-z_]\w*)\s+table")
_RANGE_RE = re.compile(r"(?i)\b([a-z_]\w*?)s?\b\s+must be\s+(-?\d+)\s+(?:to|-|through)\s+(-?\d+)")
# The same sentence shape for dates, so a spec can bound the window that
# decides whether a child row can postdate its parent.
_DATE_RANGE_RE = re.compile(
    r"(?i)\b([a-z_]\w*)\b\s+must be\s+(\d{4}-\d{2}-\d{2})\s+(?:to|-|through)\s+(\d{4}-\d{2}-\d{2})"
)
_ENUM_HEAD_RE = re.compile(r"(?i)^\s*(.+?)\s+(?:must (?:only )?be|types?)\s*:\s*$")
_VAR_POOL_RE = re.compile(r"(?m)^\s*([a-z_]\w*)\s*:\s*(.+,.+)$")
_ENUM_ITEM_RE = re.compile(r"^\s*([A-Z][A-Za-z0-9 /&\-]{0,38})\s*$")

_BOOLEAN_NAMES = {"verified_purchase", "follow_up_required", "is_active", "paid", "churned"}
_SENTIMENT_CHOICES = ["positive", "neutral", "negative"]


def looks_like_spec(text: str) -> bool:
    """A prompt is a spec when it declares tables with explicit structure."""
    if not text or len(text) < 200:
        return False
    headers = _TABLE_HEADER_RE.findall(text)
    if len(headers) >= 2:
        return True
    return bool(headers) and bool(_ROWS_RE.search(text)) and "column" in text.lower()


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

@dataclass
class SpecReport:
    tables: int = 0
    relationships: int = 0
    enums: int = 0
    ranges: int = 0
    templates: int = 0
    curves: int = 0
    refined: int = 0
    untranslated: List[str] = field(default_factory=list)
    # Columns whose values are contractual (FKs, PKs, declared enums, declared
    # ranges, realized templates). An LLM refinement pass may add a coupling
    # to them but can never change their pools or bounds.
    locked: Dict[str, List[str]] = field(default_factory=dict)

    def lock(self, table: str, column: str) -> None:
        self.locked.setdefault(table, []).append(column)

    def summary(self) -> str:
        line = (
            f"Structured spec parsed deterministically: {self.tables} table(s), "
            f"{self.relationships} foreign key(s), {self.enums} enumeration(s), "
            f"{self.ranges} range rule(s), {self.templates} text template(s), "
            f"{self.curves} declared curve(s)."
        )
        if self.refined:
            line += f" LLM refined {self.refined} column(s) within the locked contract."
        if self.untranslated:
            line += " Rules not translated (listed, not guessed): " + "; ".join(
                self.untranslated[:6]
            )
        return line

    def emit(self, warn_untranslated: bool = True) -> None:
        """Report the parse: a warning when a rule was left out, a log line otherwise.

        A caller that reports each untranslated rule itself passes
        ``warn_untranslated=False`` and the summary is only logged.
        """
        if self.untranslated and warn_untranslated:
            from misata.exceptions import ConformanceWarning, warn

            warn(self.summary(), ConformanceWarning)
        else:
            _log.info(self.summary())


@dataclass
class _TableSpec:
    name: str
    rows: int
    columns: List[str] = field(default_factory=list)
    body: str = ""


def stated_row_counts(text: str) -> List[Tuple[str, int, Tuple[int, int]]]:
    """Each table block's stated row count with the span of the words stating it.

    Only blocks that state a count are listed; a block without one takes the
    default row count, which the spec did not ask for.
    """
    matches = list(_TABLE_HEADER_RE.finditer(text))
    counts: List[Tuple[str, int, Tuple[int, int]]] = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        rows_m = _ROWS_RE.search(text, m.end(), end)
        if rows_m:
            counts.append((m.group(1), int(rows_m.group(1).replace(",", "")), rows_m.span()))
    return counts


def _split_tables(text: str, default_rows: int) -> List[_TableSpec]:
    matches = list(_TABLE_HEADER_RE.finditer(text))
    specs: List[_TableSpec] = []
    for i, m in enumerate(matches):
        name = m.group(1)
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[m.end() : end]
        rows_m = _ROWS_RE.search(body)
        rows = int(rows_m.group(1).replace(",", "")) if rows_m else default_rows

        columns: List[str] = []
        lines = body.split("\n")
        j = 0
        while j < len(lines):
            if _COLUMNS_MARK_RE.match(lines[j]):
                j += 1
                while j < len(lines):
                    line = lines[j].strip()
                    if not line:
                        # allow a single blank inside the column list
                        if j + 1 < len(lines) and _IDENT_LINE_RE.match(lines[j + 1]):
                            j += 1
                            continue
                        break
                    ident = _IDENT_LINE_RE.match(line)
                    if not ident:
                        break
                    columns.append(ident.group(1))
                    j += 1
                break
            j += 1
        specs.append(_TableSpec(name=name, rows=rows, columns=columns, body=body))
    # A repeated later mention ("Row counts must be exactly: customers: 500")
    # never overrides the block declaration; blocks are the source of truth.
    return specs


def _singular(word: str) -> str:
    w = word.lower()
    if w.endswith("ies"):
        return w[:-3] + "y"
    if w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _find_column(table: _TableSpec, phrase: str) -> Optional[str]:
    """Match an enum heading like 'Ticket categories' or 'Interaction types'
    to a column of the table. Score every column by token overlap (an exact
    token match outweighs a substring hit) so 'category' beats 'ticket_id'
    and 'interaction_type' beats 'interaction_id'."""
    tokens = [_singular(t) for t in re.findall(r"[A-Za-z_]+", phrase)]
    best: Optional[str] = None
    best_score = 0
    for col in table.columns:
        base = col.lower()
        score = 0
        for t in tokens:
            if not t:
                continue
            if t == base:
                score += 3
            elif t in base or base in t:
                score += 1
        if score > best_score or (score == best_score and score and best and len(col) < len(best)):
            best, best_score = col, score
    return best



def _find_column_anywhere(specs: List["_TableSpec"], phrase: str,
                          exclude: Optional[str] = None) -> Optional[Tuple[str, str]]:
    """Find the one table that owns the column an unscoped rule names.

    Rules written after every table ("Rules: status must only be: ...") land in
    the last table's text, so they were only ever matched against that table.
    The example shipped in the product works purely because its one enum
    belongs to the last table; a spec with enums on two tables silently lost
    all but the last. Attach by column name instead, and only when exactly one
    table has it, so an ambiguous name is reported rather than guessed.
    """
    hits = []
    for t in specs:
        if exclude is not None and t.name == exclude:
            continue
        col = _find_column(t, phrase)
        if col:
            hits.append((t.name, col))
    return hits[0] if len(hits) == 1 else None

def _collect_enum_items(lines: List[str], start: int) -> Tuple[List[str], int]:
    items: List[str] = []
    j = start
    while j < len(lines):
        line = lines[j].strip()
        if not line:
            if items:
                break
            j += 1
            continue
        m = _ENUM_ITEM_RE.match(line)
        if not m or line.endswith(":"):
            break
        items.append(m.group(1).strip())
        j += 1
    return items, j


def _parse_templates(
    body: str, table: _TableSpec, report: SpecReport
) -> Dict[str, Dict[str, Any]]:
    """'Generate <col> using template' + variable pools + an example sentence
    becomes native template params: each pool value found in the example is
    replaced by its {slot}, and the engine fills slots per row. If the spec
    already writes {placeholder} syntax, it is taken as-is."""
    out: Dict[str, Dict[str, Any]] = {}
    tmpl_m = re.search(r"(?i)generate\s+([a-z_]\w*)\s+using\s+template", body)
    if not tmpl_m:
        return out
    col = tmpl_m.group(1)
    if col not in table.columns:
        return out

    pools: Dict[str, List[str]] = {}
    for pm in _VAR_POOL_RE.finditer(body):
        values = [v.strip() for v in pm.group(2).split(",") if v.strip()]
        if len(values) >= 2:
            pools[pm.group(1)] = values

    ex_m = re.search(r'(?i)example[^\n]*:\s*\n\s*"([^"]+)"', body)
    if not ex_m or not pools:
        report.untranslated.append(f"template for '{col}' lacked an example or pools")
        return out
    template = ex_m.group(1)

    if "{" not in template:
        # A concrete example sentence: slot it by swapping each pool value
        # found in it for its {pool_name} placeholder.
        slotted = False
        for pool_name, values in pools.items():
            hit = next((v for v in values if v.lower() in template.lower()), None)
            if hit:
                template = re.sub(
                    re.escape(hit), "{" + pool_name + "}", template,
                    count=1, flags=re.IGNORECASE,
                )
                slotted = True
        if not slotted:
            report.untranslated.append(
                f"template example for '{col}' matched no variable pools"
            )
            return out

    out[col] = {"templates": [template], "variables": pools}
    report.templates += 1
    return out


_MONTHS_3 = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
             "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}

_CURVE_HEAD_RE = re.compile(
    r"(?im)^\s*(?:revenue\s+)?curve\s+on\s+([a-z_]\w*)\.([a-z_]\w*)\s+by\s+([a-z_]\w*)\s*:\s*$"
)
_CURVE_POINT_RE = re.compile(
    r"(?i)\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\s+"
    r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\b"
)


def _extract_curves(text: str, report: "SpecReport") -> List[Dict[str, Any]]:
    """Parse `curve on <table>.<column> by <time_column>:` blocks.

    A spec could state every table, row count, key and enum exactly and had no
    way at all to say what a total must come to, which is the one thing this
    engine is for. The block was simply dropped, and silently: a spec carrying
    twelve months of declared revenue parsed as a clean success with no curve
    and no complaint.
    """
    curves: List[Dict[str, Any]] = []
    for head in _CURVE_HEAD_RE.finditer(text):
        table, column, time_column = head.group(1), head.group(2), head.group(3)
        # Read forward to the next blank-line-separated block or table header.
        tail = text[head.end():]
        stop = re.search(r"(?im)^\s*(?:table\s*\d*\s*[:\-]|rows?\s*[:\-])", tail)
        body = tail[: stop.start()] if stop else tail

        points: List[Dict[str, Any]] = []
        seen = set()
        for month_token, raw in _CURVE_POINT_RE.findall(body):
            month = _MONTHS_3[month_token.lower()[:3]]
            if month in seen:
                continue
            seen.add(month)
            points.append({"month": month, "value": float(raw.replace(",", ""))})

        if len(points) < 2:
            report.untranslated.append(
                f"{table}.{column}: curve block found but fewer than two month "
                f"values could be read from it"
            )
            continue

        points.sort(key=lambda p: p["month"])
        curves.append({
            "table": table, "column": column, "time_column": time_column,
            "time_unit": "month", "pattern_type": "custom",
            "value_mode": "absolute", "curve_points": points,
        })
    return curves


_Key = Tuple[str, str]


@dataclass
class _SpecRules:
    """Column rules read from a spec, keyed by ``(table, column)``."""

    fks: Dict[_Key, _Key] = field(default_factory=dict)
    enums: Dict[_Key, List[str]] = field(default_factory=dict)
    ranges: Dict[_Key, Tuple[int, int]] = field(default_factory=dict)
    date_ranges: Dict[_Key, Tuple[str, str]] = field(default_factory=dict)
    template_choices: Dict[_Key, Dict[str, Any]] = field(default_factory=dict)


def _collect_foreign_keys(specs: List[_TableSpec], text: str) -> Dict[_Key, _Key]:
    """Foreign keys in both syntaxes, as ``(child, col) -> (parent, key)``.

    The arrow syntax is read from the whole text, because rules often live in
    a final validation section rather than in the table block.
    """
    by_name = {t.name: t for t in specs}
    fks: Dict[_Key, _Key] = {}

    for t in specs:
        for m in _MATCH_FK_RE.finditer(t.body):
            col, parent = m.group(1), m.group(2)
            if parent in by_name and col in t.columns and parent != t.name:
                parent_key = col if col in by_name[parent].columns else (
                    by_name[parent].columns[0] if by_name[parent].columns else col
                )
                fks[(t.name, col)] = (parent, parent_key)

    def _is_pk(tbl: str, col: str) -> bool:
        cols = by_name[tbl].columns
        return bool(cols) and cols[0] == col

    for m in _ARROW_FK_RE.finditer(text):
        lt, lc, rt, rc = m.groups()
        if lt not in by_name or rt not in by_name or lt == rt:
            continue
        # The side whose column is its own primary key is the parent; when
        # neither or both are, the left side is.
        if _is_pk(rt, rc) and not _is_pk(lt, lc):
            parent, pk, child, ck = rt, rc, lt, lc
        else:
            parent, pk, child, ck = lt, lc, rt, rc
        if ck in by_name[child].columns:
            fks[(child, ck)] = (parent, pk)
    return fks


def _collect_enums(t: _TableSpec, specs: List[_TableSpec], rules: _SpecRules,
                   report: SpecReport) -> None:
    lines = t.body.split("\n")
    for j, line in enumerate(lines):
        em = _ENUM_HEAD_RE.match(line.strip())
        if not em:
            continue
        # Match on the whole heading ("Interaction types") so words the head
        # pattern consumed, like "types", still count as tokens.
        phrase = re.sub(r"(?i)\b(must|only|be)\b", " ", line)
        col = _find_column(t, phrase)
        items, _ = _collect_enum_items(lines, j + 1)
        if col and len(items) >= 2:
            rules.enums[(t.name, col)] = items
            report.enums += 1
            continue
        found = _find_column_anywhere(specs, phrase, exclude=t.name) if len(items) >= 2 else None
        if found:
            rules.enums[found] = items
            report.enums += 1
        elif items:
            report.untranslated.append(
                f"{t.name}: enumeration '{em.group(1)}' matched no column"
            )


def _collect_ranges(t: _TableSpec, specs: List[_TableSpec], rules: _SpecRules,
                    report: SpecReport) -> None:
    for dm in _DATE_RANGE_RE.finditer(t.body):
        owner, col = t.name, _find_column(t, dm.group(1))
        if not col:
            found = _find_column_anywhere(specs, dm.group(1), exclude=t.name)
            if found:
                owner, col = found
        if col:
            rules.date_ranges[(owner, col)] = (dm.group(2), dm.group(3))
            report.ranges += 1

    for rm in _RANGE_RE.finditer(t.body):
        col = _find_column(t, rm.group(1))
        key = (t.name, col) if col else _find_column_anywhere(specs, rm.group(1), exclude=t.name)
        if key:
            rules.ranges[key] = (int(rm.group(2)), int(rm.group(3)))
            report.ranges += 1


def _collect_rules(specs: List[_TableSpec], text: str, report: SpecReport) -> _SpecRules:
    """Every foreign key, enumeration, range and template the spec declares."""
    rules = _SpecRules(fks=_collect_foreign_keys(specs, text))
    for t in specs:
        _collect_enums(t, specs, rules, report)
        _collect_ranges(t, specs, rules, report)
        for col, variants in _parse_templates(t.body, t, report).items():
            rules.template_choices[(t.name, col)] = variants
    return rules


_DATE_SUFFIXES = ("_date", "_at", "_on", "_for", "_until", "_from", "_time")
_DATE_PREFIXES = ("date_", "signed_up", "hired", "issued", "scheduled", "completed",
                  "cancelled", "started", "ended", "closed", "shipped", "delivered",
                  "renewed", "expires")


def _declared_column(t: _TableSpec, name: str, rules: _SpecRules,
                     relationships: List["Relationship"],
                     report: SpecReport) -> Optional["Column"]:
    """The column a spec rule fixes, locked in the report, or None."""
    from misata.schema import Column, Relationship

    key = (t.name, name)
    if key in rules.fks:
        parent, pk = rules.fks[key]
        relationships.append(Relationship(
            parent_table=parent, child_table=t.name,
            parent_key=pk, child_key=name,
        ))
        report.relationships += 1
        report.lock(t.name, name)
        return Column(name=name, type="foreign_key", nullable=False)
    if key in rules.template_choices:
        report.lock(t.name, name)
        return Column(name=name, type="text",
                      distribution_params=dict(rules.template_choices[key]))
    if key in rules.enums:
        report.lock(t.name, name)
        return Column(name=name, type="categorical",
                      distribution_params={"choices": rules.enums[key]})
    if key in rules.date_ranges:
        start, end = rules.date_ranges[key]
        report.lock(t.name, name)
        return Column(name=name, type="date",
                      distribution_params={"start": start, "end": end})
    if key in rules.ranges:
        lo, hi = rules.ranges[key]
        report.lock(t.name, name)
        return Column(name=name, type="int", distribution_params={"min": lo, "max": hi})
    return None


def _inferred_column(t: _TableSpec, i: int, name: str, inference: "SemanticInference",
                     report: SpecReport) -> "Column":
    """A column no spec rule fixes, typed from its name."""
    from misata.schema import Column

    if name == "sentiment" or name.endswith("_sentiment"):
        return Column(name=name, type="categorical",
                      distribution_params={"choices": list(_SENTIMENT_CHOICES)})
    if name in _BOOLEAN_NAMES or name.startswith(("is_", "has_")):
        return Column(name=name, type="boolean")
    if i == 0 and (name == "id" or name.endswith("_id")):
        report.lock(t.name, name)
        return Column(name=name, type="int", unique=True,
                      distribution_params={"min": 1, "max": max(t.rows * 10, 1000)})

    inferred = inference.infer_column(name)
    if inferred is not None:
        itype, iparams = inferred
        return Column(name=name, type=itype, distribution_params=iparams)
    # `_on` and `_for` are how English writes dates (issued_on, scheduled_for),
    # so they read as dates rather than free text.
    if (name.endswith(_DATE_SUFFIXES) or name in ("date", "created", "updated")
            or name.startswith(_DATE_PREFIXES)):
        return Column(name=name, type="date",
                      distribution_params={"start": "2024-01-01", "end": "2025-12-31"})
    if name.endswith(("_score", "_votes", "_minutes", "quantity", "_count")):
        return Column(name=name, type="int", distribution_params={"min": 1, "max": 100})
    if name.endswith(("amount", "revenue", "price")):
        return Column(name=name, type="float",
                      distribution_params={"min": 10, "max": 10_000, "decimals": 2})
    return Column(name=name, type="text")


def _declared_curves(text: str, built: Set[str], columns: Dict[str, List["Column"]],
                     report: SpecReport) -> List[Dict[str, Any]]:
    """The spec's curves whose table and columns were built.

    A curve naming a table or column the spec never built is reported rather
    than dropped, because the whole point of this path is that what you wrote
    is what you get.
    """
    outcome_curves = []
    for spec_curve in _extract_curves(text, report):
        table_name, column_name = spec_curve["table"], spec_curve["column"]
        if table_name not in built:
            report.untranslated.append(
                f"curve on {table_name}.{column_name}: no table named "
                f"{table_name!r} was declared")
            continue
        known = {c.name for c in columns.get(table_name, [])}
        missing = [c for c in (column_name, spec_curve["time_column"]) if c not in known]
        if missing:
            report.untranslated.append(
                f"curve on {table_name}.{column_name}: {table_name} has no "
                f"column {', '.join(repr(m) for m in missing)}")
            continue
        outcome_curves.append(spec_curve)
    return outcome_curves


def parse_spec(text: str, default_rows: int = 1000) -> Tuple["SchemaConfig", SpecReport]:
    from misata.schema import SchemaConfig, Table
    from misata.semantic import SemanticInference

    report = SpecReport()
    specs = _split_tables(text, default_rows)
    if not specs:
        raise ValueError("No table blocks found in the spec.")
    report.tables = len(specs)
    inference = SemanticInference()
    rules = _collect_rules(specs, text, report)

    # Known prose rules we deliberately do not fake
    if re.search(r"(?i)sentiment must match rating", text):
        report.untranslated.append(
            "'sentiment must match rating' coupling (columns generated independently)"
        )

    tables: List[Table] = []
    columns: Dict[str, List[Column]] = {}
    relationships: List[Relationship] = []

    for t in specs:
        cols: List[Column] = []
        for i, name in enumerate(t.columns):
            declared = _declared_column(t, name, rules, relationships, report)
            cols.append(declared if declared is not None
                        else _inferred_column(t, i, name, inference, report))
        if not cols:
            report.untranslated.append(f"{t.name}: no columns found; skipped")
            continue
        tables.append(Table(name=t.name, row_count=t.rows, columns=[c.name for c in cols]))
        columns[t.name] = cols

    built = {t.name for t in tables}
    relationships = [
        r for r in relationships if r.parent_table in built and r.child_table in built
    ]

    outcome_curves = _declared_curves(text, built, columns, report)
    report.curves = len(outcome_curves)

    return SchemaConfig(
        name="spec prompt",
        description="Parsed deterministically from a structured spec prompt",
        tables=tables, columns=columns, relationships=relationships, seed=42,
        outcome_curves=outcome_curves,
    ), report


# ---------------------------------------------------------------------------
# LLM refinement of a parsed spec (the hybrid path)
# ---------------------------------------------------------------------------
# The parser owns the contract; the model owns the semantics. After parsing,
# an LLM may be asked to refine UNLOCKED columns (realistic distributions,
# better text types) and to translate open prose rules into conditional
# mappings ("sentiment must match rating" -> depends_on + mapping). Its
# answer is merged here under hard enforcement: structure, row counts, FKs,
# and locked pools/bounds can never change, whatever the model returns.

_SAFE_TYPES = {"int", "float", "text", "categorical", "date", "boolean"}
_SAFE_PARAMS = {
    "distribution", "mean", "std", "mu", "sigma", "min", "max", "decimals",
    "choices", "probabilities", "text_type", "start", "end",
    "depends_on", "mapping", "templates", "template", "variables",
    "formula", "null_when",
}


def spec_skeleton(schema: "SchemaConfig", report: SpecReport) -> str:
    """Compact one-line-per-table skeleton for the refinement prompt. Small on
    purpose: it replaces the full spec text, which is what blows token caps."""
    locked = {t: set(cs) for t, cs in report.locked.items()}
    lines = []
    for t in schema.tables:
        parts = []
        for c in schema.columns[t.name]:
            tag = c.type
            if c.name in locked.get(t.name, set()):
                tag += ",LOCKED"
            parts.append(f"{c.name}({tag})")
        lines.append(f"{t.name} [{t.row_count} rows]: " + ", ".join(parts))
    return "\n".join(lines)


def _as_list(v: Any) -> List[Any]:
    return v if isinstance(v, list) else [v]


def merge_refinements(
    schema: "SchemaConfig", report: SpecReport, overrides: Dict[str, Any]
) -> int:
    """Apply LLM overrides to a parsed spec schema, enforcing the contract.

    Accepted shape: {table: {column: {"type": ..., "distribution_params": {...}}}}
    (flat params on the column dict are tolerated). Rules:
      - unknown tables/columns are ignored; row counts and FKs are untouchable
      - locked columns accept ONLY a depends_on+mapping coupling whose mapped
        values stay inside the declared pool
      - unlocked columns accept safe types and whitelisted params
    Returns the number of columns changed (also recorded on the report).
    """
    if not isinstance(overrides, dict):
        return 0
    locked = {t: set(cs) for t, cs in report.locked.items()}
    applied = 0
    for tname, col_overrides in overrides.items():
        if tname not in schema.columns or not isinstance(col_overrides, dict):
            continue
        col_map = {c.name: c for c in schema.columns[tname]}
        for cname, spec in col_overrides.items():
            col = col_map.get(cname)
            if col is None or not isinstance(spec, dict):
                continue
            if col.type == "foreign_key" or col.unique:
                continue
            params = dict(spec.get("distribution_params") or {})
            for k in _SAFE_PARAMS:
                if k in spec and k not in params:
                    params[k] = spec[k]

            dep = params.get("depends_on")
            mapping = params.get("mapping")
            # A coupling is depends_on plus either a value mapping or a
            # grouped templates dict (templates keyed by the parent's values).
            has_coupling = (
                isinstance(dep, str) and dep in col_map and dep != cname
                and (
                    (isinstance(mapping, dict) and bool(mapping))
                    or isinstance(params.get("templates"), dict)
                )
            )

            if cname in locked.get(tname, set()):
                # Contractual column: a coupling is the only accepted change,
                # and every mapped value must stay inside the declared pool.
                # A value mapping can be checked against the pool; templates
                # write free text, which a declared pool cannot admit.
                declared = (col.distribution_params or {}).get("choices")
                if not (has_coupling and isinstance(mapping, dict)) or declared is None:
                    continue
                allowed = {str(v) for v in declared}
                mapped = {str(v) for vs in mapping.values() for v in _as_list(vs)}
                if not mapped.issubset(allowed):
                    continue
                col.distribution_params.update({
                    "depends_on": dep,
                    "mapping": {str(k): _as_list(v) for k, v in mapping.items()},
                    # Unmapped parent values fall back inside the vocabulary.
                    "default": list(declared),
                })
                applied += 1
                continue

            changed = False
            ntype = spec.get("type")
            if ntype in _SAFE_TYPES and ntype != col.type:
                col.type = ntype
                changed = True
            safe = {k: v for k, v in params.items() if k in _SAFE_PARAMS}
            if not has_coupling:
                safe.pop("depends_on", None)
                safe.pop("mapping", None)
            elif isinstance(safe.get("mapping"), dict):
                safe["mapping"] = {str(k): v for k, v in safe["mapping"].items()}
            if safe:
                col.distribution_params.update(safe)
                changed = True
            if changed:
                applied += 1
    report.refined += applied
    return applied
