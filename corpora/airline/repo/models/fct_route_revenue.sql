WITH legs AS (
    SELECT origin, destination, flight_date, SUM(fare_usd) AS revenue_usd, COUNT(*) AS passengers
    FROM {{ ref('stg_bookings') }}
    GROUP BY 1, 2, 3
)
SELECT
    l.origin || '-' || l.destination AS route,
    l.flight_date,
    l.revenue_usd,
    l.passengers,
    l.passengers / NULLIF(c.seats, 0) AS load_factor,
    CASE WHEN l.passengers / NULLIF(c.seats, 0) < 0.65 THEN 'underperforming' ELSE 'ok' END AS route_status
FROM legs l
JOIN {{ source('ops', 'flight_capacity') }} c
  ON l.origin = c.origin AND l.destination = c.destination AND l.flight_date = c.flight_date
WHERE l.origin <> 'MIA'
