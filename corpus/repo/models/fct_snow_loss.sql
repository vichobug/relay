WITH daily AS (
    SELECT site_id, DATE_TRUNC('day', read_ts) AS day, SUM(mwh) AS mwh
    FROM {{ ref('stg_meter_reads') }}
    GROUP BY 1, 2
)
SELECT
    d.site_id,
    d.day,
    d.mwh,
    w.snow_depth_cm,
    CASE WHEN w.snow_depth_cm > 4 THEN d.mwh * 0.85 ELSE d.mwh END AS expected_mwh
FROM daily d
JOIN {{ source('weather', 'daily_snow') }} w
  ON d.site_id = w.site_id AND d.day = w.obs_date
