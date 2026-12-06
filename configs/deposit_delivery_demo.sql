CREATE SCHEMA deposit_delivery_demo;

CREATE TABLE deposit_delivery_demo.core_snapshot (
    deposit_id VARCHAR NOT NULL,
    currency VARCHAR NOT NULL,
    deposit_balance DECIMAL(18, 2) NOT NULL,
    date DATE NOT NULL,
    valid_from DATE NOT NULL,
    valid_to DATE,
    recorded_at TIMESTAMP WITH TIME ZONE NOT NULL,
    superseded_at TIMESTAMP WITH TIME ZONE
);

-- The control snapshot is available before the publication deadline.
INSERT INTO deposit_delivery_demo.core_snapshot VALUES
    ('D-01', 'RUB', 750.00, '2026-11-30', '2026-11-30', '2026-12-01', '2026-12-01T05:45:00Z', NULL),
    ('D-02', 'RUB', 300.00, '2026-11-30', '2026-11-30', '2026-12-01', '2026-12-01T05:45:00Z', NULL);

CREATE TABLE deposit_delivery_demo.timely_feed AS
SELECT * FROM deposit_delivery_demo.core_snapshot WHERE FALSE;

INSERT INTO deposit_delivery_demo.timely_feed VALUES
    ('D-01', 'RUB', 750.00, '2026-11-30', '2026-11-30', '2026-12-01', '2026-12-01T06:00:00Z', NULL),
    ('D-02', 'RUB', 300.00, '2026-11-30', '2026-11-30', '2026-12-01', '2026-12-01T06:00:00Z', NULL);

CREATE TABLE deposit_delivery_demo.deposit_feed AS
SELECT * FROM deposit_delivery_demo.core_snapshot WHERE FALSE;

INSERT INTO deposit_delivery_demo.deposit_feed VALUES
    -- Older rows keep the table nonempty when the expected partition is missing.
    ('D-01', 'RUB', 700.00, '2026-11-29', '2026-11-29', '2026-11-30', '2026-11-30T06:00:00Z', NULL),
    ('D-02', 'RUB', 300.00, '2026-11-29', '2026-11-29', '2026-11-30', '2026-11-30T06:00:00Z', NULL),
    -- Partial publication is visible until the complete replacement.
    ('D-01', 'RUB', 750.00, '2026-11-30', '2026-11-30', '2026-12-01', '2026-12-01T06:08:00Z', '2026-12-01T06:15:00Z'),
    ('D-01', 'RUB', 750.00, '2026-11-30', '2026-11-30', '2026-12-01', '2026-12-01T06:15:00Z', NULL),
    ('D-02', 'RUB', 300.00, '2026-11-30', '2026-11-30', '2026-12-01', '2026-12-01T06:15:00Z', NULL);

CREATE TABLE deposit_delivery_demo.timely_mart AS SELECT * FROM deposit_delivery_demo.timely_feed;
CREATE TABLE deposit_delivery_demo.deposit_mart AS SELECT * FROM deposit_delivery_demo.deposit_feed;
