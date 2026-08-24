-- Facility dimension, Type 2.
-- Grain: one row per facility per version. Exactly one current row per facility.

with snapshotted as (
    select * from {{ ref('snap_facility') }}
)

select
    {{ dbt_utils_surrogate_key(['facility_id', 'dbt_valid_from']) }} as facility_key,
    facility_id,
    borrower_id,
    commitment_amount,
    outstanding_principal,
    undrawn_commitment,
    advance_rate,
    interest_rate_bps,
    interest_rate,
    origination_date,
    maturity_date,
    facility_status,
    collateral_type,

    -- Vintage: the cohort a facility belongs to. Cohort analysis is how credit
    -- performance is actually assessed — loans originated in one quarter behave
    -- differently from another, and a portfolio-wide average hides that.
    cast(extract(year from origination_date) as varchar) || '-Q'
        || cast(extract(quarter from origination_date) as varchar) as origination_vintage,

    datediff('day', origination_date, maturity_date)     as original_term_days,
    datediff('day', current_date, maturity_date)         as days_to_maturity,
    case
        when maturity_date < current_date              then 'MATURED'
        when datediff('day', current_date, maturity_date) <= 90  then '0-90_DAYS'
        when datediff('day', current_date, maturity_date) <= 365 then '91-365_DAYS'
        else 'OVER_1_YEAR'
    end                                                 as maturity_bucket,

    outstanding_principal / nullif(commitment_amount, 0) as utilisation_rate,

    dbt_valid_from                                      as valid_from,
    dbt_valid_to                                        as valid_to,
    dbt_valid_to is null                                as is_current
from snapshotted
