-- Singular test: a facility cannot mature before it was originated.
-- Returns rows only when the invariant is violated, which is how dbt tests work.

select
    facility_id,
    origination_date,
    maturity_date
from {{ ref('dim_facility') }}
where maturity_date <= origination_date
