"""Connections and catalog reads for the databases Misata seeds and introspects.

SQLite (stdlib), Postgres (psycopg 3) and DuckDB share one small surface here:
open a URL, run a statement, read rows, ask the catalog whether a table
exists and which of its columns the database computes, and manage the one
transaction a seed runs in. Everything above this module is dialect-free
except where a dialect genuinely differs.
"""

from __future__ import annotations

import sqlite3
from typing import Any, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from misata.sqlutil import quote_ident

#: Dialects Misata connects to.
DIALECTS = ("sqlite", "postgres", "duckdb")

#: URL schemes and the dialect each opens.
_SCHEMES = {"sqlite": "sqlite", "postgres": "postgres", "postgresql": "postgres",
            "duckdb": "duckdb"}


def url_dialect(db_url: str) -> Optional[str]:
    """The dialect a URL names, or None for a scheme Misata does not connect to.

    A SQLAlchemy driver suffix (``postgresql+psycopg://``) names the same dialect.
    """
    return _SCHEMES.get(urlparse(db_url).scheme.lower().split("+", 1)[0])


def without_driver(db_url: str) -> str:
    """``db_url`` with any SQLAlchemy driver suffix removed from its scheme."""
    scheme, sep, rest = db_url.partition("://")
    return scheme.split("+", 1)[0] + sep + rest if sep else db_url


def _file_path(db_url: str, example: str) -> str:
    """The file a ``sqlite://`` or ``duckdb://`` URL names.

    SQLAlchemy's convention: three slashes then a relative path
    (``sqlite:///dev.db`` is ``./dev.db``), four for an absolute one
    (``sqlite:////var/data/dev.db``). ``duckdb://dev.duckdb``, with the path
    in the host position, is read as the relative path it reads as.
    """
    parsed = urlparse(db_url)
    path = parsed.netloc + parsed.path if parsed.netloc else parsed.path[1:]
    if not path:
        raise ValueError(f"The URL must include a file path, e.g. {example}")
    return path


def connect(db_url: str) -> Tuple[str, Any]:
    """``(dialect, connection)`` for a database URL."""
    dialect = url_dialect(db_url)
    if dialect == "sqlite":
        conn = sqlite3.connect(_file_path(db_url, "sqlite:///path/to.db"))
        conn.execute("PRAGMA foreign_keys=ON")
        return dialect, conn
    if dialect == "postgres":
        try:
            import psycopg  # type: ignore
        except ImportError as exc:
            raise ImportError("Postgres driver missing. Install misata[db] (psycopg).") from exc
        return dialect, psycopg.connect(without_driver(db_url))
    if dialect == "duckdb":
        try:
            import duckdb  # type: ignore
        except ImportError as exc:
            raise ImportError("DuckDB missing. Install misata[duckdb].") from exc
        return dialect, duckdb.connect(_file_path(db_url, "duckdb:///path/to.duckdb"))
    raise ValueError(f"Unsupported database scheme: {urlparse(db_url).scheme}")


def marker(dialect: str) -> str:
    """The parameter placeholder of a dialect's driver."""
    return "%s" if dialect == "postgres" else "?"


def rows(conn: Any, dialect: str, sql: str, params: Sequence[Any] = ()) -> List[tuple]:
    """Run ``sql`` and return its rows (none for a statement without a result)."""
    if dialect == "postgres":
        with conn.cursor() as cur:
            cur.execute(sql, tuple(params) or None)
            return list(cur.fetchall()) if cur.description else []
    cur = conn.execute(sql, list(params)) if params else conn.execute(sql)
    return list(cur.fetchall()) if cur.description else []


def execute(conn: Any, dialect: str, sql: str) -> None:
    """Run one statement whose result is not needed."""
    rows(conn, dialect, sql)


def begin(conn: Any, dialect: str) -> None:
    """Open the transaction a seed runs in.

    Every dialect rolls back DDL as well as rows, so a failed seed leaves
    nothing behind. psycopg opens a transaction on the first statement.
    """
    if dialect == "sqlite":
        conn.isolation_level = None
        conn.execute("BEGIN")
    elif dialect == "duckdb":
        conn.begin()


def commit(conn: Any, dialect: str) -> None:
    if dialect == "sqlite":
        conn.execute("COMMIT")
    else:
        conn.commit()


def rollback(conn: Any, dialect: str) -> None:
    if dialect == "sqlite":
        if conn.in_transaction:
            conn.execute("ROLLBACK")
    else:
        conn.rollback()


def table_exists(conn: Any, dialect: str, table: str) -> bool:
    """Whether a base table of that name exists where Misata reads and writes."""
    if dialect == "sqlite":
        sql = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?"
    elif dialect == "postgres":
        sql = ("SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' "
               "AND table_type = 'BASE TABLE' AND table_name = %s")
    else:
        sql = ("SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() "
               "AND table_type = 'BASE TABLE' AND table_name = ?")
    return bool(rows(conn, dialect, sql, (table,)))


def count_rows(conn: Any, dialect: str, table: str) -> int:
    """Rows in ``table``, which must exist."""
    return int(rows(conn, dialect, f"SELECT COUNT(*) FROM {quote_ident(table)}")[0][0])


def table_columns(conn: Any, dialect: str, table: str) -> List[Tuple[str, bool]]:
    """``(name, computed)`` for each column of ``table``, in declared order.

    A computed column is one the database fills itself: a generated
    expression, or an identity key on Postgres.
    """
    if dialect == "sqlite":
        # table_xinfo lists generated columns too, with hidden 2 (virtual) or 3 (stored).
        found = rows(conn, dialect, f"PRAGMA table_xinfo({quote_ident(table)})")
        return [(r[1], r[6] in (2, 3)) for r in found]
    if dialect == "postgres":
        found = rows(conn, dialect, (
            "SELECT column_name, is_generated = 'ALWAYS' OR is_identity = 'YES' "
            "FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s "
            "ORDER BY ordinal_position"), (table,))
        return [(r[0], bool(r[1])) for r in found]
    found = rows(conn, dialect, (
        "SELECT column_name, is_generated = 'ALWAYS' FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = ? ORDER BY ordinal_position"),
        (table,))
    return [(r[0], bool(r[1])) for r in found]


def split_statements(script: str) -> List[str]:
    """The statements of a SQL script, split on semicolons outside quotes and comments.

    Single- and double-quoted text, ``--`` and ``/* */`` comments and
    Postgres dollar-quoted bodies (``$$ ... $$``, ``$fn$ ... $fn$``) may hold
    semicolons that do not end a statement.
    """
    out: List[str] = []
    start = i = 0
    n = len(script)
    while i < n:
        i = _skip_quoted(script, i)
        if i < n and script[i] == ";":
            out.append(script[start:i])
            start = i + 1
        i += 1
    out.append(script[start:])
    return [s.strip() for s in out if _has_code(s)]


def _skip_quoted(script: str, i: int) -> int:
    """The index of the last character of the quoted run or comment starting at ``i``."""
    ch = script[i]
    two = script[i:i + 2]
    if ch in ("'", '"'):
        end = script.find(ch, i + 1)
        while end != -1 and script[end + 1:end + 2] == ch:
            end = script.find(ch, end + 2)
        return len(script) if end == -1 else end
    if two == "--":
        end = script.find("\n", i)
        return len(script) if end == -1 else end
    if two == "/*":
        end = script.find("*/", i + 2)
        return len(script) if end == -1 else end + 1
    if ch == "$":
        close = script.find("$", i + 1)
        tag = script[i:close + 1] if close != -1 else ""
        if tag and (tag == "$$" or tag[1:-1].replace("_", "").isalnum()):
            end = script.find(tag, close + 1)
            return len(script) if end == -1 else end + len(tag) - 1
    return i


def _has_code(statement: str) -> bool:
    """Whether a split piece holds more than whitespace and comments."""
    i = 0
    while i < len(statement):
        if statement[i:i + 2] in ("--", "/*"):
            i = _skip_quoted(statement, i) + 1
        elif statement[i].isspace():
            i += 1
        else:
            return True
    return False


def frame(conn: Any, dialect: str, sql: str) -> "Any":
    """The result of a query as a DataFrame, with the query's column names."""
    import pandas as pd

    if dialect == "postgres":
        with conn.cursor() as cur:
            cur.execute(sql)
            names = [d[0] for d in cur.description or []]
            return pd.DataFrame(cur.fetchall(), columns=names)
    cur = conn.execute(sql)
    names = [d[0] for d in cur.description or []]
    return pd.DataFrame(cur.fetchall(), columns=names)
