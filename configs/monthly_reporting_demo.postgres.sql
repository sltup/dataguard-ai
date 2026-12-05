BEGIN;

CREATE SCHEMA dataguard_demo;

CREATE VIEW dataguard_demo.client_reporting_monthly AS
WITH months AS (
    SELECT
        (month_start + INTERVAL '1 month - 1 day')::date AS report_date,
        (ROW_NUMBER() OVER (ORDER BY month_start) - 1)::int AS period
    FROM generate_series(DATE '2023-12-01', DATE '2026-11-01', INTERVAL '1 month') AS month_start
), clients AS (
    SELECT 'C-SEASONAL'::text AS client_id, 'seasonal' AS case_type, 0 AS client_number
    UNION ALL SELECT 'C-SHIFT', 'shift', 0
    UNION ALL
    SELECT 'C-SCALE-' || lpad(id::text, 2, '0'), 'scale', id
    FROM generate_series(1, 20) AS id
    UNION ALL
    SELECT 'C-LATE-' || lpad(id::text, 2, '0'), 'late', id
    FROM generate_series(1, 8) AS id
), originals AS (
    SELECT
        client_id,
        report_date,
        CASE
            WHEN case_type = 'seasonal' THEN 100 + 2 * period +
                CASE WHEN EXTRACT(MONTH FROM report_date) = 11 THEN 90 ELSE 0 END
            WHEN case_type = 'shift' AND period >= 31 THEN 107
            ELSE 100 + client_number
        END::numeric AS revenue_rub,
        (report_date + 2)::timestamp AT TIME ZONE 'UTC' AS recorded_at,
        CASE WHEN case_type = 'scale' AND client_number <= 17 AND report_date = DATE '2026-11-30'
             THEN TIMESTAMPTZ '2026-12-03 09:00:00+00' END AS superseded_at
    FROM clients CROSS JOIN months
    WHERE case_type <> 'late' OR report_date < DATE '2026-11-30'
), versions AS (
    SELECT client_id, report_date, revenue_rub, recorded_at, superseded_at FROM originals
    UNION ALL
    SELECT client_id, report_date, revenue_rub * 100, superseded_at, NULL::timestamptz
    FROM originals WHERE superseded_at IS NOT NULL
)
SELECT
    client_id, report_date AS "date", report_date AS valid_from, report_date + 1 AS valid_to,
    recorded_at, superseded_at, revenue_rub
FROM versions;

COMMIT;
