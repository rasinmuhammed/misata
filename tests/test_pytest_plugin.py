"""The pytest plugin, driven the way a user's suite drives it.

Each case writes a small test suite with ``pytester`` and runs it in a fresh
interpreter, so the plugin's per-process cache starts empty every time.
"""

from __future__ import annotations

import os
import sqlite3
import textwrap
import warnings

import importlib.util

import pytest

pytest_plugins = ["pytester"]


def _needs(module: str) -> None:
    """Skip unless ``module`` is installed, without importing it here.

    pytester restores ``sys.modules`` after each test, and importing a
    compiled extension a second time in one process aborts it, so the
    module is imported only by the suites the tests run in subprocesses.
    """
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} is not installed")

SCHEMA = """\
seed: 3
tables:
  customers:
    rows: 40
    columns:
      customer_id: {type: int, primary_key: true}
      tier: {type: categorical, choices: [free, pro]}
  orders:
    rows: 120
    columns:
      order_id: {type: int, primary_key: true}
      customer_id: {type: foreign_key}
      amount: {type: float, distribution: uniform, min: 1, max: 50}
relationships:
  - customers.customer_id -> orders.customer_id
"""


@pytest.fixture
def suite(pytester):
    pytester.makefile(".yaml", misata=SCHEMA)
    return pytester


def _run(pytester, *args):
    return pytester.runpytest_subprocess("-p", "no:cacheprovider", *args)


# --------------------------------------------------------------------------- #
# Marker resolution
# --------------------------------------------------------------------------- #

def test_rows_and_seed_are_honoured_for_a_schema(suite):
    suite.makepyfile(test_rows="""
        import pytest

        @pytest.mark.misata(schema="misata.yaml", rows=7, seed=5)
        def test_rows(misata_tables):
            assert {n: len(df) for n, df in misata_tables.items()} == {"customers": 7, "orders": 7}

        @pytest.mark.misata("misata.yaml")
        def test_the_schema_counts(misata_tables):
            assert len(misata_tables["customers"]) == 40
    """)
    _run(suite).assert_outcomes(passed=2)


def test_overrides_merge_into_the_schema(suite):
    suite.makepyfile(test_overrides="""
        import pytest

        @pytest.mark.misata(schema="misata.yaml", overrides={
            "customers": {"rows": 9, "columns": {"tier": {"choices": ["gold"]}}},
            "orders": {"columns": {"amount": {"min": 100, "max": 101}}}})
        def test_overrides(misata_tables):
            assert len(misata_tables["customers"]) == 9
            assert set(misata_tables["customers"]["tier"]) == {"gold"}
            assert misata_tables["orders"]["amount"].between(100, 101).all()

        @pytest.mark.misata(schema="misata.yaml", overrides={"nope": {"rows": 1}})
        def test_unknown_table(misata_tables):
            pass
    """)
    result = _run(suite)
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*overrides names table 'nope'*"])


def test_a_schema_config_passed_in_is_never_changed(suite):
    suite.makepyfile(test_untouched="""
        import pytest
        from misata.yaml_schema import load_schema

        SCHEMA = load_schema("misata.yaml")

        @pytest.mark.misata(schema=SCHEMA, rows=5, seed=99,
                            overrides={"orders": {"rows": 2}})
        def test_uses(misata_tables):
            assert len(misata_tables["orders"]) == 2

        def test_unchanged():
            assert SCHEMA.seed == 3
            assert [t.row_count for t in SCHEMA.tables] == [40, 120]
    """)
    _run(suite).assert_outcomes(passed=2)


def test_one_generation_is_shared_and_each_test_gets_copies(suite):
    suite.makepyfile(test_cache="""
        import pytest
        import misata_pytest._data as data

        pytestmark = pytest.mark.misata(schema="misata.yaml")

        def test_first(misata_tables):
            misata_tables["orders"].drop(misata_tables["orders"].index, inplace=True)
            assert len(data._CACHE) == 1

        def test_second(misata_tables):
            assert len(misata_tables["orders"]) == 120
            assert len(data._CACHE) == 1

        @pytest.mark.misata(schema="misata.yaml", seed=8)
        def test_other_seed(misata_tables):
            assert len(data._CACHE) == 2
    """)
    _run(suite).assert_outcomes(passed=3)


def test_a_story_marker_matches_misata_generate(suite):
    suite.makepyfile(test_story="""
        import misata
        import pytest

        @pytest.mark.misata(story="A SaaS company with 60 users", rows=60, seed=4)
        def test_story(misata_tables):
            expected = misata.generate("A SaaS company with 60 users", rows=60, seed=4)
            assert misata.fingerprint(misata_tables) == misata.fingerprint(dict(expected))
    """)
    _run(suite, "-W", "ignore").assert_outcomes(passed=1)


# --------------------------------------------------------------------------- #
# Snapshots
# --------------------------------------------------------------------------- #

def test_a_snapshot_is_recorded_checked_and_refreshed(suite):
    suite.makepyfile(test_snap="""
        import pytest

        @pytest.mark.misata(schema="misata.yaml")
        def test_fingerprint(misata_tables, misata_snapshot):
            misata_snapshot(misata_tables)
    """)
    missing = _run(suite)
    missing.assert_outcomes(failed=1)
    missing.stdout.fnmatch_lines(["*No misata snapshot*--misata-update*"])

    _run(suite, "--misata-update").assert_outcomes(passed=1)
    path = suite.path / "__snapshots__" / "test_snap" / "test_fingerprint.misata"
    assert len(path.read_text().split()[0]) == 16
    _run(suite).assert_outcomes(passed=1)

    path.write_text("0000000000000000\n")
    changed = _run(suite)
    changed.assert_outcomes(failed=1)
    changed.stdout.fnmatch_lines(["*recorded 0000000000000000, now *--misata-update*"])
    _run(suite, "--misata-update").assert_outcomes(passed=1)
    _run(suite).assert_outcomes(passed=1)


def test_snapshots_of_tests_in_two_classes_and_parameters_do_not_collide(suite):
    suite.makepyfile(test_classes="""
        import pytest

        @pytest.mark.misata(schema="misata.yaml")
        class TestA:
            def test_same(self, misata_snapshot):
                misata_snapshot()

        @pytest.mark.misata(schema="misata.yaml", seed=11)
        class TestB:
            def test_same(self, misata_snapshot):
                misata_snapshot()

        @pytest.mark.parametrize("n", ["a/b", "a_b"])
        @pytest.mark.misata(schema="misata.yaml")
        def test_param(n, misata_snapshot):
            misata_snapshot()
    """)
    _run(suite, "--misata-update").assert_outcomes(passed=4)
    files = sorted(p.relative_to(suite.path).as_posix()
                   for p in (suite.path / "__snapshots__").rglob("*.misata"))
    assert len(files) == 4, files
    assert any("TestA" in f for f in files) and any("TestB" in f for f in files)
    _run(suite).assert_outcomes(passed=4)


def test_a_snapshot_without_tables_uses_the_marker(suite):
    suite.makepyfile(test_marker_snap="""
        import pytest

        @pytest.mark.misata(schema="misata.yaml")
        def test_fingerprint(misata_snapshot):
            misata_snapshot()
    """)
    _run(suite, "--misata-update").assert_outcomes(passed=1)
    _run(suite).assert_outcomes(passed=1)


# --------------------------------------------------------------------------- #
# Databases
# --------------------------------------------------------------------------- #

def test_sqlite_and_duckdb_fixtures_reuse_the_generated_tables(suite):
    _needs("duckdb")
    suite.makepyfile(test_dbs="""
        import sqlite3
        import pytest
        import misata_pytest._data as data

        pytestmark = pytest.mark.misata(schema="misata.yaml")

        def test_sqlite(misata_sqlite, misata_tables):
            with sqlite3.connect(misata_sqlite[len("sqlite:///"):]) as conn:
                conn.execute("DELETE FROM orders")
            assert len(data._CACHE) == 1

        def test_sqlite_is_fresh(misata_sqlite):
            with sqlite3.connect(misata_sqlite[len("sqlite:///"):]) as conn:
                assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 120

        def test_duckdb(misata_duckdb, misata_tables):
            total = misata_duckdb.execute("SELECT SUM(amount) FROM orders").fetchone()[0]
            assert total == pytest.approx(misata_tables["orders"]["amount"].sum())
    """)
    _run(suite).assert_outcomes(passed=3)


ROLLBACK = """
    import pytest

    pytestmark = pytest.mark.misata(schema="misata.yaml")

    def test_a_inserts(misata_db):
        misata_db.execute("INSERT INTO customers (customer_id, tier) VALUES (99999, 'pro')")
        assert misata_db.query("SELECT COUNT(*) FROM customers")[0][0] == 41

    def test_b_does_not_see_it(misata_db):
        assert misata_db.query("SELECT COUNT(*) FROM customers")[0][0] == 40
        assert misata_db.query("SELECT COUNT(*) FROM orders")[0][0] == 120
"""


def test_misata_db_on_an_in_memory_sqlite(suite):
    suite.makepyfile(test_rollback=ROLLBACK)
    _run(suite, "--misata-db-url=sqlite:///:memory:").assert_outcomes(passed=2)
    assert not list(suite.path.glob("*memory*"))


@pytest.mark.parametrize("dialect", ["sqlite", "duckdb"])
def test_misata_db_rolls_each_test_back(suite, dialect):
    if dialect == "duckdb":
        _needs("duckdb")
    suite.makepyfile(test_rollback=ROLLBACK)
    url = f"{dialect}:///{suite.path / ('app.' + dialect)}"
    _run(suite, f"--misata-db-url={url}").assert_outcomes(passed=2)
    assert not (suite.path / ("app." + dialect)).exists()   # the plugin created it, and removed it


def test_misata_db_refuses_a_populated_database_unless_told(suite):
    path = suite.path / "app.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, tier TEXT);"
                           "CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id "
                           "INTEGER REFERENCES customers(customer_id), amount REAL);"
                           "INSERT INTO customers VALUES (1, 'free');")
    suite.makepyfile(test_populated="""
        import pytest

        @pytest.mark.misata(schema="misata.yaml")
        def test_it(misata_db):
            assert misata_db.query("SELECT COUNT(*) FROM orders")[0][0] == 120
    """)
    refused = _run(suite, f"--misata-db-url=sqlite:///{path}")
    refused.assert_outcomes(errors=1)
    refused.stdout.fnmatch_lines(["*never empties a database*--misata-db-append*"])
    _run(suite, f"--misata-db-url=sqlite:///{path}", "--misata-db-append").assert_outcomes(passed=1)
    with sqlite3.connect(path) as conn:   # the session seeded a copy; the file is as it was
        assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0


def test_misata_db_is_skipped_without_a_database(suite, monkeypatch):
    monkeypatch.delenv("MISATA_DB_URL", raising=False)
    suite.makepyfile(test_nodb="""
        import pytest

        @pytest.mark.misata(schema="misata.yaml")
        def test_it(misata_db):
            pass
    """)
    result = _run(suite, "-rs")
    result.assert_outcomes(skipped=1)
    result.stdout.fnmatch_lines(["*--misata-db-url or set MISATA_DB_URL*"])


@pytest.mark.skipif(not os.environ.get("MISATA_TEST_PG_URL"),
                    reason="MISATA_TEST_PG_URL is not set; it names a Postgres server this "
                           "suite may create and drop databases on")
def test_misata_db_rolls_back_on_postgres(suite):
    import uuid

    _needs("psycopg")
    import psycopg
    from urllib.parse import urlsplit, urlunsplit

    url = os.environ["MISATA_TEST_PG_URL"]
    name = f"misata_pt_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
    try:
        db_url = urlunsplit(urlsplit(url)._replace(path=f"/{name}"))
        suite.makepyfile(test_rollback=ROLLBACK)
        _run(suite, f"--misata-db-url={db_url}").assert_outcomes(passed=2)
        # The seed was rolled back with the session, so a second run seeds again.
        _run(suite, f"--misata-db-url={db_url}").assert_outcomes(passed=2)
        with psycopg.connect(db_url) as conn:
            assert conn.execute("SELECT count(*) FROM information_schema.tables "
                                "WHERE table_schema = 'public'").fetchone()[0] == 0
        if importlib.util.find_spec("xdist") is not None:
            # Each worker seeds a schema of its own and drops it afterwards.
            _run(suite, "-n", "2", f"--misata-db-url={db_url}").assert_outcomes(passed=2)
            with psycopg.connect(db_url) as conn:
                left = conn.execute("SELECT count(*) FROM information_schema.schemata "
                                    "WHERE schema_name LIKE 'misata_gw%'").fetchone()[0]
            assert left == 0
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


# --------------------------------------------------------------------------- #
# xdist
# --------------------------------------------------------------------------- #

def test_two_workers_each_get_their_own_database(suite):
    _needs("xdist")
    suite.makepyfile(test_workers=textwrap.dedent(ROLLBACK) + textwrap.dedent("""
        def test_c_inserts_too(misata_db):
            misata_db.execute("INSERT INTO customers (customer_id, tier) VALUES (99998, 'free')")

        def test_d_still_clean(misata_db):
            assert misata_db.query("SELECT COUNT(*) FROM customers")[0][0] == 40
    """))
    url = f"sqlite:///{suite.path / 'app.db'}"
    _run(suite, "-n", "2", f"--misata-db-url={url}").assert_outcomes(passed=4)
    assert not list(suite.path.glob("app*.db"))


# --------------------------------------------------------------------------- #
# The older fixture factories
# --------------------------------------------------------------------------- #

def test_the_old_factories_warn_and_use_the_plugin():
    import misata.testing as testing
    from misata.errors import MisataDeprecationWarning

    testing._WARNED.clear()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        testing.misata_fixture("A SaaS company with 50 users", rows=50)
        testing.misata_fixture("A SaaS company with 50 users", rows=50)
        testing.misata_schema_fixture("A SaaS company with 50 users")
    deprecations = [w for w in caught if issubclass(w.category, MisataDeprecationWarning)]
    assert len(deprecations) == 2
    assert "@pytest.mark.misata" in str(deprecations[0].message)


def test_the_old_factory_fixture_runs(pytester):
    pytester.makeconftest("""
        import warnings
        from misata.testing import misata_fixture
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            saas = misata_fixture("A SaaS company with 50 users", rows=50, seed=2)
    """)
    pytester.makepyfile(test_old="""
        import misata

        def test_old(saas):
            expected = misata.generate("A SaaS company with 50 users", rows=50, seed=2)
            assert misata.fingerprint(saas) == misata.fingerprint(dict(expected))
    """)
    _run(pytester, "-W", "ignore").assert_outcomes(passed=1)


# --------------------------------------------------------------------------- #
# The testing guide runs as written
# --------------------------------------------------------------------------- #

def test_the_testing_guide_runs(pytester):
    import re
    from pathlib import Path

    _needs("duckdb")
    page = (Path(__file__).resolve().parents[1] / "docs" / "guides" / "testing.md").read_text()
    files = {}
    for lang, body in re.findall(r"```(python|yaml)\n(.*?)```", page, re.S):
        name = re.match(r"#\s*(\S+\.(?:py|yaml))\n", body)
        if name:
            files[name.group(1)] = body
    assert {"misata.yaml", "test_marker.py", "test_fixtures.py", "test_generate.py",
            "test_repository.py", "test_snapshot.py"} <= set(files)
    for name, body in files.items():
        (pytester.path / name).write_text(body)
    _run(pytester, "-W", "ignore", "--misata-update", f"--misata-db-url=sqlite:///{pytester.path / 'test.db'}"
         ).assert_outcomes(passed=10)
    _run(pytester, "-W", "ignore", f"--misata-db-url=duckdb:///{pytester.path / 'test.duckdb'}"
         ).assert_outcomes(passed=10)
    assert (pytester.path / "__snapshots__" / "test_snapshot" / "test_data_is_pinned.misata").exists()
