---
title: "Generate HR & Workforce Synthetic Data in Python"
description: Generate realistic HR synthetic datasets in Python, employees, departments, payroll, salary distributions, and tenure coherence. No real employee data required or used.
---

# Generate HR and Workforce Synthetic Data in Python

HR data is deeply sensitive, employee salaries, personal dates of birth, and compensation details are among the most protected data in any organisation. But HR analytics tools, payroll system integrations, workforce planning models, and people analytics dashboards all need realistic employee data to develop against. Misata generates a coherent HR synthetic dataset: departments with realistic headcounts, employees whose salaries rise with their role, and payroll records that start at each employee's hire date and where `net_pay` is mathematically consistent with `gross_pay` and the `tax_withheld` amount.

The temporal coherence rules are the key differentiator: every employee's `hire_date` is at least 18 years after their `date_of_birth`, never in the future, and `tenure_years` is derived directly from `hire_date`, not from a separate random distribution that could produce impossible values like negative tenure.

```python
import misata

tables = misata.generate("A tech company with 1000 employees and 4 departments", rows=1000, seed=42)
print(list(tables.keys()))   # ['departments', 'employees', 'payroll']
print(tables["employees"][["salary", "tenure_years", "performance_score"]].describe())
```

## What Misata generates

Three tables: `departments` → `employees` → `payroll`. Every employee belongs to a department; every payroll record belongs to an employee, and every employee has at least one payroll record, none dated before their hire. Salary follows role, and tenure follows the hire date, on every row.

### Tables and columns

| Table | Columns |
|:--|:--|
| `departments` | `department_id`, `name`, `headcount_budget`, `location` |
| `employees` | `employee_id`, `first_name`, `last_name`, `email`, `date_of_birth`, `department_id`, `role`, `salary`, `hire_date`, `tenure_years`, `status`, `performance_score` |
| `payroll` | `payroll_id`, `employee_id`, `period_start`, `gross_pay`, `tax_rate`, `tax_withheld`, `net_pay`, `pay_type` |

### Realistic distributions

- **Salary by `role`** (medians): Individual Contributor ~$59k, Senior IC ~$91k, Manager ~$109k, Staff ~$130k, Director ~$154k, VP ~$202k, C-Level ~$378k
- **`tax_rate`** is the effective withholding rate, beta-distributed between 18% and 40% and most often near 25%, not uniform, not a fixed percentage; **`tax_withheld`** is that share of `gross_pay`, in currency, to the cent
- **`tenure_years`** is the years from `hire_date` to the end of the data, capped at 40; no employee has negative or impossible tenure
- **Age coherence:** `hire_date` is always ≥18 years after `date_of_birth`, and never in the future
- **`net_pay`** = `gross_pay − tax_withheld`, mathematically enforced on every row
- **Pay starts at hire:** no payroll record's `period_start` is before its employee's `hire_date`, and every employee has at least one record; the certificate `misata.attest` writes checks both

## Quick start

```python
import misata

tables = misata.generate(
    "A tech company with 1000 employees, payroll, engineering and sales departments",
    rows=1000,
    seed=42,
)

# Verify age coherence: no employees hired before age 18
import pandas as pd
employees = tables["employees"].copy()
employees["hire_date"] = pd.to_datetime(employees["hire_date"])
employees["date_of_birth"] = pd.to_datetime(employees["date_of_birth"])
employees["age_at_hire"] = (employees["hire_date"] - employees["date_of_birth"]).dt.days / 365
assert (employees["age_at_hire"] >= 18).all()

# Salary distribution by role
print(employees.groupby("role")["salary"].describe())
```

## Common use cases

- **People analytics platform development**: build attrition dashboards, salary band analyses, and diversity reports on realistic employee data before your HRIS is connected
- **Payroll system integration testing**: validate your payroll calculation engine against thousands of employees with varied tax rates and pay types
- **HR reporting without employee records**: give vendors and demo audiences a generated workforce instead of real employee exports
- **Workforce planning model training**: generate historical headcount and attrition data across departments to train staffing prediction models
- **Compensation benchmarking tools**: build salary comparison features against synthetic market data without licensing real salary surveys
- **Applicant tracking system (ATS) load testing**: generate realistic employee databases with department hierarchies for performance testing

## Advanced: locale-aware generation

```python
# Indian company: "Indian" selects the hi_IN locale
tables = misata.generate("Indian software services company with 500 employees", rows=500)

# German company: "German" selects the de_DE locale
tables = misata.generate("German manufacturing company with 800 employees", rows=800)

# UK workforce: "UK" and "GBP" select the en_GB locale
tables = misata.generate("UK technology company with 300 employees, GBP payroll", rows=300)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Tech company with 1000 employees",
    min_quality_score=85,
    smart_correlations=True,  # infers correlations between related numeric columns of a table
    rows=1000,
    seed=42,
)
```

## Formula consistency

Payroll records use formula columns, `net_pay` is not independently sampled but derived:

```python
# Every row satisfies: tax_withheld = gross_pay * tax_rate and net_pay = gross_pay - tax_withheld
payroll = tables["payroll"]
assert (abs(payroll["tax_withheld"] - payroll["gross_pay"] * payroll["tax_rate"]) < 0.01).all()
assert (abs(payroll["net_pay"] - (payroll["gross_pay"] - payroll["tax_withheld"])) < 0.01).all()
```

## Related guides

- [Column Correlations](../guides/correlations.md)
- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Localisation](../localisation.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
