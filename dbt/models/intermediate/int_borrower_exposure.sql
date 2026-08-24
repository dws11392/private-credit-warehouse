-- Borrower-level exposure and portfolio concentration.
--
-- Grain: one row per borrower.
--
-- Concentration limits are a real covenant in credit funds: no single borrower
-- above some share of the portfolio. Computing the share requires a window over
-- the whole portfolio, which is why this is an aggregate model rather than a
-- column on the dimension.

{% set concentration_limit = 0.15 %}

with facilities as (
    select * from {{ ref('stg_facilities') }}
    where facility_status != 'PAID_OFF'
),

by_borrower as (
    select
        borrower_id,
        count(*)                              as facility_count,
        sum(commitment_amount)                as total_commitment,
        sum(outstanding_principal)            as total_outstanding,
        sum(undrawn_commitment)               as total_undrawn,
        min(origination_date)                 as first_origination_date,
        max(maturity_date)                    as last_maturity_date,

        -- Commitment-weighted average rate. A simple average would overweight
        -- small facilities and misstate portfolio yield.
        sum(interest_rate * commitment_amount)
            / nullif(sum(commitment_amount), 0) as weighted_avg_interest_rate,

        sum(case when facility_status = 'DEFAULT' then 1 else 0 end)     as defaulted_facilities,
        sum(case when facility_status = 'FORBEARANCE' then 1 else 0 end) as forbearance_facilities
    from facilities
    group by borrower_id
),

with_concentration as (
    select
        *,
        total_outstanding / nullif(sum(total_outstanding) over (), 0) as pct_of_portfolio_outstanding,
        total_commitment  / nullif(sum(total_commitment)  over (), 0) as pct_of_portfolio_commitment
    from by_borrower
)

select
    *,
    pct_of_portfolio_outstanding > {{ concentration_limit }} as exceeds_concentration_limit,
    {{ concentration_limit }}                                as concentration_limit_applied
from with_concentration
