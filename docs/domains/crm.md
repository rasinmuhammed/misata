---
title: "Generate CRM Synthetic Data in Python"
description: Generate realistic CRM synthetic datasets in Python, companies, contacts, deals, and activities with accurate B2B pipeline stage distributions, lognormal deal values, and sales activity mixes. No real customer data required.
---

# Generate CRM Synthetic Data in Python

CRM data is the backbone of every B2B sales tool, but it's also sensitive, and real pipeline data is never available early in development. Misata generates a four-table CRM dataset: companies, contacts, deals, and activities. Deal amounts are lognormally distributed with a median around $13k and a long enterprise tail (the shape of real B2B pipelines), and activity types mirror actual sales rep behavior: email 28%, call 22%, meeting 17%, demo 12%.

Every deal references a valid contact and company, and every activity a valid deal. A deal's contact works at the deal's company, and every company has at least one contact, so `deals.company_id` and the contact's `company_id` agree on every row. A contact's `last_activity_at` follows its `created_at`, and a deal's `close_date` falls one week to six months after the deal was created, never past the data's last day.

```python
import misata

tables = misata.generate("A B2B CRM with 500 companies and a sales pipeline", rows=500, seed=42)
print(list(tables.keys()))   # ['companies', 'contacts', 'deals', 'activities']
print(tables["deals"].groupby("stage")["amount"].describe())
```

## What Misata generates

Four tables: `companies` → `contacts` and `deals` (deals also linked to contacts), and `activities` (linked to deals). Full referential integrity throughout.

### Tables and columns

| Table | Columns |
|:--|:--|
| `companies` | `company_id`, `name`, `industry`, `size`, `country`, `website`, `annual_revenue`, `created_at` |
| `contacts` | `contact_id`, `company_id`, `first_name`, `last_name`, `email`, `job_title`, `phone`, `lead_source`, `lifecycle_stage`, `created_at`, `last_activity_at` |
| `deals` | `deal_id`, `company_id`, `contact_id`, `name`, `stage`, `amount`, `probability`, `created_at`, `close_date`, `owner` |
| `activities` | `activity_id`, `deal_id`, `type`, `outcome`, `duration_minutes`, `notes`, `occurred_at` |

### Realistic distributions

- **`amount`** lognormal, ~$13k median, from $500 to a long tail of multi-million enterprise deals
- **`stage`:** closed_won 23%, prospecting 22%, qualification 17%, proposal 15%, closed_lost 12%, negotiation 12%
- **Activity `type`:** email 28%, call 22%, meeting 17%, demo 12%, follow_up 10%, proposal_sent 8%, note 4%
- **`probability`** is a beta-distributed score around 0.5, drawn independently of `stage`
- **`lead_source`** varies across organic search, referral, paid search, social, email, event, direct and partner channels
- **`annual_revenue`** lognormal, from $50k to hundreds of millions, median around $770k

## Quick start

```python
import misata

tables = misata.generate(
    "B2B CRM with 500 companies and a sales pipeline",
    rows=500,
    seed=42,
)

# Pipeline value by stage
print(tables["deals"].groupby("stage")["amount"].agg(["count", "sum", "mean"]))

# Activity volume by type
print(tables["activities"]["type"].value_counts())

# Win rate
closed = tables["deals"][tables["deals"]["stage"] == "closed_won"]
print(f"Win rate: {len(closed)/len(tables['deals']):.1%}")

# A deal's contact works at the deal's company
deals = tables["deals"].merge(tables["contacts"][["contact_id", "company_id"]],
                              on="contact_id", suffixes=("", "_of_contact"))
assert (deals["company_id"] == deals["company_id_of_contact"]).all()
```

## Common use cases

- **CRM platform demos**: populate a demo environment with realistic accounts, contacts, and pipeline data so prospects see a lived-in product
- **Lead scoring model training**: generate thousands of contacts with source, title, and deal outcomes to train and evaluate propensity models
- **Revenue forecasting prototypes**: build weighted pipeline models against deals with stages, amounts and probability scores before connecting real data
- **CRM migration testing**: validate ETL scripts and field mappings against a full relational dataset before touching production records
- **Sales analytics dashboards**: build conversion rate, activity cadence, and pipeline velocity reports on realistic CRM data
- **Integration QA**: test webhooks, sync jobs, and API integrations against realistic email formats, phone numbers, and company sizes

## Advanced: locale-aware generation

```python
# German B2B: "German" selects the de_DE locale for contact names
tables = misata.generate("German B2B CRM with 500 companies", rows=500)

# American enterprise: "American" selects the en_US locale
tables = misata.generate("American enterprise software CRM with 300 companies", rows=300)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "B2B CRM with 500 companies",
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
