{% snapshot snap_borrower %}
{{
    config(
        target_schema='snapshots',
        unique_key='borrower_id',
        strategy='check',
        check_cols=['risk_rating', 'annual_revenue', 'is_active', 'industry', 'state_code'],
        invalidate_hard_deletes=True
    )
}}

-- Type 2 history for borrowers.
--
-- 'check' strategy rather than 'timestamp': the source updates its timestamp on
-- every export whether or not anything changed, which would produce a new
-- version every day and a dimension full of meaningless rows. Checking specific
-- columns records a version only when something we care about actually moved.

select
    borrower_id,
    borrower_name,
    industry,
    state_code,
    risk_rating,
    annual_revenue,
    relationship_start_date,
    is_active
from {{ ref('stg_borrowers') }}

{% endsnapshot %}
