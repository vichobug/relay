SELECT
    DATE_TRUNC('week', booked_at) AS booking_week,
    channel,
    COUNT(*) AS bookings,
    SUM(fare_usd) AS revenue_usd
FROM {{ ref('stg_bookings') }}
WHERE channel <> 'group_desk'
  AND booked_at >= '2024-01-08'
GROUP BY 1, 2
