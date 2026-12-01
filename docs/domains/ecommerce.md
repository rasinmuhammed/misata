---
title: "Generate Ecommerce Synthetic Data in Python"
description: Generate realistic ecommerce synthetic datasets in Python, customers, products, orders, and order items with correct FK relationships, temporal coherence, and Black Friday curves. No training data required.
---

# Generate Ecommerce Synthetic Data in Python

Ecommerce data is inherently relational: customers place orders, orders contain items, items reference products. If you generate these tables independently you get orphaned foreign keys, negative delivery times, and order amounts that don't match line-item totals. Misata generates a fully wired ecommerce dataset, customers, products and orders, where every FK relationship is valid, and order amounts follow a long-tailed distribution.

Whether you're building a Shopify analytics tool, training a product recommendation model, or demoing a warehouse management system, you can have a realistic ecommerce dataset running in under 10 seconds.

```python
import misata

tables = misata.generate("An ecommerce store with 10k customers", rows=10_000, seed=42)
print(list(tables.keys()))   # ['customers', 'products', 'orders']
print(tables["orders"][["amount", "status", "order_date"]].describe())
```

## What Misata generates

The sentence above builds three tables with complete referential integrity: every order references a real customer and a real product. Check `list(tables)` for the sentence you use.

### Tables and columns

| Table | Columns |
|:--|:--|
| `customers` | `customer_id`, `email`, `name`, `signup_date`, `country` |
| `products` | `product_id`, `name`, `category`, `price`, `stock_count`, `rating` |
| `orders` | `order_id`, `customer_id`, `product_id`, `quantity`, `order_date`, `amount`, `status`, `payment_method` |

### Realistic distributions

- **Order status** is completed 72%, shipped 12%, pending 8%, returned 5%, cancelled 3%
- **Order amounts** have a median near $88, with a long right tail
- **Every order references a real customer and a real product**, and `quantity` and `amount` are positive

## Quick start

```python
import misata

tables = misata.generate(
    "Ecommerce store with 10k customers and 50k orders",
    rows=10_000,
    seed=42,
)

# Every order references a real customer
assert tables["orders"]["customer_id"].isin(tables["customers"]["customer_id"]).all()

# Revenue by category via the orders-to-products join
orders = tables["orders"].merge(tables["products"], on="product_id")
print(orders.groupby("category")["amount"].sum().sort_values(ascending=False))
```

## Common use cases

- **Product recommendation ML**: generate customer purchase histories with realistic category affinities for training collaborative filtering models
- **Shopify analytics development**: build revenue dashboards, cohort analyses, and funnel reports before your store has enough real sales
- **Warehouse / fulfillment system testing**: validate shipment tracking logic against thousands of orders in all status states
- **Fraud detection training data**: combine with `anomaly_rate` to inject outlier transactions for classifier training
- **A/B test simulation**: generate two cohorts with different discount rates and measure the impact on order volume
- **Exports with no real customers**: share a generated customer base with vendors and analysts instead of real customer records

## Advanced: seasonal narrative curves

Ecommerce revenue is highly seasonal, Black Friday, Christmas, and post-holiday slumps are the defining patterns. Misata extracts these from your story and generates row-level data that rolls up to your target monthly revenue.

```python
tables = misata.generate(
    "Ecommerce store with 10k customers: "
    "Black Friday spike, revenue from $500k to $2M",
    rows=10_000,
    seed=42,
)

# Monthly revenue follows the narrative
monthly_revenue = tables["orders"].groupby(
    tables["orders"]["order_date"].dt.to_period("M")
)["amount"].sum()
print(monthly_revenue)
```

## Advanced: locale-aware generation

```python
# Brazilian ecommerce: Portuguese names, customers in Brazil
tables = misata.generate("Brazilian ecommerce store with 5k customers", rows=5000)

# UK ecommerce: "UK" selects the en_GB locale
tables = misata.generate("UK online shop with 3k customers", rows=3000)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Ecommerce store with 10k customers",
    min_quality_score=85,
    smart_correlations=True,  # infers correlations between related numeric columns of a table
    rows=10_000,
    seed=42,
)
```

## Export and seed

```python
# Seed a test database from the same story (any SQLAlchemy URL, such as
# postgresql://user:pass@localhost/shop_test)
schema = misata.parse("Ecommerce store with 10k customers", rows=10_000)
schema.seed = 42
misata.seed_database(schema, "sqlite:///shop_test.db", create=True)

# Export to Parquet, one file per table
misata.experimental.to_parquet(tables, output_dir="./ecommerce_data/")
```

## Related guides

- [Narrative Patterns](../guides/narrative-patterns.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Anomaly Injection](../guides/anomaly-injection.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
