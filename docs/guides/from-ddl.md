---
title: "Generate Test Data From SQL DDL (CREATE TABLE)"
description: "Parse CREATE TABLE statements with misata.from_ddl and generate data that honours primary and foreign keys, NOT NULL, UNIQUE, composite keys, CHECK ranges and enums."
---

# Generate Synthetic Data from SQL DDL

`misata.from_ddl()` parses SQL `CREATE TABLE` statements and converts them into a `SchemaConfig` ready for data generation. Paste your real schema DDL and get synthetic data that matches your database structure, column types, foreign key relationships, and NOT NULL constraints all preserved.

## Quick start

```python
import misata

schema = misata.from_ddl("""
    CREATE TABLE users (
        id SERIAL PRIMARY KEY,
        email VARCHAR(255) NOT NULL,
        created_at TIMESTAMP
    );

    CREATE TABLE orders (
        id SERIAL PRIMARY KEY,
        user_id INT REFERENCES users(id),
        amount DECIMAL(10, 2),
        status VARCHAR(50),
        placed_at TIMESTAMP
    );
""")

tables = misata.generate_from_schema(schema)
print(tables["users"].head())
print(tables["orders"].head())

# FK integrity guaranteed
assert tables["orders"]["user_id"].isin(tables["users"]["id"]).all()
```

## Supported SQL dialects

- **PostgreSQL**: `SERIAL`, `BIGSERIAL`, `TIMESTAMP WITH TIME ZONE`, schema-qualified names, `"quoted"` identifiers
- **MySQL**: `INT AUTO_INCREMENT`, `DATETIME`, `TINYINT`
- **SQLite**: `INTEGER PRIMARY KEY`, `TEXT`, `REAL`
- **Generic ANSI SQL**: standard `CREATE TABLE` with `REFERENCES` clauses

## SQL type mapping

| SQL types | Misata type |
|:--|:--|
| `INT`, `INTEGER`, `BIGINT`, `SMALLINT`, `SERIAL` | `int` |
| `FLOAT`, `REAL`, `DOUBLE`, `DECIMAL`, `NUMERIC`, `MONEY` | `float` |
| `VARCHAR`, `TEXT`, `CHAR`, `STRING`, `UUID`, `JSON`, `JSONB` | `text` |
| `DATE` | `date` |
| `TIMESTAMP`, `DATETIME` (any variant) | `datetime` (a date and a time of day) |
| `BOOLEAN`, `BOOL` | `boolean` |

## Foreign key detection

Three sources of FK relationships are supported:

**1. Inline `REFERENCES` clause:**
```sql
user_id INT REFERENCES users(id)
```

**2. Standalone `FOREIGN KEY` constraint:**
```sql
FOREIGN KEY (user_id) REFERENCES users(id)
```

**3. Naming convention inference (`infer_fks=True`, default):**

Columns ending in `_id` that don't have an explicit `REFERENCES` clause are automatically inferred as foreign keys to the table named by the prefix:

```sql
-- order_id → orders(id) inferred automatically
order_id INT
```

Disable with `infer_fks=False` if you don't want this behavior.

## Configuration

```python
schema = misata.from_ddl(
    ddl,
    infer_fks=True,       # infer FKs from _id naming convention (default True)
    default_rows=1000,    # row count per table (default 1000)
)
```

Adjust per-table row counts after parsing:

```python
schema = misata.from_ddl(ddl)
# Customize row counts
for table in schema.tables:
    if table.name == "users":
        table.row_count = 5000
    elif table.name == "orders":
        table.row_count = 20000

tables = misata.generate_from_schema(schema)
```

## Full example: PostgreSQL schema

```python
import misata

schema = misata.from_ddl("""
    CREATE TABLE public.customers (
        id          BIGSERIAL PRIMARY KEY,
        email       VARCHAR(255) NOT NULL,
        country     VARCHAR(2),
        created_at  TIMESTAMP WITH TIME ZONE DEFAULT NOW()
    );

    CREATE TABLE public.products (
        id          BIGSERIAL PRIMARY KEY,
        name        TEXT NOT NULL,
        price       NUMERIC(10, 2) NOT NULL,
        category    VARCHAR(100),
        created_at  TIMESTAMP WITH TIME ZONE
    );

    CREATE TABLE public.orders (
        id          BIGSERIAL PRIMARY KEY,
        customer_id BIGINT NOT NULL REFERENCES public.customers(id),
        status      VARCHAR(50) DEFAULT 'pending',
        total       NUMERIC(12, 2),
        placed_at   TIMESTAMP WITH TIME ZONE
    );

    CREATE TABLE public.order_items (
        id          BIGSERIAL PRIMARY KEY,
        order_id    BIGINT NOT NULL REFERENCES public.orders(id),
        product_id  BIGINT NOT NULL REFERENCES public.products(id),
        quantity    INT NOT NULL DEFAULT 1,
        unit_price  NUMERIC(10, 2) NOT NULL
    );
""", default_rows=500)

# Scale appropriately
for t in schema.tables:
    if t.name == "order_items":
        t.row_count = 2000

tables = misata.generate_from_schema(schema, min_quality_score=80)
for name, df in tables.items():
    print(f"{name}: {len(df)} rows")
```

## Export to your database

Generate and seed directly:

```python
import misata

schema = misata.from_ddl(open("schema.sql").read())

# Seed PostgreSQL: generates and inserts in one transaction
misata.seed_database(schema, "postgresql://user:pass@localhost/mydb")
```

## Constraints the importer carries into generation

Generated rows are meant to insert into the schema they were imported from,
so the constraints a database would reject them for are part of the import:

| DDL | Becomes |
|---|---|
| `PRIMARY KEY` (single column), inline `UNIQUE`, `UNIQUE (col)` | `unique: true`. A text primary key becomes a code (`CUS-########`, or a UUID when it is 36+ characters wide), never a sentence |
| `VARCHAR(n)`, `CHAR(n)` | `max_length: n`: longer values are cut at a word boundary, and a uniqueness suffix never pushes a value past its width |
| `CHAR(2)` named like `country`, `state`, `lang`; `CHAR(3)` named like `currency` | ISO 3166 / US state / ISO 639 / ISO 4217 codes instead of full names |
| `NUMERIC(p, s)` / `DECIMAL(p, s)` | `decimals: s`, and bounds cut to what the column stores; with no bound of its own and fewer than three integer digits, a uniform draw from zero to that magnitude |
| `CHECK (col IN ('a', 'b'))`, `CHECK (col = 'a')` | categorical `choices` |
| `CREATE TYPE t AS ENUM (...)`, inline `ENUM(...)` | categorical `choices` |
| `CHECK (col BETWEEN x AND y)`, `CHECK (col >= x AND col < y)`, `CHECK (0 < col)` | `min` / `max` (strict bounds step inward) |
| `CHECK (length(col) <= n)` | `max_length` |
| `CHECK (col IS NOT NULL)` | `nullable: false` |
| `CHECK (b > a)`, `CHECK (b IS NULL OR b >= a)` | an `inequality` constraint between the two columns |
| `PRIMARY KEY (a, b)`, `UNIQUE (a, b)` | a `unique_combination` constraint |
| `FOREIGN KEY (a, b) REFERENCES p (a, b)` | one relationship per column, each later column drawn from the parent rows that match the earlier ones, so the pair exists in `p` |
| `GENERATED ... AS IDENTITY`, `GENERATED ALWAYS AS (expr)` | `computed: identity` / `computed: generated`: the column is never inserted, and the database computes it |

A `CHECK` the importer cannot translate (an `OR` other than an `IS NULL`
guard, a `LIKE`, a function call other than `length`, a comparison with
something that is not a column of the table such as `CURRENT_DATE`) is listed
in the schema's `report` with the
reason, and warned about. The parts of a CHECK it did read still apply.
`seed_database` refuses a table carrying one unless you pass
`allow_untranslated=True`; the database then checks every row, and because
the seed runs in one transaction a failure leaves the database exactly as
it was.

The schema keeps the DDL it was read from as `schema.ddl` (and `ddl:` in a
saved `misata.yaml`), and `seed_database(schema, url, create=True)` runs it
verbatim, so the database gets your exact keys, CHECKs and types.

## Limitations

- **Generated columns**: an expression made of arithmetic, `||`, comparisons, `CASE`, `COALESCE`, `ABS`, `ROUND`, `UPPER`, `LOWER`, `LENGTH` or a non-integer `CAST` becomes a `formula`, so files carry the value the database would compute (this needs `pip install "misata[formulas]"`). Any other expression, and a division where no operand is a float, leaves the column NULL in files and is listed in the report (kind `GENERATED`); seeding is not refused over it, because the database computes the column itself
- **Untranslatable `CHECK` constraints**: see above; declare the rule in `misata.yaml` instead
- **A multi-column foreign key whose columns are named differently from the parent's**: reported, not drawn
- **Complex DEFAULT expressions**: `DEFAULT NOW()`, `DEFAULT uuid_generate_v4()` are ignored; Misata generates values from type-appropriate distributions

## Related

- [YAML Schema](../generation/yaml.md), full control over distributions and constraints
- [Database Seeding](database-seeding-python.md), seed your generated data into a real database
- [Validate](../validate.md), verify generated data quality
- [Seed a dev database from its DDL](../usecases/seed-a-dev-database.md), the end-to-end recipe with an attestation of 22 invariants
- [Validity benchmark](../validity-benchmark.md), violations per schema against a Faker script and SDV
