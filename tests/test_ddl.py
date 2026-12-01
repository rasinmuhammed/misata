"""
Tests for the SQL DDL reader.

`from_ddl` had one test before this file existed, which is why it could not
handle the single most common shape in real SQL: a plural table whose primary
key is singular. `CREATE TABLE customers (customer_id INT PRIMARY KEY, ...)`
produced a schema that refused to generate, because the key was read as a
reference to a `customer` table nobody had written.
"""

import warnings

import pandas as pd
import pytest

import misata
from misata.ddl import from_ddl
from misata.exceptions import ConformanceWarning


def rels(schema):
    return {(r.parent_table, r.parent_key, r.child_table, r.child_key)
            for r in schema.relationships}


def column(schema, table, name):
    return next(c for c in schema.get_columns(table) if c.name == name)


# ── A table's own key is not a foreign key ────────────────────────────────────

def test_singular_key_on_plural_table_is_not_a_foreign_key():
    schema = from_ddl(
        "CREATE TABLE customers (customer_id INT PRIMARY KEY, name VARCHAR(80));"
    )
    assert rels(schema) == set()
    assert column(schema, "customers", "customer_id").type != "foreign_key"


def test_table_level_primary_key_is_respected():
    schema = from_ddl("""
        CREATE TABLE customers (
            customer_id INT,
            name VARCHAR(80),
            PRIMARY KEY (customer_id)
        );
    """)
    assert rels(schema) == set()
    assert column(schema, "customers", "customer_id").type != "foreign_key"


def test_named_primary_key_constraint_is_respected():
    schema = from_ddl("""
        CREATE TABLE customers (
            customer_id INT,
            CONSTRAINT pk_customers PRIMARY KEY (customer_id)
        );
    """)
    assert rels(schema) == set()


def test_composite_primary_key_columns_are_all_guarded():
    schema = from_ddl("""
        CREATE TABLE order_items (
            order_id INT,
            item_id INT,
            PRIMARY KEY (order_id, item_id)
        );
    """)
    assert rels(schema) == set()


# ── Inference still works where it should ─────────────────────────────────────

def test_singular_reference_resolves_to_the_plural_table():
    schema = from_ddl("""
        CREATE TABLE categories (category_id INT PRIMARY KEY, title VARCHAR(50));
        CREATE TABLE products (product_id INT PRIMARY KEY, category_id INT);
    """)
    assert ("categories", "category_id", "products", "category_id") in rels(schema)


def test_y_to_ies_plural_resolves():
    schema = from_ddl("""
        CREATE TABLE companies (company_id INT PRIMARY KEY, name VARCHAR(50));
        CREATE TABLE staff (staff_id INT PRIMARY KEY, company_id INT);
    """)
    assert ("companies", "company_id", "staff", "company_id") in rels(schema)


def test_inferred_key_points_at_a_column_that_exists():
    """The `_id` rule guesses a parent key of `id`, which is usually wrong."""
    schema = from_ddl("""
        CREATE TABLE categories (category_id INT PRIMARY KEY);
        CREATE TABLE products (product_id INT PRIMARY KEY, category_id INT);
    """)
    parent_keys = {r.parent_key for r in schema.relationships}
    assert parent_keys == {"category_id"}


def test_rails_style_id_column_still_infers():
    schema = from_ddl("""
        CREATE TABLE categories (id INT PRIMARY KEY, title VARCHAR(50));
        CREATE TABLE products (id INT PRIMARY KEY, category_id INT);
    """)
    assert ("categories", "id", "products", "category_id") in rels(schema)


def test_infer_fks_false_disables_the_rule():
    schema = from_ddl("""
        CREATE TABLE categories (category_id INT PRIMARY KEY);
        CREATE TABLE products (product_id INT PRIMARY KEY, category_id INT);
    """, infer_fks=False)
    assert rels(schema) == set()


# ── Explicit constraints win, and bad ones do not corrupt the schema ──────────

def test_explicit_references_is_used_as_written():
    schema = from_ddl("""
        CREATE TABLE customers (customer_id INT PRIMARY KEY);
        CREATE TABLE orders (
            order_id INT PRIMARY KEY,
            buyer_id INT REFERENCES customers(customer_id)
        );
    """)
    assert ("customers", "customer_id", "orders", "buyer_id") in rels(schema)


def test_standalone_foreign_key_constraint_is_used():
    schema = from_ddl("""
        CREATE TABLE customers (customer_id INT PRIMARY KEY);
        CREATE TABLE orders (
            order_id INT PRIMARY KEY,
            buyer_id INT,
            FOREIGN KEY (buyer_id) REFERENCES customers(customer_id)
        );
    """)
    assert ("customers", "customer_id", "orders", "buyer_id") in rels(schema)


def test_reference_to_a_missing_table_demotes_the_column():
    """
    Dropping the relationship but leaving the column typed foreign_key produced
    a schema that could not generate, and an error message telling the caller to
    add a relationship to a table that does not exist.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        schema = from_ddl("""
            CREATE TABLE orders (
                order_id INT PRIMARY KEY,
                buyer_id INT REFERENCES people(person_id)
            );
        """)
    assert rels(schema) == set()
    assert column(schema, "orders", "buyer_id").type != "foreign_key"
    misata.generate_from_schema(schema)  # must not raise


# ── End to end ────────────────────────────────────────────────────────────────

def test_a_plain_schema_generates_with_every_key_resolving():
    schema = from_ddl("""
        CREATE TABLE customers (customer_id INT PRIMARY KEY, name VARCHAR(80));
        CREATE TABLE categories (category_id INT PRIMARY KEY, title VARCHAR(50));
        CREATE TABLE orders (
            order_id INT PRIMARY KEY,
            customer_id INT REFERENCES customers(customer_id),
            category_id INT,
            amount DECIMAL(10,2),
            order_date DATE
        );
    """, default_rows=120)

    tables = misata.generate_from_schema(schema)
    assert set(tables) == {"customers", "categories", "orders"}

    for parent, key, child in [("customers", "customer_id", "orders"),
                               ("categories", "category_id", "orders")]:
        valid = set(tables[parent][key])
        orphans = [v for v in tables[child][key] if v not in valid]
        assert orphans == [], f"{child}.{key} has {len(orphans)} orphans"


@pytest.mark.parametrize("ddl", [
    "CREATE TABLE t (id SERIAL PRIMARY KEY, v INT);",
    'CREATE TABLE "users" ("user_id" INTEGER PRIMARY KEY, "email" TEXT);',
    "CREATE TABLE IF NOT EXISTS public.events (event_id BIGINT PRIMARY KEY, ts TIMESTAMP);",
])
def test_common_dialect_spellings_generate(ddl):
    misata.generate_from_schema(from_ddl(ddl, default_rows=20))


CLINIC = """
CREATE TABLE patients (
  patient_id SERIAL PRIMARY KEY,
  date_of_birth DATE NOT NULL
);
CREATE TABLE appointments (
  appointment_id SERIAL PRIMARY KEY,
  patient_id INT NOT NULL REFERENCES patients(patient_id),
  booked_at TIMESTAMP NOT NULL,
  seen_at TIMESTAMP,
  CHECK (seen_at IS NULL OR seen_at >= booked_at)
);
CREATE TABLE prescriptions (
  prescription_id SERIAL PRIMARY KEY,
  appointment_id INT NOT NULL REFERENCES appointments(appointment_id),
  drug_code VARCHAR(12) NOT NULL,
  postcode VARCHAR(10) NOT NULL
);
"""


def _clinic():
    with warnings.catch_warnings():
        warnings.simplefilter("error", ConformanceWarning)
        schema = from_ddl(CLINIC, default_rows=600)
    schema.seed = 2
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return schema, misata.generate_from_schema(schema)


def test_a_rule_guarded_by_is_null_is_honoured_without_a_warning():
    schema, tables = _clinic()
    rule = schema.get_table("appointments").constraints[0]
    assert (rule.type, rule.column_a, rule.operator, rule.column_b) == (
        "inequality", "seen_at", ">=", "booked_at")
    seen = tables["appointments"].dropna(subset=["seen_at"])
    assert (pd.to_datetime(seen["seen_at"]) >= pd.to_datetime(seen["booked_at"])).all()


def test_a_birth_date_spans_living_adults():
    _, tables = _clinic()
    born = pd.to_datetime(tables["patients"]["date_of_birth"])
    assert born.min() >= pd.Timestamp("1940-01-01")
    assert born.max() <= pd.Timestamp("2007-12-31")


def test_a_short_code_column_holds_codes():
    _, tables = _clinic()
    codes = tables["prescriptions"]["drug_code"].astype(str)
    assert codes.str.fullmatch(r"[A-Z]{3}\d{6}").all()
    assert not tables["prescriptions"]["postcode"].astype(str).str.fullmatch(
        r"[A-Z]{3}\d+").any()


# --------------------------------------------------------------------------- #
# Computed columns, composite foreign keys, the report and the stored DDL
# --------------------------------------------------------------------------- #

COMPUTED = """
CREATE TABLE customers (
  customer_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  legacy_id INTEGER GENERATED BY DEFAULT AS IDENTITY,
  email VARCHAR(40) NOT NULL
);
CREATE TABLE orders (
  order_id INTEGER PRIMARY KEY,
  customer_id BIGINT NOT NULL REFERENCES customers(customer_id),
  quantity INTEGER NOT NULL CHECK (quantity > 0),
  total NUMERIC GENERATED ALWAYS AS (quantity * 2.0) STORED,
  doubled REAL AS (quantity * 2)
);
"""


def test_identity_and_generated_columns_are_marked_computed():
    schema = from_ddl(COMPUTED)
    kinds = {(t, c.name): c.computed for t, cols in schema.columns.items() for c in cols}
    assert kinds[("customers", "customer_id")] == "identity"
    assert kinds[("customers", "legacy_id")] == "identity"
    assert kinds[("orders", "total")] == "generated"
    assert kinds[("orders", "doubled")] == "generated"
    assert kinds[("orders", "quantity")] is None
    assert kinds[("customers", "email")] is None


def test_the_schema_keeps_its_ddl_through_a_yaml_round_trip(tmp_path):
    from misata.yaml_schema import load_yaml_schema, save_yaml_schema

    schema = from_ddl(COMPUTED)
    assert schema.ddl == COMPUTED
    path = save_yaml_schema(schema, tmp_path / "misata.yaml")
    again = load_yaml_schema(path)
    assert again.ddl == COMPUTED
    total = next(c for c in again.columns["orders"] if c.name == "total")
    assert total.computed == "generated"


def test_an_untranslated_check_is_reported_with_its_reason():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        schema = from_ddl("""
            CREATE TABLE accounts (
              account_id INTEGER PRIMARY KEY,
              kind TEXT NOT NULL CHECK (kind IN ('a', 'b')),
              code TEXT NOT NULL CHECK (code LIKE 'AC%'),
              lo INTEGER, hi INTEGER,
              CHECK (lo > 0 OR hi > 0)
            );""")
    report = schema.report
    assert report.tables() == ["accounts"]
    expressions = sorted(item.expression for item in report.untranslated)
    assert expressions == ["code LIKE 'AC%'", "lo > 0 OR hi > 0"]
    assert all(item.reason.startswith("cannot translate") for item in report.untranslated)
    kind = next(c for c in schema.columns["accounts"] if c.name == "kind")
    assert kind.distribution_params["choices"] == ["a", "b"]


def test_a_composite_foreign_key_draws_pairs_that_exist_in_the_parent():
    schema = from_ddl("""
        CREATE TABLE orders (order_id INTEGER PRIMARY KEY);
        CREATE TABLE order_items (
          order_id INTEGER NOT NULL REFERENCES orders(order_id),
          line_no INTEGER NOT NULL,
          PRIMARY KEY (order_id, line_no)
        );
        CREATE TABLE shipments (
          ship_id INTEGER PRIMARY KEY,
          order_id INTEGER NOT NULL,
          line_no INTEGER NOT NULL,
          FOREIGN KEY (order_id, line_no) REFERENCES order_items(order_id, line_no)
        );""", default_rows=200)
    assert "FOREIGN" not in {c.name for c in schema.columns["shipments"]}
    schema.seed = 4
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate_from_schema(schema)
    items = set(map(tuple, tables["order_items"][["order_id", "line_no"]].to_numpy().tolist()))
    shipped = set(map(tuple, tables["shipments"][["order_id", "line_no"]].to_numpy().tolist()))
    assert shipped and shipped <= items


# --------------------------------------------------------------------------- #
# Generated columns hold their expression, or nothing
# --------------------------------------------------------------------------- #

EXPRESSIONS = """
CREATE TABLE items (
  item_id INTEGER PRIMARY KEY,
  quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 9),
  discount REAL,
  total NUMERIC GENERATED ALWAYS AS (quantity * 2.5 + 1) STORED,
  label TEXT GENERATED ALWAYS AS ('Q-' || quantity) VIRTUAL,
  bucket TEXT AS (CASE WHEN quantity > 5 THEN 'big' WHEN quantity > 2 THEN 'mid' ELSE 'small' END),
  safe REAL AS (COALESCE(discount, 0)),
  shout TEXT AS (UPPER(label)),
  digest TEXT AS (md5(label))
);
"""


def _expressions():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        schema = from_ddl(EXPRESSIONS, default_rows=300)
        schema.seed = 6
        for col in schema.columns["items"]:
            if col.name == "discount":
                col.distribution_params.update(null_rate=0.3)
                col.nullable = True
        return schema, misata.generate_from_schema(schema)["items"]


def test_a_generated_column_holds_its_expression_in_files():
    _, items = _expressions()
    q = items["quantity"].astype(int)
    assert (items["total"].astype(float) == q * 2.5 + 1).all()
    assert (items["label"] == "Q-" + q.astype(str)).all()
    expected = q.map(lambda v: "big" if v > 5 else ("mid" if v > 2 else "small"))
    assert (items["bucket"] == expected).all()
    assert (items["safe"].astype(float) == items["discount"].fillna(0).astype(float)).all()
    assert (items["shout"] == items["label"].str.upper()).all()


def test_an_expression_that_does_not_translate_is_null_and_reported():
    schema, items = _expressions()
    assert items["digest"].isna().all()
    reported = [(i.table, i.kind, i.expression) for i in schema.report.untranslated]
    assert reported == [("items", "GENERATED", "md5(label)")]


def test_postgres_and_duckdb_renderings_translate():
    from misata.sqlexpr import to_formula

    columns = {"quantity", "price"}
    assert to_formula("((quantity)::numeric * 2.0)", columns)[0] is not None
    assert to_formula("CAST((quantity * 2) AS DOUBLE)", columns)[0] is not None
    formula, reason = to_formula("quantity / 2", columns)
    assert formula is None and "division" in reason
    assert to_formula("nope + 1", columns)[1].startswith("cannot translate")
