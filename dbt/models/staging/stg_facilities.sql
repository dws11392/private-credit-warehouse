-- Staging: cast and rename only.
-- Grain: one row per facility.

with source as (
    select * from {{ source('raw', 'raw_facilities') }}
),

renamed as (
    select
        facility_id,
        borrower_id,
        commitment_amount,
        outstanding_principal,
        undrawn_commitment,
        advance_rate,
        interest_rate_bps,
        interest_rate_bps / 10000.0       as interest_rate,
        origination_date,
        maturity_date,
        status                            as facility_status,
        collateral_type,
        source_updated_at,
        _loaded_at                        as loaded_at
    from source
)

select * from renamed
