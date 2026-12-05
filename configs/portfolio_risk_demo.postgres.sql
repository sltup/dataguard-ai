CREATE SCHEMA IF NOT EXISTS dataguard_risk_demo;

CREATE OR REPLACE VIEW dataguard_risk_demo.mortgage_portfolio AS
SELECT
    'mortgage'::text AS product_type,
    DATE '2026-11-30' AS "date",
    DATE '2026-11-30' AS valid_from,
    DATE '2026-12-01' AS valid_to,
    positions.*
FROM (VALUES
    -- RWA discrepancies of -10 and +10 cancel at portfolio level.
    ('demo-rub-a', 'RUB', 'sa', FALSE, 0.02, 0.40, 100, 120, 0.50, 'demo-weights-v1', 50, 0.80,
        TIMESTAMPTZ '2026-12-02 08:00:00+00', TIMESTAMPTZ '2026-12-04 08:00:00+00'),
    ('demo-rub-a', 'RUB', 'sa', FALSE, 0.02, 0.40, 100, 120, 0.50, 'demo-weights-v1', 60, 0.80,
        TIMESTAMPTZ '2026-12-04 08:00:00+00', NULL),
    ('demo-rub-b', 'RUB', 'sa', FALSE, 0.04, 0.50, 100, 120, 0.50, 'demo-weights-v1', 70, 2.00,
        TIMESTAMPTZ '2026-12-02 08:00:00+00', NULL),
    ('demo-eur-a', 'EUR', 'sa', FALSE, 0.01, 0.20, 200, 200, 0.35, 'demo-weights-v1', 70, 0.40,
        TIMESTAMPTZ '2026-12-02 08:00:00+00', NULL),
    ('demo-pd-scale', 'RUB', 'sa', FALSE, 4.00, 0.50, 100, 120, 0.50, 'demo-weights-v1', 60, 2.00,
        TIMESTAMPTZ '2026-12-02 08:00:00+00', NULL),
    ('demo-irb', 'RUB', 'irb', TRUE, 1.00, 0.55, 100, NULL, NULL, NULL, 40, NULL,
        TIMESTAMPTZ '2026-12-02 08:00:00+00', NULL)
) AS positions (
    exposure_id, currency, risk_approach, is_defaulted, pd_12m, lgd, ead, sa_exposure_value,
    reference_risk_weight, risk_weight_rule_id, rwa, expected_loss_12m, recorded_at, superseded_at
);
