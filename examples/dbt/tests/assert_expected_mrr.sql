-- Written by `misata dbt-known-answer` from misata.yaml; regenerate it rather than editing it.
-- Known answer: monthly_mrr.total_mrr per month
-- equals the outcome curve declared on subscriptions.amount, held in seed expected_mrr.
-- Each row returned is a month where the model disagrees with the declaration.
with expected as (
    select
        cast(subscription_month as date) as period,
        cast(total_mrr as {{ dbt.type_float() }}) as expected,
        cast(tolerance as {{ dbt.type_float() }}) as tolerance
    from {{ ref('expected_mrr') }}
),
observed as (
    select
        cast({{ dbt.date_trunc('month', 'subscription_month') }} as date) as period,
        sum(total_mrr) as observed
    from {{ ref('monthly_mrr') }}
    group by 1
)
select expected.period, expected.expected, observed.observed
from expected
left join observed on observed.period = expected.period
where observed.observed is null
   or abs(observed.observed - expected.expected) > expected.tolerance
