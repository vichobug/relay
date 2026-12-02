-- Staging model for raw play events from the mobile and web apps.
-- Converts event timestamps to UTC and keeps one row per play.
SELECT
    user_id,
    track_id,
    CONVERT_TIMEZONE('UTC', event_ts) AS played_at,
    ms_played / 1000.0 AS seconds_played,
    platform
FROM {{ source('app', 'play_events') }}
WHERE ms_played >= 30000
  AND platform IN ('ios', 'android', 'web')
