---
title: "Business Rule Constraints for Synthetic Data: Inequality, Range, Sum"
description: "Declare row and group rules such as price above cost, a value between two columns, a cap on a group's total, unique combinations and balanced ledgers, and have them hold on every generated row."
---

# Constraints

A constraint is a business rule the generated rows must keep: a price above
its cost, a discount between two columns, a cap on an employee's hours per
day. Declare it on the schema and Misata enforces it while it generates the
table it names, before the integrity and audit passes run.

## Declare a constraint

In `misata.yaml`, list constraints under `constraints:`, each naming its
table:

```yaml
constraints:
  - name: profit_margin
    table: orders
    type: inequality
    column_a: amount
    operator: ">"
    column_b: cost
  - name: daily_hours
    table: shifts
    type: sum_limit
    group_by: [employee_id, day]
    column: hours
    value: 8
```

A dict schema takes the same entries under `__constraints__`, at the top
level or inside the table they describe. In Python each entry is a
`misata.experimental.Constraint`.

| `type` | Fields | Holds |
|---|---|---|
| `inequality` | `column_a`, `operator` (`>`, `>=`, `<`, `<=`), `column_b` | `column_a OP column_b` on every row; a violating row moves `column_a` just past `column_b` |
| `col_range` | `column`, `low_column`, `high_column` | `low_column <= column <= high_column` on every row, by clipping |
| `max_per_group` | `group_by`, `column`, `value` | no row of `column` exceeds `value` |
| `min_per_group` | `group_by`, `column`, `value` | no row of `column` falls below `value` |
| `sum_limit` | `group_by`, `column`, `value` | each group's total of `column` is at most `value`; a group over the limit is scaled down |
| `unique_combination` | `group_by`, `action: drop` | each combination of the `group_by` columns appears once; duplicates are dropped, so the table can end up with fewer rows than declared |
| `when_then` | `when_column`, `when_op`, `when_value`, `then_column`, `then` (`null`, `not_null`, `set`), `then_value` | where the condition holds, `then_column` is NULL, filled, or set to `then_value` |
| `balanced_ledger` | `group_by`, `debit_column`, `credit_column`, `decimals` | every journal entry's debits equal its credits to the cent |
| `lte_parent` | `column`, `parent_table`, `parent_column` | each child row's `column` is at most its parent's `parent_column` |
| `sum_lte_parent` | `column`, `parent_table`, `parent_column` | the child rows of each parent sum to at most its `parent_column` |

A constraint that names a column the table lacks is skipped with a
`ConformanceWarning`. `misata explain` lists constraints with the schema's
other declarations, and `misata attest` re-checks `inequality`, `col_range`,
`lte_parent` and `sum_lte_parent` against the files on disk (see
[Attest a dataset](guides/attest.md)). Every other declaration a schema can
make is in the [declarations reference](reference/declarations.md).

## DataFrame post-processors

`misata.constraints` holds a separate set of classes that rewrite a single
DataFrame you already have. Generation does not use them: they are not
declarations, they know nothing of the schema, its relationships or the other
tables, and an attestation does not see what they change. They are internal,
so import them from `misata.constraints`; their signatures may change in any
release.

Each class has `apply(df)`, which returns a corrected copy, and
`validate(df)`, which says whether the rule already holds. Both leave a
DataFrame without the named columns as it is.

```python
import pandas as pd
from misata.constraints import (
    ConstraintEngine, InequalityConstraint, NotNullConstraint, RangeConstraint,
    RatioConstraint, SumConstraint, UniqueConstraint,
)

df = pd.DataFrame({
    "order_id": [1, 2, 2, 3],
    "employee_id": [7, 7, 8, 8],
    "price": [12.0, 4.0, 9.0, None],
    "cost": [10.0, 5.0, 6.0, 3.0],
    "plan": ["free", "pro", "free", "pro"],
})

InequalityConstraint("price", ">", "cost").apply(df)      # price 4.0 becomes 5.05, just above its cost
RangeConstraint("cost", min_val=0, max_val=8).apply(df)   # cost clipped to [0, 8]
SumConstraint("cost", max_sum=12, group_by=["employee_id"]).apply(df)  # employee 7's costs scaled to total 12
UniqueConstraint(["order_id"]).apply(df)                  # the second order 2 dropped
NotNullConstraint("price", fill_value=0.0).apply(df)      # null price filled; without fill_value, the row is dropped
RatioConstraint("plan", {"free": 0.75, "pro": 0.25}).apply(df)  # plan reassigned to the target shares

engine = ConstraintEngine([
    InequalityConstraint("price", ">", "cost"),
    UniqueConstraint(["order_id"]),
])
clean = engine.apply_all(df)
engine.validate_all(clean)   # {"InequalityConstraint": True, "UniqueConstraint": True}
```

`ColumnRangeConstraint(column, low_column, high_column)` clips a column
between two others. `RatioConstraint` reassigns the column through NumPy's
global random generator, so a Misata seed does not reproduce its output;
declare category shares on the schema when the result must be reproducible.
