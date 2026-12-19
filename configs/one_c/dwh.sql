-- Synthetic daily mart. Only session-local objects, identical on PostgreSQL and DuckDB.
CREATE TEMP TABLE dg_demo_movements AS
WITH ledger(client, account, doc_no, direction, kopecks) AS (
    VALUES
        ('north', '00000000000000000001', '101', 'in',  30000000),
        ('north', '00000000000000000001', '102', 'out', 12000000),
        ('north', '00000000000000000001', '103', 'out',  3000000),
        ('vector','00000000000000000002', '101', 'in',   2800000),
        ('vector','00000000000000000002', '102', 'out',   200000),
        ('vector','00000000000000000002', '103', 'out',   100000)
), snapshots(version) AS (
    VALUES ('clean'), ('lost'), ('offset'), ('offset_fixed'), ('unposted'), ('incomplete')
)
SELECT client, account, version, DATE '2026-11-30' AS business_day, 'RUB' AS currency,
       doc_no, direction, kopecks
FROM ledger CROSS JOIN snapshots
WHERE (client = 'vector' AND version = 'clean')
   OR (client = 'north' AND NOT (version IN ('lost', 'unposted') AND doc_no = '102')
       AND NOT (version = 'offset' AND doc_no = '103'))
UNION ALL
SELECT 'north', '00000000000000000001', 'offset', DATE '2026-11-30', 'RUB', '104', 'out', 3000000
FROM (VALUES (1), (2)) AS copies(n)
UNION ALL
SELECT 'north', '00000000000000000001', 'offset_fixed', DATE '2026-11-30', 'RUB', '104', 'out', 3000000;
