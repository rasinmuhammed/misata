"""
Schema introspection utilities for Misata.

Supports database URLs and SQLAlchemy metadata.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from misata import _dbconn, sqlcheck
from misata._dbconn import connect as _connect
from misata.schema import Column, Constraint, Relationship, SchemaConfig, Table
from misata.sqlcheck import SchemaReport, Untranslated
from misata.sqlutil import quote_ident, quote_literal, quote_qualified


def schema_from_db(
    db_url: str,
    *,
    default_rows: int = 1000,
    include_tables: Optional[List[str]] = None,
) -> SchemaConfig:
    """A schema read from a live SQLite, Postgres or DuckDB database.

    Every table's columns, keys (composite ones included), foreign keys,
    UNIQUE and CHECK constraints, identity and generated columns, precision
    and length are read from the database's own catalog and translated by
    the parser :func:`misata.from_ddl` uses, so a CHECK means the same thing
    whichever database declared it. Views are not tables and are not read.

    A constraint that cannot be translated is listed in the returned
    schema's ``report`` with the reason, and seeding refuses its table unless
    told otherwise; it is never approximated. Column-name heuristics then
    fill only what the database leaves open, never contradicting a declared
    constraint.
    """
    dialect, conn = _connect(db_url)
    try:
        reader = {"sqlite": _sqlite_schema, "postgres": _postgres_schema,
                  "duckdb": _duckdb_schema}[dialect]
        read: Tuple[SchemaConfig, Dict[str, tuple]] = reader(conn, include_tables, default_rows)
        config, external = read
    finally:
        conn.close()
    config.name = "IntrospectedSchema"

    # A foreign key can point out of `public` at a table somebody else owns.
    # Supabase is the common case: every project's `public.profiles.id`
    # references `auth.users.id`, and auth rows are created by the auth service,
    # not by us. Carry such a parent in the config so the relationship resolves,
    # with row_count 0 so nothing is generated for it. The seeder reads its real
    # keys and draws children from those.
    external_counts = {}
    for name, (schema_name, key_col, existing, children) in external.items():
        external_counts[name] = existing
        config.tables.append(Table(
            name=name, row_count=0, external_schema=schema_name,
            description=(f"Read-only: owned by the {schema_name} schema, "
                         f"{existing:,} existing row(s).")))
        config.columns.setdefault(
            name, [Column(name=key_col, type="text", distribution_params={}, unique=True)])
        for child_table, child_col in children:
            _mark_fk_column(config.columns.get(child_table, []), child_col)
            config.relationships.append(Relationship(
                parent_table=name, child_table=child_table,
                parent_key=key_col, child_key=child_col))

    # Auto-assign proportional row counts based on FK graph
    assign_proportional_row_counts(config, default_rows, external_counts)

    # Auto-enrich with realistic column constraints
    enrich_introspected_schema(config)
    return config


def list_tables(conn, dialect: str, include_tables: Optional[List[str]] = None) -> List[str]:
    """The base tables of an open database, views excluded, in catalog order."""
    if dialect == "sqlite":
        sql = ("SELECT name FROM sqlite_master WHERE type = 'table' "
               "AND name NOT LIKE 'sqlite_%' ORDER BY rowid")
    elif dialect == "postgres":
        sql = ("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
               "WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY c.relname")
    else:
        sql = ("SELECT table_name FROM duckdb_tables() WHERE schema_name = current_schema() "
               "AND NOT temporary ORDER BY table_name")
    names = [r[0] for r in _dbconn.rows(conn, dialect, sql)]
    if include_tables:
        names = [t for t in names if t in include_tables]
    return names


def _translated(ddl: str, default_rows: int, dialect: Optional[str] = None) -> SchemaConfig:
    """``ddl`` read by :func:`misata.from_ddl`, keys taken only from the DDL.

    Untranslated constraints are carried in the schema's report rather than
    warned about.
    """
    from misata.ddl import from_ddl

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return from_ddl(ddl, infer_fks=False, default_rows=default_rows, dialect=dialect)


# --------------------------------------------------------------------------- #
# SQLite: the stored CREATE TABLE text is the DDL
# --------------------------------------------------------------------------- #

def _sqlite_schema(conn, include_tables: Optional[List[str]], default_rows: int):
    tables = list_tables(conn, "sqlite", include_tables)
    if not tables:
        return _empty_schema(), {}
    stored = _dbconn.rows(conn, "sqlite", (
        "SELECT type, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL "
        "AND name NOT LIKE 'sqlite_%' ORDER BY rowid"))
    config = _translated(";\n".join(sql for kind, tbl, sql in stored
                                     if kind == "table" and tbl in tables), default_rows,
                         "sqlite")
    kept = [sql for kind, tbl, sql in stored if include_tables is None or tbl in tables]
    config.ddl = ";\n".join(kept) + ";\n"
    for table in tables:
        _sqlite_unique_indexes(conn, config, table)
    return config, {}


def _sqlite_unique_indexes(conn, config: SchemaConfig, table: str) -> None:
    """Uniqueness a ``CREATE UNIQUE INDEX`` declares, which the table's DDL does not show."""
    for _seq, name, unique, origin, partial in _dbconn.rows(
            conn, "sqlite", f"PRAGMA index_list({quote_ident(table)})"):
        if not unique or origin != "c":
            continue
        members = [m[2] for m in sorted(_dbconn.rows(
            conn, "sqlite", f"PRAGMA index_info({quote_ident(name)})"))]
        _add_unique(config, table, name, members, partial=bool(partial))


def _add_unique(config: SchemaConfig, table: str, name: str, members: List[Optional[str]],
                *, partial: bool) -> None:
    """Fold a unique index into the schema, or report it when it covers an expression or a subset."""
    if partial or not members or any(m is None for m in members):
        config.report.untranslated.append(Untranslated(
            table, name, "a unique index over an expression or a subset of rows is not "
            "declared to generation", kind="UNIQUE INDEX"))
        return
    columns = config.columns.get(table, [])
    if len(members) == 1:
        for i, col in enumerate(columns):
            if col.name == members[0] and not col.unique:
                columns[i] = col.model_copy(update={"unique": True})
        return
    t = config.get_table(table)
    if t is not None and not any(c.type == "unique_combination" and c.group_by == members
                                 for c in t.constraints):
        t.constraints.append(Constraint(name=name, type="unique_combination",
                                        group_by=list(members), action="drop"))


def _empty_schema() -> SchemaConfig:
    return SchemaConfig(name="IntrospectedSchema", tables=[], columns={})


# --------------------------------------------------------------------------- #
# Postgres and DuckDB: DDL rebuilt from the catalog, one table at a time
# --------------------------------------------------------------------------- #

@dataclass
class _CatalogColumn:
    """A column as the catalog describes it, in the terms DDL spells it."""

    name: str
    sql_type: str
    not_null: bool = False
    computed: Optional[str] = None       # "identity" | "generated"
    expression: Optional[str] = None     # a generated column's expression
    choices: Optional[List[str]] = None  # an enum type's labels
    comment: Optional[str] = None


@dataclass
class _CatalogTable:
    name: str
    columns: List[_CatalogColumn] = field(default_factory=list)
    constraints: List[str] = field(default_factory=list)
    comment: Optional[str] = None


def _column_ddl(col: _CatalogColumn) -> str:
    parts = [quote_ident(col.name), col.sql_type]
    if col.not_null:
        parts.append("NOT NULL")
    if col.computed == "identity":
        parts.append("GENERATED ALWAYS AS IDENTITY")
    elif col.computed == "generated":
        parts.append(f"GENERATED ALWAYS AS ({col.expression or 'NULL'}) STORED")
    return " ".join(parts)


def _table_ddl(table: _CatalogTable) -> str:
    lines = [_column_ddl(c) for c in table.columns]
    lines += [f"CHECK ({quote_ident(c.name)} IN ({', '.join(quote_literal(v) for v in c.choices)}))"
              for c in table.columns if c.choices]
    lines += table.constraints
    return f"CREATE TABLE {quote_ident(table.name)} (\n  " + ",\n  ".join(lines) + "\n)"


def _catalog_schema(tables: List[_CatalogTable], default_rows: int,
                    dialect: Optional[str] = None) -> SchemaConfig:
    """The schema the catalog describes, read through :func:`misata.from_ddl`."""
    if not tables:
        return _empty_schema()
    config = _translated(";\n".join(_table_ddl(t) for t in tables) + ";", default_rows, dialect)
    config.ddl = None
    comments = {(t.name, c.name): c.comment for t in tables for c in t.columns if c.comment}
    for t in tables:
        target = config.get_table(t.name)
        if target is not None and t.comment:
            target.description = t.comment
        columns = config.columns.get(t.name, [])
        for i, col in enumerate(columns):
            comment = comments.get((t.name, col.name))
            if comment:
                columns[i] = col.model_copy(update={"description": comment})
    return config


_SINGLE_WORD = (
    (re.compile(r"^character varying(\(\d+\))?$", re.I), "varchar"),
    (re.compile(r"^character(\(\d+\))?$", re.I), "char"),
    (re.compile(r"^timestamp(?:\(\d+\))? with time zone$", re.I), "timestamptz"),
    (re.compile(r"^timestamp(?:\(\d+\))?(?: without time zone)?$", re.I), "timestamp"),
    (re.compile(r"^time(?:\(\d+\))?(?: with(?:out)? time zone)?$", re.I), "time"),
    (re.compile(r"^(?:double precision|double|float8|float4|real)$", re.I), "float"),
    (re.compile(r"^(?:decimal|numeric)(\(\d+,\s*\d+\))?$", re.I), "numeric"),
    (re.compile(r"^(?:hugeint|ubigint|uinteger|usmallint|utinyint|tinyint|int\d)$", re.I), "bigint"),
)


def _single_word_type(sql_type: str) -> str:
    """A catalog type as the one-word spelling the DDL parser reads, length and scale kept."""
    sql_type = sql_type.strip()
    if sql_type.endswith("]"):
        return "text"
    for pattern, word in _SINGLE_WORD:
        m = pattern.match(sql_type)
        if m:
            suffix = m.group(1) if m.groups() and m.group(1) else ""
            return word + suffix.replace(" ", "")
    return sql_type.split()[0] if sql_type else "text"


def _postgres_schema(conn, include_tables: Optional[List[str]], default_rows: int):
    names = list_tables(conn, "postgres", include_tables)
    tables = {n: _CatalogTable(name=n) for n in names}
    for name, comment in _dbconn.rows(conn, "postgres", (
            "SELECT c.relname, obj_description(c.oid, 'pg_class') FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind = 'r'")):
        if name in tables:
            tables[name].comment = comment
    enums: Dict[int, List[str]] = {}
    for type_oid, label in _dbconn.rows(conn, "postgres", (
            "SELECT enumtypid, enumlabel FROM pg_enum ORDER BY enumtypid, enumsortorder")):
        enums.setdefault(type_oid, []).append(label)
    reports: List[Untranslated] = []
    _postgres_columns(conn, tables, enums, reports)
    external = _postgres_constraints(conn, tables, reports)
    _postgres_unique_indexes(conn, tables, reports)
    config = _catalog_schema(list(tables.values()), default_rows, "postgres")
    config.report.untranslated.extend(reports)
    return config, external


#: Postgres type categories Misata generates; any other (arrays, ranges,
#: intervals, geometry, network, composite) is reported.
_PG_CATEGORIES = frozenset("NSBDE")
_PG_OTHER_TYPES = frozenset({"uuid", "json", "jsonb"})


def _postgres_columns(conn, tables: Dict[str, _CatalogTable], enums: Dict[int, List[str]],
                      reports: List[Untranslated]) -> None:
    """Columns from the catalog; a domain resolves to its base type and its CHECKs.

    A column of a type Misata cannot generate is reported.
    """
    found = _dbconn.rows(conn, "postgres", """
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
               a.attidentity, a.attgenerated, t.typtype, t.oid,
               col_description(a.attrelid, a.attnum), pg_get_expr(d.adbin, d.adrelid),
               CASE WHEN t.typtype = 'd' THEN format_type(t.typbasetype, t.typtypmod) END,
               COALESCE(b.typcategory, t.typcategory), COALESCE(b.typname, t.typname),
               COALESCE(b.typtype, t.typtype), COALESCE(b.oid, t.oid),
               ARRAY(SELECT pg_get_constraintdef(k.oid) FROM pg_constraint k
                     WHERE k.contypid = t.oid AND k.contype = 'c' ORDER BY k.conname),
               t.typnotnull
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_type t ON t.oid = a.atttypid
        LEFT JOIN pg_type b ON t.typtype = 'd' AND b.oid = t.typbasetype
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE n.nspname = 'public' AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY c.relname, a.attnum""")
    for (table, name, fmt, not_null, identity, generated, _typtype, _oid, comment, default,
         base, category, typname, base_typtype, base_oid, domain_checks, domain_not_null) in found:
        if table not in tables:
            continue
        is_enum = base_typtype == "e"
        if category not in _PG_CATEGORIES and typname not in _PG_OTHER_TYPES:
            reports.append(Untranslated(table, f"{name} {fmt}", f"Misata does not generate "
                                        f"values of type {fmt}", kind="TYPE"))
        for check in domain_checks or []:
            tables[table].constraints.append(
                re.sub(r"\bVALUE\b", quote_ident(name), check))
        tables[table].columns.append(_CatalogColumn(
            name=name,
            sql_type="text" if is_enum else _single_word_type(base or fmt),
            not_null=bool(not_null or domain_not_null),
            computed="identity" if identity else ("generated" if generated else None),
            expression=default if generated else None,
            choices=enums.get(base_oid) if is_enum else None,
            comment=comment))


def _postgres_constraints(conn, tables: Dict[str, _CatalogTable],
                          reports: List[Untranslated]) -> Dict[str, tuple]:
    """Keys, UNIQUE, CHECK and foreign keys, each as its own constraint definition.

    A multi-column key is one constraint, so its columns stay together. A
    foreign key to a table in another schema is returned separately: that
    table is read, never written. Constraints generation cannot hold are
    added to ``reports``.
    """
    external: Dict[str, tuple] = {}
    found = _dbconn.rows(conn, "postgres", """
        SELECT c.relname, con.conname, con.contype, pg_get_constraintdef(con.oid),
               fn.nspname, fc.relname,
               ARRAY(SELECT a.attname FROM unnest(con.conkey) k
                     JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k),
               ARRAY(SELECT a.attname FROM unnest(con.confkey) k
                     JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k)
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_class fc ON fc.oid = con.confrelid
        LEFT JOIN pg_namespace fn ON fn.oid = fc.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r' AND con.contype IN ('p', 'u', 'f', 'c', 'x')
        ORDER BY c.relname, con.conname""")
    for table, name, kind, definition, parent_schema, parent, cols, parent_cols in found:
        if table not in tables:
            continue
        if kind == "x":
            reports.append(Untranslated(table, definition, "an exclusion constraint is not "
                                        "declared to generation", kind="EXCLUDE"))
        elif kind == "f" and parent_schema != "public":
            if len(cols) == 1 and len(parent_cols) == 1:
                _external_parent(conn, external, parent_schema, parent, parent_cols[0],
                                 (table, cols[0]))
            else:
                reports.append(Untranslated(table, definition, "a multi-column foreign key to "
                                            "another schema is not drawn", kind="FOREIGN KEY"))
        elif kind == "f" and parent not in tables:
            continue
        else:
            tables[table].constraints.append(definition)
    return external


def _external_parent(conn, external: Dict[str, tuple], schema: str, table: str, key: str,
                     child: Tuple[str, str]) -> None:
    """Record a parent owned by another schema, with its existing row count.

    The count is taken while the connection is open: it is the ceiling on
    any child keyed one-to-one off this table.
    """
    if table not in external:
        n = int(_dbconn.rows(conn, "postgres",
                             "SELECT COUNT(*) FROM " + quote_qualified(schema, table))[0][0])
        external[table] = (schema, key, n, [])
    external[table][3].append(child)


def _postgres_unique_indexes(conn, tables: Dict[str, _CatalogTable],
                             reports: List[Untranslated]) -> None:
    """Unique indexes that back no constraint (``CREATE UNIQUE INDEX``)."""
    found = _dbconn.rows(conn, "postgres", """
        SELECT c.relname, i.relname, ix.indpred IS NOT NULL OR ix.indexprs IS NOT NULL,
               ARRAY(SELECT a.attname FROM unnest(ix.indkey) k
                     JOIN pg_attribute a ON a.attrelid = ix.indrelid AND a.attnum = k)
        FROM pg_index ix
        JOIN pg_class c ON c.oid = ix.indrelid
        JOIN pg_class i ON i.oid = ix.indexrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND ix.indisunique
          AND NOT EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = ix.indexrelid)""")
    for table, index, partial, cols in found:
        if table not in tables:
            continue
        if partial or not cols:
            reports.append(Untranslated(table, index, "a unique index over an expression or a "
                                        "subset of rows is not declared to generation",
                                        kind="UNIQUE INDEX"))
        else:
            tables[table].constraints.append(
                f"UNIQUE ({', '.join(quote_ident(c) for c in cols)})")


_DUCKDB_ENUM = re.compile(r"^ENUM\((.*)\)$", re.I | re.S)


#: DuckDB types Misata does not generate.
_DUCKDB_UNSUPPORTED = re.compile(r"\[\]|\b(?:STRUCT|MAP|UNION|INTERVAL|BLOB|BIT|LIST)\b", re.I)


#: The leading column name of a column definition, quoted or bare.
_DEFINITION_NAME = re.compile(r'\s*("(?:[^"]|"")*"|[^\s(]+)')
#: How DuckDB renders a generated column in the CREATE TABLE text it stores.
_DUCKDB_GENERATED = re.compile(r"\bGENERATED\s+ALWAYS\s+AS\s*\(", re.I)


def _duckdb_generated(conn, tables: Dict[str, "_CatalogTable"]) -> Dict[Tuple[str, str], str]:
    """Each generated column's expression, keyed by ``(table, column)``.

    Read from the CREATE TABLE text DuckDB stores for every table, which names
    generated columns the same way in every release; the information schema
    reports them only from DuckDB 2.0.
    """
    from misata.ddl import _generated_expression, _split_column_defs, _unquote

    found: Dict[Tuple[str, str], str] = {}
    for table, sql in _dbconn.rows(conn, "duckdb", (
            "SELECT table_name, sql FROM duckdb_tables() WHERE schema_name = current_schema()")):
        opening = (sql or "").find("(")
        body = sqlcheck.balanced(sql, opening) if table in tables and opening >= 0 else None
        for definition in _split_column_defs(body or ""):
            expr = _generated_expression(definition) if _DUCKDB_GENERATED.search(definition) else None
            name = _DEFINITION_NAME.match(definition)
            if expr is not None and name:
                found[(table, _unquote(name.group(1)))] = expr
    return found


def _duckdb_schema(conn, include_tables: Optional[List[str]], default_rows: int):
    reports: List[Untranslated] = []
    names = list_tables(conn, "duckdb", include_tables)
    tables = {n: _CatalogTable(name=n) for n in names}
    for name, comment in _dbconn.rows(conn, "duckdb", (
            "SELECT table_name, comment FROM duckdb_tables() WHERE schema_name = current_schema()")):
        if name in tables:
            tables[name].comment = comment
    generated = _duckdb_generated(conn, tables)
    for table, name, data_type, nullable, comment in _dbconn.rows(conn, "duckdb", (
            "SELECT table_name, column_name, data_type, is_nullable, comment FROM duckdb_columns() "
            "WHERE schema_name = current_schema() AND NOT internal ORDER BY table_name, column_index")):
        if table not in tables:
            continue
        enum = _DUCKDB_ENUM.match(data_type)
        if not enum and _DUCKDB_UNSUPPORTED.search(data_type):
            reports.append(Untranslated(table, f"{name} {data_type}", f"Misata does not "
                                        f"generate values of type {data_type}", kind="TYPE"))
        expr = generated.get((table, name))
        tables[table].columns.append(_CatalogColumn(
            name=name,
            sql_type="text" if enum else _single_word_type(data_type),
            not_null=not nullable,
            computed="generated" if expr else None,
            expression=expr,
            choices=sqlcheck.list_literals(enum.group(1)) if enum else None,
            comment=comment))
    for table, kind, text, columns, referenced, referenced_columns in _dbconn.rows(conn, "duckdb", (
            "SELECT table_name, constraint_type, constraint_text, constraint_column_names, "
            "referenced_table, referenced_column_names "
            "FROM duckdb_constraints() WHERE schema_name = current_schema() "
            "AND constraint_type IN ('PRIMARY KEY', 'UNIQUE', 'FOREIGN KEY', 'CHECK') "
            "ORDER BY table_name, constraint_index")):
        if table not in tables:
            continue
        if kind == "FOREIGN KEY":
            # Built from the column lists: the stored text is empty for a
            # self-reference before DuckDB 2.0.
            if referenced not in tables:
                continue
            text = (f"FOREIGN KEY ({', '.join(map(quote_ident, columns))}) "
                    f"REFERENCES {quote_ident(referenced)}"
                    f"({', '.join(map(quote_ident, referenced_columns))})")
        tables[table].constraints.append(text)
    # A CREATE UNIQUE INDEX is read the way from_ddl reads one in DDL.
    from misata.ddl import _attached_constraints

    index_sql = [sql for table, sql in _dbconn.rows(conn, "duckdb", (
        "SELECT table_name, sql FROM duckdb_indexes() WHERE schema_name = current_schema() "
        "AND is_unique AND sql IS NOT NULL")) if table in tables]
    index_report = SchemaReport()
    for table, lines in _attached_constraints(";\n".join(index_sql), index_report).items():
        for name, entry in tables.items():
            if name.lower() == table:
                entry.constraints.extend(lines)
    reports.extend(index_report.untranslated)
    config = _catalog_schema(list(tables.values()), default_rows, "duckdb")
    config.report.untranslated.extend(reports)
    return config, {}


def assign_proportional_row_counts(
    config: SchemaConfig,
    base_rows: int,
    external_counts: Optional[Dict[str, int]] = None,
) -> None:
    """
    Assign realistic, proportional row counts to tables based on the FK graph
    and table name semantics.

    Instead of flat N rows per table, this analyzes the relational structure
    to determine each table's tier:

    Tier 0 — Reference tables (categories, types, statuses): base × 0.15
    Tier 1 — Entity tables (users, customers, products):     base × 1.0
    Tier 2 — Transaction tables (orders, bookings):           base × 2.5
    Tier 3 — Line-item tables (order_items, line_items):      base × 5.0
    Tier 4 — Activity tables (reviews, logs, events):         base × 1.5

    The result: categories=15, users=100, products=100, orders=250,
    order_items=500, reviews=150 (for base_rows=100).
    """
    # Build the FK graph: parent → [children]
    parent_to_children: dict = {}
    child_to_parents: dict = {}
    for rel in config.relationships:
        parent_to_children.setdefault(rel.parent_table, []).append(rel.child_table)
        child_to_parents.setdefault(rel.child_table, []).append(rel.parent_table)


    # ─── Classify each table into a tier ───
    # Reference tables: have children but no parents, and match reference-like names
    REFERENCE_PATTERNS = {
        "categor", "type", "status", "tag", "role", "permission",
        "department", "region", "currency", "language", "country",
        "brand", "color", "size", "material", "genre", "topic",
    }

    # Line-item patterns: the "many" side of many-to-many or order→items
    LINE_ITEM_PATTERNS = {
        "item", "line", "detail", "entry", "cart_item", "basket_item",
        "order_item", "order_line", "invoice_item", "invoice_line",
    }

    # Activity/feedback patterns: things users do, fewer than transactions
    ACTIVITY_PATTERNS = {
        "review", "comment", "feedback", "rating", "log", "event",
        "notification", "message", "audit", "history", "note",
    }

    # Transaction patterns: the core business events
    TRANSACTION_PATTERNS = {
        "order", "booking", "payment", "invoice", "transaction",
        "purchase", "sale", "subscription", "shipment", "return",
    }

    tier_map: dict = {}

    for table in config.tables:
        name = table.name.lower()
        parents = child_to_parents.get(table.name, [])
        children = parent_to_children.get(table.name, [])

        # Check name patterns
        is_reference = any(pat in name for pat in REFERENCE_PATTERNS)
        is_line_item = any(pat in name for pat in LINE_ITEM_PATTERNS)
        is_activity = any(pat in name for pat in ACTIVITY_PATTERNS)
        is_transaction = any(pat in name for pat in TRANSACTION_PATTERNS)

        if is_line_item:
            tier_map[table.name] = 3  # Line items: most rows
        elif is_activity:
            tier_map[table.name] = 4  # Activity: moderate
        elif is_reference and not parents:
            tier_map[table.name] = 0  # Reference: fewest rows
        elif is_reference:
            tier_map[table.name] = 0  # Still reference even with parents
        elif is_transaction:
            tier_map[table.name] = 2  # Transactions
        elif not parents and children:
            # Root entity (no parents, has children) — like users, products
            tier_map[table.name] = 1
        elif parents and children:
            # Bridge/Transaction (has both parents and children)
            tier_map[table.name] = 2
        elif parents and not children:
            # Leaf (only parents, no children) — could be line item or activity
            num_parents = len(parents)
            if num_parents >= 2:
                tier_map[table.name] = 3  # Many FKs → line item
            else:
                tier_map[table.name] = 4  # Single FK → activity
        else:
            tier_map[table.name] = 1  # Default: entity

    # ─── Assign row counts based on tier ───
    TIER_MULTIPLIERS = {
        0: 0.15,   # Reference: 15% of base  (100 → 15 categories)
        1: 1.0,    # Entity: 100% of base    (100 → 100 users)
        2: 2.5,    # Transaction: 250%       (100 → 250 orders)
        3: 5.0,    # Line item: 500%         (100 → 500 order_items)
        4: 1.5,    # Activity: 150%          (100 → 150 reviews)
    }

    for table in config.tables:
        if table.external_schema:
            # Somebody else's table. We read it, we never fill it.
            table.row_count = 0
            continue
        tier = tier_map.get(table.name, 1)
        multiplier = TIER_MULTIPLIERS[tier]
        row_count = max(5, int(base_rows * multiplier))  # Minimum 5 rows
        table.row_count = row_count

    # A child whose foreign key is also its own primary key is one-to-one with
    # its parent, so it cannot have more rows than the parent has. Supabase's
    # `profiles.id -> auth.users.id` is exactly this, and asking for 2,500
    # profiles against 25 auth users is not a shortfall to be filled in later,
    # it is arithmetic that cannot hold.
    by_name = {t.name: t for t in config.tables}
    unique_cols = {
        (t, c.name) for t, cols in config.columns.items() for c in cols if c.unique
    }
    for rel in config.relationships:
        child, parent = by_name.get(rel.child_table), by_name.get(rel.parent_table)
        if not child or not parent or child.row_count == 0:
            continue
        if (rel.child_table, rel.child_key) not in unique_cols:
            continue
        # An external parent's ceiling is the rows it already has, not the
        # zero we will generate for it.
        ceiling = (external_counts or {}).get(rel.parent_table, parent.row_count)
        if ceiling:
            child.row_count = min(child.row_count, ceiling)


def _enrich_text_column(col: Column, name_lower: str, table_lower: str) -> None:
    """Give a text column a text_type, a domain hint or a categorical pool."""
    params = col.distribution_params
    if params.get("text_type") in ("uuid", "json"):
        return
    # UUID
    if name_lower in ("id", "uuid") or name_lower.endswith("_uuid") or (name_lower.endswith("_id") and col.unique):
        params["text_type"] = "uuid"
    # JSON
    elif name_lower in ("metadata", "settings", "config", "payload", "attributes", "properties", "extra", "preferences"):
        params["text_type"] = "json"
    # Email
    elif "email" in name_lower:
        params["text_type"] = "email"
    # Phone
    elif "phone" in name_lower or "mobile" in name_lower or "tel" in name_lower:
        col.type = "categorical"
        params["choices"] = [
            "+1 (212) 555-0101", "+1 (310) 555-0142", "+1 (415) 555-0198",
            "+1 (312) 555-0167", "+1 (713) 555-0134", "+1 (602) 555-0156",
            "+1 (206) 555-0189", "+1 (305) 555-0112", "+1 (404) 555-0178",
            "+1 (617) 555-0145", "+1 (512) 555-0123", "+1 (303) 555-0191",
            "+1 (503) 555-0167", "+1 (919) 555-0134", "+1 (703) 555-0156",
            "+1 (469) 555-0189", "+1 (704) 555-0112", "+1 (858) 555-0178",
            "+1 (952) 555-0145", "+1 (480) 555-0198",
        ]
    # Address / street
    elif name_lower in ("street", "address", "address_line", "street_address"):
        params["text_type"] = "address"
    # City
    elif name_lower == "city":
        col.type = "categorical"
        params["choices"] = [
            "New York", "Los Angeles", "Chicago", "Houston", "Phoenix",
            "Philadelphia", "San Antonio", "San Diego", "Dallas", "Austin",
            "San Francisco", "Seattle", "Denver", "Boston", "Nashville",
            "Portland", "Las Vegas", "Atlanta", "Miami", "Minneapolis",
        ]
    # State
    elif name_lower in ("state", "province", "region"):
        col.type = "categorical"
        params["choices"] = [
            "California", "Texas", "Florida", "New York", "Pennsylvania",
            "Illinois", "Ohio", "Georgia", "North Carolina", "Michigan",
            "New Jersey", "Virginia", "Washington", "Arizona", "Massachusetts",
            "Tennessee", "Indiana", "Missouri", "Maryland", "Colorado",
        ]
    # Zip / postal code
    elif name_lower in ("zip_code", "postal_code", "zip", "zipcode"):
        col.type = "categorical"
        params["choices"] = [
            "10001", "10013", "10016", "10019", "10022",
            "90001", "90012", "90036", "90045", "90210",
            "60601", "60614", "60657", "77001", "77024",
            "94102", "94110", "94133", "98101", "98109",
            "33101", "33139", "30301", "30308", "02101",
        ]
    # Country
    elif name_lower == "country":
        col.type = "categorical"
        params["choices"] = [
            "United States", "United Kingdom", "Canada", "Germany", "France",
            "Australia", "Japan", "India", "Brazil", "Netherlands",
            "Spain", "Italy", "Sweden", "Switzerland", "Singapore",
        ]
        params["probabilities"] = [
            0.40, 0.10, 0.08, 0.06, 0.05,
            0.04, 0.04, 0.04, 0.03, 0.03,
            0.03, 0.03, 0.02, 0.02, 0.03,
        ]
    # First name
    elif name_lower in ("first_name", "firstname", "given_name"):
        params["text_type"] = "name"
    # Last name
    elif name_lower in ("last_name", "lastname", "surname", "family_name"):
        params["text_type"] = "name"
    # SKU
    elif name_lower == "sku":
        params["smart_generate"] = True
        params["domain_hint"] = "sku"
    # Product or category name: generated from the table's domain
    elif name_lower == "name":
        # Use table context for domain detection
        if "product" in table_lower:
            params["smart_generate"] = True
            params["domain_hint"] = "product"
        elif "categor" in table_lower:
            col.type = "categorical"
            params["choices"] = [
                "Electronics", "Clothing & Apparel", "Home & Garden",
                "Sports & Outdoors", "Beauty & Personal Care", "Books & Media",
                "Toys & Games", "Food & Grocery", "Health & Wellness",
                "Automotive", "Office Supplies", "Jewelry & Watches",
                "Baby & Kids", "Pet Supplies", "Arts & Crafts",
                "Shoes & Footwear", "Kitchen & Dining", "Tools & Hardware",
                "Furniture", "Travel & Luggage",
            ]
        elif "user" in table_lower or "customer" in table_lower or "person" in table_lower:
            params["text_type"] = "name"
        else:
            params["smart_generate"] = True
    # Description or body: long text
    elif name_lower in ("description", "body", "content", "details", "bio", "summary"):
        if "review" in table_lower:
            params["smart_generate"] = True
            params["domain_hint"] = "review_text"
        elif "product" in table_lower or "categor" in table_lower:
            col.type = "categorical"
            params["choices"] = [
                "Premium quality with durable construction and modern design.",
                "Versatile and reliable, perfect for everyday use.",
                "High-performance solution designed for demanding users.",
                "Eco-friendly materials with excellent craftsmanship.",
                "Compact and lightweight with advanced features.",
                "Best-in-class warranty and customer support included.",
                "Innovative design combining style and functionality.",
                "Professional-grade quality at an affordable price point.",
                "Top-rated by customers for reliability and value.",
                "Engineered for maximum efficiency and long-lasting use.",
                "Sleek modern aesthetic with intuitive controls.",
                "Essential everyday item with premium materials.",
            ]
        else:
            params["smart_generate"] = True
            params["domain_hint"] = "description"
    # Title
    elif name_lower == "title":
        if "review" in table_lower:
            params["smart_generate"] = True
            params["domain_hint"] = "review_title"
        else:
            params["smart_generate"] = True
            params["domain_hint"] = "title"
    # Slug
    elif name_lower == "slug":
        params["text_type"] = "word"
    # Status (convert to categorical with proper enum)
    elif name_lower == "status":
        col.type = "categorical"
        if "order" in table_lower:
            params["choices"] = ["pending", "processing", "shipped", "delivered", "cancelled"]
            params["probabilities"] = [0.15, 0.10, 0.15, 0.45, 0.15]
        elif "user" in table_lower or "account" in table_lower:
            params["choices"] = ["active", "inactive", "suspended"]
            params["probabilities"] = [0.80, 0.15, 0.05]
        else:
            params["choices"] = ["active", "inactive", "pending"]
            params["probabilities"] = [0.60, 0.25, 0.15]
    # Tier / plan
    elif name_lower in ("tier", "plan", "subscription_plan"):
        col.type = "categorical"
        params["choices"] = ["free", "premium", "enterprise"]
        params["probabilities"] = [0.60, 0.30, 0.10]
    # Anything else is left to smart value generation
    else:
        params["smart_generate"] = True


def _enrich_int_column(col: Column, name_lower: str) -> None:
    """Give an int column a realistic range.

    ``rng.integers(low, high)`` excludes ``high``, so each ``max`` is one past
    the largest value wanted.
    """
    params = col.distribution_params
    if name_lower == "rating":
        col.type = "categorical"
        params["choices"] = [1, 2, 3, 4, 5]
        params["probabilities"] = [0.05, 0.08, 0.15, 0.35, 0.37]
    elif name_lower == "quantity" or name_lower == "qty":
        params["distribution"] = "uniform"
        params["min"] = 1
        params["max"] = 11  # exclusive → gives 1-10
    elif name_lower in ("helpful_votes", "upvotes", "likes"):
        params["distribution"] = "uniform"
        params["min"] = 0
        params["max"] = 51  # exclusive → gives 0-50
    elif name_lower == "stock_qty" or name_lower == "inventory":
        params["distribution"] = "uniform"
        params["min"] = 0
        params["max"] = 501  # exclusive → gives 0-500


def _enrich_float_column(col: Column, name_lower: str) -> None:
    """Give a money or weight column a realistic range."""
    params = col.distribution_params
    if name_lower in ("price", "unit_price"):
        params["distribution"] = "uniform"
        params["min"] = 4.99
        params["max"] = 999.99
        params["decimals"] = 2
    elif name_lower == "cost":
        params["distribution"] = "uniform"
        params["min"] = 2.00
        params["max"] = 500.00
        params["decimals"] = 2
    elif name_lower in ("subtotal", "total", "line_total"):
        params["distribution"] = "uniform"
        params["min"] = 9.99
        params["max"] = 2500.00
        params["decimals"] = 2
    elif name_lower in ("tax", "shipping_cost", "fee"):
        params["distribution"] = "uniform"
        params["min"] = 0.00
        params["max"] = 50.00
        params["decimals"] = 2
    elif name_lower == "discount":
        params["distribution"] = "uniform"
        params["min"] = 0.00
        params["max"] = 25.00
        params["decimals"] = 2
    elif "weight" in name_lower:
        params["distribution"] = "uniform"
        params["min"] = 0.1
        params["max"] = 30.0
        params["decimals"] = 2


def _enrich_boolean_column(col: Column, name_lower: str) -> None:
    """Give a flag column a realistic share of true values."""
    params = col.distribution_params
    if name_lower in ("is_active", "active", "enabled"):
        params["probability"] = 0.85
    elif name_lower in ("is_default",):
        params["probability"] = 0.20
    elif name_lower in ("verified_purchase", "verified"):
        params["probability"] = 0.75


def enrich_introspected_schema(config: SchemaConfig) -> None:
    """
    Auto-detect column semantics from names and set proper distribution_params.

    This transforms generic introspected columns into well-parameterized ones
    that produce realistic data: domains, ranges, enums and text types.
    Foreign keys and computed columns are left alone.

    A heuristic only fills what the database leaves open: a declared choice
    list, pattern or bound is kept, a heuristic range is cut to the declared
    bounds, and a heuristic whose values the declarations would reject (a
    pool wider than the column's length, a range outside its CHECK) is not
    applied at all.
    """
    for table in config.tables:
        table_lower = table.name.lower()
        columns = config.columns.get(table.name, [])
        for i, col in enumerate(columns):
            if col.computed or col.type == "foreign_key":
                continue
            declared = col.model_copy(deep=True)
            name_lower = col.name.lower()
            if col.type == "text":
                if not _declares_values(declared):
                    _enrich_text_column(col, name_lower, table_lower)
            elif col.type == "int":
                _enrich_int_column(col, name_lower)
            elif col.type == "float":
                _enrich_float_column(col, name_lower)
            elif col.type == "boolean":
                _enrich_boolean_column(col, name_lower)
            columns[i] = _within_declared(col, declared)


def _declares_values(col: Column) -> bool:
    """Whether a column's values are already fixed by a declaration."""
    params = col.distribution_params or {}
    return any(params.get(k) for k in ("choices", "pattern", "text_type", "formula"))


def _within_declared(enriched: Column, declared: Column) -> Column:
    """``enriched`` cut back to what ``declared`` allows, or ``declared`` when it cannot be."""
    params = enriched.distribution_params or {}
    before = declared.distribution_params or {}
    limit = before.get("max_length")
    if limit and any(len(str(v)) > limit for v in params.get("choices") or []):
        return declared
    lo, hi = before.get("min"), before.get("max")
    if lo is None and hi is None:
        return enriched
    if "choices" in params and enriched.type == "categorical" and declared.type != "categorical":
        kept = [v for v in params["choices"] if isinstance(v, (int, float))
                and (lo is None or v >= lo) and (hi is None or v <= hi)]
        return enriched if len(kept) == len(params["choices"]) else declared
    if params.get("min") == lo and params.get("max") == hi:
        return enriched
    new_lo = lo if lo is not None else params.get("min")
    new_hi = hi if hi is not None else params.get("max")
    if new_lo is None or new_hi is None or new_lo >= new_hi:
        return declared
    merged = {**params, "min": new_lo, "max": new_hi}
    merged.pop("_distribution_is_default", None)
    narrowed: Column = enriched.model_copy(update={"distribution_params": merged})
    return narrowed


def schema_from_sqlalchemy(
    sqlalchemy_obj,
    *,
    default_rows: int = 1000,
) -> SchemaConfig:
    """A schema built from SQLAlchemy models, a declarative base or a ``MetaData``.

    Each table is rendered to the CREATE TABLE SQLAlchemy would emit and read
    by the parser :func:`misata.from_ddl` uses, so composite keys, UNIQUE and
    CHECK constraints, identity and computed columns mean what they mean
    when read from a database. What cannot be translated is listed in the
    schema's ``report``.
    """
    metadata = _extract_metadata(sqlalchemy_obj)
    if metadata is None:
        raise ValueError("Could not extract SQLAlchemy MetaData from object.")
    tables = list(metadata.sorted_tables)
    if not tables:
        return SchemaConfig(name="SQLAlchemySchema", tables=[], columns={})
    config = _translated(";\n".join(_sqlalchemy_ddl(t) for t in tables) + ";", default_rows)
    config.name = "SQLAlchemySchema"
    config.ddl = None
    for table in tables:
        _sqlalchemy_enums(config, table)
    return config


def _sqlalchemy_ddl(table) -> str:
    """The CREATE TABLE SQLAlchemy emits for ``table``.

    Rendered for Postgres, whose DDL spells the most constraints; a type only
    another dialect can render falls back to SQLite's, then to the generic one.
    """
    from sqlalchemy.dialects import postgresql, sqlite
    from sqlalchemy.engine import default
    from sqlalchemy.exc import CompileError
    from sqlalchemy.schema import CreateTable

    error: Optional[Exception] = None
    # A named paramstyle keeps a literal % as written rather than doubled.
    for dialect in (postgresql.dialect(paramstyle="named"), sqlite.dialect(),
                    default.DefaultDialect()):
        try:
            return str(CreateTable(table).compile(dialect=dialect))
        except CompileError as exc:
            error = exc
    raise ValueError(f"SQLAlchemy cannot render table {table.name}: {error}")


def _sqlalchemy_enums(config: SchemaConfig, table) -> None:
    """Columns typed ``Enum`` take its labels; DDL renders them as a bare type name."""
    columns = config.columns.get(table.name, [])
    for col in table.columns:
        labels = getattr(col.type, "enums", None)
        if not labels:
            continue
        for i, existing in enumerate(columns):
            if existing.name == col.name and existing.type != "foreign_key":
                params = {k: v for k, v in existing.distribution_params.items()
                          if k == "computed"}
                columns[i] = Column(name=existing.name, type="categorical",
                                    nullable=existing.nullable, unique=existing.unique,
                                    distribution_params={**params, "choices": list(labels)})


def load_sqlalchemy_target(import_path: str):
    import importlib

    if ":" not in import_path:
        raise ValueError("SQLAlchemy target must be in form module:object")

    module_path, attr = import_path.split(":", 1)
    module = importlib.import_module(module_path)
    target = getattr(module, attr, None)
    if target is None:
        raise ValueError(f"Could not import '{attr}' from '{module_path}'")
    return target


def _extract_metadata(obj):
    try:
        from sqlalchemy import MetaData  # type: ignore
        if isinstance(obj, MetaData):
            return obj
    except ImportError:
        pass
    if hasattr(obj, "metadata"):
        return obj.metadata
    return None


def _mark_fk_column(columns: List[Column], name: str) -> None:
    for col in columns:
        if col.name == name:
            col.type = "foreign_key"
            break
