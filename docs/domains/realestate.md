---
title: "Generate Real Estate Synthetic Data in Python"
description: Generate realistic real estate synthetic datasets in Python, agents, properties, and transactions with lognormal home price distributions, realistic days-on-market, and referential integrity. No real MLS data required.
---

# Generate Real Estate Synthetic Data in Python

Real estate data has patterns that random generation misses: home prices follow a lognormal distribution with a heavy right tail (the $1M+ tier), days-on-market is lognormal with a median around three weeks, and agent ratings cluster toward 4–5 stars due to platform selection effects. Misata generates a three-table real estate dataset, agents, properties, and transactions, where these distributions are built in and FK relationships are always valid.

```python
import misata

tables = misata.generate("A real estate agency with 500 properties and 50 agents", rows=500, seed=42)
print(list(tables.keys()))   # ['agents', 'properties', 'transactions']
print(tables["properties"][["list_price", "bedrooms", "sqft"]].describe())
```

## What Misata generates

Three tables: `agents` (who manage listings), `properties` (listed inventory), and `transactions` (closed sales). Every property references a valid agent; every transaction references a valid property.

### Tables and columns

| Table | Columns |
|:--|:--|
| `agents` | `agent_id`, `first_name`, `last_name`, `email`, `years_experience`, `rating`, `total_sales`, `agency` |
| `properties` | `property_id`, `agent_id`, `property_type`, `bedrooms`, `bathrooms`, `sqft`, `list_price`, `city`, `state`, `listed_date`, `status` |
| `transactions` | `transaction_id`, `property_id`, `sale_price`, `days_on_market`, `close_date`, `commission_pct`, `financing_type` |

### Realistic distributions

- **`list_price`** lognormal with a US-like median ~$415k, realistic heavy right tail for luxury properties
- **`days_on_market`** lognormal with median ~21 days, fast movers and long-stale listings both present
- **Agent ratings** beta-distributed toward 4–5 stars, reflecting real platform rating dynamics
- **Listing `status`:** sold 53%, active 22%, pending 11%, withdrawn 10%, expired 4%; a sale's `close_date` is never before the listing's `listed_date`
- **`sqft`** lognormal, median near 2,000; it is drawn independently of `list_price`
- **`commission_pct`** clusters around 3.3%, between 2.2% and 4%

## Quick start

```python
import misata

tables = misata.generate("A real estate agency with 500 properties and 50 agents", rows=500, seed=42)

# Price distribution
print(tables["properties"]["list_price"].describe())
# Listing status breakdown
print(tables["properties"]["status"].value_counts())
# Commission revenue
transactions = tables["transactions"]
transactions["commission"] = transactions["sale_price"] * transactions["commission_pct"]
print(f"Total commission revenue: ${transactions['commission'].sum():,.0f}")
```

## Common use cases

- **MLS / property search platform development**: seed a test database with listings across price tiers and bedroom counts for search, filter, and sort testing
- **AVMs (automated valuation models)**: generate training data with realistic price, sqft, bedrooms, and location features for regression model development
- **Agent performance analytics**: build conversion rate, average days-on-market, and commission dashboards on realistic agent histories
- **CRM for real estate agents**: test lead management and listing pipeline workflows with realistic property and transaction data
- **Proptech demo environments**: replace real MLS data exports with synthetic equivalents for vendor demos and investor presentations
- **Market report generation**: validate report templates and calculations against a full year of synthetic transaction data

## Advanced: market cycle narrative

```python
tables = misata.generate(
    "Real estate market with sales strong in Q2, Q3 dip",
    rows=1000,
    seed=42,
)
```

## Advanced: locale-aware generation

```python
# UK agency: "UK" and "London" select the en_GB locale for people's names;
# property cities and states come from the template's list, which is mostly US cities
tables = misata.generate("UK real estate agency with 300 properties in London and Manchester", rows=300)

# Australian agency: no locale covers Australia, so "Australian" is reported as not
# understood and names and places follow the template's US defaults
tables = misata.generate("Australian real estate agency with 400 properties", rows=400)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Real estate market with 500 listings",
    min_quality_score=85,
    smart_correlations=True,  # infers correlations between related numeric columns of a table
    rows=500,
    seed=42,
)
```

## Related guides

- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Column Correlations](../guides/correlations.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
