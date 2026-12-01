"""
Database seeding utilities for Misata.

Supports SQLite (stdlib), Postgres (psycopg v3) and DuckDB.
"""

from __future__ import annotations

import time
from contextlib import suppress
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from io import StringIO
from typing import Any, Collection, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlparse

import pandas as pd

from misata import _dbconn
from misata.exceptions import ConfigurationError
from misata.schema import DERIVED_VALUE_KEYS, SchemaConfig
from misata.simulator import DataSimulator
from misata.sqlutil import quote_ident, quote_literal, quote_qualified


@dataclass
class SeedReport:
    """What :func:`seed_database` wrote: rows per table, tables created or truncated, time taken."""

    db_url: str
    dialect: str
    total_rows: int
    table_rows: Dict[str, int]
    created_tables: List[str] = field(default_factory=list)
    truncated_tables: List[str] = field(default_factory=list)
    duration_seconds: float = 0.0


#: One generated batch: its table and rows.
Batch = tuple[str, pd.DataFrame]
#: A step between generation and insertion that sees every batch first.
Review = Callable[[Iterator[Batch]], Iterable[Batch]]


@dataclass(frozen=True)
class Target:
    """Where a seed's tables live in the database.

    ``schema`` is a Postgres or DuckDB schema (created when tables are
    created); ``names`` maps a schema table to the relation it is written
    as, for a dbt source whose identifier differs from its name.
    """

    schema: Optional[str] = None
    names: Mapping[str, str] = field(default_factory=dict)
    #: The schema a table's own DDL creates it in, where it names one.
    schemas: Mapping[str, str] = field(default_factory=dict)

    def ident(self, table: str) -> str:
        return self.names.get(table, table)

    def schema_of(self, table: str) -> Optional[str]:
        return self.schemas.get(table, self.schema)

    def relation(self, table: str) -> str:
        """The quoted, schema-qualified name ``table`` is written as."""
        return quote_qualified(self.schema_of(table), self.ident(table))

    @classmethod
    def of(cls, config: SchemaConfig, dialect: str, schema: Optional[str],
           names: Mapping[str, str]) -> "Target":
        """The target a seed writes: the one asked for, or where the schema's DDL puts each table."""
        placed: Dict[str, str] = {}
        if config.ddl and schema is None and dialect != "sqlite":
            from misata.ddl import ddl_relations

            known = {t.name for t in config.tables}
            placed = {name: where for where, name in ddl_relations(config.ddl)
                      if where and name in known}
        return cls(schema, dict(names), placed)


def seed_database(
    config: SchemaConfig,
    db_url: str,
    *,
    create: bool = False,
    truncate: bool = False,
    batch_size: int = 10_000,
    smart_mode: bool = False,
    use_llm: bool = True,
    append: bool = False,
    review: Review | None = None,
    allow_untranslated: bool = False,
    db_schema: Optional[str] = None,
    table_names: Optional[Mapping[str, str]] = None,
    connection: Optional[Tuple[str, Any]] = None,
) -> SeedReport:
    """
    Seed a SQLite, Postgres or DuckDB database from a SchemaConfig.

    The whole seed is one transaction: tables created, tables emptied and
    every row inserted commit together or not at all. Tables are written
    parents first, and columns the database computes (identity keys,
    generated expressions) are left to the database; a child that references
    an identity key gets the key the database assigned.

    Args:
        config: Schema configuration
        db_url: ``sqlite:///path``, ``postgresql://...`` or ``duckdb:///path``
        create: Create the tables first. A schema read from DDL runs that DDL
            verbatim; any other schema gets a CREATE TABLE built from its
            declarations. Tables that already exist are left as they are.
        truncate: Empty the tables before inserting. Never implied by any
            other option; pass it only when replacing the rows is intended.
        batch_size: Rows per insert; the rows generated are the same at any size
        smart_mode: Enable smart value generation
        use_llm: Use LLM-backed pools when smart_mode is True
        append: Leave already-populated tables untouched and generate only the
            empty ones, drawing their foreign keys from the existing rows.
        review: Receives the generated ``(table, batch)`` pairs before any is
            inserted and returns the pairs to insert. An exception it raises
            rolls the whole seed back, so nothing is written.
        allow_untranslated: Seed tables whose ``config.report`` lists a
            constraint generation does not honour. The database still checks
            every row, so a violating row fails the seed and nothing is written.
        db_schema: The Postgres or DuckDB schema the tables live in, rather
            than ``public`` (Postgres) or the current schema (DuckDB).
        table_names: The relation each schema table is written as, where it
            differs from the table's name.
        connection: A ``(dialect, connection)`` pair to write on instead of
            opening ``db_url``: the seed runs inside the transaction its owner
            holds and is neither committed nor rolled back.

    Raises:
        ConfigurationError: A table already has rows and neither ``truncate``
            nor ``append`` says what to do with them; or a table carries an
            untranslated constraint and ``allow_untranslated`` is not set.
            Nothing is written.
    """
    def generated(preloaded, skip):
        simulator = DataSimulator(config, batch_size=batch_size, smart_mode=smart_mode,
                                  use_llm=use_llm, preloaded_context=preloaded,
                                  skip_tables=skip)
        return _reviewed(simulator.generate_all(), review)

    return _seed(config, db_url, generated, create=create, truncate=truncate, append=append,
                 allow_untranslated=allow_untranslated,
                 target=Target(db_schema, dict(table_names or {})), only=None,
                 connection=connection)


def insert_tables(
    tables: Mapping[str, pd.DataFrame],
    db_url: str,
    config: SchemaConfig,
    *,
    create: bool = False,
    truncate: bool = False,
    append: bool = False,
    allow_untranslated: bool = False,
    db_schema: Optional[str] = None,
    table_names: Optional[Mapping[str, str]] = None,
    connection: Optional[Tuple[str, Any]] = None,
) -> SeedReport:
    """Insert tables already generated from ``config``, as :func:`seed_database` would.

    Only the tables given are touched: created, emptied, checked for rows and
    written, parents first, in one transaction, under the same consent rules
    (a populated table is refused unless ``truncate`` or ``append`` says
    otherwise). ``config`` supplies their keys, types and order; a foreign
    key to a table not given is not created. ``connection``, a ``(dialect,
    connection)`` pair, writes inside a transaction the caller holds instead,
    without committing it.

    Raises:
        ConfigurationError: as :func:`seed_database`. Nothing is written.
    """
    only = set(tables)

    def given(_preloaded, skip):
        order = [t for t in _topological_sort(config) if t in only and t not in (skip or ())]
        return ((t, tables[t]) for t in order)

    return _seed(config, db_url, given, create=create, truncate=truncate, append=append,
                 allow_untranslated=allow_untranslated,
                 target=Target(db_schema, dict(table_names or {})), only=only,
                 connection=connection)


def _seed(config: SchemaConfig, db_url: str, batches_for: Callable[..., Iterable[Batch]], *,
          create: bool, truncate: bool, append: bool, allow_untranslated: bool,
          target: "Target", only: Optional[set],
          connection: Optional[Tuple[str, Any]] = None) -> SeedReport:
    """Create, empty and fill the tables in one transaction; see :func:`seed_database`.

    With ``connection`` the work runs on that open connection, inside the
    transaction its owner holds, and is neither committed nor rolled back.
    """
    start_time = time.time()
    owned = connection is None
    dialect, conn = _connect(db_url) if connection is None else connection
    if target.schema and dialect == "sqlite":
        if owned:
            conn.close()
        raise ConfigurationError("SQLite has no schemas; seed it without db_schema.")
    target = Target.of(config, dialect, target.schema, target.names)
    if owned:
        _dbconn.begin(conn, dialect)
    try:
        report = _fill(config, conn, dialect, batches_for, create=create, truncate=truncate,
                       append=append, allow_untranslated=allow_untranslated, target=target,
                       only=only)
        if owned:
            _dbconn.commit(conn, dialect)
        report.db_url = db_url
        report.duration_seconds = time.time() - start_time
        return report
    except BaseException:
        if owned:
            try:
                _dbconn.rollback(conn, dialect)
            except Exception:  # noqa: BLE001 - cleanup must not mask the original error
                pass
        raise
    finally:
        if owned:
            conn.close()


def _fill(config: SchemaConfig, conn, dialect: str, batches_for: Callable[..., Iterable[Batch]],
          *, create: bool, truncate: bool, append: bool, allow_untranslated: bool,
          target: "Target", only: Optional[set]) -> SeedReport:
    """Everything a seed writes, on an open transaction."""
    # What the schema says it cannot honour is refused before anything
    # runs; append mode decides which tables it writes only after reading them.
    if not append:
        _refuse_untranslated(config, None, allow_untranslated, only)
    created = (create_tables(config, conn, dialect, commit=False, target=target, only=only)
               if create else [])
    truncated = (truncate_tables(config, conn, dialect, commit=False, target=target,
                                 only=only) if truncate else [])
    preloaded_context, skip_tables = _seed_context(conn, dialect, config, append=append,
                                                   truncate=truncate, target=target, only=only)
    _refuse_untranslated(config, skip_tables, allow_untranslated, only)
    writer = _Writer(conn, dialect, config, target)
    for table_name, batch_df in batches_for(preloaded_context, skip_tables):
        writer.write(table_name, batch_df)

    # Postgres serial sequences do not advance when explicit key values
    # are inserted, so the app's next insert would collide. Realign each
    # sequence to its column's current max. (SQLite rowids advance on
    # their own; DuckDB sequences are left to the schema's defaults.)
    if dialect == "postgres" and writer.table_rows:
        _reset_postgres_sequences(conn, [target.relation(t) for t in writer.table_rows])
    return SeedReport(db_url="", dialect=dialect, total_rows=sum(writer.table_rows.values()),
                      table_rows=writer.table_rows, created_tables=created,
                      truncated_tables=truncated)


def _seed_context(conn, dialect: str, config: SchemaConfig, *, append: bool, truncate: bool,
                  target: Optional["Target"] = None, only: Optional[set] = None,
                  ) -> Tuple[Optional[Dict[str, pd.DataFrame]], Optional[set]]:
    """Rows the seed reads rather than writes, and the tables it must not write.

    Raises:
        ConfigurationError: a table to be written already has rows, and
            neither ``truncate`` nor ``append`` says what to do with them.
    """
    target = target or Target()
    preloaded_context = None
    skip_tables = None
    if append:
        preloaded_context, skip_tables = _load_existing_context(conn, dialect, config, target)

    # Tables owned by another schema are read, never written. This is not
    # append mode; it applies always, because generating rows for
    # Supabase's `auth.users` would be both wrong and rejected.
    ext_context, ext_skip = _load_external_context(conn, dialect, config)
    if ext_context:
        preloaded_context = {**(preloaded_context or {}), **ext_context}
        skip_tables = (skip_tables or set()) | ext_skip

    if not (truncate or append):
        populated = [target.ident(t.name) for t in config.tables
                     if t.name not in (skip_tables or set())
                     and (only is None or t.name in only)
                     and _row_count_or_zero(conn, dialect, t.name, target)]
        if populated:
            raise ConfigurationError(
                f"{len(populated)} table(s) already have rows ({', '.join(populated)}). "
                f"Pass truncate=True to replace them, or append=True to keep them "
                f"and seed only the empty tables.")
    return preloaded_context, skip_tables


def _refuse_untranslated(config: SchemaConfig, skip_tables: Optional[set],
                         allow_untranslated: bool, only: Optional[set] = None) -> None:
    """Refuse to write a table whose report lists a constraint generation does not honour."""
    if allow_untranslated:
        return
    written = ({t.name for t in config.tables} if only is None else set(only)) \
        - (skip_tables or set())
    # A generated column is computed by the database, never inserted, so its
    # expression cannot be violated by the rows a seed writes.
    items = [item for item in config.report.untranslated
             if item.table in written and item.kind != "GENERATED"]
    if not items:
        return
    listed = "\n".join(f"  - {item}" for item in items)
    raise ConfigurationError(
        f"{len(items)} constraint(s) could not be translated into declarations, so "
        f"generated rows may violate them:\n{listed}\n"
        f"Declare each rule in the schema, or pass allow_untranslated=True "
        f"(--allow-untranslated) to seed anyway: the database still checks every "
        f"row, and a violation rolls the whole seed back.")


class _Writer:
    """Inserts generated batches, leaving computed columns to the database.

    A column the schema or the database marks computed is never inserted.
    When a child references an identity key, the key the database assigned
    to each parent row replaces the generated one in the child's rows.
    """

    def __init__(self, conn, dialect: str, config: SchemaConfig,
                 target: Optional["Target"] = None):
        self.conn, self.dialect, self.config = conn, dialect, config
        self.target = target or Target()
        self.table_rows: Dict[str, int] = {}
        self._columns: Dict[str, List[str]] = {}
        self._dates = {t.name: frozenset(c.name for c in config.get_columns(t.name)
                                         if c.type == "date") for t in config.tables}
        computed = {(t, c.name): c.computed for t, cols in config.columns.items() for c in cols}
        self._identity = {(r.parent_table, r.parent_key) for r in config.relationships
                          if computed.get((r.parent_table, r.parent_key)) == "identity"}
        for rel in config.relationships:
            if rel.parent_table == rel.child_table and (rel.parent_table, rel.parent_key) in self._identity:
                raise ConfigurationError(
                    f"{rel.child_table}.{rel.child_key} references the identity key "
                    f"{rel.parent_table}.{rel.parent_key} of its own table, whose values the "
                    f"database assigns only as each row is inserted. Seed it with the key "
                    f"inserted explicitly (drop `computed: identity`) or the reference nullable "
                    f"and filled later.")
        self._assigned: Dict[Tuple[str, str], Dict[Any, Any]] = {}
        # DuckDB checks a foreign key against the rows already in the table,
        # not those arriving in the same statement, so a self-referencing
        # batch goes in one generation of the tree at a time.
        self._self_refs = {} if dialect != "duckdb" else {
            t.name: [(r.parent_key, r.child_key) for r in config.relationships
                     if r.parent_table == r.child_table == t.name]
            for t in config.tables}

    def write(self, table: str, df: pd.DataFrame) -> None:
        columns = self._insertable(table, list(df.columns))
        df = self._with_assigned_keys(table, df)
        watched = [key for (t, key) in self._identity if t == table]
        before = {key: self._max(table, key) for key in watched}
        n = 0
        for part in _parents_first(df, self._self_refs.get(table, [])):
            n += _insert_batch(self.conn, self.dialect, table, part[columns], commit=False,
                               date_columns=self._dates.get(table, ()),
                               relation=self.target.relation(table))
        for key in watched:
            self._record_assigned(table, key, df[key], before[key])
        self.table_rows[table] = self.table_rows.get(table, 0) + n

    def _insertable(self, table: str, batch_columns: List[str]) -> List[str]:
        if table not in self._columns:
            schema_computed = {c.name for c in self.config.get_columns(table) if c.computed}
            self._columns[table] = _validate_table_schema(
                self.conn, self.dialect, self.target.ident(table), batch_columns,
                schema_computed, db_schema=self.target.schema_of(table))
        return self._columns[table]

    def _max(self, table: str, key: str) -> Any:
        found = _dbconn.rows(self.conn, self.dialect,
                             f"SELECT MAX({quote_ident(key)}) FROM {self.target.relation(table)}")
        return found[0][0]

    def _record_assigned(self, table: str, key: str, generated: pd.Series, before: Any) -> None:
        where = "" if before is None else f" WHERE {quote_ident(key)} > {_dbconn.marker(self.dialect)}"
        assigned = _dbconn.rows(
            self.conn, self.dialect,
            f"SELECT {quote_ident(key)} FROM {self.target.relation(table)}{where} "
            f"ORDER BY {quote_ident(key)}",
            () if before is None else (before,))
        if len(assigned) != len(generated):
            raise ConfigurationError(
                f"{table}.{key} is an identity key, and {len(assigned)} new key(s) were read "
                f"back for {len(generated)} inserted row(s); another writer may be inserting "
                f"into {table}. Seed without concurrent writes.")
        mapping = self._assigned.setdefault((table, key), {})
        mapping.update(zip(generated.tolist(), (row[0] for row in assigned), strict=True))

    def _with_assigned_keys(self, table: str, df: pd.DataFrame) -> pd.DataFrame:
        for rel in self.config.relationships:
            ident = (rel.parent_table, rel.parent_key)
            if rel.child_table != table or ident not in self._identity or rel.child_key not in df:
                continue
            mapping = self._assigned.get(ident, {})
            values = df[rel.child_key]
            df = df.assign(**{rel.child_key: values.map(mapping).where(values.notna(), None)})
        return df


def _parents_first(df: pd.DataFrame, self_refs: List[Tuple[str, str]]) -> List[pd.DataFrame]:
    """``df`` split so every row comes after the rows of its own table it references.

    Each ``(key, reference)`` pair is a self-reference; a row whose reference
    is null, or points outside the batch, is in the first part.
    """
    if not self_refs or df.empty:
        return [df]
    remaining = df
    parts: List[pd.DataFrame] = []
    while not remaining.empty:
        waiting = pd.Series(False, index=remaining.index)
        for key, ref in self_refs:
            waiting |= remaining[ref].isin(remaining[key]) & remaining[ref].ne(remaining[key])
        if waiting.all():
            raise ConfigurationError("a self-reference in the generated rows forms a cycle, "
                                     "so no row can be inserted first")
        parts.append(remaining[~waiting])
        remaining = remaining[waiting]
    return parts


def _reviewed(batches: Iterator[Batch], review: Review | None) -> Iterable[Batch]:
    """``batches`` passed through ``review`` when one is given."""
    return batches if review is None else review(batches)


class _Savepoint:
    """A statement that may fail without aborting the seed's transaction.

    Postgres marks the whole transaction aborted after any failed statement,
    so a probe that is allowed to fail (a COPY with an executemany fallback)
    runs inside a savepoint. SQLite needs nothing: a failed statement leaves
    its transaction usable. DuckDB has no savepoints, so nothing that may
    fail is run against it inside the seed's transaction.
    """

    def __init__(self, conn, dialect: str, name: str = "misata_sp"):
        self.conn, self.dialect, self.name = conn, dialect, name

    def __enter__(self):
        if self.dialect == "postgres":
            with self.conn.cursor() as cur:
                cur.execute(f"SAVEPOINT {self.name}")
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.dialect != "postgres":
            return False
        with self.conn.cursor() as cur:
            if exc_type is None:
                cur.execute(f"RELEASE SAVEPOINT {self.name}")
            else:
                cur.execute(f"ROLLBACK TO SAVEPOINT {self.name}")
                cur.execute(f"RELEASE SAVEPOINT {self.name}")
        return False


def _load_external_context(conn, dialect: str, config: SchemaConfig):
    """Read the real keys of tables owned by another schema.

    Supabase is the case this exists for. Every project has
    ``public.profiles.id`` referencing ``auth.users.id``, and auth rows belong
    to the auth service: you cannot invent them, and inserting a profile whose
    id is not already an auth user fails the foreign key. So read the ids that
    exist and let children draw from those.

    Raises if such a table is empty, because there is no honest way to continue:
    every child row would violate its foreign key.
    """
    external = [t for t in config.tables if t.external_schema]
    if not external:
        return {}, set()

    keys_needed: Dict[str, set] = {}
    for rel in config.relationships:
        keys_needed.setdefault(rel.parent_table, set()).add(rel.parent_key)

    preloaded: Dict[str, pd.DataFrame] = {}
    for table in external:
        qualified = quote_qualified(table.external_schema, table.name)
        cols = sorted(keys_needed.get(table.name, {"id"}))
        col_list = ", ".join(quote_ident(c) for c in cols)
        df = _dbconn.frame(conn, dialect, f"SELECT {col_list} FROM {qualified}")
        if df.empty:
            raise ValueError(
                f"{table.external_schema}.{table.name} has no rows, and "
                f"{', '.join(sorted({r.child_table for r in config.relationships if r.parent_table == table.name}))} "
                f"references it. Every row generated would violate that foreign "
                f"key, so there is nothing valid to insert.\n\n"
                f"Create some {table.external_schema}.{table.name} rows first. On "
                f"Supabase that means signing up a few users (the dashboard, the "
                f"admin API, or `supabase auth` in the CLI), then run this again."
            )
        # The FK sampler's fast path looks for "id".
        if "id" not in df.columns and len(cols) == 1:
            df = df.rename(columns={cols[0]: "id"}).assign(**{cols[0]: df[cols[0]]})
        preloaded[table.name] = df

    return preloaded, {t.name for t in external}


def _load_existing_context(conn, dialect: str, config: SchemaConfig,
                           target: Optional["Target"] = None):
    """For append mode: load the key columns of already-populated tables so
    generated children can reference their real rows. Returns
    (preloaded_context, skip_tables)."""
    # Which key columns does each parent table expose to children?
    keys_needed: Dict[str, set] = {}
    for rel in config.relationships:
        needed = keys_needed.setdefault(rel.parent_table, set())
        needed.add(rel.parent_key)
        # Which stored parents a conditional min_children owes children is
        # read off these columns, so they are loaded with the key.
        if rel.min_children_when:
            needed.update(rel.min_children_when)
            needed.update(rel.filters or {})
    target = target or Target()
    preloaded: Dict[str, pd.DataFrame] = {}
    skip: set = set()
    for table in config.tables:
        name = table.name
        if table.external_schema or not _row_count_or_zero(conn, dialect, name, target):
            continue
        skip.add(name)
        present = [c for c, _ in _dbconn.table_columns(conn, dialect, target.ident(name),
                                                        target.schema_of(name))]
        # The FK sampling fast path uses "id"; a key the table does not have
        # (a composite or renamed key) loads every column instead.
        wanted = keys_needed.get(name, set()) | ({"id"} & set(present))
        cols = sorted(wanted) if wanted <= set(present) else present
        col_list = ", ".join(quote_ident(c) for c in cols)
        preloaded[name] = _dbconn.frame(conn, dialect,
                                        f"SELECT {col_list} FROM {target.relation(name)}")
    return preloaded, skip


def _row_count_or_zero(conn, dialect: str, table: str, target: Optional["Target"] = None) -> int:
    """Rows in ``table``, or 0 when it does not exist yet."""
    target = target or Target()
    ident = target.ident(table)
    if not _dbconn.table_exists(conn, dialect, ident, target.schema_of(table)):
        return 0
    return _dbconn.count_rows(conn, dialect, ident, target.schema_of(table))


def _count_rows(conn, dialect: str, table: str) -> int:
    """Number of rows in ``table`` on an open connection."""
    return _dbconn.count_rows(conn, dialect, table)


def _reset_postgres_sequences(conn, relations: Sequence[str]) -> None:
    """Advance each relation's identity/serial sequence to its column max, so the
    application's next INSERT does not collide with a seeded key.

    Each relation is a quoted, possibly schema-qualified name.
    """
    for relation in relations:
        try:
            with _Savepoint(conn, "postgres", "misata_seq"), conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT a.attname
                    FROM pg_attribute a
                    WHERE a.attrelid = to_regclass(%s)
                      AND a.attnum > 0
                      AND NOT a.attisdropped
                      AND pg_get_serial_sequence(%s, a.attname) IS NOT NULL
                    """,
                    (relation, relation),
                )
                cols = [r[0] for r in cur.fetchall()]
                for col in cols:
                    cur.execute(
                        "SELECT setval(pg_get_serial_sequence(%s, %s), "
                        f"COALESCE((SELECT MAX({quote_ident(col)}) FROM {relation}), 1))",
                        (relation, col),
                    )
        except Exception:  # noqa: BLE001 - realignment is best-effort
            # Sequence realignment is best-effort; never fail the seed over it.
            pass


def _engine_url(engine) -> str:
    """A SQLAlchemy engine's URL with its password, which ``str(engine.url)`` masks."""
    url = engine.url
    render = getattr(url, "render_as_string", None)
    return render(hide_password=False) if render else str(url)


def seed_database_sqlalchemy(
    config: SchemaConfig,
    engine,
    *,
    create: bool = False,
    truncate: bool = False,
    batch_size: int = 10_000,
    smart_mode: bool = False,
    use_llm: bool = True,
    append: bool = False,
    review: Review | None = None,
    allow_untranslated: bool = False,
) -> SeedReport:
    """Seed the database a SQLAlchemy engine points at; see :func:`seed_database`.

    The engine's URL is opened with Misata's own driver for its dialect
    (SQLite, Postgres or DuckDB), whatever driver the engine names.
    """
    return seed_database(
        config,
        _engine_url(engine),
        create=create,
        truncate=truncate,
        batch_size=batch_size,
        smart_mode=smart_mode,
        use_llm=use_llm,
        append=append,
        review=review,
        allow_untranslated=allow_untranslated,
    )


def seed_from_sqlalchemy_models(
    engine,
    sqlalchemy_obj,
    *,
    default_rows: int = 1000,
    create: bool = False,
    truncate: bool = False,
    batch_size: int = 10_000,
    smart_mode: bool = False,
    use_llm: bool = True,
) -> SeedReport:
    """
    Build a schema from SQLAlchemy models/metadata and seed the database.
    """
    from misata.introspect import schema_from_sqlalchemy

    config = schema_from_sqlalchemy(sqlalchemy_obj, default_rows=default_rows)
    return seed_database_sqlalchemy(
        config,
        engine,
        create=create,
        truncate=truncate,
        batch_size=batch_size,
        smart_mode=smart_mode,
        use_llm=use_llm,
    )


def create_tables(config: SchemaConfig, conn, dialect: str, commit: bool = True, *,
                  target: Optional[Target] = None,
                  only: Optional[Collection[str]] = None) -> List[str]:
    """Create the schema's tables, parents first, and return the ones created.

    A schema read from DDL (``config.ddl``) runs that DDL verbatim, so the
    database gets the author's keys, CHECKs, types, views and comments. It
    runs only when none of the schema's tables exists yet; when all of them
    do, nothing is run. Any other schema gets a CREATE TABLE per missing
    table built from its declarations, in ``target``'s schema (created if
    missing) and limited to the tables in ``only`` when it is given.

    Raises:
        ConfigurationError: some of a DDL schema's tables exist and others do
            not, so the DDL can neither be skipped nor run whole; or a DDL
            schema is asked for a schema, a renamed table or a subset, which
            its DDL does not describe.
    """
    target = target or Target()
    own = [t for t in _topological_sort(config) if not _is_external(config, t)
           and (only is None or t in only)]
    existing = {t for t in own
                if _dbconn.table_exists(conn, dialect, target.ident(t), target.schema_of(t))}
    created = [t for t in own if t not in existing]
    if config.ddl:
        _run_ddl(config, conn, dialect, target, only, created, existing)
    else:
        if target.schema and created:
            _dbconn.execute(conn, dialect, f"CREATE SCHEMA IF NOT EXISTS {quote_ident(target.schema)}")
        for table_name in created:
            _dbconn.execute(conn, dialect, _build_create_table_sql(
                config, table_name, dialect, target=target, only=only))
    if commit and (dialect != "sqlite" or conn.in_transaction):
        conn.commit()
    return created


def _run_ddl(config: SchemaConfig, conn, dialect: str, target: Target,
             only: Optional[Collection[str]], created: List[str], existing: set) -> None:
    """Run a schema's own DDL, when none of its tables exists yet."""
    from misata.ddl import unsafe_statements

    unsafe = unsafe_statements(config.ddl or "")
    if unsafe:
        listed = "\n".join(f"  - {st[:200]}" for st in unsafe)
        raise ConfigurationError(
            f"create runs the schema's DDL as written, and {len(unsafe)} statement(s) in it "
            f"would change or remove what already exists:\n{listed}\nOnly CREATE, COMMENT "
            f"ON, SET and ALTER TABLE ... ADD statements are run. Remove these, or run the "
            f"DDL yourself and seed without create.")
    if not created:
        return
    if target.schema or target.names or only is not None:
        raise ConfigurationError(
            "create runs the schema's DDL as written, which names its own tables; it "
            "cannot place them in another schema, rename them or create only some.")
    if existing:
        raise ConfigurationError(
            f"create runs the schema's DDL, and {', '.join(sorted(existing))} already "
            f"exist(s) while {', '.join(created)} do(es) not. Drop the existing tables "
            f"or create the missing ones yourself, then seed without create.")
    for statement in _dbconn.split_statements(config.ddl or ""):
        _dbconn.execute(conn, dialect, statement)


def truncate_tables(config: SchemaConfig, conn, dialect: str, commit: bool = True, *,
                    target: Optional[Target] = None,
                    only: Optional[Collection[str]] = None) -> List[str]:
    """Empty every schema table that exists, children first, and return them.

    On Postgres this is one ``TRUNCATE`` naming all the tables: truncating them
    one at a time fails as soon as a parent is referenced by a foreign key,
    even from a child that was already emptied, while a single statement may
    truncate a set of tables that reference each other. ``CASCADE`` is
    deliberately not used: it would also empty tables outside the schema that
    happen to reference these, which is someone else's data.
    """
    target = target or Target()
    order = [t for t in reversed(_topological_sort(config))
             if not _is_external(config, t) and (only is None or t in only)
             and _dbconn.table_exists(conn, dialect, target.ident(t), target.schema_of(t))]
    if dialect == "duckdb":
        _refuse_duckdb_referenced(conn, order, target)
    if dialect == "postgres":
        if order:
            names = ", ".join(target.relation(t) for t in order)
            _execute(conn, dialect, f"TRUNCATE TABLE {names}", commit=commit)
        return order
    for table_name in order:
        _execute(conn, dialect, f"DELETE FROM {target.relation(table_name)}", commit=commit)
    return order


def _refuse_duckdb_referenced(conn, tables: List[str], target: Target) -> None:
    """Refuse to empty DuckDB tables that reference one another by foreign key.

    DuckDB rejects deleting a referenced row in the transaction that deleted
    the rows referencing it, so emptying such a pair inside one seed cannot
    succeed; saying so before anything runs names the cause.
    """
    idents = {target.ident(t) for t in tables}
    schema_test = "schema_name = ?" if target.schema else "schema_name = current_schema()"
    found = _dbconn.rows(conn, "duckdb", (
        "SELECT table_name, referenced_table FROM duckdb_constraints() "
        f"WHERE constraint_type = 'FOREIGN KEY' AND {schema_test}"),
        (target.schema,) if target.schema else ())
    pairs = sorted({(child, parent) for child, parent in found
                    if child in idents and parent in idents and child != parent})
    if pairs:
        listed = ", ".join(f"{child} -> {parent}" for child, parent in pairs)
        raise ConfigurationError(
            f"DuckDB cannot empty a table another table references within one transaction "
            f"({listed}), so truncate cannot reseed these tables. Recreate the database "
            f"file, or drop the tables and seed with create.")


def _is_external(config: SchemaConfig, table_name: str) -> bool:
    return any(t.name == table_name and t.external_schema for t in config.tables)


def _connect(db_url: str) -> Tuple[str, Any]:
    """``(dialect, connection)`` for a SQLite, Postgres or DuckDB URL."""
    return _dbconn.connect(db_url)


def _execute(conn, dialect: str, sql: str, params: Optional[Sequence] = None,
             commit: bool = True) -> None:
    _dbconn.rows(conn, dialect, sql, params or ())
    if commit and (dialect != "sqlite" or conn.in_transaction):
        conn.commit()


def _insert_batch(conn, dialect: str, table_name: str, df: pd.DataFrame,
                  commit: bool = True, date_columns: Collection[str] = (),
                  relation: Optional[str] = None) -> int:
    """Insert ``df`` into ``table_name``, or into ``relation`` (quoted) when given."""
    if df.empty:
        return 0

    into = relation or quote_ident(table_name)
    columns = list(df.columns)
    col_list = ", ".join(quote_ident(c) for c in columns)

    if dialect == "duckdb":
        # DuckDB reads the frame in place, with its own types: datetimes stay
        # timestamps and a NaN in a float column is NULL.
        import duckdb

        conn.register("misata_batch", df)
        try:
            conn.execute(f"INSERT INTO {into} ({col_list}) SELECT {col_list} FROM misata_batch")
        except duckdb.Error:
            # The failed insert aborts the transaction, so the unregister may
            # fail too; the insert's own error is the one that names the cause.
            with suppress(duckdb.Error):
                conn.unregister("misata_batch")
            raise
        conn.unregister("misata_batch")
        if commit:
            conn.commit()
        return len(df)

    marker = _dbconn.marker(dialect)
    placeholders = ", ".join([marker] * len(columns))
    sql = f"INSERT INTO {into} ({col_list}) VALUES ({placeholders})"

    clean_df = df.where(pd.notnull(df), None)

    # Timestamps are written as text in the form the CSV and Parquet exports
    # use: a declared date as YYYY-MM-DD, anything else as
    # YYYY-MM-DD HH:MM:SS. In SQLite, where dates are compared as text, this
    # is also the form its own date functions return, so a filter such as
    # `day <= '2025-04-30'` includes the last day.
    for col in clean_df.columns:
        if pd.api.types.is_datetime64_any_dtype(clean_df[col]):
            clean_df[col] = _timestamp_text(clean_df[col], date_only=col in date_columns)

    rows = list(clean_df.itertuples(index=False, name=None))

    if dialect == "postgres":
        # COPY for speed, executemany as the fallback.
        #
        # psycopg3's `cur.copy()` takes query parameters as its second
        # argument and returns a context manager that moves no data until it
        # is entered, so the CSV is written into the entered context.
        # A savepoint, not a rollback: rolling back the failed COPY must not
        # also discard every batch already inserted in this transaction.
        try:
            csv_buf = StringIO()
            clean_df.to_csv(csv_buf, index=False, header=False)
            with _Savepoint(conn, dialect, "misata_copy"), conn.cursor() as cur:
                copy_sql = (f"COPY {into} ({col_list}) "
                            "FROM STDIN WITH (FORMAT CSV)")
                with cur.copy(copy_sql) as copy:
                    copy.write(csv_buf.getvalue())
        except Exception:  # noqa: BLE001 - any COPY failure falls back to executemany
            with conn.cursor() as cur:
                cur.executemany(sql, rows)
        if commit:
            conn.commit()
    else:
        cur = conn.cursor()
        cur.executemany(sql, rows)
        if commit and conn.in_transaction:
            conn.commit()

    return len(rows)


def _timestamp_text(values: pd.Series, *, date_only: bool) -> pd.Series:
    """Timestamps as ``YYYY-MM-DD`` or ``YYYY-MM-DD HH:MM:SS[.ffffff]`` text, nulls as None.

    A value with a fraction of a second carries its microseconds, as
    ``Timestamp.isoformat(sep=" ")`` writes them; nanoseconds are dropped,
    since SQLite, Postgres and DuckDB timestamps hold microseconds. A
    timezone-aware column keeps ``isoformat``, offset included.
    """
    if date_only:
        text = values.dt.strftime("%Y-%m-%d")
    elif values.dt.tz is None:
        text = values.dt.strftime("%Y-%m-%d %H:%M:%S")
        micro = values.dt.microsecond
        fraction = micro.ne(0) & values.notna()
        if fraction.any():
            text = text.where(~fraction, text + "." + micro.astype("Int64").astype(str).str.zfill(6))
    else:
        return values.apply(lambda x: x.isoformat(sep=" ") if pd.notnull(x) else None)
    return text.astype(object).where(values.notna(), None)


def load_tables_from_db(
    db_url: str,
    *,
    tables: Optional[List[str]] = None,
    limit: Optional[int] = None,
) -> Dict[str, pd.DataFrame]:
    """
    Load tables from a database into DataFrames.
    """
    dialect, conn = _connect(db_url)
    try:
        if tables is None:
            from misata.introspect import list_tables

            tables = list_tables(conn, dialect)
        result: Dict[str, pd.DataFrame] = {}
        for table in tables:
            limit_sql = f" LIMIT {int(limit)}" if limit is not None else ""
            result[table] = _dbconn.frame(conn, dialect,
                                          f"SELECT * FROM {quote_ident(table)}{limit_sql}")
        return result
    finally:
        conn.close()


def _validate_table_schema(
    conn,
    dialect: str,
    table_name: str,
    batch_columns: List[str],
    computed: Collection[str] = (),
    db_schema: Optional[str] = None,
) -> List[str]:
    """The batch columns to insert into ``table_name``, checked against the table.

    Columns ``computed`` names, and columns the database computes itself,
    are not inserted; every other column must match the table exactly.

    Raises:
        ValueError: the table does not exist, or its columns differ from the batch's.
    """
    found = _dbconn.table_columns(conn, dialect, table_name, db_schema)
    if not found:
        raise ValueError(
            f"Table '{table_name}' not found. Use --db-create to create tables."
        )
    db_computed = {name for name, is_computed in found if is_computed}
    skipped = set(computed) | db_computed
    insert = [c for c in batch_columns if c not in skipped]
    actual = {name for name, _ in found} - skipped

    missing = sorted(set(insert) - actual)
    extra = sorted(actual - set(insert))
    if missing or extra:
        msg = f"Schema mismatch for table '{table_name}'."
        if missing:
            msg += f" Missing columns: {missing}."
        if extra:
            msg += f" Extra columns: {extra}."
        raise ValueError(msg)
    return insert


def _get_table_columns(conn, dialect: str, table_name: str) -> List[str]:
    return [name for name, _ in _dbconn.table_columns(conn, dialect, table_name)]


def _primary_key(config: SchemaConfig, table_name: str) -> Optional[str]:
    """The single column a DDL-less schema's table is keyed by, if it has one.

    The key children reference wins; then a unique, non-null ``id`` or
    ``<table>_id``.
    """
    columns = {c.name: c for c in config.get_columns(table_name)}
    referenced = [r.parent_key for r in config.relationships
                  if r.parent_table == table_name and r.parent_key in columns]
    candidates = list(dict.fromkeys(referenced)) + ["id", f"{table_name}_id",
                                                    f"{table_name.rstrip('s')}_id"]
    for name in candidates:
        col = columns.get(name)
        if col is not None and (col.unique or name == "id") and not col.nullable:
            return name
    return None


def _column_type(config: SchemaConfig, table_name: str, column: Any, dialect: str,
                 seen: Optional[set] = None) -> str:
    """The SQL type of a column; a foreign key takes its parent key's type."""
    if column.type != "foreign_key":
        return _map_type(column.type, dialect)
    seen = (seen or set()) | {(table_name, column.name)}
    for rel in config.relationships:
        if rel.child_table == table_name and rel.child_key == column.name:
            parent = next((c for c in config.get_columns(rel.parent_table)
                           if c.name == rel.parent_key), None)
            if parent is not None and (rel.parent_table, parent.name) not in seen:
                return _column_type(config, rel.parent_table, parent, dialect, seen)
    return _map_type("int", dialect)


def _names_in(value: Any, out: set) -> set:
    """Every string in a declaration's dump, keys included."""
    if isinstance(value, str):
        out.add(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            _names_in(key, out)
            _names_in(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _names_in(item, out)
    return out


def _rewritten_names(config: SchemaConfig) -> Optional[set]:
    """Column names a schema-level declaration may write, or None when noise may touch any.

    An event, a curve, a lifecycle, a table rule or a dirt declaration can
    set a value outside a column's own choices or range, so a column any of
    them names gets no CHECK from those.
    """
    if config.noise_config is not None:
        return None
    names: set = set()
    for field_name in type(config).model_fields:
        items = getattr(config, field_name)
        if field_name in ("tables", "columns", "relationships") or not isinstance(items, list):
            continue
        for item in items:
            dump = item.model_dump() if hasattr(item, "model_dump") else item
            _names_in(dump, names)
    for table in config.tables:
        for rule in table.constraints:
            _names_in(rule.model_dump(), names)
        _names_in([table.state_machine, table.workflow_config, table.correlations,
                   table.cluster_effect], names)
    return names


def _declared_check(column: Any, rewritten: Optional[set]) -> Optional[str]:
    """A CHECK the column's declared choices or bounds guarantee, or None.

    Only declarations generation holds exactly are written: a choice list,
    and the bounds of a uniform draw on a column that is not a key (a key's
    range is how generation numbers rows, not a rule the application keeps).
    A bound the engine chose itself, a
    column derived from another, and a column another declaration may
    rewrite (``rewritten``; None means any) are left out.
    """
    params = column.distribution_params or {}
    if rewritten is None or column.name in rewritten or any(params.get(k) for k in DERIVED_VALUE_KEYS):
        return None
    name = quote_ident(column.name)
    if column.type == "categorical" and params.get("choices"):
        items = ", ".join(quote_literal(v) for v in params["choices"])
        return f"CHECK ({name} IN ({items}))"
    if (column.type in ("int", "float") and params.get("distribution") == "uniform"
            and not column.unique and isinstance(params.get("min"), (int, float))
            and isinstance(params.get("max"), (int, float))):
        return f"CHECK ({name} >= {quote_literal(params['min'])} AND {name} <= {quote_literal(params['max'])})"
    return None


def _build_create_table_sql(config: SchemaConfig, table_name: str, dialect: str, *,
                            target: Optional[Target] = None,
                            only: Optional[Collection[str]] = None) -> str:
    """A CREATE TABLE for a schema with no DDL: keys, foreign keys and declared CHECKs.

    The table and the parents it references are named as ``target`` writes
    them; a foreign key to a table outside ``only`` is left out. DuckDB
    tables get no foreign keys: DuckDB cannot empty a referenced table in the
    transaction that empties its children, so a table Misata creates there
    could never be reseeded with ``truncate``.
    """
    target = target or Target()
    columns = config.get_columns(table_name)
    table = config.get_table(table_name)
    key = _primary_key(config, table_name)
    rewritten = _rewritten_names(config)
    defs: List[str] = []
    for col in columns:
        col_def = f"{quote_ident(col.name)} {_column_type(config, table_name, col, dialect)}"
        if col.name == key:
            col_def += " PRIMARY KEY"
        elif col.unique:
            col_def += " UNIQUE"
        if not col.nullable and col.name != key:
            col_def += " NOT NULL"
        check = _declared_check(col, rewritten)
        if check:
            col_def += f" {check}"
        defs.append(col_def)

    combos = [c.group_by for c in (table.constraints if table else [])
              if c.type == "unique_combination" and c.group_by]
    for i, combo in enumerate(combos):
        names = ", ".join(quote_ident(c) for c in combo)
        if key is None and i == 0 and not any(c.nullable for c in columns if c.name in combo):
            defs.append(f"PRIMARY KEY ({names})")
        else:
            defs.append(f"UNIQUE ({names})")

    for rel in config.relationships:
        if (dialect == "duckdb" or rel.child_table != table_name or rel.partition_by
                or (only is not None and rel.parent_table not in only)):
            continue
        partitioned = [r for r in config.relationships if r.child_table == table_name
                       and r.parent_table == rel.parent_table and rel.child_key in r.partition_by]
        child = [rel.child_key] + [r.child_key for r in partitioned]
        parent = [rel.parent_key] + [r.parent_key for r in partitioned]
        defs.append(f"FOREIGN KEY ({', '.join(quote_ident(c) for c in child)}) "
                    f"REFERENCES {target.relation(rel.parent_table)}"
                    f"({', '.join(quote_ident(c) for c in parent)})")
    return f"CREATE TABLE IF NOT EXISTS {target.relation(table_name)} ({', '.join(defs)})"


def _map_type(col_type: str, dialect: str) -> str:
    if col_type == "int" or col_type == "foreign_key":
        return "BIGINT" if dialect == "duckdb" else "INTEGER"
    if col_type == "float":
        return "DOUBLE PRECISION" if dialect == "postgres" else ("DOUBLE" if dialect == "duckdb" else "REAL")
    if col_type in ("text", "categorical"):
        return "VARCHAR" if dialect == "duckdb" else "TEXT"
    if col_type in ("json", "array"):
        # Values are canonical JSON text, which every dialect accepts as text.
        return "JSONB" if dialect == "postgres" else ("VARCHAR" if dialect == "duckdb" else "TEXT")
    if col_type == "boolean":
        return "INTEGER" if dialect == "sqlite" else "BOOLEAN"
    if col_type == "date":
        return "DATE"
    if col_type == "datetime":
        return "TIMESTAMP"
    if col_type == "time":
        return "TIME"
    return "VARCHAR" if dialect == "duckdb" else "TEXT"


@dataclass
class RelationshipIntegrity:
    parent_table: str
    parent_key: str
    child_table: str
    child_key: str
    orphans: int

    @property
    def intact(self) -> bool:
        return self.orphans == 0

    @property
    def label(self) -> str:
        return f"{self.child_table}.{self.child_key} → {self.parent_table}.{self.parent_key}"


@dataclass
class IntegrityReport:
    relationships: List[RelationshipIntegrity] = field(default_factory=list)
    # Relationships that could not be checked, and why. Kept separate from the
    # ones that passed: a check that did not run is not a check that passed.
    skipped: List[str] = field(default_factory=list)

    @property
    def verified(self) -> bool:
        # `all([])` is True, so an empty result is handled first: it means the
        # verifier did not run, not that the data is clean.
        if not self.relationships:
            return False
        return all(r.intact for r in self.relationships)

    @property
    def complete(self) -> bool:
        """True when every declared relationship was actually queried."""
        return bool(self.relationships) and not self.skipped

    @property
    def total_orphans(self) -> int:
        return sum(r.orphans for r in self.relationships)


def verify_referential_integrity(config: SchemaConfig, db_url: str) -> IntegrityReport:
    """Query the live database and confirm every foreign key resolves.

    For each declared relationship, count child rows whose (non-null) foreign
    key has no matching parent. Zero orphans across the board means the seeded
    data is referentially intact *in the database itself*, not just in memory.
    """
    dialect, conn = _connect(db_url)
    report = IntegrityReport()
    # A parent living in another schema is named with it; otherwise the query
    # looks in `public` and errors, and on Postgres that error aborts the
    # transaction for every remaining check.
    schema_of = {t.name: t.external_schema for t in config.tables if t.external_schema}
    try:
        for rel in config.relationships:
            parent = rel.parent_table
            qualified = quote_qualified(schema_of.get(parent), parent)
            child_key = quote_ident(rel.child_key)
            sql = (
                f"SELECT COUNT(*) FROM {quote_ident(rel.child_table)} c "
                f"WHERE c.{child_key} IS NOT NULL "
                f"AND NOT EXISTS (SELECT 1 FROM {qualified} p "
                f"WHERE p.{quote_ident(rel.parent_key)} = c.{child_key})"
            )
            try:
                if dialect == "postgres":
                    with conn.cursor() as cur:
                        cur.execute(sql)
                        orphans = int(cur.fetchone()[0])
                else:
                    orphans = int(conn.execute(sql).fetchone()[0])
            except Exception as exc:  # noqa: BLE001 - an uncheckable relationship is reported as skipped
                # A relationship we cannot check (a view, a table we lack rights
                # to) is recorded as skipped, never as a pass. Roll back first:
                # in Postgres a failed statement poisons the transaction for
                # every later check.
                if dialect == "postgres":
                    try:
                        conn.rollback()
                    except Exception:  # noqa: BLE001 - the skip is recorded either way
                        pass
                report.skipped.append(
                    f"{rel.child_table}.{rel.child_key} -> {parent}.{rel.parent_key}: "
                    f"{type(exc).__name__}: {str(exc).splitlines()[0]}"
                )
                continue
            report.relationships.append(
                RelationshipIntegrity(
                    parent_table=rel.parent_table,
                    parent_key=rel.parent_key,
                    child_table=rel.child_table,
                    child_key=rel.child_key,
                    orphans=orphans,
                )
            )
        return report
    finally:
        conn.close()


def table_row_counts(db_url: str, tables: Sequence[str]) -> Dict[str, int]:
    """Current row count for each named table (missing tables report as 0)."""
    dialect, conn = _connect(db_url)
    counts: Dict[str, int] = {}
    try:
        for name in tables:
            try:
                counts[name] = _count_rows(conn, dialect, name)
            except Exception:  # noqa: BLE001 - a missing table reports as 0
                counts[name] = 0
        return counts
    finally:
        conn.close()


def mask_db_url(db_url: str) -> str:
    """Mask the password in a database connection URL for safe logging and display."""
    try:
        parsed = urlparse(db_url)
        if parsed.password:
            user = parsed.username or ""
            netloc = f"{user}:***@{parsed.hostname}"
            if parsed.port:
                netloc += f":{parsed.port}"
            return parsed._replace(netloc=netloc).geturl()
    except (ValueError, TypeError):
        pass
    return db_url


def find_database_url() -> Optional[Tuple[str, str]]:
    """Auto-detect database URL from environment (.env), prisma schema, or local SQLite files.

    Returns:
        (db_url, source_description) or None
    """
    import os
    import re
    from pathlib import Path

    # 1. Try loading .env from current working directory or parents
    try:
        import dotenv
        env_path = dotenv.find_dotenv(usecwd=True)
        if env_path:
            dotenv.load_dotenv(env_path)
    except Exception:  # noqa: BLE001 - .env loading is optional and never blocks detection
        pass

    # 2. Check standard environment variables
    for var in ("DATABASE_URL", "POSTGRES_URL", "SUPABASE_DB_URL", "SQLITE_URL"):
        val = os.environ.get(var)
        if val and _dbconn.url_dialect(val):
            return val, f"{var} in .env"

    # 3. Check for Prisma schema
    prisma_candidates = [Path("prisma/schema.prisma"), Path("schema.prisma")]
    for p in prisma_candidates:
        if p.exists():
            try:
                text = p.read_text(encoding="utf-8")
                url_match = re.search(r'url\s*=\s*(?:env\(["\']([^"\']+)["\']\)|["\']([^"\']+)["\'])', text)
                if url_match:
                    env_name, direct_val = url_match.groups()
                    if env_name and os.environ.get(env_name):
                        return os.environ[env_name], f"env('{env_name}') in {p}"
                    elif direct_val:
                        if direct_val.startswith("file:"):
                            rel_path = direct_val[5:].lstrip("/")
                            sqlite_path = (p.parent / rel_path).resolve()
                            return f"sqlite:///{sqlite_path}", f"sqlite datasource in {p}"
                        elif direct_val.startswith("postgres://") or direct_val.startswith("postgresql://"):
                            return direct_val, f"datasource in {p}"
            except (OSError, RuntimeError, ValueError):
                pass

    # 4. Check for local SQLite database files in common project locations
    local_sqlite_candidates = [
        "dev.db", "local.db", "app.db", "development.db",
        "prisma/dev.db", "db/development.sqlite3", "storage/development.sqlite3",
    ]
    for rel in local_sqlite_candidates:
        f = Path(rel)
        if f.is_file() and f.stat().st_size > 0:
            return f"sqlite:///{f.resolve()}", f"local file {rel}"

    return None


def _topological_sort(config: SchemaConfig) -> List[str]:
    from collections import defaultdict, deque

    graph = defaultdict(list)
    in_degree = {table.name: 0 for table in config.tables}

    # Map relationships, skipping self-referential foreign keys
    for rel in config.relationships:
        if rel.parent_table == rel.child_table:
            continue
        graph[rel.parent_table].append(rel.child_table)
        in_degree[rel.child_table] += 1

    queue = deque([name for name, degree in in_degree.items() if degree == 0])
    sorted_tables: List[str] = []

    while queue:
        table_name = queue.popleft()
        sorted_tables.append(table_name)

        for neighbor in graph[table_name]:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                queue.append(neighbor)

    # If circular dependencies exist across distinct tables, break them gracefully
    if len(sorted_tables) != len(config.tables):
        remaining = [t.name for t in config.tables if t.name not in sorted_tables]
        while remaining:
            best_table = min(remaining, key=lambda t: in_degree.get(t, 0))
            sorted_tables.append(best_table)
            remaining.remove(best_table)
            for neighbor in graph[best_table]:
                in_degree[neighbor] -= 1
                if in_degree[neighbor] <= 0 and neighbor in remaining:
                    queue.append(neighbor)
            while queue:
                next_tbl = queue.popleft()
                if next_tbl in remaining:
                    sorted_tables.append(next_tbl)
                    remaining.remove(next_tbl)
                    for neighbor in graph[next_tbl]:
                        in_degree[neighbor] -= 1
                        if in_degree[neighbor] <= 0 and neighbor in remaining:
                            queue.append(neighbor)

    return sorted_tables
