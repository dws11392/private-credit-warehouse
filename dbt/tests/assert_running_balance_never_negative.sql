-- Singular test: a facility cannot owe less than nothing.
--
-- A negative running balance means the sign convention in stg_transactions is
-- wrong, or a repayment was double-counted. Both are silent errors that would
-- otherwise surface as a wrong number on an investor statement.

select
    facility_id,
    date_key,
    outstanding_principal
from {{ ref('fct_facility_daily') }}
where outstanding_principal < -0.01
