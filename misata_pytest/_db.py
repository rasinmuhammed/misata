"""The user's own database, seeded for one session and left as it was found.

``--misata-db-url`` (or ``MISATA_DB_URL``) names a SQLite, DuckDB or
Postgres database. The first test that asks for ``misata_db`` seeds it with
its marker's tables (with ``--misata-db-append``, tables that already have
rows keep them and the rest are generated to reference them). Each test then
runs inside a SAVEPOINT (SQLite, Postgres) or a transaction (DuckDB) that is
rolled back when it ends, so a row one test inserts is gone before the next.

Nothing the session does is kept:

* Postgres seeds inside one transaction held for the whole session and
  rolled back at its end. Sequences are not transactional, so a key drawn
  from one advances between tests and between runs.
* A SQLite or DuckDB file is copied, and the copy is seeded and deleted at
  the end of the session; the file the URL names is never written. A
  ``:memory:`` database lives on the session's one connection.

Under pytest-xdist each worker has its own copy of a file database, and on
Postgres its own schema, named for the worker and the run, created inside
the session's transaction and so rolled back with it.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

import pytest

ENV_URL = "MISATA_DB_URL"


@dataclass
class MisataDB:
    """A seeded database, handed to one test inside a transaction it never commits.

    Attributes:
        url: The database the test runs against: the session's copy of a
            file database, or the URL given.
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


def file_path(url: str) -> Optional[Path]:
    """The file a ``sqlite://`` or ``duckdb://`` URL names; None for an in-memory database."""
    from misata._dbconn import _file_path

    path = _file_path(url, "sqlite:///path/to.db")
    return None if path == ":memory:" or path.startswith("file:") else Path(path)


class Session:
    """One database per process, seeded from the first marker that asks for it."""

    def __init__(self, url: str, *, append: bool) -> None:
        from misata._dbconn import url_dialect

        dialect = url_dialect(url)
        if dialect is None:
            raise pytest.UsageError(f"--misata-db-url takes sqlite:///, duckdb:/// or "
                                    f"postgresql:// URLs, not {url.split(':', 1)[0]!r}")
        self.dialect = dialect
        self.given = url
        self.url = url
        self.append = append
        worker = worker_id()
        self.schema = (f"misata_{worker}_{uuid.uuid4().hex[:8]}"
                       if worker and dialect == "postgres" else None)
        self.key: Optional[Tuple] = None
        self.tables: List[str] = []
        self.conn: Any = None
        self._copy_dir: Optional[Path] = None

    @property
    def _on_file(self) -> bool:
        return self.dialect in ("sqlite", "duckdb") and file_path(self.url) is not None

    def seed(self, key: Tuple, schema: Any, tables: dict) -> None:
        """Seed the database the first time; refuse a second, different marker."""
        if self.key is not None:
            if key != self.key:
                raise pytest.UsageError(
                    "misata_db seeds one schema per session, and this test's marker names a "
                    "different one. Give tests that need another schema their own run, or "
                    "use misata_sqlite or misata_duckdb, which build a database per marker.")
            return
        from misata.exceptions import ConfigurationError

        if self._on_file:
            self._copy()
        else:
            self.conn = self._connect()
        try:
            self._write(schema, tables)
        except ConfigurationError as exc:
            raise pytest.UsageError(
                f"misata_db could not seed {self.given}: {exc}\nmisata_db never empties a "
                f"database. Point --misata-db-url at an empty one, or pass "
                f"--misata-db-append to keep its rows and add the marker's.") from None
        if self.conn is None:
            self.conn = self._connect()
        self.key = key
        self.tables = [t for t in tables if schema.get_table(t) is not None]

    def _copy(self) -> None:
        """Point the session at a private copy of the file database."""
        path = file_path(self.url)
        assert path is not None
        self._copy_dir = Path(tempfile.mkdtemp(prefix="misata-db-"))
        copy = self._copy_dir / path.name
        for suffix in ("", ".wal"):
            source = Path(f"{path}{suffix}")
            if source.exists():
                shutil.copyfile(source, Path(f"{copy}{suffix}"))
        self.url = f"{self.dialect}:///{copy}"

    def _connect(self) -> Any:
        from misata import _dbconn

        _, conn = _dbconn.connect(self.url)
        if self.dialect == "sqlite":
            conn.isolation_level = None
            if not self._on_file:
                conn.execute("BEGIN")
        return conn

    def _write(self, schema: Any, tables: dict) -> None:
        from misata.db import insert_tables, seed_database
        from misata.sqlutil import quote_ident

        connection = None if self._on_file else (self.dialect, self.conn)
        if self.schema:
            self.conn.execute(f"CREATE SCHEMA {quote_ident(self.schema)}")
            self.conn.execute(f"SET search_path TO {quote_ident(self.schema)}, public")
            schema = schema.model_copy(deep=True)
            schema.ddl = None
        if self.append:
            # Kept rows are parents the new rows must reference, so the
            # marker's schema is generated against them rather than reused.
            seed_database(schema, self.url, create=True, append=True, use_llm=False,
                          allow_untranslated=True, db_schema=self.schema, connection=connection)
        else:
            insert_tables(tables, self.url, schema, create=True, allow_untranslated=True,
                          db_schema=self.schema, connection=connection)

    def begin(self) -> MisataDB:
        """Open the test's transaction and hand out the database."""
        if self.dialect == "duckdb":
            self.conn.begin()
        else:
            if self.dialect == "sqlite" and not self.conn.in_transaction:
                self.conn.execute("BEGIN")
            self.conn.execute("SAVEPOINT misata_test")
        return MisataDB(url=self.url, dialect=self.dialect, conn=self.conn,
                        schema=self.schema, tables=list(self.tables))

    def rollback(self) -> None:
        """Undo everything the test did on its connection."""
        if self.dialect == "duckdb":
            self.conn.rollback()
            return
        self.conn.execute("ROLLBACK TO SAVEPOINT misata_test")
        self.conn.execute("RELEASE SAVEPOINT misata_test")
        if self.dialect == "sqlite" and self._on_file:
            self.conn.execute("ROLLBACK")

    def close(self) -> None:
        """Roll back the session's seed, close, and delete the copy of a file database."""
        if self.conn is not None:
            if self.dialect == "postgres" or (self.dialect == "sqlite"
                                              and self.conn.in_transaction):
                self.conn.rollback()
            self.conn.close()
        if self._copy_dir is not None:
            shutil.rmtree(self._copy_dir, ignore_errors=True)
