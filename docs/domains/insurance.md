---
title: "Generate Insurance Synthetic Data in Python"
description: Generate realistic insurance synthetic datasets in Python, customers, policies, claims, and payments with actuarially accurate premium distributions, claim rates, and temporal coherence. No real policyholder data required or used.
---

# Generate Insurance Synthetic Data in Python

Insurance data is among the most sensitive and regulated data in any industry, GDPR, HIPAA, and state insurance regulations govern exactly who can access real policyholder records. Yet developers building insurtech platforms, actuaries prototyping pricing models, and data engineers testing claims pipelines all need realistic insurance data. Misata generates a four-table insurance dataset with lognormally distributed premiums, claims on roughly one policy in eight, and complete temporal coherence: a claim's `filed_at` always falls within its policy's active period, `resolved_at` follows `filed_at`, and a policy's `end_date`, when it has one, is one to five years after `start_date`.

```python
import misata

tables = misata.generate("An insurance company with 2k customers, auto and home policies, and claims", rows=2000, seed=42)
print(list(tables.keys()))   # ['customers', 'policies', 'claims', 'payments']
print(tables["claims"].groupby("status")["amount_claimed"].describe())
```

## What Misata generates

Four tables: `customers` → `policies` → `claims` and `payments` (both linked to policies). A claim's `amount_paid` is its `amount_claimed` times its `settlement_ratio`, and is set only on approved and settled claims.

### Tables and columns

| Table | Columns |
|:--|:--|
| `customers` | `customer_id`, `first_name`, `last_name`, `email`, `date_of_birth`, `gender`, `credit_score`, `state`, `customer_since` |
| `payments` | `payment_id`, `policy_id`, `amount`, `method`, `status`, `paid_at` |
| `policies` | `policy_id`, `customer_id`, `policy_type`, `status`, `premium_monthly`, `coverage_amount`, `deductible`, `risk_score`, `start_date`, `end_date` |
| `claims` | `claim_id`, `policy_id`, `claim_type`, `status`, `amount_claimed`, `settlement_ratio`, `amount_paid`, `is_fraudulent`, `filed_at`, `resolved_at` |

### Realistic distributions

- **`premium_monthly`** lognormal, median near $190 a month, from $20 to $2,000
- **`policy_type`:** auto 31%, home 26%, life 19%, health 13%, renters 6%, umbrella 3%, business 2%
- **Claim volume** is 18 claims per 100 policies, falling on roughly one policy in eight
- **`filed_at`** always falls within the policy's active `start_date` → `end_date` window
- **`coverage_amount`** lognormal, median near $270k, drawn independently of the premium
- **`credit_score`** normally distributed around 680, the realistic consumer credit distribution

## Quick start

```python
import misata
import pandas as pd

tables = misata.generate(
    "Personal lines insurance company with auto, home, and life policies",
    rows=2000,
    seed=42,
)

# Claim rate by policy type
policies = tables["policies"]
claims = tables["claims"]
claim_policies = set(claims["policy_id"])
policies["has_claim"] = policies["policy_id"].isin(claim_policies)
print(policies.groupby("policy_type")["has_claim"].mean())

# Average claim amount by status
print(claims.groupby("status")["amount_claimed"].mean())

# Payment method mix
print(tables["payments"]["method"].value_counts(normalize=True))
```

## Common use cases

- **Fraud detection models**: generate labeled claims with realistic amounts, timing, and status patterns to train anomaly classifiers
- **Underwriting algorithm validation**: test pricing models against customers with varied credit scores, ages, and states
- **Policy management system testing**: seed full policy lifecycles, issuance, renewal, lapse, cancellation, with correct date semantics
- **Actuarial analysis prototypes**: build loss ratio, combined ratio, and claims frequency dashboards before connecting to real policy data
- **Billing system QA**: test payment processing, reminder workflows, and lapse detection against payments with varied methods and statuses
- **Regulatory compliance testing**: validate data masking and anonymization pipelines against realistic PII-containing insurance records

## Advanced: locale-aware generation

```python
# American insurer: "American" selects the en_US locale
tables = misata.generate("American personal lines insurance with auto and home policies", rows=2000)

# UK insurer: "UK" selects the en_GB locale
tables = misata.generate("UK insurance company with 1k customers and auto and home policies", rows=1000)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Insurance company with 2k customers",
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
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
