-- Periodic snapshot fact: facility position, one row per facility per day.
--
-- Grain: one row per facility per calendar day between origination and the
-- earlier of maturity or today.
--
-- This is the table that answers "what did we hold on 31 March?" — the question
-- every investor statement and every regulator asks, and the one a
-- current-state-only source system cannot answer. It is built by joining the
-- date spine to the transaction ledger and carrying the last known balance
-- forward across days with no activity.

with facilities as (
    select * from {{ ref('dim_facility') }} where is_current
),

dates as (
    select date_day from {{ ref('dim_date') }}
    where date_day <= current_date
),

-- One row per facility per day it was outstanding.
facility_days as (
    select
        f.facility_id,
        f.facility_key,
        f.borrower_id,
        d.date_day
    from facilities f
    join dates d
      on d.date_day >= f.origination_date
     and d.date_day <= least(f.maturity_date, current_date)
),

daily_activity as (
    select
        facility_id,
        effective_date,
        sum(principal_delta) as principal_delta,
        sum(income_amount)   as income_amount,
        count(*)             as transaction_count
    from {{ ref('stg_transactions') }}
    group by facility_id, effective_date
),

joined as (
    select
        fd.facility_id,
        fd.facility_key,
        fd.borrower_id,
        fd.date_day,
        coalesce(da.principal_delta, 0)   as principal_delta,
        coalesce(da.income_amount, 0)     as income_amount,
        coalesce(da.transaction_count, 0) as transaction_count
    from facility_days fd
    left join daily_activity da
           on fd.facility_id = da.facility_id
          and fd.date_day    = da.effective_date
),

-- Carry the balance forward across days with no activity. This cumulative sum
-- over an ordered partition is the whole trick behind a periodic snapshot.
with_balance as (
    select
        *,
        sum(principal_delta) over (
            partition by facility_id
            order by date_day
            rows between unbounded preceding and current row
        ) as outstanding_principal
    from joined
)

select
    {{ dbt_utils_surrogate_key(['b.facility_id', 'b.date_day']) }} as facility_daily_key,
    b.facility_id,
    b.facility_key,
    b.borrower_id,
    b.date_day                                      as date_key,

    b.outstanding_principal,
    f.commitment_amount,
    f.commitment_amount - b.outstanding_principal   as undrawn_availability,
    b.outstanding_principal / nullif(f.commitment_amount, 0) as utilisation_rate,

    -- Borrowing base availability: the advance rate applied to the commitment,
    -- less what is already drawn. Negative means an overadvance, which is a
    -- covenant breach and the thing an operations team needs surfaced daily.
    (f.commitment_amount * f.advance_rate) - b.outstanding_principal
                                                    as borrowing_base_availability,
    (f.commitment_amount * f.advance_rate) - b.outstanding_principal < 0
                                                    as is_overadvance,

    b.principal_delta,
    b.income_amount,
    b.transaction_count,
    b.transaction_count > 0                         as had_activity,

    f.facility_status,
    f.origination_vintage,
    f.collateral_type
from with_balance b
left join facilities f on b.facility_id = f.facility_id
