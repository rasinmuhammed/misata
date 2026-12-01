---
title: "Generate EdTech Synthetic Data in Python"
description: Generate realistic EdTech synthetic datasets in Python, instructors, courses, students, enrollments, and quiz attempts with back-to-school seasonality, completion rate distributions, and referential integrity. No real student data required.
---

# Generate EdTech Synthetic Data in Python

EdTech platforms have a distinctive data model: instructors create courses, students enroll and progress at non-uniform rates, and quiz scores cluster toward passing. Misata generates a five-table EdTech dataset, instructors, courses, students, enrollments, and quiz attempts, with no orphaned foreign keys, and a completion date, full progress and a certificate only on enrollments that were completed.

```python
import misata

tables = misata.generate(
    "An edtech platform with 5k students and 200 courses",
    rows=5000,
    seed=42,
)
print(list(tables.keys()))   # ['instructors', 'courses', 'students', 'enrollments', 'quiz_attempts']
print(tables["enrollments"][["progress_pct", "certificate_issued"]].describe())
```

## What Misata generates

Five tables: `instructors` → `courses` → `enrollments` (linking students to courses) → `quiz_attempts`. Every enrollment references a real student and course; every quiz attempt references a real enrollment.

### Tables and columns

| Table | Columns |
|:--|:--|
| `students` | `student_id`, `first_name`, `last_name`, `email`, `country`, `signup_date`, `is_premium`, `total_courses_enrolled` |
| `enrollments` | `enrollment_id`, `student_id`, `course_id`, `enrolled_at`, `status`, `progress_pct`, `completed_at`, `certificate_issued`, `rating_given` |
| `quiz_attempts` | `attempt_id`, `enrollment_id`, `quiz_number`, `score_pct`, `passed`, `time_taken_minutes`, `attempted_at` |
| `instructors` | `instructor_id`, `first_name`, `last_name`, `email`, `expertise`, `rating`, `total_courses`, `joined_date` |
| `courses` | `course_id`, `instructor_id`, `title`, `category`, `level`, `price`, `duration_hours`, `num_lessons`, `rating`, `enrolled_count`, `is_free`, `published_at` |

### Realistic distributions

- **Enrollment `status`** is completed 41%, active 39%, dropped 12%, paused 8%; `completed_at` falls one week to a year after `enrolled_at` and is empty on about 60% of enrollments, as is `rating_given`
- **`progress_pct`** follows `status`: 100 on every completed enrollment, short of 100 on every other, with a median near 58% for active and paused learners and near 25% for those who dropped out; `certificate_issued` is true on about 85% of completed enrollments and on no other
- **`score_pct`** clusters toward passing (half of attempts score 55–81) with a fail tail; `passed` is true on about 72% of attempts
- **Course `price`** is lognormal with a median near $31; `is_free` flags about 14% of courses
- **`level`** is beginner 38%, intermediate 37%, advanced 18%, all_levels 7%

## Quick start

```python
import misata

tables = misata.generate(
    "An edtech platform with 5k students and programming courses",
    rows=5000,
    seed=42,
)

# Enrollments per month
import pandas as pd
enrollments = tables["enrollments"].copy()
enrollments["month"] = pd.to_datetime(enrollments["enrolled_at"]).dt.month
print(enrollments.groupby("month").size())

# Certificate issuance rate among completions; nobody else holds a certificate
completed = tables["enrollments"]["status"] == "completed"
cert_rate = tables["enrollments"].loc[completed, "certificate_issued"].mean()
print(f"Certificate issuance rate: {cert_rate:.1%}")
assert not tables["enrollments"].loc[~completed, "certificate_issued"].any()
assert (tables["enrollments"].loc[completed, "progress_pct"] == 100).all()

# Quiz pass rate by course level
merged = tables["quiz_attempts"].merge(
    tables["enrollments"].merge(tables["courses"][["course_id", "level"]], on="course_id"),
    on="enrollment_id"
)
print(merged.groupby("level")["passed"].mean())
```

## Common use cases

- **LMS platform development**: seed a test database with instructors, courses, and enrollment histories before your platform has real users
- **Learning analytics dashboards**: build completion rate, dropout analysis, and learner progress reports on realistic enrollment data
- **Recommendation engine training**: use enrollment and quiz score histories to prototype course recommendation models
- **Revenue and subscription analytics**: test cohort revenue, course monetization, and refund rate calculations before real sales data exists
- **Adaptive learning system testing**: validate quiz difficulty adaptation logic against thousands of attempts with varied score distributions
- **Integrations without student records**: test vendor integrations against a generated student body instead of real records

## Advanced: locale-aware generation

```python
# Indian edtech: "Indian" selects the hi_IN locale for student names
tables = misata.generate("Indian edtech platform with 5k students and courses", rows=5000)

# No locale covers several countries: "Global" is reported as not understood
# and names follow the default locale
tables = misata.generate("Global online learning platform with 10k students", rows=10_000)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "EdTech platform with 5k students",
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
