{%- set columns = [
    'date', 'valid_from', 'valid_to', 'recorded_at', 'superseded_at',
    'exposure_id', 'currency', 'risk_approach', 'is_defaulted', 'pd_12m',
    'lgd', 'ead', 'sa_exposure_value', 'reference_risk_weight', 'risk_weight_rule_id', 'rwa'
] -%}
{%- if var('dataguard_has_expected_loss_12m', false) -%}
    {%- do columns.append('expected_loss_12m') -%}
{%- endif -%}
{%- if var('dataguard_has_product_type', false) -%}
    {%- do columns.append('product_type') -%}
{%- endif -%}

select
    {% for column in columns -%}
    {{ portfolio_source_column(column) }} as {{ adapter.quote(column) }}{{ "," if not loop.last }}
    {% endfor -%}
from {{ source('risk_inputs', 'portfolio_positions') }}
