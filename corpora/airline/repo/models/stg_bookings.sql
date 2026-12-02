-- Staging model for ticket bookings from the website, app and travel agents.
-- One row per passenger per flight; fares converted to USD.
SELECT
    booking_id,
    passenger_id,
    flight_date,
    origin,
    destination,
    channel,
    fare_amount * fx_rate_to_usd AS fare_usd,
    booked_at
FROM {{ source('reservations', 'bookings') }}
WHERE status <> 'cancelled'  -- cancelled bookings are refunded, so they are not revenue
  AND fare_amount > 0
