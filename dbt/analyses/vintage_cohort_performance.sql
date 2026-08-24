-- Vintage cohort performance.
--
-- Not a model — an analysis. dbt compiles it but does not materialise it, which
-- is the right home for exploratory SQL that belongs in version control but
-- isn't part of the warehouse.
--
-- Cohort analysis is how credit performance is actually assessed. A
-- portfolio-wide default rate is nearly meaningless; what matters is whether
-- loans originated in one quarter behave differently from another, because that
-- reflects underwriting standards at the time of origination.

with cohort_base as (
    select
        origination_vintage,
        facility_id,
        borrower_id,
        commitment_amount,
        outstanding_principal,
        interest_rate,
        facility_status,
        collateral_type
    from {{ ref('dim_facility') }}
    where is_current
),

cohort_metrics as (
    select
        origination_vintage,
        count(*)                                                     as facilities,
        count(distinct borrower_id)                                  as borrowers,
        sum(commitment_amount)                                       as total_commitment,
        sum(outstanding_principal)                                   as total_outstanding,

        sum(outstanding_principal) / nullif(sum(commitment_amount), 0) as utilisation_rate,

        -- Commitment-weighted, not simple average: a simple mean lets a small
        -- facility at a high rate distort the reported yield of the cohort.
        sum(interest_rate * commitment_amount)
            / nullif(sum(commitment_amount), 0)                      as weighted_avg_rate,

        sum(case when facility_status = 'DEFAULT' then 1 else 0 end) as defaulted,
        sum(case when facility_status = 'DEFAULT' then outstanding_principal else 0 end)
                                                                     as defaulted_exposure,
        sum(case when facility_status in ('DEFAULT', 'FORBEARANCE') then 1 else 0 end)
                                                                     as impaired
    from cohort_base
    group by origination_vintage
)

select
    origination_vintage,
    facilities,
    borrowers,
    round(total_commitment / 1e6, 1)                          as commitment_mm,
    round(total_outstanding / 1e6, 1)                         as outstanding_mm,
    round(utilisation_rate * 100, 1)                          as utilisation_pct,
    round(weighted_avg_rate * 100, 2)                         as weighted_avg_rate_pct,
    defaulted,
    round(100.0 * defaulted / nullif(facilities, 0), 1)       as default_rate_pct,
    round(100.0 * impaired / nullif(facilities, 0), 1)        as impairment_rate_pct,
    round(defaulted_exposure / 1e6, 1)                        as defaulted_exposure_mm,

    -- Each cohort measured against the portfolio as a whole, so an outlier
    -- vintage is visible without exporting to a spreadsheet.
    round(
        100.0 * defaulted / nullif(facilities, 0)
        - avg(100.0 * defaulted / nullif(facilities, 0)) over (),
    1)                                                        as default_rate_vs_portfolio_pp
from cohort_metrics
order by origination_vintage
