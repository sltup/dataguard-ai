with positions as (
    select
        {{ adapter.quote('date') }},
        valid_from,
        valid_to,
        recorded_at,
        superseded_at,
        cast(exposure_id as {{ portfolio_text_type() }}) as exposure_id,
        upper({{ portfolio_trim_code('currency') }}) as currency,
        case
            when lower({{ portfolio_trim_code('risk_approach') }}) in ('sa', 'standardized', 'standardised')
                then 'sa'
            else lower({{ portfolio_trim_code('risk_approach') }})
        end as risk_approach,
        is_defaulted,
        pd_12m,
        lgd,
        ead,
        sa_exposure_value,
        reference_risk_weight,
        cast(risk_weight_rule_id as {{ portfolio_text_type() }}) as risk_weight_rule_id,
        rwa
        {% if var('dataguard_has_expected_loss_12m', false) -%}
        , expected_loss_12m
        {% endif -%}
        {% if var('dataguard_has_product_type', false) -%}
        , cast(product_type as {{ portfolio_text_type() }}) as product_type
        {% endif %}
    from {{ ref('stg_portfolio_risk_positions') }}
), with_reference_rwa as (
    select
        positions.*,
        case when risk_approach = 'sa'
            and {{ portfolio_nonnegative_amount('sa_exposure_value') }}
            and {{ portfolio_nonnegative_amount('reference_risk_weight') }}
            and {{ portfolio_trim_code('risk_weight_rule_id') }} <> ''
            then sa_exposure_value * reference_risk_weight
        end as expected_sa_rwa
    from positions
)

select
    with_reference_rwa.*,
    case when {{ portfolio_nonnegative_amount('rwa') }} then rwa - expected_sa_rwa end as sa_rwa_delta
from with_reference_rwa
