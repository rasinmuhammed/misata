---
title: "Generate Food Delivery Synthetic Data in Python"
description: Generate realistic food delivery synthetic datasets in Python, restaurants, customers, couriers, orders, and order items with delivery time coherence and cuisine distributions. No real order data required.
---

# Generate Food Delivery Synthetic Data in Python

Food delivery platforms have a five-entity data model: restaurants, customers, couriers, orders, and the individual items within each order. Misata generates all five tables in one call, with a `delivered_at` timestamp on every delivered order, exactly its `delivery_minutes` after `placed_at`, cuisine types drawn from realistic distributions, and order subtotals that are the sum of their line items.

The data is built for immediate use: no orphaned order_items, no orders pointing at non-existent restaurants, customers or couriers.

```python
import misata

tables = misata.generate(
    "A food delivery app with 500 restaurants, 2k customers, and 1k couriers",
    rows=2000,
    seed=42,
)
print(list(tables.keys()))   # ['restaurants', 'customers', 'couriers', 'orders', 'order_items']
print(tables["orders"][["subtotal", "delivery_fee", "tip_amount"]].describe())
```

## What Misata generates

Five tables: `restaurants`, `customers`, `couriers`, `orders` (linking all three) and `order_items` (line items per order). Complete referential integrity throughout.

### Tables and columns

| Table | Columns |
|:--|:--|
| `restaurants` | `restaurant_id`, `name`, `cuisine_type`, `city`, `rating`, `delivery_fee`, `min_order`, `avg_prep_minutes`, `is_active`, `joined_date` |
| `couriers` | `courier_id`, `first_name`, `last_name`, `vehicle_type`, `rating`, `total_deliveries`, `status`, `joined_date` |
| `customers` | `customer_id`, `first_name`, `last_name`, `email`, `city`, `signup_date`, `total_orders`, `is_premium` |
| `orders` | `order_id`, `customer_id`, `restaurant_id`, `courier_id`, `status`, `subtotal`, `delivery_fee`, `tip_rate`, `tip_amount`, `payment_method`, `placed_at`, `delivery_minutes`, `delivered_at`, `customer_rating` |
| `order_items` | `item_id`, `order_id`, `item_name`, `category`, `quantity`, `unit_price`, `line_total`, `special_instructions` |

### Realistic distributions

- **`delivered_at`** is set on delivered orders only: `placed_at` plus `delivery_minutes` (median ~38, 15 to 120), so it is always after `placed_at`, which the certificate `misata.attest` writes checks on every row. An order still preparing or in transit, cancelled or refunded has no `delivered_at`, `delivery_minutes` or `customer_rating`
- **`cuisine_type`** drawn from a realistic mix: indian, japanese, mexican, american, italian, mediterranean, chinese, korean and pizza
- **Delivery fees** lognormal, from $0.99 to $9.99, consistent with platform fee structures
- **Courier ratings** beta-distributed toward 4–5 stars
- **`subtotal`** is the sum of the order's `line_total`s (`quantity * unit_price`), and `tip_amount` is `subtotal * tip_rate`

## Quick start

```python
import misata
import pandas as pd

tables = misata.generate(
    "Food delivery app with 300 restaurants and 1k orders",
    rows=1000,
    seed=42,
)

# Average order value by cuisine
merged = tables["orders"].merge(tables["restaurants"][["restaurant_id", "cuisine_type"]], on="restaurant_id")
print(merged.groupby("cuisine_type")["subtotal"].mean().sort_values(ascending=False))

# Each subtotal is the sum of its line items
lines = tables["order_items"].groupby("order_id")["line_total"].sum()
orders = tables["orders"].set_index("order_id")
assert (orders["subtotal"] - lines.reindex(orders.index, fill_value=0)).abs().max() < 0.01

# Delivery time distribution of delivered orders, each delivered that many minutes after it was placed
delivered = tables["orders"][tables["orders"]["status"] == "delivered"]
print(pd.to_numeric(delivered["delivery_minutes"]).describe())
took = (delivered["delivered_at"] - delivered["placed_at"]).dt.total_seconds() / 60
assert (took == delivered["delivery_minutes"]).all()
```

## Common use cases

- **Delivery routing algorithm testing**: generate orders with restaurant locations and courier positions to validate dispatch and routing logic
- **Food tech platform development**: seed test databases with full order histories before your app has real restaurant partners
- **Demand forecasting models**: generate order volumes with hour-of-day and day-of-week patterns to train surge prediction models
- **Courier performance analytics**: build delivery time, rating, and completion rate dashboards on realistic courier histories
- **Restaurant analytics tools**: develop order volume, revenue, and rating trend reports before real restaurant data is available
- **Customer LTV and retention models**: generate customer order histories with realistic reorder rates and recency patterns

## Advanced: locale-aware generation

```python
# Indian food delivery: Indian cities and names
tables = misata.generate("Food delivery app in India with 200 restaurants in Mumbai and Delhi", rows=1000)

# UK platform: "UK" and "London" select the en_GB locale
tables = misata.generate("UK food delivery platform with 150 restaurants in London", rows=800)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Food delivery platform with 500 restaurants",
    min_quality_score=85,
    smart_correlations=True,
    rows=2000,
    seed=42,
)
```

## Related guides

- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Narrative Patterns](../guides/narrative-patterns.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
