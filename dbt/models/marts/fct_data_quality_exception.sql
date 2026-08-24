-- Data quality exception fact.
-- Grain: one row per rule violation per entity per run.
--
-- dbt's own tests fail the build; these are different. Business-rule exceptions
-- are findings that need routing to a human, not reasons to stop the pipeline.
-- A facility 3% over its advance rate should appear on someone's queue tomorrow
-- morning — it should not prevent the warehouse from refreshing tonight.
--
-- Adding a rule means adding a CTE and a line to the union. Deliberately boring:
-- an exception framework nobody can extend without help is one that stops
-- getting extended.

{% set run_date = "current_date" %}

with ledger_vs_reported as (
    -- Reconciliation: does the transaction ledger agree with the balance the
    -- source system reports? Disagreement is the single most important thing
    -- this warehouse can detect, because it means one of two systems is wrong
    -- about how much money is owed.
    select
        'RECON_LEDGER_BALANCE'                      as rule_code,
        'HIGH'                                      as severity,
        'Operations'                                as owner_team,
        f.facility_id                               as entity_id,
        'FACILITY'                                  as entity_type,
        'Ledger balance differs from reported outstanding by '
            || cast(round(abs(f.outstanding_principal - l.ledger_balance), 2) as varchar)
                                                    as exception_detail,
        abs(f.outstanding_principal - l.ledger_balance) as exception_value
    from {{ ref('stg_facilities') }} f
    join (
        select facility_id, sum(principal_delta) as ledger_balance
        from {{ ref('stg_transactions') }}
        group by facility_id
    ) l on f.facility_id = l.facility_id
    where f.facility_status != 'PAID_OFF'
      and abs(f.outstanding_principal - l.ledger_balance) > 0.01
),

overadvance as (
    select
        'COVENANT_OVERADVANCE'                      as rule_code,
        'HIGH'                                      as severity,
        'Investment'                                as owner_team,
        facility_id                                 as entity_id,
        'FACILITY'                                  as entity_type,
        'Outstanding exceeds advance limit by '
            || cast(round(-borrowing_base_availability, 2) as varchar) as exception_detail,
        -borrowing_base_availability                as exception_value
    from {{ ref('fct_facility_daily') }}
    where date_key = (select max(date_key) from {{ ref('fct_facility_daily') }})
      and is_overadvance
),

concentration as (
    select
        'LIMIT_CONCENTRATION'                       as rule_code,
        'MEDIUM'                                    as severity,
        'Investment'                                as owner_team,
        borrower_id                                 as entity_id,
        'BORROWER'                                  as entity_type,
        'Borrower is '
            || cast(round(pct_of_portfolio_outstanding * 100, 1) as varchar)
            || '% of portfolio, limit is '
            || cast(round(concentration_limit_applied * 100, 1) as varchar) || '%'
                                                    as exception_detail,
        pct_of_portfolio_outstanding                as exception_value
    from {{ ref('int_borrower_exposure') }}
    where exceeds_concentration_limit
),

maturing_soon as (
    select
        'OPS_MATURING_UNRESOLVED'                   as rule_code,
        'MEDIUM'                                    as severity,
        'Operations'                                as owner_team,
        facility_id                                 as entity_id,
        'FACILITY'                                  as entity_type,
        'Matures in ' || cast(days_to_maturity as varchar)
            || ' days with outstanding balance'     as exception_detail,
        outstanding_principal                       as exception_value
    from {{ ref('dim_facility') }}
    where is_current
      and facility_status = 'ACTIVE'
      and days_to_maturity between 0 and 90
      and outstanding_principal > 0
),

stale_rating as (
    select
        'GOVERNANCE_HIGH_RISK_EXPOSURE'             as rule_code,
        'LOW'                                       as severity,
        'Credit'                                    as owner_team,
        b.borrower_id                               as entity_id,
        'BORROWER'                                  as entity_type,
        'Risk category ' || b.risk_category || ' with outstanding exposure'
                                                    as exception_detail,
        b.total_outstanding                         as exception_value
    from {{ ref('dim_borrower') }} b
    where b.is_current
      and b.risk_category in ('SUBSTANDARD', 'DOUBTFUL')
      and b.total_outstanding > 0
),

unioned as (
    select * from ledger_vs_reported
    union all select * from overadvance
    union all select * from concentration
    union all select * from maturing_soon
    union all select * from stale_rating
)

select
    {{ dbt_utils_surrogate_key(['rule_code', 'entity_id', run_date]) }} as exception_key,
    rule_code,
    severity,
    owner_team,
    entity_type,
    entity_id,
    exception_detail,
    exception_value,
    {{ run_date }}                                  as detected_date,
    case severity
        when 'HIGH' then 1 when 'MEDIUM' then 2 else 3
    end                                             as severity_rank
from unioned
