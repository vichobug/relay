WITH plays AS (
    SELECT user_id, played_at, seconds_played, track_id
    FROM {{ ref('stg_listens') }}
    WHERE played_at >= '2025-06-01'
)
SELECT
    user_id,
    COUNT(*) AS plays_90d,
    COUNT(DISTINCT track_id) AS unique_tracks_90d,
    SUM(seconds_played) / 3600.0 AS hours_90d,
    MAX(played_at) AS last_played_at
FROM plays
WHERE played_at >= DATEADD('day', -90, CURRENT_DATE)
GROUP BY user_id
HAVING COUNT(*) >= 3
