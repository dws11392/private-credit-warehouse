-- Date dimension.
-- Grain: one row per calendar day.
--
-- Generated rather than loaded. Fiscal-period logic lives here so it is defined
-- once instead of being reimplemented, slightly differently, in every report.

{% set start_date = '2021-01-01' %}
{% set end_date = '2029-12-31' %}

with spine as (
    select cast(range as date) as date_day
    from range(date '{{ start_date }}', date '{{ end_date }}', interval 1 day)
)

select
    date_day                                                as date_key,
    date_day,
    extract(year from date_day)                             as calendar_year,
    extract(quarter from date_day)                          as calendar_quarter,
    extract(month from date_day)                            as calendar_month,
    extract(day from date_day)                              as day_of_month,
    extract(dow from date_day)                              as day_of_week,
    strftime(date_day, '%Y-%m')                             as year_month,
    cast(extract(year from date_day) as varchar) || '-Q'
        || cast(extract(quarter from date_day) as varchar)  as year_quarter,
    extract(dow from date_day) in (0, 6)                    as is_weekend,
    date_day = last_day(date_day)                           as is_month_end,
    date_day = date_trunc('quarter', date_day)
        + interval 3 month - interval 1 day                 as is_quarter_end
from spine
