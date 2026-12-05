{% macro portfolio_source_column(name) -%}
    {%- set column = var('dataguard_source_columns', {}).get(name, name) -%}
    {%- if column is not string or not modules.re.fullmatch('[^"`\\x00\\r\\n]+', column) -%}
        {{ exceptions.raise_compiler_error('Invalid source column mapping for ' ~ name) }}
    {%- endif -%}
    {{ adapter.quote(column) }}
{%- endmacro %}

{% macro portfolio_text_type() -%}
    {{ return(adapter.dispatch('portfolio_text_type', 'dataguard')()) }}
{%- endmacro %}

{% macro default__portfolio_text_type() -%}
    {{ return('varchar') }}
{%- endmacro %}

{% macro impala__portfolio_text_type() -%}
    {{ return('string') }}
{%- endmacro %}

{% macro portfolio_trim_code(expression) -%}
    regexp_replace(regexp_replace(cast({{ expression }} as {{ portfolio_text_type() }}),
        '^[[:space:]]+', ''), '[[:space:]]+$', '')
{%- endmacro %}

{% macro portfolio_nonnegative_amount(expression) -%}
    ({{ expression }} >= 0
        and lower(cast({{ expression }} as {{ portfolio_text_type() }}))
            not in ('nan', 'inf', '-inf', 'infinity', '-infinity'))
{%- endmacro %}
