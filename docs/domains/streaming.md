---
title: "Generate Streaming Platform Synthetic Data in Python"
description: Generate realistic streaming platform synthetic datasets in Python, subscribers, content, watch history, and ratings with churn coherence, completion rates, and content type distributions. No real viewer data required.
---

# Generate Streaming Platform Synthetic Data in Python

Streaming platform data has a critical coherence requirement: `churned_at` must be null for active subscribers and non-null for churned ones, and `is_churned` must match. Get this wrong and your churn prediction model trains on contaminated labels. Misata generates a four-table streaming dataset where `is_churned` and `churned_at` are always consistent, content types follow a realistic catalog mix (movies 41%, series 34%, shorts and documentaries 10% each, specials 5%), and about 61% of views are watched to completion.

```python
import misata

tables = misata.generate(
    "A Netflix-like streaming service with 10k subscribers and a content library",
    rows=10_000,
    seed=42,
)
print(list(tables.keys()))   # ['subscribers', 'content', 'watch_history', 'ratings']

# churned_at is null for all active subscribers
active = tables["subscribers"][~tables["subscribers"]["is_churned"]]
assert active["churned_at"].isna().all()
```

## What Misata generates

Four tables: `subscribers`, `content`, `watch_history` (linking subscribers to content), and `ratings`. Churn logic is coherent, content distribution is realistic, and viewing patterns match real streaming behavior.

### Tables and columns

| Table | Columns |
|:--|:--|
| `subscribers` | `subscriber_id`, `first_name`, `last_name`, `email`, `plan`, `country`, `signup_at`, `last_active_at`, `is_churned`, `churned_at` |
| `content` | `content_id`, `title`, `type`, `genre`, `language`, `release_year`, `duration_minutes`, `rating_mpaa`, `imdb_score`, `added_at` |
| `watch_history` | `history_id`, `subscriber_id`, `content_id`, `started_at`, `watch_duration_minutes`, `completed`, `device` |
| `ratings` | `rating_id`, `subscriber_id`, `content_id`, `stars`, `rated_at` |

### Realistic distributions

- **`churned_at` is null for active subscribers**: `is_churned` and `churned_at` are always consistent
- **Content `type`:** movie 41%, series 34%, short 10%, documentary 10%, special 5%, matching real platform catalog ratios
- **`completed`** is true on about 61% of views
- **`plan`:** standard 38%, premium 28%, basic 24%, family 10%
- **`device`:** smart_tv 38%, mobile 28%, desktop 18%, tablet 10%, console 6%, matching real streaming device splits
- **`churned_at`** falls 30 days to five years after `signup_at`, and `last_active_at` is never before `signup_at`

## Quick start

```python
import misata
import pandas as pd

tables = misata.generate(
    "A streaming service with 5k subscribers and a content library",
    rows=5000,
    seed=42,
)

# Churn rate
churn_rate = tables["subscribers"]["is_churned"].mean()
print(f"Churn rate: {churn_rate:.1%}")

# Watch completion by content type
merged = tables["watch_history"].merge(
    tables["content"][["content_id", "type"]], on="content_id"
)
print(merged.groupby("type")["completed"].mean())

# Plan distribution
print(tables["subscribers"]["plan"].value_counts(normalize=True))
```

## Common use cases

- **Recommendation model training**: use `watch_history` and `ratings` as the interaction matrix for collaborative filtering models before you have real viewing data
- **Churn prediction pipelines**: train models on subscriber engagement patterns (watch frequency, completion rates, last active date) against `is_churned` labels
- **Content performance analytics**: build watch time, completion rate, and rating dashboards by genre, type, and release year
- **A/B test framework validation**: generate subscriber cohorts with varied plan and country distributions to test experiment assignment pipelines
- **Personalization engine testing**: validate recommendation ranking logic and fallback strategies against a full content catalog
- **Subscriber lifecycle QA**: test onboarding, upgrade, downgrade, and cancellation workflows against subscribers with realistic join and churn patterns

## Advanced: locale-aware generation

```python
# Spanish streaming: "Spanish" selects the es_ES locale
tables = misata.generate("Spanish streaming platform with a content library", rows=5000)

# Korean streaming: "Korean" selects the ko_KR locale
tables = misata.generate("Korean streaming platform with drama and animation content", rows=5000)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Streaming platform with 10k subscribers",
    min_quality_score=85,
    smart_correlations=True,  # infers correlations between related numeric columns of a table
    rows=10_000,
    seed=42,
)
```

## Related guides

- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Narrative Patterns](../guides/narrative-patterns.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
