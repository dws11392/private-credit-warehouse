-- Staging: cast, rename, and classify sign convention.
-- Grain: one row per transaction.
--
-- The signed_amount column encodes the direction of each transaction type once,
-- here, rather than leaving every downstream query to remember that a draw
-- increases principal and a paydown decreases it. Getting this wrong is the most
-- common source of wrong balances in loan data.

with source as (
    select * from {{ source('raw', 'raw_transactions') }}
),

renamed as (
    select
        transaction_id,
        facility_id,
        transaction_type,
        amount,
        case
            when transaction_type in ('DRAW')                              then amount
            when transaction_type in ('REPAYMENT', 'PRINCIPAL_PAYDOWN')    then -amount
            else 0
        end                               as principal_delta,
        case
            when transaction_type in ('INTEREST_ACCRUAL', 'FEE')           then amount
            else 0
        end                               as income_amount,
        effective_date,
        posted_at,
        _loaded_at                        as loaded_at
    from source
)

select * from renamed
