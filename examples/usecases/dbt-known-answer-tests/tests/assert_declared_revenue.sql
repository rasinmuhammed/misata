-- Written by `misata dbt-known-answer` from misata.yaml; regenerate it rather than editing it.
-- Known answer: fct_monthly_revenue.revenue per month
-- equals the outcome curve declared on orders.amount, held in seed declared_revenue.
-- Each row returned is a month where the model disagrees with the declaration.
with expected as (
    select
        cast(month as date) as period,
        cast(revenue as {{ dbt.type_float() }}) as expected,
        cast(tolerance as {{ dbt.type_float() }}) as tolerance
    from {{ ref('declared_revenue') }}
),
observed as (
    select
        cast({{ dbt.date_trunc('month', 'month') }} as date) as period,
        sum(revenue) as observed
    from {{ ref('fct_monthly_revenue') }}
    group by 1
)
select expected.period, expected.expected, observed.observed
from expected
left join observed on observed.period = expected.period
where observed.observed is null
   or abs(observed.observed - expected.expected) > expected.tolerance
