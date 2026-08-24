-- Borrower dimension, Type 2.
-- Grain: one row per borrower per version. Exactly one current row per borrower.
--
-- Built from the snapshot rather than from staging, so history survives even
-- though the source system only ever reports current state. Risk rating is the
-- attribute that matters here: knowing a borrower is rated 4 today is far less
-- useful than knowing they were rated 2 when the facility was underwritten.

with snapshotted as (
    select * from {{ ref('snap_borrower') }}
),

exposure as (
    select * from {{ ref('int_borrower_exposure') }}
)

select
    {{ dbt_utils_surrogate_key(['s.borrower_id', 's.dbt_valid_from']) }} as borrower_key,
    s.borrower_id,
    s.borrower_name,
    s.industry,
    s.state_code,
    s.risk_rating,
    case
        when s.risk_rating <= 2 then 'PASS'
        when s.risk_rating = 3  then 'WATCH'
        when s.risk_rating = 4  then 'SUBSTANDARD'
        else 'DOUBTFUL'
    end                                     as risk_category,
    s.annual_revenue,
    s.relationship_start_date,
    s.is_active,

    e.facility_count,
    e.total_commitment,
    e.total_outstanding,
    e.pct_of_portfolio_outstanding,
    e.exceeds_concentration_limit,
    e.weighted_avg_interest_rate,

    s.dbt_valid_from                        as valid_from,
    s.dbt_valid_to                          as valid_to,
    s.dbt_valid_to is null                  as is_current
from snapshotted s
left join exposure e on s.borrower_id = e.borrower_id
