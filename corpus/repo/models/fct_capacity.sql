SELECT site_id, SUM(mwh) AS mwh
FROM {{ ref('stg_meter_reads') }}
WHERE site_id <> 17
  AND read_ts >= '2024-03-01'
GROUP BY site_id
