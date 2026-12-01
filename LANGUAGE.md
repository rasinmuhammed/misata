# The Misata declaration language

Misata is a declarative synthetic data generator. You state what must be true of
the data; the engine solves for rows that satisfy it; an independent SQL engine
verifies the result.

This document is the reference for **what can be declared**. For every
declaration it answers four questions:

- **Guarantees**: exactly what holds afterwards, stated so you could test it.
- **Owns**: which columns the declaration writes. Anything it owns, you should
  not also govern another way.
- **Costs**: what it buffers, rewrites, or forces into memory.
- **Refuses**: when the engine will not generate at all, and what it says.

Two rules run through everything:

1. **Declared fractions are counts, not probabilities.** A declared 40% is 40%
   of rows, allocated by largest remainder, not 40% in expectation.
2. **Every guarantee is re-checked by `coherence_audit`**, which recomputes it
   from the emitted rows rather than trusting the pass that wrote them.

---

## How a declaration is verified

```python
import misata
from misata.coherence import coherence_audit

tables = misata.generate_from_schema(schema)      # refuses if infeasible
report = coherence_audit(tables, schema=schema)   # independent re-check
assert report.clean
```

`generate_from_schema` raises `InfeasibleSchema` **before generating anything**
when declarations cannot all hold. Pass `strict=False` for the older behaviour,
where the engine warns and then overrides one of your declarations. You almost
never want that.

---

## Aggregate declarations

### `outcome_curves`: exact per-period totals

```python
OutcomeCurve(
    table="orders", column="amount", time_column="order_date",
    time_unit="month", value_mode="absolute",
    curve_points=[{"date": "2025-01-01", "target_value": 120000.0}, ...],
)
```

**Guarantees.** Rows bucketed by `time_column` at `time_unit` sum to
`target_value` in every declared period, to the cent.

**Owns.** `column`, and the temporal density of `time_column`.

**Costs.** Buffers the table. Extends generated dates to cover the curve's span
even beyond the column's declared range; the curve wins.

**Refuses.** When `value_mode="absolute"` but the points carry `relative_value`
instead of `target_value`. That mismatch silently produced totals four orders of
magnitude off before it was a refusal, which is exactly why it is one now.

### `rate_curves`: exact per-period rates

As above, for a rate rather than a sum. Count-rounding limited: a rate that
cannot be hit exactly with whole rows is reported rather than approximated.

### `group_shares`: exact proportions across groups

```python
GroupShares(table="orders", measure="amount", group_column="segment",
            shares={"smb": 0.5, "mid": 0.3, "ent": 0.2})
```

**Guarantees.** Each group's share of `measure` is exactly as declared. **Paired
with an `OutcomeCurve` on the same measure, the shares hold exactly within every
declared period**, not merely over the table total. Both hold simultaneously;
this is verified in the Gauntlet.

**Owns.** `group_column` (labels are rewritten) and `measure`.

**Refuses.** Shares summing above 1.0. Shares naming a group absent from the
column's `choices`.

---

## Identity declarations

These are the ones no other generator has: facts that span rows and tables.

### `rollups`: a parent aggregate equals its child facts

```python
Column(name="lifetime_value", type="float", distribution_params={"rollup": {
    "from_table": "payments", "via": ["orders"],     # multi-hop
    "fk": "customer_id", "agg": "sum", "column": "amount"}})
```

**Guarantees.** The parent column equals `agg` over the child rows, to the cent,
including through a declared `via` chain of intermediate tables. Childless
parents get `fillna` (0 by default).

**Owns.** The target column.

**Costs.** Buffers parent, child, and every `via` table.

**Refuses.** A curve and a roll-up both claiming one column. An unresolvable
`via` chain warns loudly and leaves the column alone rather than aggregating a
guessed path.

### `waterfalls` / `stock_flows` / `balanced_ledger`

Period identities: opening + movements = closing; open + received − shipped =
close; sum(debit) = sum(credit) per journal entry. Each holds to the cent on
every row and every consecutive pair.

A stock flow can declare where it starts. `opening` maps each SKU to its level
before the first period:

```python
StockFlowIdentity(table="inventory", periods=["2026-11-02"],
                  opening={"flour": 120, "eggs": 0, "milk": 45})
```

**Guarantees.** Those SKUs are the ledger's SKUs, in that order, and each one
opens the first period at exactly its declared level. This is how one run
continues another: the closing levels of its last period are the next run's
`opening`.

**Refuses.** A table whose row count is not one row per declared SKU per period,
with the arithmetic, and a negative opening level.

A stock flow can instead be **posted from source tables**: declare `sources`
in place of `periods` and the ledger becomes a bank account's daily balances
or a customer's monthly statements.

```python
StockFlowIdentity(
    table="daily_balances", sku_column="account_id", period_column="balance_date",
    open_column="opening_balance", received_column="credits",
    shipped_column="debits", close_column="closing_balance",
    period_unit="day", rows="active", allow_negative=True,
    sources=[StockFlowSource(table="transactions", key="account_id",
                             time_column="posted_at", amount_column="signed_amount",
                             direction="signed", where={"status": "completed"}),
             StockFlowSource(table="fees", key="account_id", time_column="charged_at",
                             amount_column="amount", direction="out")],
    entity=StockFlowEntity(table="accounts", key="account_id",
                           opening_column="opening_balance", balance_column="balance"),
    fee=StockFlowFee(table="fees", trigger="transactions", trigger_id="transaction_id",
                     reference_column="transaction_id", amount=35.0,
                     where={"overdraft_eligible": True}, max_per_day=3),
)
```

**Guarantees.** One ledger row per entity and period of `period_unit` (`day`
or `month` of each posting's UTC time): every period from the entity's first
posting to its last (`rows="span"`, the default) or only periods with
postings (`rows="active"`). Each row's received and shipped columns are its
period's postings (`in`, `out`, or `signed` by the amount's sign; `where`
selects source rows), summed exactly in units of `10 ** -decimals`. The first
opening is the `entity` table's `opening_column` (zero without one), every
later opening the previous closing, and `balance_column` receives the final
closing. The **fee** is not drawn at a rate: every posting is replayed per
entity in time order (same-timestamp credits first, then debits in `order`,
`low_to_high` or `high_to_low`), and a fee row posts, at the debit's own
time, exactly where a debit from `trigger` matching `where`, on an entity
matching `entity_where`, takes the running balance from at or above `floor`
(or the entity's `floor_column`) to below it; `charge="each"` charges every
eligible debit that leaves it below, and `max_per_day` caps an entity's fees
per UTC day. The fee table is itself a source, so balances include same-day
fees. Without `allow_negative`, a ledger driven below zero warns.

**Owns.** The whole ledger table, the fee table's rows, entity and time and
reference columns, and `balance_column`. The declared row counts of the
ledger and fee tables are not used.

**Costs.** Buffers every source table; runs once they are complete. A
posting time a relationship contains in its parent's span is contained just
before the ledger posts (`posted_containment`), so postings land in the
periods of their final times.

**Refuses.** `stock_flow_source_unknown` (a table or column it names is
missing), `stock_flow_extra_columns` (ledger columns beyond its six),
`stock_flow_balance_overwrites` (a balance column a formula or roll-up also
writes), `stock_flow_posted_parent` (a posted table others point at),
`stock_flow_fee_trigger_not_unique`, `stock_flow_posted_column_range` (a
range, choices or distribution on a column the posting writes),
`stock_flow_fee_amount_out_of_range`, and `stock_flow_source_rewritten` (a
column it reads or writes that a later pass rewrites, such as `missingness`,
`outliers` or `typos` on the entity balance, or a declaration that rewrites
whole rows, `duplicates` without a `subset` or `retention`, on a source, the
entity, the ledger, the fee table or a parent whose span contains a posted
moment). A roll-up inferred from column names onto a column the ledger
reads or writes is dropped with a `ConformanceWarning`. The one-row-per-SKU
rule above does not apply: a posted ledger has as many rows as its postings
call for.

**Certified as.** `stock_flow_arithmetic` and `stock_flow_chain` as for any
ledger, plus `stock_flow_sources` (each period's flows from its postings),
`stock_flow_entity_opening`, `stock_flow_entity_balance` and `stock_flow_fee`
(fees on exactly the debits the replayed balance calls for); with
`allow_negative`, `stock_flow_negative` is left out.

### `lifecycles`: a state implies a legal history

```python
Lifecycle(
    name="order_lifecycle", table="orders", state_column="status",
    start_column="order_date", initial="placed",
    states=[LifecycleState(name="placed", timestamp="placed_at"),
            LifecycleState(name="shipped", timestamp="shipped_at"),
            LifecycleState(name="cancelled", timestamp="cancelled_at",
                           terminal=True)],
    transitions=[("placed", "shipped"), ("placed", "cancelled")],
    weights={"placed": .2, "shipped": .7, "cancelled": .1},
)
```

**Guarantees.** For a row in state S with route P from `initial` to S: every
state in P has its timestamp populated, in route order; every state outside P
has its timestamp NULL; the whole chain postdates `start_column`. State shares
match `weights` exactly under `overrun="compress"`, the default.

A state reachable several ways splits its rows across every route, in exact
counts. Each route's share is how often a walk that takes every transition out
of a state equally often follows it: with `placed -> cancelled` and
`placed -> shipped -> cancelled` both declared, two thirds of cancelled orders
never shipped and one third did. Routes that timestamp the same states leave
the same history, so they count as one.

A returned order therefore carries the shipment and completion it necessarily
passed through, which is the thing a per-pair rule cannot express. The
attestation checks the history row by row (`lifecycle_history`) and each
state's count to within one row of its weight (`lifecycle_mix`).

**Owns.** `state_column` and every declared state timestamp.

**Costs.** Buffers the table. Runs during that table's own generation, before
children, so a relationship filtering on the state sees final values.

A lifecycle can end with the data and give each state a length:

```python
Lifecycle(name="encounter_status", table="encounters", state_column="status",
          start_column="admitted_at", initial="admitted",
          end="2024-12-31T23:59:59", overrun="stop",
          states=[LifecycleState(name="admitted", duration={
                      "unit": "hours", "distribution": "lognormal", "mu": 0.405,
                      "sigma": 0.5, "min": 0.25, "max": 2160,
                      "profiles": [{"when": "encounter_type == 'inpatient'",
                                    "mu": 4.43, "sigma": 0.7}]}),
                  LifecycleState(name="discharged", timestamp="discharged_at",
                                 terminal=True)],
          transitions=[("admitted", "discharged")],
          weights={"admitted": 0.0, "discharged": 1.0})
```

`end` is the latest instant a state is entered. With `overrun="compress"` a
route that would run past it is fitted before it, keeping its order. With
`overrun="stop"` the entity stays in the last state it entered by `end`, its
later timestamps NULL: `weights` are then the shares routes head for, and
only the entities still under way when the data ends fall short of them.
`duration` on a state is how long an entity stays before its next
transition, as a numeric column's parameters (with `profiles` on the row's
own columns) plus a `unit` (`seconds`, `minutes`, `hours` or `days`);
without it each step is drawn up to `max_days_per_step`.

**Refuses.** Two lifecycles on one state column. Weights on states no transition
reaches. A `when_then` rule contradicting the machine. When the schema loads:
`overrun="stop"` without an `end`, a `duration` on a state no transition
leaves, a duration a float column would refuse, and durations together with
an `end` under `compress`, which would shorten them.

**Certified as.** `lifecycle_history`, and `lifecycle_mix` under `compress`
or `lifecycle_end` (no state entered after `end`) under `stop`.

**Subsumes** `when_then` and status gating. Prefer a lifecycle when a status has
more than one dependent column.

### `when_then`: a status gates one column

```python
Constraint(type="when_then", when_column="status", when_op="in",
           when_value=["active"], then_column="cancelled_at", then="null")
```

`then` is `null`, `not_null` (filled from `then_value`, else by sampling the
column's own non-null values), or `set`.

A formula column is computed again after constraints, so a `when_then` whose
`then_column` has a `formula` is refused (`when_then_on_formula`): write the
condition into the formula with `where(...)`, or declare `null_if` on it to
blank it. An `inequality` on a formula column stays legal and checks the
formula's values: it never rewrites them, and a formula that breaks it on
any row is refused at generation (`inequality_on_formula`).

### `lte_parent` / `sum_lte_parent`: child money bounded by its parent

Row-level clamp, and per-parent proportional rescale. The FK is resolved from the
declared relationship, never guessed.

**Guarantees.** Each row (`lte_parent`) or each parent's sum of rows
(`sum_lte_parent`) is at or under the parent's column, exactly, in units of the
child column's declared decimals. When the child column also carries an exact
outcome curve or group shares, the clamp keeps them: the amount it removes
moves onto rows of the same period and group whose bound still has room, so
"no account spends more than it holds" and "the café took 41,250 on Monday" hold
together.

**Owns.** The child column's values on clamped rows, and on the rows that take
the moved amount.

**Costs.** Buffers parent and child.

**Yields.** When no row in a period and group has room, the declared aggregate
takes precedence, as it does over per-row bounds everywhere else. Generation
warns with the number of bounds that yielded, and the audit and the
attestation both report them.

### `min_children`: every parent covered

`Relationship(..., min_children=1)`. An order with zero line items does not
exist in real data, and a zero-item order poisons everything downstream of it.

`min_children_when` narrows who is owed children, in the form of `filters`
(a list means any of them): every inpatient encounter has a claim, and an
outpatient one may have none.

```python
Relationship(parent_table="encounters", child_table="claims",
             parent_key="encounter_id", child_key="encounter_id",
             min_children=1, min_children_when={"encounter_type": "inpatient"})
```

**Guarantees.** Every owed parent has at least `min_children` children. A
parent is owed when it matches `filters` and `min_children_when`, values
compared as the parent column's declared type (`"3"` on an integer column
means 3, `"2025-01-02"` on a date column that day), read as the parent's
lifecycles leave it. Under containment a parent is owed only when its span
meets the child time's declared window, so an account closed before the
transactions begin owes none. Keys are drawn with the usual popularity
weighting first, then moved to uncovered owed parents, keeping temporal
eligibility and `partition_by`.

**Owns.** The foreign-key column of the rows it moves.

**Refuses.** `min_children_exceeds_capacity` when the child table cannot
cover the owed parents: before generation when the declared shares or spans
say so, otherwise once the owed parents are counted.
`min_children_when_invalid`: a condition with `min_children` 0, on a
self-referencing or unique key, on a column the parent lacks or a later
pass rewrites, or with a value the column cannot hold.
`relationship_on_formula_key`: `min_children`, `max_children`,
`min_children_when`, `partition_by`, temporal eligibility, `filters` or
`first_child` on a relationship whose child key has a `formula`, which
computes the key on every row so none is drawn for them to shape.

**Certified as.** `min_children`, counting only the owed parents; a claim
whose condition column noise or dirt disturbs is listed under `skipped`.

### `first_child`: what a parent's first child is

```python
Relationship(parent_table="accounts", child_table="postings",
             parent_key="account_id", child_key="account_id",
             parent_time="opened_on", child_time="posted_on",
             min_children=1, first_child={"kind": "opening_deposit"})
```

**Guarantees.** Every parent with children has a child at the parent's own
time (its day, for a `date` child) holding the declared values, so no other
child precedes it; the columns drawn after the key read those values, so an
amount drawn by kind is an opening deposit's. Give the values no weight in
the column's own draw so the first child alone holds them.

**Owns.** The time and the named columns of each parent's first child.

**Refuses.** `first_child_invalid`: a time that is not a declared column, a
`date` child time under a `datetime` parent time, a unique or
self-referencing key, a set column that is missing, a formula, unique,
rewritten by a later pass, or unable to hold the value, and a parent or
child table whose whole rows a later declaration rewrites (`duplicates`
without a `subset`, `retention`). `misata lint` and `misata explain` warn when the
column's own draw also gives the value weight. A roll-up inferred from
column names onto the child time or a set column is dropped with a
`ConformanceWarning`.

**Certified as.** `first_child`.

### temporal FK eligibility: a parent that already existed

```python
Relationship(parent_table="products", child_table="order_items",
             parent_key="product_id", child_key="product_id",
             parent_time="created_at",
             child_time="order_date", child_time_table="orders")
```

**Guarantees.** Every child row references a parent in force at the child's
own moment: its `parent_time` at or before it and, with `parent_end`, its
end not before it (a `date` end covers its whole day; a missing end is
open). That moment is `child_time` on the child, or on `child_time_table`
when the moment belongs to another parent: an order line has no date of its
own and inherits its order's.

**Owns.** The foreign-key column. The draw among the parents in force is
weighted by popularity, as an unconstrained key is, and `sampling="uniform"`
on the key makes it even; it outranks `sampling="pareto"` and temporal
density weighting, because a popularity weight that picks a product which
did not exist yet is still wrong. The key is generated after the time it
reads, whatever the declared column order; the output order is unchanged.
`min_children`, `min_children_when` and `partition_by` respect it, so
coverage cannot re-introduce the violation, and the parent-causality pass
leaves a row drawn this way at its drawn time.

**Costs.** One sort of the parents and one binary search per column, rather than
a per-row filter.

**Refuses.** `temporal_eligibility_impossible` when the parent's declared
birth window starts after the child's window ends, so no assignment exists
at all, and `eligibility_via_ambiguous` when two keys of the child reach
the `child_time_table`. A *partial* overlap warns instead: rows dated before
the first parent existed point at the earliest parent, and the
certificate's check reports any that remain before it.

**Certified as.** `temporal_eligibility`.

### containment: a child inside its parent's span

```python
Relationship(parent_table="visits", child_table="orders",
             parent_key="visit_id", child_key="visit_id",
             parent_time="arrived_at", parent_end="left_at",
             child_time="ordered_at")
```

**Guarantees.** Every child's `child_time` lies inside its parent's span:
`parent_time <= child_time <= parent_end`. An order is placed during its
restaurant visit; a charge falls inside its billing period.

**Owns.** The child's `child_time` on rows that fall outside the span. A key is
drawn among the parents in force at the row's moment; a row with none is
drawn among the parents started by then, and its time is moved to a moment
drawn uniformly from that parent's span, on the child column's time grid
when it has one. The moved time stays inside its own declared window (its
`start` and `end`), and the times it follows or that follow it by a
declared gap (`after_column`) move by the same amount, keeping their gaps.

**Costs.** Buffers parent and child. Runs after time grids, on the final clocks;
a child moment a posted ledger reads is contained just before the ledger
posts (`posted_containment`), so postings land in the periods of their
final times.

**Refuses.** `containment_wiring`: `parent_end` without `parent_time`,
without a `child_time` on the child itself, or on a column that is not a
time. `containment_window_impossible`: a child window that starts after
every parent's end.

**Yields.** A row whose parent's span does not meet its declared window keeps
its time; a warning counts such rows and the certificate's containment check
fails on them. A move that would take the child out of its outcome-curve or
rate-curve period is not made; generation warns and the audit reports the
row.

**Certified as.** `temporal_containment`. Plain temporal eligibility
(`parent_time` without `parent_end`) is re-established on the final clocks
too, so a time grid that moves the parent's start cannot leave a child
before it.

### `scd2`: versions tile a timeline

No gaps, no overlaps, exactly one current version per entity.

---

## Dynamics declarations

### `retention`: a cohort curve that actually holds

```python
CohortRetention(
    table="orders", event_time="order_date", cohort_key="customer_id",
    cohort_table="customers", cohort_time="signup_date", unit="month",
    curve={0: 1.0, 1: 0.55, 2: 0.40, 3: 0.34},
)
```

**Guarantees.** For every cohort period and declared offset k, exactly
`round(fraction × cohort_size)` distinct entities have at least one event in
period `cohort + k`. Retention **nests** for a non-increasing curve: an entity
active at offset 2 was almost always active at offset 1, which is what real
curves look like.

Note the honest limit: the *count* per cohort is exact, so the realised *rate*
varies slightly between cohorts of different sizes. 50 of 90 is 55.6%, not 55%.

**Owns.** The event table's `cohort_key` and `event_time`. Every other column is
untouched.

**Costs.** Buffers both tables and rewrites two columns of the event table.

**Refuses.** When the curve needs more active entity-periods than the event
table has rows, with the arithmetic and the row count you would need.

### `missingness`: values absent for a reason (MNAR)

```python
Missingness(table="customers", column="income", rate=0.40, else_rate=0.05,
            when_column="age_band", when_op="in", when_value=["18-24"])
```

**Guarantees.** Exactly `rate` of matching rows are NULL, and exactly
`else_rate` of the rest. Integer columns are widened to float rather than
coerced. Omit the condition for a plain unconditional rate.

Why it matters: a flat null rate produces MCAR, the one pattern real data almost
never has. MNAR is what breaks models and pipelines in production.

**Owns.** `column`'s null pattern. Runs last, so nothing refills what it emptied.

### `late_arrivals`: some rows land in a later partition

```python
LateArrival(table="orders", event_time="order_date",
            ingest_time="ingested_at", late_fraction=0.05, max_delay_days=3)
```

**Guarantees.** `ingest_time` is always at or after `event_time`. Exactly
`late_fraction` of rows land in a **later calendar day** than the event; the rest
stay inside the event's own day. No delay exceeds `max_delay_days`.

"Late" means the partition boundary, not 24 hours, because the partition is what
an incremental model or a watermark actually keys on.

**Owns.** `ingest_time`, which must be declared on the table as a nullable
datetime. Never modifies `event_time`.

**Note.** An ingest timestamp is excluded from cross-table causality: it records
when a row was *recorded*, not when anything happened, so it must not define when
a parent came into existence.

---

### `time_grids`: a declared clock

```python
TimeGrid(table="support_tickets", column="created_at",
         minute_grid=15, seconds="zero", hours=(9, 17))
```

**Guarantees.** Every value of the column sits on a multiple of `minute_grid`
minutes, carries no seconds when `seconds="zero"`, and falls inside `hours`.
No value is ever moved earlier than it was.

**Owns.** The time of day of its column, and it may advance the date by one day
for a value with no slot left in its window. When it moves a value forward, the
row's later timestamps move with it and keep their exact gaps, so the row's
internal ordering survives.

**Costs.** Forward-only movement can push a value past a same-day *upper* bound.
The audit reports that rather than hiding it. It cannot break a *lower* bound,
by construction: causality is enforced before this pass runs and every causal
guarantee in Misata is a lower bound, so lowering a timestamp here could
silently undo one.

A column that itself follows another (`after_column`) stays inside its gap: a
value the next slot would carry past `max_delta_days` takes the latest slot
inside the gap instead, which may be earlier than it was but never before
`min_delta_days`.

**Refuses.** A grid with no slot inside its hour window (a 24-hour grid inside
09:00–10:00). `time_grid_outside_gap`: a grid on an `after_column` follower
whose gap is shorter than the longest wait between two slots, so some rows
would have no slot inside it.

**Note.** Misata has snapped timestamps onto grids since early on, guessed from
the column name. That guess is still the default and is still unverified. This
is what you write when the grid matters and you want it proven.

---

### `no_overlap`: one place at a time

```python
NoOverlap(table="whereabouts", key="resident_id",
          start="arrived_at", end="left_at")
```

**Guarantees.** For every `key`, its half-open intervals `[start, end)`, taken in
start order, never overlap: each begins at or after the previous one ends. A
resident is not at the café and on the bus at once.

**Owns.** `start` and `end` on intervals that overlapped. The later interval
moves forward to where the earlier one ends and keeps its duration; the row's
other timestamps that it would overtake keep their gaps. Values only move
forward, so no causal lower bound can be undone, and intervals already on a
time grid stay on it.

**Costs.** Buffers the table; one sort and one pass over it.

**Refuses.** A table, key or bound that does not exist, and a bound that is not a
timestamp.

**Yields.** A move out of an outcome-curve or rate-curve period of `start` is not
made. Moving forward can push an interval past a time grid's hours or a column's
declared window; the audit reports both rather than hiding them. Intervals that
fit their entity's day are the schema's job: declare durations that fit.

### `capacity`: a resource never overfull

```python
Capacity(table="whereabouts", resource="place_id",
         start="arrived_at", end="left_at", capacity_column="seats")
```

**Guarantees.** At every instant, the rows occupying one `resource` (intervals
covering that instant) number at most its capacity: a constant `capacity`, or
`capacity_column` on the resource's table, read through the declared
relationship. Intervals are half-open, so one leaving at 10:00 and one arriving
at 10:00 never meet.

**Owns.** The `resource` foreign key on overflowing rows. Such a row moves to
another resource with room for it that the relationship allows: the same
`partition_by` values, passing its `filters`, and already existing at the
interval's start when the relationship declares `parent_time`. Times never
change, so curves and grids on them are untouched.

**Costs.** Buffers the table and the resource table; one sweep over the
intervals in start order.

**Refuses.** Missing columns, a resource no relationship resolves, a
`capacity_column` the resource table lacks, and a capacity of zero.

**Yields.** A row with no allowed resource free keeps its own and overfills it;
generation warns with the count and the audit reports the resource.

### `duplicates`: an exact number of copies

```python
Duplicates(table="support_tickets", fraction=0.03, keys=["ticket_id"])
```

**Guarantees.** `len(df) - len(df[subset].drop_duplicates())` equals exactly the
declared count. `keys` stay distinct. The row count does not move.

**Owns.** The `subset` columns of the rows it selects. Rows are overwritten, not
appended, which is what a real re-ingest looks like: the same record arriving
twice under two surrogate keys. Without a `subset`, the copy and the comparison
leave out the keys and every column an exact aggregate totals: an outcome or
rate curve's value and time column, an `exact_incidence` column and its group,
a group share's measure and group, a roll-up's target, summed, filter and join
columns, a waterfall's or ledger's columns, and the key of a relationship with
`min_children` or `max_children`, with every column a row rule ties to one of
those, so no copy splits a constraint, an `after_column` gap, a formula or a
foreign key from the times and attributes it governs. Every declared total and
row rule holds over the copies. `noise_config.duplicate_rate` copies on the same
terms.

**Refuses.** `duplicates_on_aggregate`: a `subset` naming a column an exact
aggregate totals, since the copy would move the totals it feeds. At generation
time it warns and changes nothing if the table already holds more duplicates on
`subset` than were declared, which means `subset` is not distinct enough to
control.

---

### `partition_by`: a key that stays inside its tenant

```python
Relationship(parent_table="projects", child_table="tasks",
             parent_key="project_id", child_key="project_id",
             partition_by=["tenant_id"])
```

**Guarantees.** Every child row references a parent that agrees with it on every
named column. Named after the SQL clause deliberately: the bug it prevents is the
one a missing `partition by` causes.

**Owns.** The foreign-key column. It outranks temporal eligibility and every
sampling weight, and composes with eligibility rather than replacing it: inside
the partition, the parent must also already have existed. `min_children`
respects it, so coverage cannot re-open the leak.

**Costs.** One factorisation and a loop over partitions, vectorised inside each.
Partitions are normally few, so this is cheaper than a per-row filter.

**Refuses.** Nothing statically. At generation time it warns, naming the count,
when a child's partition holds no parent at all.

**Note.** This is the highest-value check in the language for multi-tenant data,
and the only one whose absence is invisible on single-tenant fixtures. That is
not hypothetical: `fivetran/dbt_stripe` shipped a rolling total with no
`partition by` to production, and the reason no test caught it is that its
fixture contained exactly one account.

---

### self-referential keys: a forest, not a graph

`Relationship(parent_table="orgs", child_table="orgs", parent_key="org_id",
child_key="parent_org_id")`

**Guarantees.** No cycles at any depth, no row its own parent, at least one root,
and no row predating the row it nests inside. Acyclicity is by construction, not
by repair: a row may only reference a row earlier in insertion order.

**Owns.** The key, and the anchor date when the hierarchy would otherwise invert.
With `partition_by`, the forest nests inside each partition independently.

**Costs.** Nothing measurable. Roots come from a declared `null_rate` on the
column, which is the one case where a foreign key may be null: an absent optional
reference is not a broken one.

---

### `event_logs`: the log says what the state says

```python
EventLog(name="task_log", table="task_events", entity_table="tasks",
         entity_key="task_id", event_type_column="event_type",
         event_time_column="occurred_at",
         state_events={"open": "created", "in_progress": "started",
                       "done": "completed"},
         filler_events=["unblocked"])
```

**Guarantees.** For every entity: exactly one event for each state on the path
its own status implies, no event for a state it never reached, in path order, and
agreeing with the timestamps the lifecycle wrote. `lifecycles` makes a status
column trustworthy; this makes its log trustworthy too.

**Owns.** The event table's type and time columns, *and* which entity each row
belongs to. Ownership of the key is necessary rather than convenient: a done task
needs three events and `min_children` can only promise one, so rows are allocated
by requirement. Reassigning a row also moves its partition columns and re-draws
its other partitioned keys, because a row that changes tenant cannot keep
references to the old one.

**Costs.** The whole event table is rewritten, and it must be large enough.

**Refuses.** When the declared state mix implies more events than the table has
rows, with the arithmetic. Computable before generation because lifecycle
weights are declared.

---

### `processes`: how a history unfolds

A semi-Markov chain per case: declared transition probabilities (loops
allowed, bounded by `max_steps`) and per-state or per-transition dwell
distributions, written out as an event table. See the
[processes guide](docs/guides/processes.md).

**Guarantees.** Every case starts in `initial` at or after its start column;
only declared transitions occur; steps are `1..n`; timestamps never go
backwards; every case ends terminal or at `max_steps`; an optional
`final_state_column` agrees with the log. `process_audit` re-derives all of
it from the rows.

**Does not guarantee.** Path shares and durations are drawn, not exact. No
queues or resources.

### `outliers` / `typos`: dirt with an answer key

```python
Outliers(table="readings", column="value", count=30, sigma=6.0, direction="high")
Typos(table="invoices", column="status", count=18)
```

**Guarantees.** Exactly `count` values sit beyond `sigma` robust deviations from
the median; exactly `count` values fall outside a categorical column's declared
`choices`. Both are answer keys: an anomaly detector or a deduplication routine
can be *scored*, which is impossible against a probabilistic rate.

**Owns.** The column's values on the rows it picks.

**Costs.** Outliers move the mean, which is why the guarantee is stated in median
and MAD: those do not drift as outliers are added, so the audit recomputes the
same threshold the generator used.

**Refuses.** `typos` refuses a column that declares neither `choices` nor
`pattern`, because a typo nobody can describe is unfalsifiable. `choices`
enumerates legal values; `pattern` describes them, and Misata's pattern
syntax is regex-shaped already, so it doubles as the checker. Both warn, and change nothing, when the
column already contains more dirt than was declared.

---

### `after_column` / `relative_to`: a time that follows another

```python
Column(name="submitted_at", type="datetime", distribution_params={
    "relative_to": "encounters.discharged_at", "min_delta_days": 1,
    "max_delta_days": 31, "delta_shape": "skewed",
    "latest": "2024-12-31T23:59:59"})
```

**Guarantees.** The column follows its base by a whole number of days, from
`min_delta_days` to `max_delta_days` with both included, so equal bounds give
exactly that gap: `after_column` names a column of the same row (defaults 1
and 30), `relative_to` a parent's column reached through the relationship
(defaults 0 and 365). The gap is uniform, or mostly short
with a few long under `delta_shape="skewed"`. A `date` is its base's
calendar day plus the gap in days, whatever time of day the base carries;
a `datetime` keeps a time of day of its own. With `latest` (on either form), a time the gap would carry past it
lands at a uniform point between the row's earliest time and `latest` (or
between its base time and `latest` when the earliest is past it too); a
`date` compares its base's day with `latest`. A row whose base is within
`min_delta_days` of `latest` lands short of the minimum gap, and a row
whose base time is itself past `latest` keeps its time; a
`ConformanceWarning` counts each. When another pass moves the base, the derived time
moves with it and keeps its gap.

**Owns.** The derived column.

**Refuses.** When the schema loads, a `latest` that is not a date or
timestamp, or on a column with neither `relative_to` nor `after_column`.
Before generating, a `min_delta_days` above `max_delta_days`
(`delta_days_inverted`), a `relative_to` that names no column of a parent
the table has a relationship to (`relative_to_unreachable`), and an
`after_column` the table does not declare (`after_column_unknown`).

**Certified as.** `after_column_gap`, one per `after_column` time. A gap the
written rows cannot show is listed under `skipped` with the reason: a
`max_date` clamp, a dirt declaration on either time, or a later pass that
rewrites the follower or moves the base without carrying it.

### `window_labels`: a label exact from the next event

```python
WindowLabel(table="sessions", time_column="started_at", entity_key="user_id",
            label_column="buys_within_7d", window="7d",
            event=WindowEvent(table="purchases", time_column="purchased_at",
                              entity_key="user_id", where={"status": "paid"}))
```

**Guarantees.** The label is 1 exactly when an event of the row's entity
falls in the closed interval `[t, t + window]` after the row's time `t`, the
event row itself included, and 0 otherwise. `window` is a positive number in
the time's units, or a duration (`30m`, `24h`, `7d`) for a date or datetime;
datetimes compare as UTC instants. A row with no time or entity is 0.

**Owns.** `label_column`.

**Costs.** Written after every other pass, from the final timestamps.

**Refuses.** `window_label_unknown_column`, `window_unit_mismatch`,
`window_not_positive`, `window_entity_type_mismatch`,
`window_label_overwrites` (a label column another declaration writes or the
label reads, or one declared unique) and `window_label_read_before_written`
(a formula, filter, constraint or missingness condition reading the label
during generation).

**Certified as.** `window_label`, which recomputes every label in SQL. A
label whose `where` names one column also implies
`event_labels.window_label_agrees`.

### `degradations`: units that wear out

A degradation owns its table, one row per unit per cycle: remaining useful
life, damage, a failure label and mode, and sensor responses that track the
damage.

**Guarantees.** Each unit's cycles run 1 to n with one row each; the failure
label is 1 on the last cycle only and the failure mode is a declared mode
there and `none` before; remaining life is 0 on the failure row and falls by
one per cycle under every maintenance policy; a monotonic response never
moves against its direction. A response's `floor` and `ceiling` are applied
after the noise and before rounding: a reading the noise carried past a
bound is reflected back inside it, so readings near it keep their
neighbours' density, and a monotonic response is clipped instead, keeping
its order.

**Owns.** Its whole table.

**Refuses.** `sensor_bound_excludes_baseline` (a bound excluding the
response's `baseline` or `at_failure`) and `degradation_table_shared` (two
degradations on one table).

**Certified as.** `cycle_sequence`, `failure_label`, `failure_mode`,
`rul_terminal`, `rul_monotonic`, `sensor_monotonic`, `sensor_floor` and
`sensor_ceiling`. A claim on a column another declaration rewrites after
generation is listed under `skipped` with the reason. A floor of zero or
above implies `physical.non_negative`.

### `bitemporal`: two independent time axes

```python
Bitemporal(name="position_history", table="positions",
           entity_columns=["party_id", "instrument_id"],
           valid_from="valid_from", valid_to="valid_to",
           recorded_at="recorded_at", superseded_at="superseded_at")
```

**Guarantees.** Per entity: exactly one version is current in system time and
leaves valid time open; system time tiles, so every `superseded_at` is the
`recorded_at` of the version that replaced it; an as-of query at any instant
returns exactly one row. Intervals never close before they open on either axis.

**Owns.** All four timestamp columns. Nothing else on the row is touched, so
foreign keys and any partition survive.

**Costs.** The whole table is rewritten. Business time is written *inside* each
system-time version, which is what lets a later correction restate an earlier
period. That overlap across versions is correct rather than a defect: it is what
a correction looks like.

**Note.** `scd2` tiles one axis. This is not a bigger `scd2`, it is a different
shape, and the query it exists to answer is "as of last Tuesday, what did we
think this was?"

---

### `dag_edges` / `closures`: a graph that stays a graph

```python
DagEdges(name="task_dag", table="dependencies", node_table="tasks",
         node_key="task_id", from_column="from_task_id", to_column="to_task_id")
TransitiveClosure(name="task_closure", table="closure",
                  edge_table="dependencies",
                  edge_from="from_task_id", edge_to="to_task_id",
                  ancestor_column="ancestor_id",
                  descendant_column="descendant_id", depth_column="depth")
```

**Guarantees.** The edge table has no self-edges, no duplicate pairs, and no
cycle at any depth. The closure table contains exactly the reachable pairs of the
edge table, each once, with `depth` equal to the true shortest path.

**Owns.** The edge columns; and for a closure, the whole table. A closure is not
generated and then checked, it is *computed* from the edges, because a closure
that disagrees with its own edges is precisely the defect.

**Costs.** The declared `row_count` on a closure table is advisory: the closure
is whatever the graph makes it, so the table is resized to fit. Columns the
declaration does not own keep their generated values, and any column declared
`unique` is rebuilt as a fresh run so resizing cannot break the key.

**Note.** The forest rule for self-referential *columns* does not extend to an
edge table, because there is no insertion order to point backwards along. Nodes
get a topological rank instead and edges only run low rank to high.

---

## Domain rules

```yaml
rules:
  - rule: insurance.paid_le_claimed
    roles: {claims: claims, paid: amount_paid, claimed: amount_claimed}
```

A rule is a named, versioned property of a domain (`<pack>.<name>`, with a
`version` bumped when its meaning changes), shipped in the packs under
`misata/rules/packs` and listed in [`docs/rules/`](docs/rules/index.md).
`rules` (`__rules__` in a dict schema) binds one to the schema's tables and
columns.

**Guarantees.** The bound property holds: each binding compiles before
generation into the declarations that make it hold (a constraint, a
relationship's fields, a ledger, a sensor bound, a window label), added or
found already declared. Declarations also imply rules with no binding: a
stock flow whose period labels sort in declared order implies
`accounting.opening_equals_prior_closing`, a sensor floor of zero or above
`physical.non_negative`, and a window label selected by one column
`event_labels.window_label_agrees`. Implied rules certify and never refuse.

**Owns.** Nothing of its own: what it compiles into owns its columns.

**Refuses.** `rule_unknown`, `rule_version_mismatch` (a pinned version the
installed pack does not define), `rule_role_unbound` (a role unbound or
bound to something the schema lacks, a join no single relationship
completes, or a checked value with no formula), `rule_param_invalid`,
`rule_unenforceable` (a rule no declaration can make hold),
`rule_enforcement_conflict` (an entry the schema contradicts) and
`rule_source_implied` (a binding marked `implied` placed in `rules` past
validation, as by `model_copy` or appending).

**Certified as.** `domain_rule`, by id and version
(`rule.<id>@<version>[<table>]`), with each rule's title, statement, source
and status in the certificate's `rules` list. A rule that applies to no row
is `not_exercised`, a warning unless `--require-exercised`. `misata check`
runs the same rules over data Misata did not write.

---

## Value and structural guarantees

Not declarations, but always on:

| | |
|---|---|
| FK integrity | topological insert order, zero orphans, verified |
| Determinism | same spec, same seed, same `batch_size`, identical bytes |
| Anchored streams | edit one declaration and only it changes |
| Atomic geo | city, state and zip drawn as one consistent tuple |
| Temporal profiles | timestamps quantised by name-guess, with a daily cycle and a domain-dependent weekend dip; activity `date` columns get the weekend dip only. The *default*, not a guarantee: declare `time_grids` to make it one, or `time_profile: "uniform"` to opt out. Curve time columns are never reshaped |
| Popularity-weighted FKs | children per parent follow a lognormal popularity weight (`popularity_sigma`, default 1.1, Gini about 0.55), stable per parent across batches. The *default*, not a guarantee: `sampling: "pareto"` changes the shape, `sampling: "uniform"` opts out |
| Forest hierarchies | a self-referential key is always acyclic, with roots |
| FK temporal eligibility | when declared on a relationship, a row can only reference a parent that already existed and, with `parent_end`, had not yet ended |
| Declared NOT NULL | a column declared `nullable: false` holds no NULL. One a declaration leaves NULL on some rows is refused as `not_null_column_emptied`, naming it: `null_if`, `null_rate`, a null among its choices, a lifecycle timestamp of a state some route skips (any but the initial state's under `overrun: stop`), a `when_then` setting NULL, a `missingness` with a nonzero rate, or a time declared `relative_to` or `after_column` such a column |

---

## What is not part of the language

Kept in the codebase, deliberately outside the contract, because they cannot be
both declared and verified: the LLM story parser, vocabulary and capsule
enrichment, PDF export, Spark output, fidelity/TSTR scoring, and the last of
`noise_config`'s probabilistic rates. `null_rate` graduated into `missingness`,
`duplicate_rate` into `duplicates`, `outlier_rate` into `outliers` and
`typo_rate` into `typos`; what remains of `noise_config` is a convenience, not a
guarantee, and the README says so.

They are conveniences. The rule that decides: **a capability earns a place in the
language only if it can be declared and verified.** If you cannot state it in the
schema it is not language; if the audit cannot check it, it is not a guarantee.

---

## Conformance

`benchmarks/gauntlet.py` is the conformance suite: 13 tables, an M:N junction, a
diamond dependency, and 136 SQL assertions executed by DuckDB, which shares no
code with the generator. It runs in CI on every push with a `KNOWN_RED` contract,
so it cannot quietly shrink to fit the product.

`benchmarks/warren.py` is the second suite, and it exists because the first one
reached 100%. A suite at 100% has stopped being able to find anything, so the
Warren is deliberately the wrong shape: multi-tenant, self-referential,
event-sourced, 10 tables and 110 assertions. It found 22 failures on its first
run, four of which were real gaps in the language rather than mistakes in the
schema.

`benchmarks/ledger.py` is the third: bitemporal and graph-shaped, 48 assertions.
Fifteen of them fail with its declarations removed, which is the control that
keeps a suite from being decorative.

`benchmarks/borough.py` is the fourth, shaped like a town's day: residents in one
place at a time, cafés never over their seats, orders placed inside their visit,
accounts spending within their means under exact daily takings and merchant
shares, and a pantry that opens at declared levels. 51 assertions. On its first
run it found a time grid collapsing "left after arriving" into a zero-length
stay, a defect none of the other three suites could see.

Alongside them, `misata.composition` answers a question none of the suites do:
when two declarations write the same column, which one writes last. Every
declaration is verified individually and nothing checked that several compose,
which is where four shipped defects came from. `misata lint` reports it.

```bash
python -m benchmarks.gauntlet                        # 136/136
python -m benchmarks.gauntlet_compare --tool faker   # 78/136
python -m benchmarks.warren                          # 110/110
python -m benchmarks.ledger                          # 48/48
python -m benchmarks.borough                         # 51/51
python -m benchmarks.bench_dynamics --big            # what the passes cost
```

`KNOWN_RED` is empty as of 0.9.1. The mechanism stays: an assertion written
before the capability exists goes in it with a roadmap note, shows red in every
run, and fails the build the day it starts passing without being promoted out.
