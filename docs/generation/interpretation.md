---
title: "Reading a Sentence: What Misata Honoured and What It Assumed"
description: "How misata.generate() reports a plain-English sentence: the claims it honoured exactly, the choices it assumed, the phrases it could not honour, and strict mode that turns those into an error."
---

# Reading a Sentence

A sentence given to `misata.generate()` is either honoured exactly or the
result says what was not. Every number and label the parser recognises is
measured against the generated rows, and everything it did not use is listed.

```python
import misata

tables = misata.generate(
    "SaaS startup with 500 users, monthly subscriptions, and 12% churn",
    seed=42,
)
print(tables)
```

`generate()` returns a `SentenceResult`: a plain `dict` of table name to
DataFrame, with the report on `tables.report`. `print(tables)` shows the table
sizes and the report:

```text
users: 500 rows
subscriptions: 600 rows

Declared from the sentence:
  '500 users' -> users.row_count = 500 (500 → 500)
  'monthly' -> subscriptions.billing_cycle = monthly (monthly → monthly)
  '12% churn' -> users.churned exact_incidence rate=0.12 (0.12 → 0.12)

Assumed:
  users.signup_date: 2022-01-01 to 2024-12-31
  users.country: United States 32% / United Kingdom 10% / Canada 7% / Germany 7% / France 6% / Australia 5% / India 7% / Brazil 4% / Netherlands 3% / Sweden 3% / Spain 3% / Japan 4% / Singapore 3% / Mexico 3% / Italy 3%
  subscriptions: rows = 600
  subscriptions.plan: free 40% / starter 30% / pro 25% / enterprise 5%
  subscriptions.start_date: 2022-01-01 to 2024-12-31
  subscriptions.mrr: by plan: free 0; starter lognormal mu=3.9 sigma=0.25, min 9; pro lognormal mu=5 sigma=0.3, min 49; enterprise lognormal mu=6.5 sigma=0.5, min 200; otherwise lognormal mu=4.6 sigma=0.9; min 0
  subscriptions.status: cancelled exactly when the user churned; otherwise active 83% / paused 10% / trialing 7%
```

The numbers in brackets are the stated value and the value measured from the
rows. The three sections are always the same:

| Section | What it holds |
|:--|:--|
| **Declared from the sentence** | Each phrase Misata recognised, the declaration it became, and the stated and measured value. Counts, rates and attributes are `honored` only after the rows were measured (`report.measured` is `True`). A qualitative phrase ("Q4 spike") is `interpreted`: the report says how it was read, and the direction is checked (Q4 above Q3), not a value |
| **Assumed** | Every choice the template made because the sentence did not say: table sizes that were not stated, category shares, distributions and date windows. Identifier, key and name columns are not listed |
| **Not honoured** | Each phrase Misata could not apply or the rows contradicted, with the words underlined and the reason |

## What is exact

- **Counts.** "500 users" gives exactly 500 rows. "half a million users" is
  500,000 and "a quarter million" 250,000; "a couple hundred" is read as 200
  and reported as interpreted, like "a few hundred". A count of 0, one above
  1,000,000,000 rows per table, or one with a decimal point ("1.000 users",
  "1.5 users") is refused: write thousands as 1000 or 1,000.
- **Rates.** A flat rate on a yes/no column is an exact count: 12% of 500 is
  60 churned users, always. When the rate times the rows is not whole, the
  nearest whole row is used and ties round up (0.5 becomes 1), and the report
  gives the realised rate.
- **Attributes.** A choice label up to four words before a table's noun binds
  the column: "monthly subscriptions" makes every subscription monthly, and
  "auto and home policies" restricts `policy_type` to those two.
- **Consistency across tables.** On the SaaS template a subscription is
  `cancelled` exactly when its user churned, and a stated "cancellation rate"
  sets the churn rate.

## When a claim is not honoured

A phrase that cannot be applied is reported, never dropped quietly. The
sentence below has a refund rate the SaaS template has no column for:

```python
tables = misata.generate("SaaS startup with 500 users and 7% refund rate", seed=42)
print(tables.report.summary())
```

```text
Declared from the sentence:
  '500 users' -> users.row_count = 500 (500 → 500)

Assumed:
  users.signup_date: 2022-01-01 to 2024-12-31
  users.country: United States 32% / United Kingdom 10% / Canada 7% / Germany 7% / France 6% / Australia 5% / India 7% / Brazil 4% / Netherlands 3% / Sweden 3% / Spain 3% / Japan 4% / Singapore 3% / Mexico 3% / Italy 3%
  users.churned: true 15%
  subscriptions: rows = 600
  subscriptions.plan: free 40% / starter 30% / pro 25% / enterprise 5%
  subscriptions.start_date: 2022-01-01 to 2024-12-31
  subscriptions.mrr: by plan: free 0; starter lognormal mu=3.9 sigma=0.25, min 9; pro lognormal mu=5 sigma=0.3, min 49; enterprise lognormal mu=6.5 sigma=0.5, min 200; otherwise lognormal mu=4.6 sigma=0.9; min 0
  subscriptions.status: cancelled exactly when the user churned; otherwise active 83% / paused 10% / trialing 7%
  subscriptions.billing_cycle: monthly 35% / annual 65%

Not honoured:
    SaaS startup with 500 users and 7% refund rate
                                    ^^^^^^^^^^^^^^
    the parser could not turn it into a declaration, so it had no effect on the data
```

Each not-honoured claim also emits one `MisataInterpretationWarning`. It is a
sibling of `ConformanceWarning` under `MisataWarning`, so a filter on
`ConformanceWarning` does not catch it:

```python
import warnings
from misata.exceptions import MisataInterpretationWarning

warnings.simplefilter("error", MisataInterpretationWarning)
```

The report and the warning and error classes are imported from
`misata.interpretation` and `misata.exceptions`; they are not in the top-level
`misata` namespace.

Common reasons:

- **A rate per period.** "20% monthly churn" is a hazard per month, and a
  sentence cannot express one. It is refused, never read as 20% overall. State
  an overall rate ("12% churn") or declare `rate_curves` in a schema.
- **A count per label.** "300 monthly and 200 annual subscriptions" needs an
  exact category split; declare it in a schema.
- **A label outside the window, or in a mixed list.** A label more than four
  words from a table noun is reported as unbound, a label that fits several
  columns as ambiguous, and a list that mixes values with other words ("motor
  and home policies" on a column with no `motor`) binds nothing.
- **A trend with no curve.** "Churn spikes in Q3" needs an outcome curve to act
  on; where the template built none, it is reported with that reason.
- **Two different values for one rate.** "12% churn, and churn of 15%".

## Strict mode

`strict=True` raises `MisataInterpretationError` instead of warning. The error
points at each phrase and gives its reason, and carries the full report as
`error.interpretation`. It is raised before generating when the parse already
shows an unhonoured claim, and after generating when the rows contradict one.

```python
from misata.exceptions import MisataInterpretationError

story = "SaaS startup with 500 users and 7% refund rate"
try:
    misata.generate(story, seed=42, strict=True)
except MisataInterpretationError as error:
    print(error)
```

```text
SaaS startup with 500 users and 7% refund rate
                                ^^^^^^^^^^^^^^
  the parser could not turn it into a declaration, so it had no effect on the data
```

`strict` is `False` by default and becomes `True` at 1.0; see the
[stability policy](../stability.md#sentences). Pass it explicitly if your code
must behave the same either side of 1.0.

On the command line, `misata generate --story "..."` prints the report before
the write summary, `--json` carries it as `data.interpretation`, and
`--strict` exits 3 with one conflict per claim and writes nothing; see the
[CLI reference](../cli.md). The MCP `preview_story` tool returns the report as
parsed, and `generate_dataset` returns it measured against the rows.

## Fixing a claim that was not honoured

Move what the sentence cannot say into a dict or YAML schema, where a
declaration is honoured or refused with an error and never silently replaced.
Per-period churn, for example, becomes a [rate curve](../guides/rate_curves.md)
that rises from one month's rate to another's.

Run `misata explain schema.yaml` to see what each declaration will write before
generating. The [YAML schema](yaml.md) and [Python dict](dict.md) pages list
every declaration.
