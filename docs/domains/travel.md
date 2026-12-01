---
title: "Generate Travel Synthetic Data in Python"
description: Generate realistic travel synthetic datasets in Python, users, hotels, flights, bookings, and reviews with temporal coherence, conditional cancellation reasons, and loyalty tier distributions. No real booking data required.
---

# Generate Travel Synthetic Data in Python

Travel platform data has subtle but critical coherence requirements: a trip's `travel_date` must come after it was booked, and `cancellation_reason` should only be populated for cancelled or refunded bookings, never for active or completed ones. Get any of these wrong and your analytics will look broken from the first query. Misata generates a five-table travel dataset where these invariants hold from the start, across users, hotels, flights, bookings, and reviews.

```python
import misata

tables = misata.generate(
    "A travel booking platform with 5k users, hotels, and flights",
    rows=5000,
    seed=42,
)
print(list(tables.keys()))   # ['users', 'hotels', 'flights', 'bookings', 'reviews']

# Cancellation reason is only set for cancelled and refunded bookings
ended = tables["bookings"]["status"].isin(["cancelled", "refunded"])
assert tables["bookings"].loc[~ended, "cancellation_reason"].isna().all()
print(tables["bookings"].loc[ended, "cancellation_reason"].value_counts(normalize=True))
```

## What Misata generates

Five tables: `users` → `bookings` → `reviews`, and the `hotels` and `flights` catalogues. A booking's `booking_type` says whether it is a hotel stay, a flight or a package; bookings do not reference a hotel or flight row. Users are distributed across loyalty tiers.

### Tables and columns

| Table | Columns |
|:--|:--|
| `users` | `user_id`, `first_name`, `last_name`, `email`, `phone`, `country`, `loyalty_tier`, `points_balance`, `signup_at` |
| `hotels` | `hotel_id`, `name`, `city`, `country`, `star_rating`, `price_per_night`, `review_score`, `total_rooms` |
| `flights` | `flight_id`, `origin`, `destination`, `airline`, `cabin`, `price`, `duration_minutes`, `departure_at`, `seats_total`, `seats_booked` |
| `bookings` | `booking_id`, `user_id`, `booking_type`, `status`, `total_price`, `currency`, `num_travelers`, `booked_at`, `travel_date`, `cancellation_reason` |
| `reviews` | `review_id`, `booking_id`, `rating`, `title`, `body`, `helpful_votes`, `posted_at` |

### Realistic distributions

- **`cancellation_reason` is null for bookings that were not cancelled or refunded**: conditional null enforced consistently
- **`travel_date`** falls one day to a year after `booked_at`
- **Hotel `star_rating`** is mostly 3 and 4 stars; `price_per_night` is lognormal (median near $140), drawn independently of the stars
- **Loyalty tier** follows a realistic pyramid: bronze 55%, silver 28%, gold 12%, platinum 5%
- **Review ratings** slightly right-skewed with a realistic 1-star tail

## Quick start

```python
import misata
import pandas as pd

tables = misata.generate(
    "A travel platform with 3k users, hotels, and flights",
    rows=3000,
    seed=42,
)

# Hotel price by star rating
print(tables["hotels"].groupby("star_rating")["price_per_night"].describe())

# Booking status distribution
print(tables["bookings"]["status"].value_counts(normalize=True))

# Average review by loyalty tier
merged = tables["reviews"].merge(
    tables["bookings"][["booking_id", "user_id"]], on="booking_id"
).merge(
    tables["users"][["user_id", "loyalty_tier"]], on="user_id"
)
print(merged.groupby("loyalty_tier")["rating"].mean())
```

## Common use cases

- **Hotel recommendation engine development**: use booking history, star ratings, and review scores to build and evaluate hotel ranking models
- **Cancellation prediction models**: train classifiers on bookings with status, total_price, loyalty_tier, and lead time to predict cancellation likelihood
- **Dynamic pricing prototype**: test pricing algorithms against flights and hotels with realistic base price distributions
- **Booking flow QA**: validate end-to-end booking, modification, and cancellation workflows against data with correct date semantics and status transitions
- **Customer support tooling**: test support dashboards with realistic booking histories, cancellation reasons, and review text
- **Loyalty program analytics**: analyse tier upgrade patterns and booking frequency across a realistic loyalty tier distribution

## Advanced: locale-aware generation

```python
# Japanese travel platform: "Japanese" selects the ja_JP locale
tables = misata.generate("Japanese travel platform with flights and hotels", rows=2000)

# French OTA: "French" selects the fr_FR locale
tables = misata.generate("French travel agency with flights and hotels", rows=3000)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Travel platform with 5k users",
    min_quality_score=85,
    smart_correlations=True,  # infers correlations between related numeric columns of a table
    rows=5000,
    seed=42,
)
```

## Related guides

- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Narrative Patterns](../guides/narrative-patterns.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
