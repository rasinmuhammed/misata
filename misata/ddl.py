"""
SQL DDL → SchemaConfig parser.

Converts CREATE TABLE statements into a Misata SchemaConfig that can be passed
directly to ``misata.generate_from_schema()``.

Supported SQL dialects: PostgreSQL, MySQL, SQLite, generic ANSI SQL.
"""

import re
import warnings
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from misata.schema import Column, Constraint, Relationship, SchemaConfig, Table
from misata.exceptions import ConformanceWarning, warn
from misata.sqlcheck import (
    CheckTranslation, EmptyRule, SchemaReport, Untranslated, apply_rules, balanced,
    check_bodies, list_literals, merge_rules, normalise, resolve_name, translate_check,
)


def _parent_key_for(parent: str, columns_map: Dict[str, List[Column]], fallback: str) -> str:
    """
    Pick the column an inferred foreign key should point at.

    The `_id` rule guesses a parent key called `id`, which is right for Rails
    and wrong for most hand-written SQL, where `categories` is keyed by
    `category_id`. Look at what the parent table actually has before pointing
    at a column that is not there.
    """
    names = [c.name for c in columns_map.get(parent, [])]
    if not names:
        return fallback
    lookup = {n.lower(): n for n in names}
    for candidate in (fallback, "id", f"{parent}_id"):
        if candidate and candidate.lower() in lookup:
            return lookup[candidate.lower()]
    for name in names:
        if name.lower().endswith("_id"):
            return name
    return names[0]


# SQL type → Misata type
_TYPE_MAP: List[Tuple[str, str]] = [
    (r"bool(?:ean)?",                                   "boolean"),
    (r"(?:big|small|tiny)?int(?:eger)?(?:\s*\(\d+\))?|serial|bigserial|smallserial", "int"),
    (r"(?:double(?:\s+precision)?|float|real|decimal|numeric|money)(?:\s*\(\d+(?:,\s*\d+)?\))?", "float"),
    (r"(?:timestamp(?:tz)?|datetime)(?:\s+with(?:out)?\s+time\s+zone)?(?:\s*\(\d+\))?", "datetime"),
    (r"date",                                            "date"),
    (r"(?:var)?char(?:acter)?(?:\s+varying)?(?:\s*\(\d+\))?|text|string|clob|varchar2", "text"),
    (r"uuid",                                            "text"),
    (r"json(?:b)?",                                      "text"),
    (r"time(?:\s+with(?:out)?\s+time\s+zone)?(?:\s*\(\d+\))?", "text"),
]

_COMPILED: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"^" + p + r"$", re.IGNORECASE), t)
    for p, t in _TYPE_MAP
]


# Fixed-width code columns: CHAR(2) named country is an ISO 3166 code, not a
# country name that overflows it.
_ISO_COUNTRIES = ["US", "GB", "DE", "FR", "IN", "CA", "AU", "BR", "ES", "IT", "NL", "JP",
                  "MX", "SE", "PL", "IE", "SG", "AE", "ZA", "NG", "KR", "CH", "BE", "PT"]
_ISO_CURRENCIES = ["USD", "EUR", "GBP", "INR", "CAD", "AUD", "BRL", "JPY", "MXN", "SEK",
                   "PLN", "CHF", "SGD", "AED", "ZAR", "NGN", "KRW"]
_ISO_LANGUAGES = ["en", "es", "de", "fr", "pt", "it", "nl", "ja", "hi", "ar", "ko", "sv", "pl"]
_US_STATES = ["CA", "TX", "FL", "NY", "PA", "IL", "OH", "GA", "NC", "MI", "NJ", "VA",
              "WA", "AZ", "MA", "TN", "IN", "MO", "MD", "WI", "CO", "MN", "OR", "NV"]

_LEN_RE = re.compile(
    r"(?:var)?char(?:acter)?(?:\s+varying)?\s*\(\s*(\d+)\s*\)|varchar2\s*\(\s*(\d+)", re.I)
_FIXED_CHAR_RE = re.compile(r"^(?:char|character|nchar)\s*\(", re.I)


#: An identifier column named *_code, excluding codes with their own generators.
_CODE_COLUMN = re.compile(
    r"^(?!.*(post|zip|country|currency|lang|locale|state|phone|area|color|colour))"
    r"(\w+_)?code$", re.I)


def _code_prefix(col_name: str) -> str:
    """Letters a code column's values share, from its name: drug_code gives DRG.

    A fixed prefix reads like a real identifier scheme, where random letters
    would sometimes spell a word.
    """
    stem = re.sub(r"_?code$", "", col_name.lower()).replace("_", "")
    if not stem:
        return "C"
    return (stem[0] + re.sub(r"[aeiou]", "", stem[1:]))[:3].upper()


def _length_of(sql_type: str) -> Optional[int]:
    m = _LEN_RE.search(sql_type)
    if not m:
        return None
    return int(m.group(1) or m.group(2))


def _code_choices(col_name: str, length: int) -> Optional[List[str]]:
    n = col_name.lower()
    if length == 2 and "country" in n:
        return _ISO_COUNTRIES
    if length == 3 and "currenc" in n:
        return _ISO_CURRENCIES
    if length == 2 and ("lang" in n or "locale" in n):
        return _ISO_LANGUAGES
    if length == 2 and "state" in n:
        return _US_STATES
    return None


def _pair_duration(late: str, early: str) -> Tuple[int, int]:
    """Days between two dates a CHECK orders, from what the pair is called."""
    n = (late + " " + early).lower()
    if any(k in n for k in ("check_out", "checkout", "departure", "depart", "nights")):
        return 1, 14
    if any(k in n for k in ("ship", "deliver", "dispatch", "arriv")):
        return 1, 10
    if any(k in n for k in ("resolv", "closed", "complet", "respond", "answered")):
        return 0, 30
    if any(k in n for k in ("expir", "valid_to", "until", "renew", "end", "terminat", "cancel")):
        return 30, 730
    if any(k in n for k in ("due", "paid", "settle")):
        return 7, 60
    return 1, 365


def _map_sql_type(raw: str) -> str:
    raw = raw.strip()
    for pattern, misata_type in _COMPILED:
        if pattern.match(raw):
            return misata_type
    return "text"


def _strip_comments(ddl: str) -> str:
    """Remove SQL line comments (--) and block comments (/* */)."""
    ddl = re.sub(r"/\*.*?\*/", " ", ddl, flags=re.DOTALL)
    ddl = re.sub(r"--[^\n]*", " ", ddl)
    return ddl


def _split_column_defs(body: str) -> List[str]:
    """Split the body of a CREATE TABLE into individual definitions, respecting parentheses."""
    parts: List[str] = []
    depth = 0
    current: List[str] = []
    for ch in body:
        if ch == "(":
            depth += 1
            current.append(ch)
        elif ch == ")":
            depth -= 1
            current.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    if current:
        parts.append("".join(current).strip())
    return [p for p in parts if p]


def from_ddl(
    ddl: str,
    *,
    infer_fks: bool = True,
    default_rows: int = 1000,
    dialect: Optional[str] = None,
) -> SchemaConfig:
    """Parse SQL DDL CREATE TABLE statements into a :class:`SchemaConfig`.

    Supports PostgreSQL, MySQL, SQLite, and generic ANSI SQL. Inline
    ``REFERENCES`` clauses and standalone ``FOREIGN KEY`` constraints both
    produce :class:`Relationship` entries.

    Args:
        ddl:          One or more ``CREATE TABLE`` statements as a string.
        infer_fks:    If True (default), columns named ``<table>_id`` that
                      don't have an explicit ``REFERENCES`` clause are treated
                      as foreign keys to the table named by the prefix.
                      Set to False to only use explicit constraints.
        default_rows: Row count assigned to each generated table (default 1000).
        dialect:      ``sqlite``, ``postgres`` or ``duckdb``, when known. A generated
                      column whose value depends on the database (a cast to an
                      integer, ``ROUND`` of a float) is evaluated only when it is.

    Returns:
        :class:`SchemaConfig` ready for :func:`misata.generate_from_schema`.

    Example::

        schema = misata.from_ddl(\"\"\"
            CREATE TABLE users (
                id SERIAL PRIMARY KEY,
                email VARCHAR(255) NOT NULL,
                created_at TIMESTAMP
            );
            CREATE TABLE orders (
                id SERIAL PRIMARY KEY,
                user_id INT REFERENCES users(id),
                amount DECIMAL(10, 2),
                placed_at TIMESTAMP
            );
        \"\"\")
        tables = misata.generate_from_schema(schema)
        print(tables["orders"].head())
    """
    source = ddl
    ddl = _strip_comments(ddl)
    enums = _enum_types(ddl)
    report = SchemaReport()
    constraints_of = _attached_constraints(ddl, report)
    domains = _domains(ddl)

    # Match CREATE TABLE headers and then walk character-by-character to find the
    # matching closing paren, which handles nested parens like DECIMAL(10,2) and
    # REFERENCES users(id), which a non-greedy .*? pattern would truncate.
    header_pattern = _CREATE_TABLE

    def _extract_tables(ddl_text: str) -> List[Tuple[str, str]]:
        results = []
        for hdr in header_pattern.finditer(ddl_text):
            tname = _unquote(hdr.group("name"))
            depth = 1
            i = hdr.end()
            while i < len(ddl_text) and depth > 0:
                ch = ddl_text[i]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                i += 1
            body = ddl_text[hdr.end(): i - 1]
            attached = constraints_of.get(tname.lower(), [])
            results.append((tname, ", ".join([body, *attached]) if attached else body))
        return results

    def _singular(name: str) -> str:
        """
        Enough English to recognise a table's own key.

        Tables are usually plural and their key is usually singular, so
        `customers` has `customer_id`. Without this the key looks like a
        reference to a `customer` table that was never created. This only needs
        to catch the naming conventions people actually use in DDL, so it stays
        a handful of rules rather than a dependency.
        """
        lowered = name.lower()
        if lowered.endswith("ies") and len(name) > 3:
            return name[:-3] + "y"
        if lowered.endswith(("sses", "shes", "ches", "xes", "zes")):
            return name[:-2]
        if lowered.endswith("s") and not lowered.endswith("ss"):
            return name[:-1]
        return name

    fk_inline = re.compile(
        r"REFERENCES\s+(?:\"?[\w]+\"?\.)?"
        r"\"?([\w]+)\"?"
        r"\s*\(\s*\"?([\w]+)\"?\s*\)",
        re.IGNORECASE,
    )
    fk_constraint = re.compile(
        r"FOREIGN\s+KEY\s*\(([^)]*)\)"
        r"\s*REFERENCES\s+(?:\"?[\w]+\"?\.)?"
        r"\"?([\w]+)\"?"
        r"\s*\(([^)]*)\)",
        re.IGNORECASE,
    )
    skip_pattern = re.compile(
        r"^\s*(?:PRIMARY\s+KEY|UNIQUE|CHECK|EXCLUDE|FOREIGN\s+KEY"
        r"|CONSTRAINT\s+(?:\"[^\"]+\"|\w+)\s+(?:PRIMARY|UNIQUE|CHECK|FOREIGN|EXCLUDE)|INDEX|KEY)\b",
        re.IGNORECASE,
    )
    col_pattern = re.compile(
        r"^(?:\"((?:[^\"]|\"\")+)\"|`([^`]+)`|\[([^\]]+)\]|([\w]+))"
        r"\s+([\w]+(?:\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?)", re.IGNORECASE)
    pk_table_level = re.compile(
        r"^\s*(?:CONSTRAINT\s+\w+\s+)?PRIMARY\s+KEY\s*\(([^)]*)\)", re.IGNORECASE
    )

    tables: List[Table] = []
    columns_map: Dict[str, List[Column]] = {}
    relationships: List[Relationship] = []
    all_table_names: List[str] = []
    inferred_fks: set = set()  # (child_table, child_col) that came from the _id rule

    for table_name, body in _extract_tables(ddl):
        all_table_names.append(table_name)
        cols: List[Column] = []
        fk_specs: List[Tuple[str, str, str]] = []  # (child_col, parent_table, parent_col)
        explicit_fk_cols: set = set()
        pk_cols: set = set()
        unique_cols: set = set()
        checks: Dict[str, Dict] = {}
        not_null: set = set()
        untranslated: List[Untranslated] = []
        pair_checks: List[Tuple[str, str, str]] = []
        unique_sets: List[List[str]] = []
        composite_fks: List[Tuple[List[str], str, List[str]]] = []
        precision: Dict[str, Tuple[int, int]] = {}
        expressions: Dict[str, Optional[str]] = {}
        sql_types: Dict[str, str] = {}

        check_texts: List[str] = []
        for line in _split_column_defs(body):
            # CHECK constraints, inline or table-level, are read once every
            # column is known, so each name resolves to a column of this table.
            check_texts.extend(check_bodies(line))
            if re.match(r"^\s*(?:CONSTRAINT\s+(?:\"[^\"]+\"|\w+)\s+)?EXCLUDE\b", line, re.I):
                untranslated.append(Untranslated(table_name, line.strip(), "an exclusion "
                                                 "constraint is not declared to generation",
                                                 kind="EXCLUDE"))
            table_unique = re.match(
                r"^\s*(?:CONSTRAINT\s+\"?\w+\"?\s+)?UNIQUE\s*\(([^)]*)\)", line, re.I)
            if table_unique:
                ucols = [c.strip().strip('"') for c in table_unique.group(1).split(",")]
                if len(ucols) == 1:
                    unique_cols.add(ucols[0])
                elif ucols:
                    unique_sets.append(ucols)

            # Standalone FOREIGN KEY constraint
            fk_match = fk_constraint.search(line)
            if fk_match:
                child_list = _identifiers(fk_match.group(1))
                parent_list = _identifiers(fk_match.group(3))
                if len(child_list) == 1 and len(parent_list) == 1:
                    fk_specs.append((child_list[0], fk_match.group(2), parent_list[0]))
                else:
                    composite_fks.append((child_list, fk_match.group(2), parent_list))
                explicit_fk_cols.update(child_list)
                continue

            # Table-level PRIMARY KEY (a, b). Recorded before the constraint is
            # skipped, because a table's own key must never be inferred as a
            # foreign key pointing somewhere else.
            pk_constraint = pk_table_level.search(line)
            if pk_constraint:
                pk_cols.update(
                    c.strip().strip('"') for c in pk_constraint.group(1).split(",")
                )

            # Skip other table-level constraints
            if skip_pattern.match(line):
                continue

            # Column definition
            col_match = col_pattern.match(line)
            if not col_match:
                continue

            col_name = next(g for g in col_match.groups()[:4] if g is not None).replace('""', '"')
            sql_type = col_match.group(5)
            domain = domains.get(sql_type.lower())
            if domain is not None:
                sql_type = domain.base
                check_texts.extend(re.sub(r"\bVALUE\b", '"' + col_name.replace('"', '""') + '"',
                                          c, flags=re.I) for c in domain.checks)
            misata_type = _map_sql_type(sql_type)
            sql_types[col_name] = sql_type
            labels = enums.get(sql_type.lower()) or _inline_enum(line)
            # Ignore keywords inside CHECK bodies and string literals.
            bare = re.sub(r"'[^']*'", "''", line)
            for chk in check_bodies(bare):
                bare = bare.replace(chk, "")
            upper = bare.upper()
            nullable = "NOT NULL" not in upper and "PRIMARY KEY" not in upper
            if "PRIMARY KEY" in upper:
                pk_cols.add(col_name)
            if re.search(r"\bUNIQUE\b", upper):
                unique_cols.add(col_name)
            length = _length_of(sql_type) if misata_type == "text" else None
            computed = _computed_kind(upper)
            if computed == "generated":
                expressions[col_name] = _generated_expression(line)

            # Inline REFERENCES
            inline = fk_inline.search(line)
            if inline:
                parent_table, parent_col = inline.group(1), inline.group(2)
                fk_specs.append((col_name, parent_table, parent_col))
                explicit_fk_cols.add(col_name)
                misata_type = "foreign_key"
                distribution_params: Dict = {"references": f"{parent_table}.{parent_col}"}
            else:
                distribution_params = {}
                scale = re.search(r"(?:decimal|numeric)\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)",
                                  sql_type, re.I)
                if scale and misata_type == "float":
                    distribution_params["decimals"] = int(scale.group(2))
                    precision[col_name] = (int(scale.group(1)), int(scale.group(2)))
                if length:
                    distribution_params["max_length"] = length
                    codes = (_code_choices(col_name, length)
                             if _FIXED_CHAR_RE.match(sql_type) or length <= 3 else None)
                    if codes:
                        misata_type = "categorical"
                        distribution_params = {"choices": codes}
                    elif length >= 4 and _CODE_COLUMN.search(col_name):
                        # A short *_code column holds an identifier, not prose.
                        prefix = _code_prefix(col_name)
                        distribution_params["pattern"] = (
                            prefix + "\\d{" + str(min(length - len(prefix), 6)) + "}")

            if labels:
                misata_type, distribution_params = "categorical", {"choices": labels}
            if computed:
                distribution_params["computed"] = computed
            cols.append(Column(name=col_name, type=misata_type, nullable=nullable,
                               distribution_params=distribution_params))

        names = [c.name for c in cols]
        pk_cols = {resolve_name(c, names) or c for c in pk_cols}
        unique_cols = {resolve_name(c, names) or c for c in unique_cols}
        fk_columns = {c.name for c in cols if c.type == "foreign_key"} | explicit_fk_cols
        for chk in check_texts:
            found = translate_check(chk, names)
            pair_checks.extend(found.pairs)
            not_null.update(found.not_null)
            left_out = _fold_rules(found, checks, fk_columns, untranslated, table_name, chk)
            if not found.complete or left_out:
                reasons = [r for r in (found.reason, left_out) if r]
                untranslated.append(Untranslated(table_name, normalise(chk), "; ".join(reasons)))

        # Keys and declared uniqueness: a single-column primary key is unique,
        # as is any column under an inline or single-column UNIQUE.
        if len(pk_cols) == 1:
            unique_cols |= pk_cols
        final_cols = []
        for col in cols:
            if col.name in checks:
                try:
                    col = apply_rules(col, checks[col.name])
                except EmptyRule as exc:
                    untranslated.append(Untranslated(table_name, f"rules on {col.name}", str(exc)))
            if col.name in not_null and col.nullable:
                col = col.model_copy(update={"nullable": False})
            if col.name in precision:
                col = _within_precision(col, *precision[col.name])
            if col.name in unique_cols and not col.unique:
                params = dict(col.distribution_params or {})
                if col.type == "text" and col.name in pk_cols and "pattern" not in params:
                    # A text primary key is a code, not a sentence: prose
                    # keys collide, overflow their width, and read as fake.
                    width = params.get("max_length")
                    if width is None or width >= 36:
                        params["text_type"] = "uuid"
                    else:
                        digits = max(1, min(width - 4, 12)) if width > 4 else width
                        prefix = (re.sub(r"[^A-Z]", "", _singular(table_name).upper())[:3]
                                  if width > 4 else "")
                        params["pattern"] = (f"{prefix}-" if prefix else "") + "#" * digits
                col = Column(name=col.name, type=col.type, nullable=col.nullable,
                             unique=True, distribution_params=params)
            final_cols.append(col)
        cols = final_cols

        # FK inference from _id suffix
        if infer_fks:
            own_key_names = {"id", f"{table_name}_id", f"{_singular(table_name)}_id"}
            for col in cols:
                if (col.name.endswith("_id") and col.name not in explicit_fk_cols
                        and col.name not in own_key_names
                        and col.name not in pk_cols and not col.computed):
                    guessed_parent = col.name[:-3]
                    fk_specs.append((col.name, guessed_parent, "id"))
                    explicit_fk_cols.add(col.name)
                    inferred_fks.add((table_name, col.name))

        # Promote inferred FK columns to foreign_key type
        explicit_fk_set = {c for c, _, _ in fk_specs}
        new_cols = []
        for col in cols:
            if col.name in explicit_fk_set and col.type not in ("foreign_key",):
                # A unique foreign key is one-to-one with its parent.
                new_cols.append(Column(
                    name=col.name,
                    type="foreign_key",
                    nullable=col.nullable,
                    unique=col.unique,
                    distribution_params=col.distribution_params,
                ))
            else:
                new_cols.append(col)
        cols = new_cols
        composite_rels = _composite_relationships(table_name, cols, composite_fks, report)
        if composite_rels:
            claimed = {r.child_key for r in composite_rels}
            fk_specs = [spec for spec in fk_specs if spec[0] not in claimed]
            cols = [c if c.name not in claimed or c.type == "foreign_key"
                    else Column(name=c.name, type="foreign_key", nullable=c.nullable,
                                distribution_params=c.distribution_params)
                    for c in cols]

        # A later date checked against an earlier one (check_out > check_in)
        # is drawn as the earlier date plus a duration that fits the pair,
        # not as an unrelated date repaired afterwards.
        by_name = {c.name: c for c in cols}
        for a_col, op, b_col in pair_checks:
            late, early = (a_col, b_col) if ">" in op else (b_col, a_col)
            lc, ec = by_name.get(late), by_name.get(early)
            if (lc is not None and ec is not None and lc.type in ("date", "datetime")
                    and ec.type in ("date", "datetime")):
                lo_days, hi_days = _pair_duration(late, early)
                params = dict(lc.distribution_params or {})
                params.update(after_column=early, max_delta_days=hi_days,
                              min_delta_days=max(lo_days, 1 if op in (">", "<") else 0))
                if hi_days <= 30:
                    params["delta_shape"] = "skewed"
                by_name[late] = Column(name=lc.name, type=lc.type, nullable=lc.nullable,
                                       unique=lc.unique, distribution_params=params)
        cols = [by_name[c.name] for c in cols]
        cols = _ordered_bounds(table_name, cols, pair_checks, untranslated)
        cols = _evaluated(table_name, cols, expressions, report, sql_types, dialect)

        # Rules across columns: CHECK (a > b) and composite keys.
        col_names = {c.name for c in cols}
        table_constraints: List[Constraint] = []
        for a, op, b in pair_checks:
            if a in col_names and b in col_names:
                table_constraints.append(Constraint(
                    name=f"{table_name}_{a}_{'gt' if '>' in op else 'lt'}_{b}", type="inequality",
                    column_a=a, operator=op, column_b=b, action="cap"))
        if len(pk_cols) > 1:
            unique_sets.append(sorted(pk_cols, key=[c.name for c in cols].index)
                               if all(c in col_names for c in pk_cols) else sorted(pk_cols))
        for us in unique_sets:
            if all(c in col_names for c in us):
                table_constraints.append(Constraint(
                    name=f"{table_name}_unique_{'_'.join(us)}", type="unique_combination",
                    group_by=list(us), action="drop"))
        tables.append(Table(name=table_name, row_count=default_rows, constraints=table_constraints))
        columns_map[table_name] = cols
        if untranslated:
            warn(
                f"{table_name}: {len(untranslated)} constraint(s) are beyond what the "
                f"importer can translate (see the schema's report); the database will "
                f"still enforce them, and seeding refuses the table unless "
                f"allow_untranslated=True.",
                ConformanceWarning,
            )
        report.untranslated.extend(untranslated)

        for child_col, parent_table, parent_col in fk_specs:
            relationships.append(Relationship(
                parent_table=parent_table,
                child_table=table_name,
                parent_key=parent_col,
                child_key=child_col,
            ))
        relationships.extend(composite_rels)

    if not tables:
        raise ValueError(
            "No CREATE TABLE statements found in DDL. "
            "Make sure each statement follows the standard syntax: "
            "CREATE TABLE name (col_definitions);"
        )

    # Drop relationships referencing unknown tables, which avoids SchemaConfig
    # validation errors
    known = set(all_table_names)

    # `category_id` guesses a parent called `category`, but the table is almost
    # always `categories`. Resolve the plural before giving up, and only for
    # names we guessed: an explicit REFERENCES naming a missing table is the
    # author's error, not ours to reinterpret.
    by_lower = {t.lower(): t for t in all_table_names}

    def _resolve_parent(guess: str) -> Optional[str]:
        for candidate in (guess, guess + "s", guess + "es",
                          (guess[:-1] + "ies") if guess.endswith("y") else guess):
            match = by_lower.get(candidate.lower())
            if match:
                return match
        return None

    resolved: List[Relationship] = []
    for rel in relationships:
        if rel.parent_table not in known and (rel.child_table, rel.child_key) in inferred_fks:
            parent = _resolve_parent(rel.parent_table)
            if parent:
                rel = Relationship(
                    parent_table=parent,
                    child_table=rel.child_table,
                    parent_key=_parent_key_for(parent, columns_map, rel.parent_key),
                    child_key=rel.child_key,
                )
        resolved.append(rel)
    relationships = resolved

    valid_rels = [r for r in relationships if r.parent_table in known]
    dropped = len(relationships) - len(valid_rels)
    if dropped:
        warn(
            f"{dropped} inferred FK relationship(s) dropped because the referenced "
            "table was not found in the DDL. Pass infer_fks=False to suppress.",
        )

    # A column left typed foreign_key after its relationship was dropped is an
    # invalid schema, and the error it raises names a fix the caller cannot
    # apply because the parent table does not exist. Demote it instead.
    surviving = {(r.child_table, r.child_key) for r in valid_rels}
    for tname, tcols in columns_map.items():
        for index, col in enumerate(tcols):
            if col.type == "foreign_key" and (tname, col.name) not in surviving:
                tcols[index] = Column(
                    name=col.name,
                    type="int",
                    nullable=col.nullable,
                    distribution_params={},
                )

    schema = SchemaConfig(
        name="from_ddl",
        tables=tables,
        columns=columns_map,
        relationships=valid_rels,
        ddl=source,
    )
    schema.report = report
    return schema


def ddl_report(ddl: str) -> SchemaReport:
    """What :func:`from_ddl` cannot translate from ``ddl``, without warning about it."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        report: SchemaReport = from_ddl(ddl).report
    return report


_IDENTITY = re.compile(r"\bGENERATED\s+(?:ALWAYS|BY\s+DEFAULT)\s+AS\s+IDENTITY\b", re.I)
_GENERATED = re.compile(r"\b(?:GENERATED\s+ALWAYS\s+)?AS\s*\(", re.I)


#: Below this magnitude a NUMERIC(p, s) bound is one the engine's default draw
#: (centred near 100) can cross, so the bound is declared to generation.
_TIGHT_PRECISION = 1000


def _within_precision(col: Column, precision: int, scale: int) -> Column:
    """``col`` held inside what NUMERIC(precision, scale) stores.

    Declared bounds past the largest storable magnitude are cut to it. A
    column with no bound of its own whose storable range is narrow enough for
    a default draw to overflow is drawn uniformly from zero to that magnitude.
    """
    largest = 10 ** (precision - scale) - 10 ** (-scale)
    params = dict(col.distribution_params or {})
    lo, hi = params.get("min"), params.get("max")
    if hi is not None and hi > largest:
        params["max"] = largest
    if lo is not None and lo < -largest:
        params["min"] = -largest
    if largest < _TIGHT_PRECISION and (lo is None or hi is None):
        params["min"] = max(lo if lo is not None else 0.0, -largest)
        params["max"] = min(hi if hi is not None else largest, largest)
        params["distribution"] = "uniform"
        params.pop("_distribution_is_default", None)
    if params == col.distribution_params:
        return col
    bounded: Column = col.model_copy(update={"distribution_params": params})
    return bounded


def _generated_expression(definition: str) -> Optional[str]:
    """The expression of a ``[GENERATED ALWAYS] AS (expr)`` column definition."""
    m = _GENERATED.search(definition)
    return balanced(definition, m.end() - 1) if m else None


def _sql_kind(sql_type: str, misata_type: str) -> str:
    """The kind of value a column holds, as SQL arithmetic sees it."""
    lowered = sql_type.lower()
    if re.match(r"(?:decimal|numeric|money)\b", lowered):
        return "numeric"
    return misata_type


def _evaluated(table: str, cols: List[Column], expressions: Dict[str, Optional[str]],
               report: SchemaReport, sql_types: Optional[Dict[str, str]] = None,
               dialect: Optional[str] = None) -> List[Column]:
    """Generated columns given the formula their expression translates to.

    A column whose expression has no formula is left NULL in generated files
    and reported, so no drawn value ever stands in for a declared expression.
    The database computes its own value either way.
    """
    if not expressions:
        return cols
    from misata.sqlexpr import to_formula

    kinds = {c.name: _sql_kind((sql_types or {}).get(c.name, ""), c.type) for c in cols}
    types = {name: kind for name, kind in kinds.items() if name not in expressions
             or to_formula(expressions[name] or "", {}, dialect)[0] is not None
             or "no such column" in str(to_formula(expressions[name] or "", {}, dialect)[1])}
    out = []
    for col in cols:
        if col.name not in expressions:
            out.append(col)
            continue
        expression = expressions[col.name] or ""
        formula, reason = to_formula(expression, types, dialect)
        params: Dict[str, Any] = {"computed": "generated"}
        if formula is not None:
            params["formula"] = formula
        else:
            params["null_rate"] = 1.0
            report.untranslated.append(Untranslated(
                table, normalise(expression), f"{reason}; the column is left NULL in "
                f"generated files, and the database computes it", kind="GENERATED"))
        out.append(Column(name=col.name, type=col.type, nullable=formula is None or col.nullable,
                          unique=col.unique, description=col.description,
                          distribution_params=params))
    return out


def _computed_kind(definition: str) -> Optional[str]:
    """``identity`` or ``generated`` when a column definition makes the database compute it."""
    if _IDENTITY.search(definition):
        return "identity"
    if _GENERATED.search(definition):
        return "generated"
    return None



_NAME = r'(?:"(?:[^"]|"")+"|`[^`]+`|\[[^\]]+\]|[\w$]+)'
#: ``CREATE [TEMP|UNLOGGED] TABLE [IF NOT EXISTS] [schema.]name (``
_CREATE_TABLE = re.compile(
    r"CREATE\s+(?:(?:GLOBAL|LOCAL)\s+)?(?:TEMP(?:ORARY)?\s+|UNLOGGED\s+)?TABLE\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?(?:(?P<schema>" + _NAME + r")\s*\.\s*)?(?P<name>" + _NAME + r")\s*\(",
    re.I)
_ALTER_TABLE = re.compile(
    r"^ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?(?:" + _NAME + r"\s*\.\s*)?(?P<name>"
    + _NAME + r")\s+(?P<actions>.*)$", re.I | re.S)
_CREATE_INDEX = re.compile(
    r"^CREATE\s+(?P<unique>UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(?:" + _NAME + r"\s+)?ON\s+(?:ONLY\s+)?(?:" + _NAME + r"\s*\.\s*)?(?P<name>" + _NAME
    + r")\s*(?:USING\s+\w+\s*)?\((?P<rest>.*)$", re.I | re.S)
_CREATE_DOMAIN = re.compile(
    r"^CREATE\s+DOMAIN\s+(?:" + _NAME + r"\s*\.\s*)?(?P<name>" + _NAME + r")\s+(?:AS\s+)?"
    r"(?P<base>[\w ]+?(?:\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?)(?=\s+(?:CONSTRAINT|CHECK|NOT|NULL|"
    r"DEFAULT|COLLATE)\b|\s*$)", re.I | re.S)
#: Statements that put a rule on rows which Misata does not read, and the table they name.
_RULE_STATEMENTS = re.compile(
    r"^CREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?(?P<kind>TRIGGER|RULE|POLICY|ASSERTION)\b"
    r".*?\bON\s+(?:" + _NAME + r"\s*\.\s*)?(?P<name>" + _NAME + r")", re.I | re.S)
#: ALTER TABLE actions that change no rule rows must keep.
_HARMLESS_ALTER = re.compile(
    r"^(?:OWNER\s+TO|ALTER\s+(?:COLUMN\s+)?" + _NAME + r"\s+(?:SET|DROP)\s+DEFAULT"
    r"|ALTER\s+(?:COLUMN\s+)?" + _NAME + r"\s+SET\s+STATISTICS|CLUSTER\s+ON|REPLICA\s+IDENTITY"
    r"|SET\s+\(|SET\s+(?:TABLESPACE|LOGGED|UNLOGGED)|ALTER\s+(?:COLUMN\s+)?" + _NAME
    + r"\s+ADD\s+GENERATED)", re.I)


def _unquote(name: str) -> str:
    """An identifier without its quotes."""
    name = name.strip()
    if name[:1] == '"' and name[-1:] == '"':
        return name[1:-1].replace('""', '"')
    if name[:1] in "`[" and name[-1:] in "`]":
        return name[1:-1]
    return name


def ddl_relations(ddl: str) -> List[Tuple[Optional[str], str]]:
    """``(schema, table)`` for every CREATE TABLE in ``ddl``; the schema is None when unqualified."""
    return [(_unquote(m.group("schema")) if m.group("schema") else None, _unquote(m.group("name")))
            for m in _CREATE_TABLE.finditer(_strip_comments(ddl))]


def _statements(ddl: str) -> List[str]:
    from misata._dbconn import split_statements

    return [" ".join(st.split()) for st in split_statements(_strip_comments(ddl))]


def _alter_actions(actions: str) -> List[str]:
    """The comma-separated actions of an ALTER TABLE, parentheses respected."""
    out: List[str] = []
    current: List[str] = []
    depth, quoted = 0, False
    for ch in actions:
        if ch == "'":
            quoted = not quoted
        if not quoted and ch == "(":
            depth += 1
        elif not quoted and ch == ")":
            depth -= 1
        if ch == "," and depth == 0 and not quoted:
            out.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    out.append("".join(current).strip())
    return [a for a in out if a]


def _attached_constraints(ddl: str, report: SchemaReport) -> Dict[str, List[str]]:
    """Table constraints declared outside CREATE TABLE, as table-level definitions by table.

    ``ALTER TABLE ... ADD [CONSTRAINT x] PRIMARY KEY | UNIQUE | FOREIGN KEY |
    CHECK`` (as pg_dump writes them) and ``CREATE UNIQUE INDEX`` on plain
    columns are read as if declared in the table. A partial or expression
    unique index, a trigger, rule or policy, and any other ALTER TABLE action
    that constrains rows is reported.
    """
    out: Dict[str, List[str]] = {}
    for statement in _statements(ddl):
        m = _ALTER_TABLE.match(statement)
        if m:
            table = _unquote(m.group("name"))
            for action in _alter_actions(m.group("actions")):
                add = re.match(r"^ADD\s+(?=(?:CONSTRAINT|PRIMARY|UNIQUE|FOREIGN|CHECK|EXCLUDE)\b)",
                               action, re.I)
                if add:
                    out.setdefault(table.lower(), []).append(action[add.end():])
                elif not _HARMLESS_ALTER.match(action):
                    report.untranslated.append(Untranslated(
                        table, f"ALTER TABLE {table} {action}", "an ALTER TABLE action "
                        "Misata does not read", kind="ALTER TABLE"))
            continue
        m = _CREATE_INDEX.match(statement)
        if m:
            if m.group("unique"):
                _unique_index(statement, m, out, report)
            continue
        m = _RULE_STATEMENTS.match(statement)
        if m:
            report.untranslated.append(Untranslated(
                _unquote(m.group("name")), statement, f"a {m.group('kind').lower()} is not "
                f"declared to generation", kind=m.group("kind").upper()))
    return out


def _unique_index(statement: str, m: "re.Match[str]", out: Dict[str, List[str]],
                  report: SchemaReport) -> None:
    table = _unquote(m.group("name"))
    columns = balanced("(" + m.group("rest"), 0)
    tail = ("(" + m.group("rest"))[len(columns or "") + 2:] if columns is not None else ""
    names = [c.strip() for c in (columns or "").split(",")]
    plain = all(re.fullmatch(_NAME + r"(?:\s+(?:ASC|DESC))?", n, re.I) for n in names)
    if columns is None or not plain or re.search(r"\bWHERE\b", tail, re.I):
        report.untranslated.append(Untranslated(
            table, statement, "a unique index over an expression or a subset of rows is not "
            "declared to generation", kind="UNIQUE INDEX"))
        return
    cols = [re.sub(r"\s+(?:ASC|DESC)$", "", n, flags=re.I) for n in names]
    out.setdefault(table.lower(), []).append(f"UNIQUE ({', '.join(cols)})")


@dataclass
class _Domain:
    base: str
    checks: List[str]


def _domains(ddl: str) -> Dict[str, "_Domain"]:
    """``CREATE DOMAIN`` types by lower-cased name: the base type and its CHECKs on ``VALUE``."""
    out: Dict[str, _Domain] = {}
    for statement in _statements(ddl):
        m = _CREATE_DOMAIN.match(statement)
        if m:
            out[_unquote(m.group("name")).lower()] = _Domain(m.group("base").strip(),
                                                             check_bodies(statement))
    return out


#: Statements a schema's DDL may hold when ``create`` runs it verbatim.
_SAFE_STATEMENT = re.compile(
    r"^(?:CREATE\s+(?!OR\s+REPLACE\s+(?:(?:TEMP(?:ORARY)?|UNLOGGED)\s+)?TABLE\b)|COMMENT\s+ON\s|SET\s"
    r"|SELECT\s+pg_catalog\.set_config\s*\("
    r"|ALTER\s+TABLE\s)", re.I | re.S)


def unsafe_statements(ddl: str) -> List[str]:
    """Statements of ``ddl`` that would change or remove data or objects that already exist.

    ``create`` runs a schema's DDL as written, so only statements that add
    objects are allowed: CREATE (not CREATE OR REPLACE TABLE, which replaces a
    table's rows), COMMENT ON, SET, and ALTER TABLE adding constraints,
    columns, defaults or an owner.
    DROP, TRUNCATE, DELETE, UPDATE, INSERT, an ALTER that drops or renames,
    and anything else are returned.
    """
    bad = []
    for statement in _statements(ddl):
        if not _SAFE_STATEMENT.match(statement):
            bad.append(statement)
            continue
        m = _ALTER_TABLE.match(statement)
        if m and any(re.match(r"^(?:DROP|RENAME|ALTER\s+(?:COLUMN\s+)?" + _NAME
                              + r"\s+(?:TYPE|SET\s+DATA\s+TYPE))\b", a, re.I)
                     for a in _alter_actions(m.group("actions"))):
            bad.append(statement)
    return bad


_CREATE_ENUM = re.compile(
    r"CREATE\s+TYPE\s+(?:\"?\w+\"?\.)?\"?(\w+)\"?\s+AS\s+ENUM\s*\(([^)]*)\)", re.I)
_INLINE_ENUM = re.compile(r"^\s*\"?\w+\"?\s+ENUM\s*\(([^)]*)\)", re.I)


def _enum_types(ddl: str) -> Dict[str, List[str]]:
    """Labels of each ``CREATE TYPE ... AS ENUM``, keyed by the lower-cased type name."""
    return {m.group(1).lower(): list_literals(m.group(2)) for m in _CREATE_ENUM.finditer(ddl)}


def _inline_enum(definition: str) -> Optional[List[str]]:
    """Labels of a column typed ``ENUM('a', 'b')`` in place, as MySQL and DuckDB write it."""
    m = _INLINE_ENUM.match(definition)
    return list_literals(m.group(1)) if m else None


def _identifiers(text: str) -> List[str]:
    """The column names of a parenthesised key list, unquoted."""
    return [part.strip().strip('"`[]') for part in text.split(",") if part.strip()]


def _fold_rules(found: CheckTranslation, checks: Dict[str, Dict], fk_columns: set,
                untranslated: List[Untranslated], table: str, expression: str) -> Optional[str]:
    """Merge one translated CHECK's column rules into the table's; why any was left out.

    A rule on a foreign-key column is not applied: its values are the
    parent's keys, which generation draws as they are. Rules that leave a
    column no value are not applied either.
    """
    reasons = []
    for column, rule in found.columns.items():
        if column in fk_columns:
            reasons.append(f"a rule on the foreign key {column}, whose values are drawn "
                           f"from its parent's keys")
            continue
        try:
            checks[column] = merge_rules(checks.get(column, {}), rule, column)
        except EmptyRule as exc:
            reasons.append(str(exc))
    return "; ".join(reasons) or None


def _ordered_bounds(table: str, cols: List[Column], pairs: List[Tuple[str, str, str]],
                    untranslated: List[Untranslated]) -> List[Column]:
    """Numeric bounds narrowed so ``a < b`` can hold inside both columns' ranges.

    The rule is kept by moving ``a`` below ``b``; for that never to push ``a``
    past its own minimum, ``a``'s maximum stays below ``b``'s maximum and
    ``b``'s minimum above ``a``'s minimum. Ranges that cannot be ordered are
    reported.
    """
    by_name = {c.name: c for c in cols}
    for a, op, b in pairs:
        low, high = (a, b) if "<" in op else (b, a)
        lc, hc = by_name.get(low), by_name.get(high)
        if lc is None or hc is None or lc.type not in ("int", "float") or hc.type != lc.type:
            continue
        lp, hp = dict(lc.distribution_params or {}), dict(hc.distribution_params or {})
        step = (1 if lc.type == "int" else 10.0 ** -int(lp.get("decimals", 2))) if op in ("<", ">") else 0
        if "max" in hp and ("max" not in lp or lp["max"] > hp["max"] - step):
            lp["max"] = hp["max"] - step
        if "min" in lp and ("min" not in hp or hp["min"] < lp["min"] + step):
            hp["min"] = lp["min"] + step
        if ("min" in lp and "max" in lp and lp["min"] > lp["max"]) or (
                "min" in hp and "max" in hp and hp["min"] > hp["max"]):
            untranslated.append(Untranslated(
                table, f"{a} {op} {b}", f"the bounds of {low} and {high} leave no pair "
                f"with {low} below {high}"))
            continue
        by_name[low] = lc.model_copy(update={"distribution_params": lp})
        by_name[high] = hc.model_copy(update={"distribution_params": hp})
    return [by_name[c.name] for c in cols]


def _composite_relationships(table: str, cols: List[Column],
                             composite_fks: List[Tuple[List[str], str, List[str]]],
                             report: SchemaReport) -> List[Relationship]:
    """Relationships that draw a multi-column foreign key as one parent row.

    The first key column (in the child's column order) draws from the parent;
    each later one draws from the parent rows that agree with the child on
    the columns before it, so the tuple always exists in the parent. That
    needs the child's key columns to share the parent's names; a key that
    renames them is reported, not approximated.
    """
    order = {c.name: i for i, c in enumerate(cols)}
    out: List[Relationship] = []
    for child_cols, parent, parent_cols in composite_fks:
        expression = (f"FOREIGN KEY ({', '.join(child_cols)}) REFERENCES "
                      f"{parent}({', '.join(parent_cols)})")
        if child_cols != parent_cols or not all(c in order for c in child_cols):
            report.untranslated.append(Untranslated(
                table, expression, "a multi-column foreign key is drawn only when its "
                "columns have the parent's names", kind="FOREIGN KEY"))
            continue
        ranked = sorted(child_cols, key=order.__getitem__)
        for i, column in enumerate(ranked):
            out.append(Relationship(parent_table=parent, child_table=table,
                                    parent_key=column, child_key=column,
                                    partition_by=ranked[:i]))
    return out
