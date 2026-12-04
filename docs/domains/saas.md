---
title: "Generate SaaS Synthetic Data in Python"
description: Generate realistic SaaS synthetic datasets in Python: users, subscriptions, MRR and churn with correct FK relationships and narrative growth curves. No API key required.
---

# Generate SaaS Synthetic Data in Python

Building a SaaS product means working with data that has complex relationships: users who subscribe to plans, subscriptions that cancel when their user churns. When you need realistic test data for your billing engine, BI dashboard, ML churn model, or load tests, generating it by hand wastes hours. Misata generates a production-realistic SaaS dataset, users and subscriptions with correct FK wiring, from a single line of Python.

The generated data reflects how real SaaS businesses look: MRR follows a lognormal distribution, churn rates are configurable from the story description, only a churned user's subscriptions are `cancelled`, and plan distributions match typical freemium SaaS splits. You get data that passes `GROUP BY plan` queries without bizarre outliers.

```python
import misata

tables = misata.generate("A SaaS company with 5k users and 20% churn", rows=5000, seed=42)
print(list(tables.keys()))        # ['users', 'subscriptions']
print(tables["users"].head())
print(tables["subscriptions"][["plan", "mrr", "status"]].describe())
```

## What Misata generates

Two tables with full referential integrity: `users` → `subscriptions`. Every subscription references a real user ID. The churn logic is coherent: a subscription's `status` is `cancelled` exactly when its user is churned.

### Tables and columns

| Table | Columns |
|:--|:--|
| `users` | `user_id`, `email`, `name`, `signup_date`, `country`, `churned` |
| `subscriptions` | `subscription_id`, `user_id`, `plan`, `start_date`, `mrr`, `status`, `billing_cycle` |

### Realistic distributions

- **MRR** is lognormal within each plan (free 0, starter around 50, pro around 150, enterprise around 670), the right shape for a freemium SaaS with a long tail of enterprise deals
- **Plan split** is free 40%, starter 30%, pro 25%, enterprise 5% unless the sentence says otherwise
- **Churn rate** is read from the sentence (`"20% churn"`) and applied exactly: 20% of 5,000 users is 1,000 churned users. A rate per period ("20% monthly churn") is refused; see [Reading a sentence](../generation/interpretation.md)
- **Subscription status** follows the user: every subscription of a churned user is `cancelled`, and no other subscription is. The rest are active, paused or trialing
- **Billing cycle** is monthly 35% / annual 65% unless the sentence names one (`"monthly subscriptions"` makes every subscription monthly)

## Quick start

```python
import misata

# Basic SaaS dataset
tables = misata.generate("A SaaS company with 5k users", rows=5000, seed=42)

# Check coherence: no active subscription belongs to a churned user
merged = tables["subscriptions"].merge(tables["users"], on="user_id")
assert not ((merged["status"] == "active") & merged["churned"]).any()

# MRR breakdown by plan
print(tables["subscriptions"].groupby("plan")["mrr"].describe())
```

## Common use cases

- **Seed a billing test database**: get `users` and `subscriptions` tables pre-joined with realistic MRR values before your billing engine ships
- **Train a churn prediction model**: generate balanced training data with controllable churn rates (e.g. `"40% churn"`) without touching production data
- **BI dashboard development**: build Looker or Metabase dashboards on realistic MRR time series before your product has enough real data
- **Load testing a subscription API**: generate 100k users and subscriptions with valid FK relationships to test pagination and filter endpoints
- **Demos without customer data**: generate a believable SaaS account base from a schema, so no real customer appears in a sales demo
- **Pytest fixtures**: mark a test `@pytest.mark.misata(story="A SaaS company with 500 users", rows=500)` and take the `misata_tables` fixture for SaaS tables without database setup

## Advanced: narrative growth curves

The most powerful SaaS feature is outcome curves, you describe a revenue narrative and Misata generates row-level data that rolls up to your specified monthly totals. The `subscriptions.mrr` column supports monthly anchors, quarterly patterns, multipliers, and named events.

```python
tables = misata.generate(
    "SaaS startup: MRR $50k in January, Q3 slump, doubled by year end",
    rows=5000,
    seed=42,
)
# Monthly MRR matches the described narrative
monthly = tables["subscriptions"].groupby(
    tables["subscriptions"]["start_date"].dt.to_period("M")
)["mrr"].sum()
print(monthly)
```

## Advanced: locale-aware generation

Misata detects locale from the story and applies the right currency, name format, and regional distributions:

```python
# German SaaS: "German" selects the de_DE locale
tables = misata.generate("A German SaaS company with 2000 users", rows=2000)

# No locale covers several regions: "global" is reported as not understood and
# names follow the default locale
tables = misata.generate("A global SaaS with 10k users", rows=10_000)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "A SaaS company with 5k users",
    min_quality_score=85,   # retries until FidelityChecker score >= 85
    smart_correlations=True,  # infers correlations between related numeric columns of a table
    rows=5000,
    seed=42,
)
```

## Export to database

```python
import misata

schema = misata.parse("A SaaS with 10k users", rows=10_000)
schema.seed = 42

# Seed a database directly (any SQLAlchemy URL, such as
# postgresql://user:pass@localhost/testdb)
misata.seed_database(schema, "sqlite:///saas_test.db", create=True)

# Or export to Parquet
tables = misata.generate_from_schema(schema)
misata.experimental.to_parquet(tables, output_dir="./saas_data/")
```

## Related guides

- [Narrative Patterns](../guides/narrative-patterns.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
- [Column Correlations](../guides/correlations.md)
