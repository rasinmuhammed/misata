---
title: "Declaration reference: every property Misata can guarantee"
description: "Complete reference for all 30 Misata schema declarations, from exact revenue curves and balancing ledgers to state machines, graph motifs and conditional missingness. Every example runs."
---

# Declaration reference

Misata is declarative. You state what must be true of a dataset and the engine
solves for rows satisfying it, deterministically. This page lists every property
you can state.

The rule that decides what belongs here: **a capability earns a place only if it
can be declared and verified.** If you cannot state it in the schema it is not
part of the language, and if the audit cannot check it afterwards it is not a
guarantee.

```diagram
# What a declaration is worth: it is checked after generation, not assumed

    your schema                  the engine                 the audit
  ┌────────────────┐        ┌──────────────────┐      ┌──────────────────┐
  │ tables         │        │ feasibility      │      │ recompute every  │
  │ relationships  │──────▶ │   refuse early   │────▶ │ declared value   │
  │ declarations   │        │ solve            │      │ from the rows    │
  └────────────────┘        │ emit rows        │      │ report mismatch  │
         ▲                  └──────────────────┘      └────────┬─────────┘
         │                                                     │
         └─────────  contradictory? named, with arithmetic ◀───┘
```

Two things follow from that shape. Contradictory declarations are refused
**before** any data exists, with both declarations and the arithmetic named,
rather than one quietly winning. And a declaration that did hold can be
re-checked by anyone, from the emitted files, with no access to the generator.

Every example below was executed against the engine before publishing.

Prefer to click rather than type? The same declarations are editable on the
canvas at [misata.studio/try](https://misata.studio/try), no sign-up.

---

## How to declare

Three surfaces, one language. Pick whichever suits you.

```python
import misata

schema = misata.load_schema({
    "customers": {"__rows__": 500, "id": {"type": "integer", "primary_key": True}},
    "orders": {
        "__rows__": 5000,
        "customer_id": {"type": "foreign_key",
                        "foreign_key": {"table": "customers", "column": "id"}},
        "revenue": {"type": "float", "min": 10, "max": 900},
    },
}, seed=42)
tables = misata.generate_from_schema(schema)
```

Schema-level declarations use a `__dunder__` key at the top level, alongside
your tables. The same document in YAML uses the bare name:

```yaml
tables:
  orders:
    rows: 5000
    columns:
      order_date: {type: date}
      category: {type: categorical, choices: [Electronics, Home, Apparel]}
      revenue: {type: float, min: 10, max: 900}

outcome_curves:
  - table: orders
    column: revenue
    time_column: order_date
    time_unit: month
    value_mode: absolute
    curve_points:
      - {date: "2026-01-01", target_value: 50000}
      - {date: "2026-06-01", target_value: 120000}

group_shares:
  - table: orders
    measure: revenue
    group_column: category
    shares: {Electronics: 0.5, Home: 0.3, Apparel: 0.2}
```

Run `misata lint schema.yaml` to have feasibility checked in CI without
generating anything.

Every `__dunder__` directive below may also be nested inside the table dict
it describes (the way `__correlations__` is usually written), not just
declared at the top level. Either placement reaches the engine, and a
nested entry's `"table"` field is filled in from context when you leave it
out. `misata lint` validates against the published JSON Schema, which keeps
`table` required on every entry either way. Include it explicitly there
even when nested, for a validator that can't see the nesting context.

---

## Structure

What rows exist, and how they point at each other.

### `relationships`, foreign keys that resolve

Declared per column. Parents are generated before children and every child key
points at a real parent row, so a join never drops rows and an orphan count is
zero by construction rather than by luck.

```python
"orders": {
    "__rows__": 5000,
    "customer_id": {"type": "foreign_key",
                    "foreign_key": {"table": "customers", "column": "id"}},
}
```

#### Temporal eligibility and containment

A child can only point at a parent that existed at the child's moment: an
order line cannot hold a product launched after the order, and a claim
cannot be filed on a policy that has lapsed. `parent_time` names the
parent's start, `child_time` the child's moment, and `parent_end`, when
given, the parent's end:

```yaml
relationships:
  - parent: policies.policy_id
    child: claims.policy_id
    parent_time: start_date
    parent_end: end_date
    child_time: filed_at
```

- **Eligibility.** Each key is drawn only from the parents in force at the
  child's moment: started by then and, with `parent_end`, not yet ended. A
  `date` end covers its whole day, and a missing end is open. The draw is
  weighted by the parent's popularity, as an unconstrained key is;
  `sampling: uniform` on the key column draws evenly among the parents in
  force. The key is generated after the time it reads, and the output column
  order is unchanged. `child_time_table` reads the moment from another
  parent the child points at (an order line takes its order's date).
- **Containment.** With `parent_end`, a row with no parent in force at its
  moment is drawn among the parents started by then, and its time is moved
  into that parent's span. The moved time stays inside its own declared
  window (`start` to `end`), and the times it follows or that follow it by a
  declared gap (`after_column`) move with it, keeping their gaps. A row
  whose parent's span does not meet that window keeps its time; a warning
  counts such rows and the certificate's containment check fails on them.
- **Coverage.** `min_children` and `min_children_when` coverage and
  `partition_by` keep to the parents in force. Under containment a parent is
  owed `min_children` only when its span meets the child time's declared
  window, so an account closed before the transactions begin owes none,
  and coverage the child table cannot give is refused as
  `min_children_exceeds_capacity`, before generation when the declared spans
  put every parent in force and otherwise once the parents in force are
  counted, with or without `strict`.
- **Posted ledgers.** When a ledger is posted from the child table
  (`stock_flows` with `sources`), the child's moments are contained just
  before the ledger posts, so each posting falls in the period of its final
  time.

Refused before any row exists: parents that all start after the latest
child moment (`temporal_eligibility_impossible`), a child window that starts
after every parent's end (`containment_window_impossible`), two keys of the
child reaching the `child_time_table` (`eligibility_via_ambiguous`), and a
`parent_end` without `parent_time` and a `child_time` on the child itself,
or on columns that are not times (`containment_wiring`). Attestation
certifies each relationship as a `temporal_eligibility` invariant, or
`temporal_containment` with `parent_end`.

Four fields on a relationship shape which parents the children land on, and
they answer different questions:

| Field | Question | Parents it leaves out |
|---|---|---|
| `filters` | Which parents may a child point at? | Never receive a child. |
| `min_children` | How many children is each parent owed? | None: every candidate parent is owed them. |
| `max_children` | How many children may each parent hold at most? | None: every parent is bounded. |
| `min_children_when` | Which parents is `min_children` owed to? | May receive children, or none. |

`min_children_when` takes column values in the form of `filters`, a list
meaning any of them. Every inpatient encounter has at least one claim, and
an outpatient encounter may have claims or none:

```yaml
relationships:
  - parent: encounters.encounter_id
    child: claims.encounter_id
    min_children: 1
    min_children_when: {encounter_type: inpatient}
```

A parent is owed children when it matches both `filters` and the condition.
Keys are drawn first with the usual popularity weighting, then rows move to
uncovered owed parents from parents holding more than they are owed, which
for a parent outside the condition is nothing, so the weighting still shapes
the children those parents keep. Temporal eligibility and `partition_by`
are kept while rows move. The condition reads the parent as its lifecycles
leave it, so `{status: discharged}` on a lifecycle state works.

Refused before any row exists (`min_children_when_invalid`): a
`min_children` of 0, a self-referencing or unique key, a column the parent
does not have or that a later pass rewrites (typos, missingness, outliers,
cascades and the like), a value outside the column's choices or the
lifecycle's states, and a condition or filter value the column's type cannot
hold. Values are read as the column's declared type, so `"3"` on an integer
column means 3 in generation and in the certificate alike, and `"2025-01-02"`
on a date column means that day.

Child capacity (`min_children_exceeds_capacity`) is checked twice. Before
any row exists, the expected number of matching parents is used when the
column's probabilities, a boolean's probability or a lifecycle's weights
declare it; when the share is unknown this step is skipped. Once the parent
table is generated, the realised number of matching parents is counted, and
a child table too small to give each of them `min_children` refuses the
schema then; with `strict=False` it warns and covers as many as it can.
Size the child table with a margin above the expected count, since the
realised count varies with the seed.

Attestation certifies it as the relationship's `min_children` invariant,
which counts only the matching parents, each condition compared as the
column's declared type. When a dirt declaration or noise disturbs a
condition column, the claim is listed under `skipped` with the reason
instead.

`max_children` bounds every parent's children from above, and with
`min_children` to a range. Each customer has 3 to 5 orders:

```yaml
relationships:
  - parent: customers.customer_id
    child: orders.customer_id
    min_children: 3
    max_children: 5
```

Keys are drawn with the usual popularity weighting; the rows a parent holds
past the maximum then move to parents below it, drawn with the same weights,
and `min_children` coverage runs after, so the skew survives under the cap.
The bound holds across the batches of a streamed child table. Under
temporal eligibility (`parent_time` and `child_time`) the rows are settled in
time order: a row keeps its drawn parent while it has room, and otherwise
draws among the parents that had started by its moment, so the bound and
the minimum hold whenever the rows' moments allow it. When they do not (an
order placed before any customer with room had signed up), the row goes to
the earliest parent that can take it and containment moves its time into
that parent's span. Refused before any row exists: a child table with more
rows than `max_children` × parents (`max_children_exceeds_capacity`), a
`max_children` below `min_children`, a `max_children` combined with
`filters`, `partition_by`, `min_children_when`, a self-reference or temporal
eligibility read on another table (`max_children_scope`), and parents whose
time can run past the end of the child time's window, which no row could
reference (`max_children_out_of_reach`). Attestation
certifies it as the relationship's `max_children` invariant: no child key
appears more than `max_children` times.

`first_child` names the values each parent's first child holds. It needs
temporal eligibility, `parent_time` and `child_time` on the child itself:
that child is placed at the parent's own time, a date child on its day, so
no other child precedes it. Its time is the parent's even when that falls
outside `child_time`'s declared `start` and `end`. The columns it sets are
drawn after the key, whatever order they are declared in, so the columns
drawn after them read its values: an account's first posting is its opening
deposit, with an opening deposit's amount.

```yaml
relationships:
  - parent: accounts.account_id
    child: postings.account_id
    parent_time: opened_on
    child_time: posted_on
    min_children: 1
    first_child: {kind: opening_deposit}
```

Give the values no weight in the columns' own draw (`opening_deposit` at
probability 0) so the first child alone holds them; `misata lint` and
`misata explain` warn when the draw gives a value weight.

Refused before any row exists (`first_child_invalid`): a `parent_time` or
`child_time` that is not a declared column, a date `child_time` under a
datetime `parent_time` (its midnight would precede the parent; make the
child time a datetime or the parent time a date), a unique or
self-referencing key, a set column that is missing, a formula, unique,
rewritten by a later pass, or cannot hold the value (its type, its choices
or its `min` and `max`), and a parent or child table whose whole rows a
later declaration rewrites (`duplicates` without a `subset`, `retention`). A
roll-up inferred from column names onto the child time or a set column is
dropped with a `ConformanceWarning`.

Attestation certifies it as the relationship's `first_child` invariant:
every parent with children has a child at the parent's time (its day, for a
date child) holding each value, compared as the column's declared type.
When a dirt declaration or a later pass disturbs the time or a set column,
the claim is listed under `skipped` with the reason instead.
[`examples/accounting_statements.yaml`](https://github.com/rasinmuhammed/misata/blob/main/examples/accounting_statements.yaml)
uses it for opening deposits.

### `constraints`, row-level rules

Bounds, inequalities between columns, composite uniqueness, and expressions.
See [Constraints](../constraints.md).

### `dag_edges`, an edge table with no cycles

Guarantees the edge table is a directed acyclic graph. Required before a
closure table can mean anything.

```python
"__dag_edges__": [{
    "name": "org_tree", "table": "edges",
    "node_table": "nodes", "node_key": "id",
    "from_column": "parent", "to_column": "child",
}]
```

### `closures`, a closure table that equals its closure

A closure (or "ancestor") table is the classic place where hand-made test data
lies: it looks plausible and does not actually equal the transitive closure of
the edges beside it. Here it does, at every depth.

```python
"__closures__": [{
    "name": "org_closure", "table": "tree_closure",
    "edge_table": "edges", "edge_from": "parent", "edge_to": "child",
    "ancestor_column": "ancestor", "descendant_column": "descendant",
    "depth_column": "depth",
}]
```

Verified by recomputing the closure independently from the edge table and
comparing triple for triple.

### `graph_motifs`, the patterns worth detecting, on purpose

A DAG is the right default and the wrong dataset for anyone building a
detector, because the shapes worth finding are the ones a DAG forbids. This
rewrites a declared fraction of the edges into rings, fan-in, fan-out,
scatter-gather and chains at an exact mix, each labelled with a case id.

```diagram
# A declared 2% of edges become motifs; the rest stay acyclic

  background (98%)          declared motifs (2%)
   a → b → c → d       ring:  p → q → r → p        case M000044
   e → f → g                  ▲___________|
   h → i                fan-in: s ┐
   (no cycles,                  t ┼→ w              case M000208
    ever)                       u ┘
```

The property is exact rather than statistical: **the subgraph of edges carrying
no case id is acyclic**, so every cycle in the output belongs to a case somebody
declared and an accidental pattern cannot exist. `benign_shares` declares hard
negatives, real motifs labelled legitimate, so a detector is measured on telling
a ring from an innocent loop rather than on finding loops.

**That property requires `dag_edges` on the same table.** Motifs rewrite a
fraction of an edge table; they do not make the rest of it acyclic, and only
`dag_edges` does. Declared alone over 60,000 random edges the background carried
879 cycles, and with `dag_edges` beside it, zero. The audit reports
`motif_background_not_declared_acyclic` when the spec is missing, because
without it "no accidental pattern can exist" is not true.

```python
"__dag_edges__": [{
    "name": "flow", "table": "transfers",
    "node_table": "accounts", "node_key": "id",
    "from_column": "src", "to_column": "dst",
}],
"__graph_motifs__": [{ ... }],
```

Full guide: [Lexicons, motifs and joint margins](../guides/declared-vocabulary-and-structure.md).
Worked example: [the AML case study](https://misata.studio/case-studies).

---

## Exact aggregates

Declare the number the data must add up to. The engine solves for rows that hit
it, rather than generating rows and hoping.

### `outcome_curves`, an aggregate over time, hit exactly

"Revenue grows from 50k to 200k over twelve months" becomes rows whose monthly
sums equal those targets to the cent. Closed-form conditional sampling, not
rejection sampling and not approximation.

```python
"__outcome_curves__": [{
    "table": "orders", "column": "revenue",
    "time_column": "order_date", "time_unit": "month",
    "value_mode": "absolute",
    "curve_points": [{"date": "2026-01-01", "target_value": 50000},
                     {"date": "2026-12-01", "target_value": 200000}],
}]
```

Full guide: [Outcome curves](../guides/outcome_curves.md).

### `rate_curves`, a rate over time, hit exactly

The same mechanism for proportions: a fraud rate, a churn rate, a pass rate,
declared per period and true per period.

Full guide: [Rate curves](../guides/rate_curves.md).

### `group_shares`, exact shares of a measure

"Electronics is 50% of revenue, Home 30%, Apparel 20%", true on the emitted
rows, and composing with any curve above it.

```python
"__group_shares__": [{
    "table": "sales", "measure": "revenue", "group_column": "category",
    "shares": {"Electronics": 0.5, "Home": 0.3, "Apparel": 0.2},
}]
```

Measured on 900 rows: `{Electronics: 0.5, Home: 0.3, Apparel: 0.2}` exactly.

### `joint_distributions`, several margins at once

Two margins used to be satisfiable one at a time and silently inconsistent
together. This solves for the unique maximum-entropy table consistent with every
declared margin, by iterative proportional fitting, and refuses up front when
they cannot all hold.

```python
"__joint_distributions__": [{
    "name": "region_by_tier", "table": "accounts",
    "margins": {
        "region": {"emea": 0.42, "apac": 0.31, "amer": 0.27},
        "tier": {"free": 0.70, "pro": 0.22, "enterprise": 0.08},
    },
}]
```

### `waterfalls`, movements that reconcile to a balance

A movements table whose signed rows per period equal that period's declared
delta, so the running balance recomputed from raw rows hits every declared
ending value.

```python
"__waterfalls__": [{
    "table": "mrr_movements", "starting_value": 100000,
    "points": [{"period": "2026-01", "ending_value": 106000},
               {"period": "2026-02", "ending_value": 112000},
               {"period": "2026-03", "ending_value": 118000}],
    "inflow_shares": {"new": 0.7, "expansion": 0.3},
    "outflow_shares": {"churn": 1.0},
}]
```

```diagram
# The running balance is recomputed from the rows, not stored

  100,000  ├─ new +8,200 ─ expansion +1,900 ─ churn -4,100 ──▶  106,000  ✓ declared
  106,000  ├─ new +7,400 ─ expansion +2,300 ─ churn -3,700 ──▶  112,000  ✓ declared
  112,000  ├─ new +6,900 ─ expansion +2,600 ─ churn -3,500 ──▶  118,000  ✓ declared
```

Measured over six periods: every recomputed balance matched its declared value
with a delta of 0.0000.

Note the key is `ending_value`, not `value`. `period_column`, `type_column` and
`amount_column` default to `period`, `movement_type` and `amount`.

### `stock_flows`, an inventory ledger that reconciles per unit

`closing = opening + received - shipped`, chained across periods per SKU, so the
closing balance of one period is the opening balance of the next.

```python
"__stock_flows__": [{
    "table": "inventory", "sku_column": "sku", "period_column": "period",
    "open_column": "opening", "received_column": "received",
    "shipped_column": "shipped", "close_column": "closing",
    "periods": ["2026-01", "2026-02", "2026-03"],
    "starting_min": 50, "starting_max": 500,
}]
```

Measured on 300 rows: maximum residual of `opening + received - shipped -
closing` was 0.0000000000. Note `periods` is a list of period labels, not a
count.

#### A ledger posted from source tables

Declare `sources` instead of `periods` and the ledger is not simulated but
posted: one row per entity and period, its received and shipped columns the
period's postings, its first opening the entity's opening balance and every
later opening the previous closing. This is a bank account's daily balances,
a customer's monthly statements, or stock moved by real shipment rows.

```python
"__stock_flows__": [{
    "table": "daily_balances", "sku_column": "account_id",
    "period_column": "balance_date", "open_column": "opening_balance",
    "received_column": "credits", "shipped_column": "debits",
    "close_column": "closing_balance",
    "period_unit": "day", "rows": "active", "allow_negative": True,
    "sources": [
        {"table": "transactions", "key": "account_id",
         "time_column": "transaction_date", "amount_column": "signed_amount",
         "direction": "signed", "where": {"status": "completed"}},
        {"table": "fees", "key": "account_id", "time_column": "fee_date",
         "amount_column": "amount", "direction": "out"},
    ],
    "entity": {"table": "accounts", "key": "account_id",
               "opening_column": "opening_balance", "balance_column": "balance"},
    "fee": {"table": "fees", "trigger": "transactions",
            "trigger_id": "transaction_id", "reference_column": "transaction_id",
            "amount": 35.0, "where": {"channel": "card"},
            "entity_where": {"overdraft_opt_in": True}},
}]
```

| Field | Meaning |
|---|---|
| `sources` | Tables posting into the ledger. `in` posts to received, `out` to shipped, `signed` posts a positive amount as received and the absolute value of a negative one as shipped. `where` keeps only matching rows. |
| `period_unit` | `day` (`YYYY-MM-DD`) or `month` (`YYYY-MM`), of each posting's UTC time (a naive time is read as UTC, so a timezone-aware local time late in the day can land on the next day). Required with `sources`. |
| `rows` | `span` (default): every period from an entity's first posting to its last; `active`: only periods with postings. |
| `entity` | The entity table: `opening_column` is where its first row opens (zero without one), and `balance_column` is written with its last closing, or its opening when nothing posted. |
| `allow_negative` | Allow balances below zero. Without it, a ledger the postings drive negative warns and its certificate fails `stock_flow_negative`. |
| `decimals` | Amounts post in whole units of `10 ** -decimals` (default 2, cents), each rounded half away from zero, so sums and floor comparisons are exact. |
| `fee` | A fee posted where an eligible debit takes the running balance below the floor. |

The fee is not drawn at a rate. Every posting except the fees is replayed per
entity in time order from its opening balance: within one timestamp credits
first, then debits in the fee's `order`, then in `sources` order, then by
`trigger_id`. `order: low_to_high` (the default) posts the smallest debit
first; `high_to_low` posts the largest first, which maximises fees and has
been litigated against banks, so it is there to reproduce such programmes. A debit from `trigger` matching `where`, on an entity
matching `entity_where`, that takes the balance from at or above the floor
(`floor`, or the entity's `floor_column`) to below it posts one fee row at the
debit's own time, and the fee lowers the balance from there on. `charge:
each` charges every eligible debit that leaves the balance below the floor.
`max_per_day` caps the fees an entity is charged per UTC day; a debit beyond
the cap posts no fee and leaves the balance where the debit put it.
The fee table is one of the `sources` (direction `out`), so the end-of-day
balance includes same-day fees. Its rows are exactly the fees: its declared
row count is not used, and its other columns (an id, a fee type) are
generated for that many rows. The ledger table's declared row count is not
used either: it has one row per entity and period. `misata explain` reports
both tables as posted from sources, with no fixed count, and `misata lint`
notes a declared count. The pass runs once every source table is complete, so
the fees are a function of the finished rows alone. A posting time that a
relationship contains in its parent's span (`parent_end`) is contained just
before the ledger posts, so each posting lands in the period of its final
time; a later pass that rewrites the parent's span is refused
(`stock_flow_source_rewritten`).

Refused before generation: a table or column the ledger names and the schema
lacks (`stock_flow_source_unknown`), a ledger table with columns beyond its six
(`stock_flow_extra_columns`), a balance column a formula or roll-up also writes
(`stock_flow_balance_overwrites`), a posted table other tables point at
(`stock_flow_posted_parent`), a fee `trigger_id` that is not unique
(`stock_flow_fee_trigger_not_unique`), a `min`, `max`, `choices` or declared
`distribution` on a column the posting writes (the ledger's six columns, the
entity balance, the fee's entity, time and reference;
`stock_flow_posted_column_range`), a fee amount outside its amount column's
`min`, `max` or `decimals` (`stock_flow_fee_amount_out_of_range`), and a
column the ledger reads or writes that a later pass rewrites, such as
`missingness`, `outliers` or `typos` on the entity balance, or a declaration
that rewrites whole rows (`duplicates` without a `subset`, `retention`) of a
source, the entity, the ledger, the fee table or a parent whose span
contains a posted moment (`stock_flow_source_rewritten`). A roll-up inferred
from column names onto a column the ledger reads or writes is dropped with a
`ConformanceWarning`. The certificate recomputes
the row arithmetic, the chain (periods ordered as text), each row's flows from
its sources (`stock_flow_sources`), each entity's first opening
(`stock_flow_entity_opening`) and final balance (`stock_flow_entity_balance`),
and the fees (`stock_flow_fee`: a fee on exactly the debits whose replayed
balance calls for one, in the declared order and under the daily cap, each at
its trigger's entity and time, for the declared amount).

Measured on 60 accounts and 2,162 completed transactions: 1,224 daily balance
rows, 17 fees, a maximum residual of `opening + credits - debits - closing`
below 1e-10, and every account's balance equal to its opening plus its posted
transactions minus its fees.

---

## Time and state

### `time_grids`, timestamps that land where real ones do

Appointments at 09:00, 09:15, 09:30, inside business hours. Real systems do not
scatter timestamps uniformly across the clock, and uniform ones are a tell.

```python
"__time_grids__": [{
    "table": "appointments", "column": "slot",
    "minute_grid": 15, "hours": [9, 17],
}]
```

Measured on 400 rows: 0 off-grid, 0 outside hours.

### `lifecycles`, a state machine that held

An entity's status column is only as trustworthy as the path it took to get
there. Declare the states and the legal transitions, and every row's state is
reachable, with the timestamps of the states on its path populated and the rest
null.

```python
"__lifecycles__": [{
    "name": "order_flow", "table": "orders",
    "state_column": "status", "start_column": "placed_at",
    "states": [{"name": "placed"}, {"name": "paid"}, {"name": "shipped"},
               {"name": "delivered"}, {"name": "refunded", "terminal": True}],
    "transitions": [["placed", "paid"], ["paid", "shipped"],
                    ["shipped", "delivered"], ["delivered", "refunded"]],
    "initial": "placed",
}]
```

`states` takes objects, not bare strings. Give a state a `timestamp` column to
have entry times recorded and null-correct.

Three optional fields make a lifecycle end with the data and give each state
a realistic length:

```yaml
lifecycles:
  - name: encounter_status
    table: encounters
    state_column: status
    start_column: admitted_at
    initial: admitted
    end: "2024-12-31T23:59:59"
    overrun: stop
    states:
      - name: admitted
        duration:               # hours: a visit lasts about 1.5, a stay about 84
          unit: hours
          distribution: lognormal
          mu: 0.405
          sigma: 0.5
          min: 0.25
          max: 2160
          profiles:
            - {when: "encounter_type == 'inpatient'", mu: 4.43, sigma: 0.7}
      - {name: discharged, timestamp: discharged_at, terminal: true}
    transitions: [[admitted, discharged]]
    weights: {admitted: 0.0, discharged: 1.0}
```

Every encounter heads for discharge; the ones still under way at the end of
2024 stay `admitted`, with no `discharged_at`.

| Field | Meaning |
|---|---|
| `end` | The latest instant a state is entered, the end of the data. |
| `overrun` | What a route that would run past `end` does. `compress` (the default) scales its gaps to finish at a uniform point before `end`, keeping their order. `stop` leaves the entity in the last state it entered by `end`, its later timestamps null, so only entities still under way when the data ends fall short: a patient admitted the day before the end is still admitted. |
| `duration` on a state | How long an entity stays in the state before its next transition: a numeric column's parameters (`distribution` and its shape, `min`, `max`, `profiles` on the row's own columns) plus a `unit` (`seconds`, `minutes`, `hours` or `days`, the default). Without it each step's gap is drawn up to `max_days_per_step`. |

Refused when the schema loads: `overrun: stop` without an `end`, a
`duration` on a state no transition leaves, a duration whose parameters a
float column would refuse, and durations together with an `end` under
`overrun: compress`, which would shorten them (set `overrun: stop`). With
`stop` the certificate checks that no state was entered after `end`
(`lifecycle_end`) in place of the weights' mix, which the end decides.

### Times derived from another time: `after_column`, `relative_to`

A column can follow another time by a declared gap in days: a claim is
resolved after it was filed (`after_column`, a column of the same row), or
submitted after its encounter's discharge (`relative_to`, a parent's column
reached through the relationship).

```yaml
submitted_at:
  type: datetime
  relative_to: encounters.discharged_at
  min_delta_days: 1
  max_delta_days: 31
  delta_shape: skewed
  latest: "2024-12-31T23:59:59"
```

- The gap is whole days from `min_delta_days` to `max_delta_days`, both
  included, for either form (defaults 1 and 30 for `after_column`, 0 and 365
  for `relative_to`), so equal bounds give exactly that gap. It is uniform,
  or with `delta_shape: skewed` mostly short with a few long, as the wait
  for a decision or a delivery is. A minimum above the maximum is refused
  (`delta_days_inverted`), as are a `relative_to` that names no column of a
  parent the table has a relationship to (`relative_to_unreachable`) and an
  `after_column` the table does not declare (`after_column_unknown`).
- A `date` holds a calendar day, and its gap is counted in calendar days
  from its base's day: it is the base's date plus the gap, whatever time of
  day the base carries, so `min_delta_days: 1, max_delta_days: 1` is the
  next calendar day. A `datetime` keeps a time of day of its own, drawn from
  its column's daily and weekly rhythm where that keeps it within the gap.
- `latest`, with `relative_to` or `after_column`, bounds the result at a
  date or timestamp, the end of the data. A time the gap would carry past
  it lands at a uniform point between the row's earliest time (its base
  time plus `min_delta_days`) and `latest`, or between its base time and
  `latest` when the earliest is past it too, so no pile of rows gathers at
  the end and every other gap is untouched. A row whose base is within
  `min_delta_days` of `latest` lands short of the minimum gap, and a row
  whose base time is itself past `latest` keeps its time, since no time
  before `latest` could follow it; a `ConformanceWarning` gives the count
  of each. End the base's range `min_delta_days` before `latest` to avoid
  both. For a `date` column the comparison uses the base's day. A `latest` that is not a date or timestamp, or on a
  column with neither `relative_to` nor `after_column`, is refused when the
  schema loads.
- When another pass moves the base time, the derived time moves with it and
  keeps its gap; a `date` moves by the calendar days its base's day moved.

### `event_logs`, a log that agrees with the status column

The same guarantee projected onto an event-sourced child table. In one audited
corpus this class of defect produced 602 done tasks with no completion event and
667 completions that happened before the work started.

```python
"__event_logs__": [{
    "name": "case_trail", "table": "case_events",
    "entity_table": "cases", "entity_key": "case_id",
    "event_type_column": "event", "event_time_column": "at",
    "state_events": {"submitted": "case_submitted",
                     "reviewed": "case_reviewed",
                     "approved": "case_approved"},
}]
```

`state_events` maps state name to event type name, and pairs with a
`lifecycles` declaration on the parent table.

### `retention`, a cohort curve the cohort table actually shows

```python
"__retention__": [{
    "table": "sessions", "event_time": "occurred_at",
    "cohort_key": "user_id", "cohort_table": "users",
    "cohort_time": "signed_up", "unit": "month",
    "curve": {0: 1.0, 1: 0.55, 2: 0.40, 3: 0.32, 4: 0.28, 5: 0.25},
}]
```

`curve` is a mapping of period offset to retained fraction. `unit` is `day`,
`week` or `month`.

### `bitemporal`, two independent time axes

When a fact was true, and when you knew it. The shape every slowly-changing
dimension and every audited price history really has, and the one hand-made
fixtures almost never get right.

```python
"__bitemporal__": [{
    "name": "price_history", "table": "prices",
    "entity_columns": ["sku"],
    "valid_from": "valid_from", "valid_to": "valid_to",
    "recorded_at": "recorded_at", "superseded_at": "superseded_at",
    "avg_versions": 3,
}]
```

```diagram
# Two axes, so "what did we believe on 3 March about 1 January?" has an answer

  valid time  ──▶   Jan          Feb          Mar
                    ├────────────┤
  recorded    Feb 2 │  price 40  │                    superseded Mar 9
                    ├────────────┼────────────┐
  recorded    Mar 9 │  price 42 (correction)  │       current
```

### `late_arrivals`, events that land after the fact

A declared fraction of events arrive with an ingest time later than their event
time, which is what breaks naive incremental pipelines.

```python
"__late_arrivals__": [{
    "table": "events", "event_time": "occurred_at",
    "ingest_time": "ingested_at",
    "late_fraction": 0.05, "max_delay_days": 3,
}]
```

### `window_labels`, a label exact from when the next event falls

A window label marks each row with 1 when an event of the same entity falls in
the closed interval `[t, t + window]` after the row's time `t`, and 0
otherwise. The event row itself is labelled, since its event falls at `t`.
Churn within 30 days, fraud within a week and failure within 24 cycles are all
this shape.

```python
"__window_labels__": [{
    "table": "sessions", "time_column": "started_at", "entity_key": "user_id",
    "label_column": "buys_within_7d", "window": "7d",
    "event": {"table": "purchases", "time_column": "purchased_at",
              "entity_key": "user_id", "where": {"status": "paid"}},
}]
```

The events may live in the labelled table itself. A degradation's failure
rows are one event source, so a remaining-life dataset gets its classification
label from the same failures:

```yaml
window_labels:
  - table: readings
    time_column: cycle
    entity_key: unit_id
    label_column: failure_within_24
    window: 24
    event: {table: readings, time_column: cycle, entity_key: unit_id,
            where: {machine_failure: 1}}
```

- `window` is a positive number in the time column's units, or a duration of
  whole minutes, hours or days (`30m`, `24h`, `7d`) for a date or datetime
  column. Datetimes compare as UTC instants, time of day included.
- `where` selects the events: equality for a value, membership for a list,
  as in a relationship's `filters`. Leave it out and every row is an event.
- A row with no time or no entity is labelled 0, and an event with no time
  or no entity, or whose `where` value is missing, never counts, as in SQL.
- The two entity keys must compare as the same kind of value
  (`window_entity_type_mismatch`); a foreign key compares as the key it
  references.
- The label is computed after every other pass, from the timestamps that are
  written out, so it is exact whatever else rewrites those timestamps, and
  the same seed gives the same labels when streamed.
- Refused before generation: a table or column that does not exist
  (`window_label_unknown_column`), a number window on a date or datetime
  column, a duration on a numeric one, or times that are neither
  (`window_unit_mismatch`), a window that is not positive
  (`window_not_positive`), a label column that is a column the label reads,
  declared unique, or written by another declaration
  (`window_label_overwrites`), and any declaration that reads the label
  while the data is generated, such as a formula, a relationship filter, a
  constraint or a missingness condition, since the label is written last
  (`window_label_read_before_written`).
- Certified by `misata attest` as a `window_label` invariant that recomputes
  every label in SQL, and audited as `window_label_mismatch`. A label whose
  `where` names one column also implies the
  `event_labels.window_label_agrees` rule.

### `events`, `degradations`

`events` declares occurrences over a time axis. `degradations` declares that
units wear out and when, producing remaining-useful-life and damage columns,
optional bearing physics, and a maintenance policy. A sensor response may
declare `floor` and `ceiling`, applied before rounding and certified as
`sensor_floor` and `sensor_ceiling` invariants. See
[Predictive maintenance](../domains/predictive-maintenance.md) and the
[public RUL dataset](https://huggingface.co/datasets/rasinmuhammed/predictive-maintenance-remaining-useful-life).

---

## Realism and imperfection

Real data is not clean. Declaring the mess is what separates a dataset that
exercises a pipeline from one that only exercises the happy path.

### `missingness`, why values are missing, not just how often

Missing-at-random is the easy case and the rare one. Declare the condition.

```python
"__missingness__": [{
    "table": "patients", "column": "discharge_note",
    "rate": 0.9, "else_rate": 0.05,
    "when_column": "admitted", "when_op": "==", "when_value": True,
}]
```

Measured on 2,000 rows: 0.9 missing where admitted, 0.05 elsewhere.

### `typos`, exactly this many corrupted values

```python
"__typos__": [{"table": "contacts", "column": "city", "count": 25}]
```

Exactly 25 of the values become corrupted versions of a legal value, so a
dedupe or cleaning step has a known number of things to find. Use `fraction`
instead of `count` for a proportion.

### `duplicates`, exactly this many duplicate rows

```python
"__duplicates__": [{"table": "contacts", "count": 10}]
```

Pass `subset` or `keys` to duplicate on a partial match, which is the harder
and more realistic case for a matching algorithm. Without a `subset`, copies
keep the keys and every column an exact aggregate totals (a curve's value and
time, a group share's measure, a roll-up's summed and join columns, a ledger's
postings) as generated, so every declared total still holds; a `subset` that
names one of them is refused as `duplicates_on_aggregate`.

### `noise`, `outliers`

Measurement noise and declared outliers, with counts you can assert against.

### `realism`, `vocabularies`, `locale`

The realism core: joint name, gender and culture identities, real geographic
facts, Zipf-shaped categorical frequencies, and rating-conformant review text.
`locale` makes names, addresses and formats region-correct, and it wins over a
generic lexicon: `locale: "ja_JP"` returns 鈴木 くみ子.

Column-level `semantic:` resolves a column to a generative lexicon whose
vocabulary keeps growing with the table instead of cycling a fixed pool. See
[Lexicons, motifs and joint margins](../guides/declared-vocabulary-and-structure.md).

---

## Domain rules

### `rules`, named properties certified by name

`rules` binds named, versioned domain rules from Misata's rule packs to the
schema's tables and columns. Each binding compiles into the declarations
that make the rule hold, or the schema is refused with the rule named, and
`misata attest` certifies it by name (`accounting.journal_balanced@1`).

```yaml
rules:
  - rule: insurance.paid_le_claimed
    roles: {claims: claims, paid: amount_paid, claimed: amount_claimed}
  - rule: accounting.statement_totals_match
    version: 1
    roles: {statements: statements, entity: account_id, period: period,
            credits: credits, debits: debits, postings: postings,
            posting_entity: account_id, posting_time: posted_on,
            posting_amount: signed_amount}
    params: {period_unit: month}
```

`roles` maps each of the rule's roles to a table, a column or, for a join,
`{keys: [[from column, to column]]}`; a join left out is completed from the
one relationship between its tables. `params` overrides the rule's defaults,
and `version` pins the meaning the binding was written against. A dict
schema takes the same list as `__rules__`. Declarations imply some rules
without a binding: every `stock_flows` ledger, a sensor `floor` of zero or
above, and a window label whose events are selected by one column. See
[Domain rules](../guides/domain-rules.md) and the
[rule packs](../rules/index.md).

---

## Control

| Key | What it does |
|---|---|
| `seed` | Same seed, identical bytes, on any machine. No model, no tokens, nothing leaves the machine. |
| `generation_mode` | `anchored` makes schema edits produce minimal data diffs: adding a column leaves the rest byte-identical. |
| `domain` | Picks a built-in domain's vocabulary and shape. Unknown domains are composed structurally rather than guessed. |
| `rows` | Default row count, overridden per table by `__rows__`. |
| `name`, `description` | Prose for the reader. Changes no data. |

---

## When a declaration cannot hold

Misata refuses rather than picking one. A generator picks and carries on; a
declarative engine names both declarations and shows the arithmetic:

```
Infeasible: orders.revenue
  outcome_curves  declares  January total = 50,000.00
  group_shares    declares  Electronics = 50% of revenue
  constraints     declares  revenue <= 900 per row
  arithmetic      50,000.00 x 0.5 = 25,000.00 needs >= 28 rows at the cap,
                  January has 20
  remedy          raise the cap, lower the share, or add rows
```

A column declared `nullable: false` that another declaration leaves NULL on
some rows is refused the same way (`not_null_column_emptied`), naming that
declaration: `null_if`, `null_rate`, a null among its `choices`, a lifecycle
timestamp of a state some route skips (any but the initial state's under
`overrun: stop`), a `when_then` setting NULL, a `missingness` with a
nonzero `rate` or `else_rate`, or a time declared `relative_to` or
`after_column` such a column. The certificate holds a
declared NOT NULL, so such a schema could not pass it.

A `when_then` that sets, nulls or fills a column with a `formula` is refused
(`when_then_on_formula`): formulas run again after constraints and recompute
every row, so the rule could never hold. Write the condition into the formula
(`formula: "where(outcome == 'denied', 0, round(billed * ratio, 2))"`), or
declare `null_if` on the formula column to blank it. A `when_then` on one of
the formula's inputs, and an `inequality` on the formula column, stay legal.
The inequality checks the formula's values and never rewrites them; a
formula that breaks it on any row is refused at generation
(`inequality_on_formula`).

See [When Misata refuses](../failure-modes.md) and
[Known limitations](https://misata.studio/limitations).

---

## Next

- [Ready-to-paste prompts](../prompts.md) for the plain-English and agent paths
- [Quick start](../quickstart.md)
- [Try the canvas, no sign-up](https://misata.studio/try)
- [Ready-made datasets](https://misata.studio/datasets)
- [Case studies](https://misata.studio/case-studies)
