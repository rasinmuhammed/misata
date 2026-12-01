---
title: "Export Synthetic Data to Parquet, DuckDB, JSON Lines and Polars"
description: "Write Misata tables to Parquet, a DuckDB database, JSON Lines with nested columns or Polars DataFrames, and render one invoice or report document per row."
---

# Export

## Parquet

```python
misata.experimental.to_parquet(tables, "data/")
# writes data/users.parquet, data/orders.parquet, …
```

## DuckDB

```python
misata.experimental.to_duckdb(tables, "data/dataset.duckdb")
# each table becomes a DuckDB table; query with SQL immediately

import duckdb
con = duckdb.connect("data/dataset.duckdb")
print(con.execute("SELECT plan, count(*) FROM users GROUP BY plan").df())
```

## JSON Lines

```python
misata.experimental.to_jsonl(tables, "data/")
# writes data/users.jsonl, data/orders.jsonl, …
```

## Polars

```python
frames = misata.experimental.to_polars(tables)        # pip install "misata[polars]"
frames["orders"].group_by("customer_id").len()
```

`json` and `array` columns become Polars structs and lists. JSON Lines output
likewise writes them as nested objects, not escaped strings.

## Document generation

Render one document per row from any table, invoices, patient reports, transaction receipts.

```python
# Built-in templates: invoice, patient_report, transaction_receipt, user_profile, generic
paths = misata.experimental.generate_documents(
    tables,
    template="invoice",
    table="orders",
    output_dir="/tmp/invoices",
    format="html",           # "html" | "markdown" | "txt" | "pdf"
)

# Custom Jinja2 template
tmpl = "<h1>Order #{{ order_id }}</h1><p>Total: ${{ amount }}</p>"
paths = misata.experimental.generate_documents(tables, tmpl, table="orders", output_dir="/tmp/custom")

# List built-in templates
print(misata.experimental.list_document_templates())
```

PDF output requires `pip install "misata[documents]"` (weasyprint).
