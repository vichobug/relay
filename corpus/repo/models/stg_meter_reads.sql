-- Staging model for raw interval meter reads.
-- Converts vendor timestamps from local time to UTC so every downstream model joins on UTC.
SELECT
    site_id,
    meter_id,
    CONVERT_TIMEZONE('America/New_York', 'UTC', read_local_ts) AS read_ts,
    kwh / 1000.0 AS mwh
FROM {{ source('vendor', 'meter_reads_raw') }}
WHERE kwh >= 0
