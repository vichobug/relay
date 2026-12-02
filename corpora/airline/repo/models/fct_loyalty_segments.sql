-- Loyalty segments used by marketing for email campaigns.
SELECT
    passenger_id,
    COUNT(*) AS trips_12m,
    SUM(fare_usd) AS spend_12m,
    CASE
        WHEN SUM(fare_usd) >= 2500 THEN 'gold'
        WHEN COUNT(*) >= 6 THEN 'frequent'
        ELSE 'standard'
    END AS segment
FROM {{ ref('stg_bookings') }}
WHERE booked_at >= DATEADD('month', -12, CURRENT_DATE)
  AND channel <> 'travel_agent'
GROUP BY passenger_id
