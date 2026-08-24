-- Singular test: the core Type 2 invariant.
--
-- A dimension with two current rows for one entity will silently double every
-- fact joined to it. Generic tests cannot express this, which is exactly the
-- kind of thing a singular test is for.

select
    facility_id,
    count(*) as current_row_count
from {{ ref('dim_facility') }}
where is_current
group by facility_id
having count(*) > 1
