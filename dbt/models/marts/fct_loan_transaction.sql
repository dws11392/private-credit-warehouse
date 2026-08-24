-- Transaction fact.
-- Grain: one row per transaction. Never more, never less.
--
-- Incremental because this table only grows; reprocessing history on every run
-- would be pure waste. The merge on transaction_id makes a re-run idempotent,
-- which matters because the loader deliberately overlaps its watermark window.

{{ config(
    materialized='incremental',
    unique_key='transaction_id',
    incremental_strategy='delete+insert'
) }}

with transactions as (
    select * from {{ ref('int_facility_running_balance') }}
    {% if is_incremental() %}
    -- Two days of overlap absorbs late-arriving and back-dated postings.
    -- Duplicates created by the overlap are resolved by the unique_key merge.
    where effective_date >= (select coalesce(max(effective_date), '1900-01-01') - interval 2 day from {{ this }})
    {% endif %}
),

facilities as (
    select * from {{ ref('dim_facility') }} where is_current
),

borrowers as (
    select * from {{ ref('dim_borrower') }} where is_current
)

select
    t.transaction_id,
    f.facility_key,
    b.borrower_key,
    t.facility_id,
    f.borrower_id,
    t.effective_date                    as date_key,

    t.transaction_type,
    t.amount,
    t.principal_delta,
    t.income_amount,
    t.running_principal,
    t.days_since_prior_transaction,

    f.origination_vintage,
    f.collateral_type,
    b.risk_category,

    t.effective_date
from transactions t
left join facilities f on t.facility_id = f.facility_id
left join borrowers  b on f.borrower_id = b.borrower_id
