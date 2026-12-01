---
title: "Python Dict Schema for Synthetic Data Generation"
description: "Describe tables and columns as a plain Python dict, from an ORM or a JSON schema, and load it as a Misata schema with load_schema."
---

# Python Dict Schema

Import your own schema structure, useful when you already have a dict representation of your tables (e.g. from an ORM introspection or a JSON schema).

```python
import misata

schema = misata.load_schema({
    "customers": {
        "id":    {"type": "integer", "primary_key": True},
        "email": {"type": "email"},
        "plan":  {"type": "string", "enum": ["free", "pro", "enterprise"]},
        "mrr":   {"type": "float", "min": 0.0, "max": 2400.0},
    },
    "orders": {
        "id":          {"type": "integer", "primary_key": True},
        "customer_id": {
            "type": "integer",
            "foreign_key": {"table": "customers", "column": "id"},
        },
        "amount": {"type": "float", "min": 1.0, "max": 999.0},
    },
}, rows=5_000)

tables = misata.generate_from_schema(schema)
```

## Type mapping

| Dict `type` | Misata type |
|:--|:--|
| `integer`, `int` | `int` |
| `float`, `number`, `decimal` | `float` |
| `string`, `str`, `text`, `email`, `url` | `text` |
| `boolean`, `bool` | `boolean` |
| `date`, `datetime`, `timestamp` | `date` |
| `enum` (with `enum` key) | `categorical` |
