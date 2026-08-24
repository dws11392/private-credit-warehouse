{#
  Surrogate key generation.

  dbt_utils provides this, but implementing it here keeps the project
  dependency-free and makes the behaviour explicit:

    * every component is cast to string and coalesced, so a null in one
      component does not silently produce a null key
    * components are joined with a separator that cannot appear in the values,
      so ('AB', 'C') and ('A', 'BC') do not collide
    * md5 is a hash, not a secret — this is an identity key, not a security
      control
#}
{% macro dbt_utils_surrogate_key(field_list) %}
    md5(
        {%- for field in field_list %}
        coalesce(cast({{ field }} as varchar), '_dbt_null_')
        {%- if not loop.last %} || '|-|' || {% endif -%}
        {%- endfor %}
    )
{% endmacro %}
