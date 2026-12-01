"""Pytest plugin for Misata, registered automatically when misata is installed.

Kept outside the ``misata`` package on purpose: pytest imports every
installed plugin at startup, and importing ``misata`` itself takes a second or
more. This module imports nothing heavy until a fixture is actually used.

The marker
----------
``@pytest.mark.misata(schema=..., story=..., seed=..., rows=..., overrides=...)``
on a test, a class or a module's ``pytestmark`` names the data:

* ``schema``: a path (``misata.yaml``, JSON or ``.sql`` DDL, found beside the
  test file first, then at the rootdir), a dict schema or a ``SchemaConfig``,
  which is copied and never changed;
* ``story``: a sentence, read as ``misata.generate`` reads it;
* ``seed``: the random seed (the schema's own, else 42);
* ``rows``: every table's row count for a schema, the primary table's for a
  story;
* ``overrides``: ``{table: {"rows": n, "columns": {column: {field: value}}}}``
  merged into the schema.

The same arguments are generated once per process and shared.

Fixtures
--------
``misata_tables``
    The tables, as a dict of DataFrames; each test gets its own copies.
``misata_sqlite``
    A ``sqlite:///`` URL to a fresh copy of a database built once per marker.
``misata_duckdb``
    An in-process DuckDB connection with the tables loaded.
``misata_db``
    The database named by ``--misata-db-url`` (or ``MISATA_DB_URL``), seeded
    for the session without keeping anything (a rolled-back transaction on
    Postgres, a copy of a file database); each test runs in a transaction
    that is rolled back.
``misata_snapshot``
    ``misata_snapshot(tables)`` checks the tables' fingerprint against
    ``__snapshots__/<module>/<test>.misata``; ``--misata-update`` records it.
``misata_generate``, ``misata_parse``, ``misata_preview``
    The library functions, for tests that build several datasets.

Disable with ``-p no:misata``.
"""
from __future__ import annotations

import os
import shutil
from typing import Any, Dict, Iterator

import pytest


def pytest_addoption(parser: Any) -> None:
    group = parser.getgroup("misata", "Misata test data")
    group.addoption("--misata-update", action="store_true", dest="misata_update",
                    default=False,
                    help="Write or refresh misata_snapshot files instead of comparing.")
    group.addoption("--misata-db-url", dest="misata_db_url", default=None,
                    help="Database the misata_db fixture seeds (sqlite:///, duckdb:///, "
                         "postgresql://); default: the MISATA_DB_URL environment variable.")
    group.addoption("--misata-db-append", action="store_true", dest="misata_db_append",
                    default=False,
                    help="Let misata_db seed a database that already has rows, keeping "
                         "them. Without it a populated database is refused; it is never "
                         "emptied.")


def pytest_configure(config: Any) -> None:
    from misata_pytest._data import MARKER_KEYS

    arguments = ", ".join(f"{key}=None" for key in MARKER_KEYS)
    config.addinivalue_line(
        "markers",
        f"misata({arguments}): data for the misata_tables, misata_sqlite, misata_duckdb, "
        f"misata_db and misata_snapshot fixtures")


@pytest.fixture
def misata_tables(request: Any) -> Dict[str, Any]:
    from misata_pytest._data import generated, marker_kwargs

    _, tables = generated(marker_kwargs(request))
    return {name: df.copy() for name, df in tables.items()}


#: The SQLite file built for each marker, copied for every test that asks.
_SQLITE_FILES: Dict[Any, Any] = {}


@pytest.fixture
def misata_sqlite(request: Any, tmp_path: Any, tmp_path_factory: Any) -> Iterator[str]:
    from misata_pytest._data import cache_key, generated, marker_kwargs

    kwargs = marker_kwargs(request)
    key = cache_key(kwargs)
    if key not in _SQLITE_FILES:
        from misata.db import insert_tables

        schema, tables = generated(kwargs)
        built = tmp_path_factory.mktemp("misata") / "misata.db"
        insert_tables(tables, f"sqlite:///{built}", schema, create=True, allow_untranslated=True)
        _SQLITE_FILES[key] = built
    copy = tmp_path / "misata.db"
    shutil.copyfile(_SQLITE_FILES[key], copy)
    yield f"sqlite:///{copy}"


@pytest.fixture
def misata_duckdb(request: Any) -> Iterator[Any]:
    duckdb = pytest.importorskip("duckdb", reason="misata_duckdb needs pip install duckdb")
    from misata.sqlutil import quote_ident
    from misata_pytest._data import generated, marker_kwargs

    _, tables = generated(marker_kwargs(request))
    conn = duckdb.connect()
    try:
        for name, df in tables.items():
            conn.register("misata_frame", df)
            conn.execute(f"CREATE TABLE {quote_ident(name)} AS SELECT * FROM misata_frame")
            conn.unregister("misata_frame")
        yield conn
    finally:
        conn.close()


@pytest.fixture(scope="session")
def _misata_db_session(request: Any) -> Iterator[Any]:
    from misata_pytest._db import ENV_URL, Session

    url = request.config.getoption("misata_db_url") or os.environ.get(ENV_URL)
    if not url:
        pytest.skip(f"misata_db needs a database: pass --misata-db-url or set {ENV_URL}")
    session = Session(str(url), append=bool(request.config.getoption("misata_db_append")))
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def misata_db(request: Any, _misata_db_session: Any) -> Iterator[Any]:
    from misata_pytest._data import cache_key, generated, marker_kwargs

    kwargs = marker_kwargs(request)
    schema, tables = generated(kwargs)
    _misata_db_session.seed(cache_key(kwargs), schema, tables)
    handle = _misata_db_session.begin()
    try:
        yield handle
    finally:
        _misata_db_session.rollback()


@pytest.fixture
def misata_snapshot(request: Any) -> Any:
    from misata_pytest._snapshot import Snapshot

    return Snapshot(request)


@pytest.fixture
def misata_generate() -> Any:
    import misata
    return misata.generate


@pytest.fixture
def misata_parse() -> Any:
    import misata
    return misata.parse


@pytest.fixture
def misata_preview() -> Any:
    from misata.experimental import preview
    return preview
