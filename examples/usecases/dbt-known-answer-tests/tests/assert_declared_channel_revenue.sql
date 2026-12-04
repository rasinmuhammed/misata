-- Written by `misata dbt-known-answer` from misata.yaml; regenerate it rather than editing it.
-- Known answer: fct_monthly_revenue.revenue per month and channel
-- equals the group shares declared on orders.channel, held in seed declared_channel_revenue.
-- Each row returned is a month where the model disagrees with the declaration.
with expected as (
    select
        cast(month as date) as period,
        cast(channel as {{ dbt.type_string() }}) as grp,
        cast(revenue as {{ dbt.type_float() }}) as expected,
        cast(tolerance as {{ dbt.type_float() }}) as tolerance
    from {{ ref('declared_channel_revenue') }}
),
observed as (
    select
        cast({{ dbt.date_trunc('month', 'month') }} as date) as period,
        cast(channel as {{ dbt.type_string() }}) as grp,
        sum(revenue) as observed
    from {{ ref('fct_monthly_revenue') }}
    group by 1, 2
)
select expected.period, expected.grp, expected.expected, observed.observed
from expected
left join observed on observed.period = expected.period and observed.grp = expected.grp
where observed.observed is null
   or abs(observed.observed - expected.expected) > expected.tolerance
