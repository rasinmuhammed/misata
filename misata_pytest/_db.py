"""The user's own database, seeded once per session, each test rolled back.

``--misata-db-url`` (or ``MISATA_DB_URL``) names a SQLite, DuckDB or
Postgres database. The first test that asks for ``misata_db`` seeds it with
its marker's tables (with ``--misata-db-append``, tables that already have
rows keep them and the rest are generated to reference them); every later test runs inside a transaction (with a SAVEPOINT on
SQLite and Postgres) that is rolled back when it ends, so a row one test
inserts is gone before the next.

Under pytest-xdist each worker gets its own database: a file database gets
the worker's name in its file name, and a Postgres URL gets a schema per
worker (``misata_gw0``, ...). A database or schema the plugin created is
removed when the session ends.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

import pytest

ENV_URL = "MISATA_DB_URL"


@dataclass
class MisataDB:
    """A seeded database, handed to one test inside a transaction it never commits.

    Attributes:
        url: The database the test runs against, this worker's under xdist.
        dialect: ``sqlite``, ``postgres`` or ``duckdb``.
        conn: The DB-API connection the test's transaction is open on. Work
            done on it is rolled back after the test; do not commit it.
        schema: The Postgres schema the tables live in under xdist, else None.
        tables: The tables seeded, by name.
    """

    url: str
    dialect: str
    conn: Any
    schema: Optional[str] = None
    tables: List[str] = field(default_factory=list)

    def query(self, sql: str, params: Sequence[Any] = ()) -> List[tuple]:
        """Run ``sql`` on the test's connection and return its rows."""
        from misata import _dbconn

        return _dbconn.rows(self.conn, self.dialect, sql, params)

    execute = query


def worker_id() -> Optional[str]:
    """The pytest-xdist worker this process is, or None outside xdist."""
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    return worker if worker and worker != "master" else None


def worker_url(url: str, dialect: str, worker: Optional[str]) -> str:
    """``url`` with a file database renamed for ``worker``; other URLs unchanged."""
    if not worker or dialect not in ("sqlite", "duckdb"):
        return url
    scheme, sep, rest = url.partition(":///")
    path = Path(rest)
    return f"{scheme}{sep}{path.with_name(f'{path.stem}-{worker}{path.suffix}')}"


class Session:
    """One database per process, seeded from the first marker that asks for it."""

    def __init__(self, url: str, *, append: bool) -> None:
        from misata._dbconn import url_dialect

        dialect = url_dialect(url)
        if dialect is None:
            raise pytest.UsageError(f"--misata-db-url takes sqlite:///, duckdb:/// or "
                                    f"postgresql:// URLs, not {url.split(':', 1)[0]!r}")
        self.dialect = dialect
        self.worker = worker_id()
        self.url = worker_url(url, dialect, self.worker)
        self.schema = f"misata_{self.worker}" if self.worker and dialect == "postgres" else None
        self.append = append
        self.key: Optional[Tuple] = None
        self.tables: List[str] = []
        self.conn: Any = None
        self._created_file: Optional[Path] = None
        self._created_schema = False

    def seed(self, key: Tuple, schema: Any, tables: dict) -> None:
        """Seed the database the first time; refuse a second, different marker."""
        if self.key is not None:
            if key != self.key:
                raise pytest.UsageError(
                    "misata_db seeds one schema per session, and this test's marker names a "
                    "different one. Give tests that need another schema their own run, or "
                    "use misata_sqlite or misata_duckdb, which build a database per marker.")
            return
        from misata.db import insert_tables, seed_database
        from misata.exceptions import ConfigurationError

        self._remember_new_storage()
        if self.schema:
            schema = schema.model_copy(deep=True)
            schema.ddl = None
        try:
            if self.append:
                # Kept rows are parents the new rows must reference, so the
                # marker's schema is generated against them rather than reused.
                seed_database(schema, self.url, create=True, append=True, use_llm=False,
                              allow_untranslated=True, db_schema=self.schema)
            else:
                insert_tables(tables, self.url, schema, create=True,
                              allow_untranslated=True, db_schema=self.schema)
        except ConfigurationError as exc:
            raise pytest.UsageError(
                f"misata_db could not seed {self.url}: {exc}\nmisata_db never empties a "
                f"database. Point --misata-db-url at an empty one, or pass "
                f"--misata-db-append to keep its rows and add the marker's.") from None
        self.key = key
        self.tables = [t for t in tables if schema.get_table(t) is not None]
        self.conn = self._connect()

    def _remember_new_storage(self) -> None:
        """Note what the plugin creates, so the session can remove it afterwards."""
        if self.dialect in ("sqlite", "duckdb"):
            path = Path(self.url.partition(":///")[2])
            if not path.exists():
                self._created_file = path
        elif self.schema:
            from misata import _dbconn

            dialect, conn = _dbconn.connect(self.url)
            try:
                found = _dbconn.rows(conn, dialect, "SELECT 1 FROM information_schema.schemata "
                                     "WHERE schema_name = %s", (self.schema,))
            finally:
                conn.close()
            self._created_schema = not found

    def _connect(self) -> Any:
        from misata import _dbconn

        dialect, conn = _dbconn.connect(self.url)
        if dialect == "sqlite":
            conn.isolation_level = None
        elif dialect == "postgres" and self.schema:
            from misata.sqlutil import quote_ident

            conn.execute(f"SET search_path TO {quote_ident(self.schema)}, public")
            conn.commit()
        return conn

    def begin(self) -> MisataDB:
        """Open the test's transaction and hand out the database."""
        if self.dialect == "duckdb":
            self.conn.begin()
        else:
            if self.dialect == "sqlite":
                self.conn.execute("BEGIN")
            self.conn.execute("SAVEPOINT misata_test")
        return MisataDB(url=self.url, dialect=self.dialect, conn=self.conn,
                        schema=self.schema, tables=list(self.tables))

    def rollback(self) -> None:
        """Undo everything the test did on its connection."""
        if self.dialect == "sqlite":
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
        else:
            self.conn.rollback()

    def close(self) -> None:
        """Close the connection and remove storage the plugin created."""
        if self.conn is not None:
            self.conn.close()
        if self._created_file is not None and self._created_file.exists():
            self._created_file.unlink()
        if self._created_schema:
            from misata import _dbconn
            from misata.sqlutil import quote_ident

            dialect, conn = _dbconn.connect(self.url)
            try:
                _dbconn.execute(conn, dialect, f"DROP SCHEMA {quote_ident(self.schema or '')} CASCADE")
                conn.commit()
            finally:
                conn.close()
