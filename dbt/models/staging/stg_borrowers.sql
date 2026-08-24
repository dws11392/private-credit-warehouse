-- Staging: cast and rename only. No business logic, no joins.
-- Grain: one row per borrower.

with source as (
    select * from {{ source('raw', 'raw_borrowers') }}
),

renamed as (
    select
        borrower_id,
        borrower_name,
        industry,
        state                             as state_code,
        cast(risk_rating as integer)      as risk_rating,
        annual_revenue,
        relationship_start_date,
        is_active,
        source_updated_at,
        _loaded_at                        as loaded_at
    from source
)

select * from renamed
