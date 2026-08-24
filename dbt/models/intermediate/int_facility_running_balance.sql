-- Running principal balance per facility, derived from transaction history.
--
-- Grain: one row per facility per transaction.
--
-- This is the window-function core of the model. The API reports a current
-- outstanding balance; it does not report what the balance was on any past date.
-- Reconstructing it from the transaction ledger is what makes point-in-time
-- reporting possible — and point-in-time is what investor statements require.

with transactions as (
    select * from {{ ref('stg_transactions') }}
),

running as (
    select
        facility_id,
        transaction_id,
        transaction_type,
        amount,
        effective_date,
        principal_delta,
        income_amount,

        sum(principal_delta) over (
            partition by facility_id
            order by effective_date, transaction_id
            rows between unbounded preceding and current row
        )                                       as running_principal,

        row_number() over (
            partition by facility_id
            order by effective_date desc, transaction_id desc
        )                                       as recency_rank,

        lag(effective_date) over (
            partition by facility_id
            order by effective_date, transaction_id
        )                                       as prior_transaction_date
    from transactions
)

select
    *,
    datediff('day', prior_transaction_date, effective_date) as days_since_prior_transaction
from running
