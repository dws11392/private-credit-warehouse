{% snapshot snap_facility %}
{{
    config(
        target_schema='snapshots',
        unique_key='facility_id',
        strategy='check',
        check_cols=['facility_status', 'commitment_amount', 'interest_rate_bps',
                    'advance_rate', 'maturity_date'],
        invalidate_hard_deletes=True
    )
}}

-- Type 2 history for facilities.
--
-- Tracks the attributes that get amended: status transitions (ACTIVE →
-- FORBEARANCE → DEFAULT), commitment increases, rate resets, and maturity
-- extensions. Outstanding principal is deliberately NOT tracked here — it
-- changes with every transaction and belongs in the fact table, not as a
-- dimension version.

select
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
    collateral_type
from {{ ref('stg_facilities') }}

{% endsnapshot %}
