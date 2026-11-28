---
title: "Generate Pharma & Clinical Research Synthetic Data in Python"
description: Generate realistic pharma and clinical research synthetic datasets in Python: clients, employees, research projects by trial phase, and timesheets that reconcile to project totals. No real trial or patient data required or used.
---

# Generate Pharma and Clinical Research Synthetic Data in Python

Pharmaceutical and clinical research data is among the most regulated in any industry, FDA 21 CFR Part 11, ICH E6 GCP, and HIPAA govern how trial data is stored, accessed, and shared. Yet research informatics teams, clinical data management (CDM) software developers, and healthcare IT vendors all need realistic trial data to develop against. Misata generates a four-table pharma synthetic dataset shaped like a contract research organisation: clients, employees, research projects by trial phase, and billable timesheets, with project totals that add up from the timesheets and no real patient or researcher records involved.

```python
import misata

tables = misata.generate("A pharma research company with 200 employees and clinical trials", rows=200, seed=42)
print(list(tables.keys()))   # ['clients', 'employees', 'research_projects', 'timesheets']
print(tables["research_projects"][["phase", "status", "total_hours", "revenue_usd"]])
```

## What Misata generates

Four tables: `clients` (the sponsors who commission work), `employees` (staff with a role and an hourly rate), `research_projects` (one per client engagement, in a trial phase) and `timesheets` (hours an employee logged on a project). Every project references a valid client, and every timesheet an employee and a project. With `rows=200` the model has 3 clients, 200 employees, 2 projects and 200 timesheets; the table sizes scale with `rows`, and `employees` follows a stated "200 employees".

### Tables and columns

| Table | Key columns |
|:--|:--|
| `clients` | `client_id`, `company`, `country` |
| `employees` | `employee_id`, `name`, `role`, `hire_date`, `hourly_rate` |
| `research_projects` | `project_id`, `client_id`, `project_name`, `phase`, `start_date`, `status`, `total_hours`, `revenue_usd` |
| `timesheets` | `entry_id`, `employee_id`, `project_id`, `date`, `hours`, `billed_usd` |

### What is declared

- **Phase and status** are categorical: Phase I 30%, Phase II 30%, Phase III 25%, Phase IV 15%; planning 10%, active 50%, completed 30%, on-hold 10%. There is no per-phase success rate or participant count, and no trial table.
- **Roles** are Research Associate 35%, Clinical Scientist 25%, Biostatistician 15%, Project Manager 15% and Regulatory Affairs 10%.
- **Hourly rates** are normal around 95 (standard deviation 30), between 45 and 250.
- **Timesheet hours** are normal around 7.5 per entry, between 0.5 and 12, and no employee logs more than 24 hours in a day.
- **Billing reconciles.** `billed_usd` is `hours` times the employee's `hourly_rate`, and a project's `total_hours` and `revenue_usd` are the sums of its timesheets. A timesheet date falls within 540 days of its project's start date.

## Quick start

```python
import misata

tables = misata.generate(
    "A pharma company with 200 employees, oncology and rare disease projects",
    rows=200,
    seed=42,
)

# Projects by phase
print(tables["research_projects"]["phase"].value_counts())

# Hours logged by role
by_role = tables["timesheets"].merge(tables["employees"], on="employee_id")
print(by_role.groupby("role")["hours"].sum())
```

## Common use cases

- **Electronic lab notebook (ELN) system testing**: seed employee records, project assignments, and timesheet data for workflow and access control testing
- **Clinical data management (CDM) platform development**: build project registration, protocol management, and data entry validation on realistic project records
- **Research resource planning tools**: generate employee-project allocation data to develop capacity planning and burn rate analytics
- **Regulatory submission data pipeline testing**: validate data transformation and export pipelines against projects spread across trial phases
- **Grant management system development**: test billing, milestone reporting, and employee allocation features against synthetic project revenue
- **R&D analytics dashboards**: build pipeline stage, billing and resource utilization reports before connecting to real CTMS data

## Advanced: sizing from the sentence

```python
# The same four tables, sized by the sentence
tables = misata.generate("European pharma research company with 150 employees", rows=150)

# A sentence that states no count uses the row count you pass
tables = misata.generate("US oncology research company with clinical trials", rows=200)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Pharma company with 200 employees",
    min_quality_score=85,
    smart_correlations=True,
    rows=200,
    seed=42,
)
```

## Related guides

- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Validate](../validate.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
