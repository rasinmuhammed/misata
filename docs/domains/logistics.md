---
title: "Generate Logistics & Supply Chain Synthetic Data in Python"
description: Generate realistic logistics synthetic datasets in Python, drivers, vehicles, routes, and shipments with delivery time coherence, on-time rates, and fleet management distributions. No real fleet data required.
---

# Generate Logistics and Supply Chain Synthetic Data in Python

Logistics data connects physical assets, vehicles, drivers, and routes, with time-sensitive operations like shipments and deliveries. Building a fleet management system, training a route optimization model, or developing a supply chain analytics dashboard requires data where `delivered_at` is always after `shipped_at`, only shipped orders carry a ship time, and route distances follow the right distribution. Misata generates all of it in one call.

The logistics domain generates four interconnected tables: drivers assigned to vehicles, shipments assigned to routes and drivers, all with FK integrity and realistic temporal constraints. About 71% of shipments are delivered.

```python
import misata

tables = misata.generate("A logistics company with 200 drivers and 50k shipments", rows=1000, seed=42)
print(list(tables.keys()))   # ['drivers', 'vehicles', 'routes', 'shipments']
print(tables["shipments"][["status", "weight_kg"]].describe())
```

## What Misata generates

Four tables: `drivers` → `vehicles`, `routes`, `shipments` (which reference both routes and drivers). Every shipment has a valid driver and route reference; temporal columns are always coherent.

### Tables and columns

| Table | Columns |
|:--|:--|
| `drivers` | `driver_id`, `first_name`, `last_name`, `license_class`, `years_experience`, `status` |
| `routes` | `route_id`, `origin_city`, `destination_city`, `distance_km`, `estimated_hours` |
| `vehicles` | `vehicle_id`, `driver_id`, `vehicle_type`, `capacity_kg`, `year`, `status` |
| `shipments` | `shipment_id`, `driver_id`, `route_id`, `weight_kg`, `status`, `shipped_at`, `delivered_at`, `cost` |

### Realistic distributions

- **Shipment `status`:** delivered 71%, in_transit 15%, pending 7%, failed 3%, returned 3%; pending and failed shipments have no `shipped_at`, and only delivered ones have a `delivered_at`
- **`delivered_at`** is one to 21 days after `shipped_at`, enforced, not probabilistic
- **Route `distance_km`** lognormal, from about 300 to 5,000 km, with `estimated_hours` to match the distance
- **Driver `years_experience`** lognormal, median 9 years; `license_class` is C 40%, B 35%, A 25%
- **`vehicle_type`:** van, motorcycle, cargo_bike, truck and semi; `capacity_kg` follows the type: about 60 kg for a motorcycle, 150 kg for a cargo bike, a tonne for a van, eight tonnes for a truck and over twenty for a semi

## Quick start

```python
import misata
import pandas as pd

tables = misata.generate(
    "A logistics company with 300 drivers, a vehicle fleet and 10k shipments",
    rows=1000,
    seed=42,
)

# Verify temporal coherence
shipments = tables["shipments"].copy()
shipped = pd.to_datetime(shipments["shipped_at"])
delivered = pd.to_datetime(shipments["delivered_at"])
completed = shipments["status"] == "delivered"
assert (delivered[completed] >= shipped[completed]).all()

# Delivery rate
delivered_count = shipments[shipments["status"] == "delivered"].shape[0]
print(f"Delivered: {delivered_count/len(shipments):.1%}")
```

## Common use cases

- **Route optimization model training**: generate training data with distance, duration, cost, and driver experience for delivery optimization
- **Fleet management dashboard development**: build vehicle utilization, driver performance, and route efficiency dashboards before your telematics data is connected
- **Supply chain simulation**: test warehouse management logic against thousands of inbound and outbound shipments with realistic weight and timing distributions
- **Delivery SLA monitoring**: validate your alerting and escalation logic against shipments in all status states (pending, in transit, delivered, failed, returned)
- **Driver scoring algorithm testing**: generate driver histories with varied experience and delivery completion rates
- **Logistics ERP integration testing**: seed test databases with full driver-vehicle-route-shipment hierarchies for API validation

## Advanced: locale-aware generation

```python
# German logistics: "German" selects the de_DE locale
tables = misata.generate("German parcel delivery company with 200 drivers and routes", rows=1000)

# Indian logistics: Indian cities, INR pricing, mixed vehicle types
tables = misata.generate("Indian last-mile delivery company with 300 drivers", rows=1500)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Logistics company with 500 drivers",
    min_quality_score=85,
    smart_correlations=True,  # infers correlations between related numeric columns of a table
    rows=2000,
    seed=42,
)
```

## Related guides

- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Narrative Patterns](../guides/narrative-patterns.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Localisation](../localisation.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
