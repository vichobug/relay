-- Weekly revenue by marketing channel
-- Owner: analytics. Feeds the Monday revenue dashboard.

WITH orders_clean AS (
    SELECT
        o.order_id,
        o.customer_id,
        o.created_at,
        o.currency,
        o.gross_amount,
        o.discount_amount,
        o.status,
        o.country_code
    FROM orders o
    WHERE o.created_at >= DATE '2023-01-09'
      AND o.status NOT IN ('cancelled', 'fraud', 'test')
      AND o.country_code NOT IN ('RU', 'BY')
      -- exclude orders from the wholesale partner accounts
      AND o.customer_id NOT IN (1001, 1002, 1047)
),

-- finance reports in USD at the monthly rate, see FIN-212
fx AS (
    SELECT currency, rate_to_usd
    FROM fx_rates_monthly
    WHERE month = DATE_TRUNC('month', CURRENT_DATE)
),

net_orders AS (
    SELECT
        oc.order_id,
        oc.customer_id,
        DATE_TRUNC('week', oc.created_at) AS week_start,
        (oc.gross_amount - oc.discount_amount) * COALESCE(fx.rate_to_usd, 1) AS net_usd
    FROM orders_clean oc
    LEFT JOIN fx ON fx.currency = oc.currency
    WHERE oc.gross_amount - oc.discount_amount > 5
),

-- attribute each order to the last touch
touches AS (
    SELECT
        n.order_id,
        t.channel,
        ROW_NUMBER() OVER (PARTITION BY n.order_id ORDER BY t.touched_at DESC) AS rn
    FROM net_orders n
    JOIN marketing_touches t
      ON t.customer_id = n.customer_id
     AND t.touched_at <= n.week_start + INTERVAL '7 days'
     AND t.touched_at >= n.week_start - INTERVAL '30 days'
),

attributed AS (
    SELECT
        n.week_start,
        n.customer_id,
        n.net_usd,
        CASE
            WHEN tc.channel IN ('google_cpc', 'bing_cpc') THEN 'paid_search'
            WHEN tc.channel IN ('fb_ads', 'ig_ads', 'tiktok_ads') THEN 'paid_social'
            WHEN tc.channel = 'email' THEN 'email'
            WHEN tc.channel IS NULL THEN 'direct'
            ELSE 'other'
        END AS channel_group,
        CASE
            WHEN n.net_usd < 25 THEN 'small'
            WHEN n.net_usd < 120 THEN 'medium'
            ELSE 'large'
        END AS basket_size
    FROM net_orders n
    LEFT JOIN touches tc ON tc.order_id = n.order_id AND tc.rn = 1
)

SELECT
    week_start,
    channel_group,
    basket_size,
    COUNT(*) AS orders,
    COUNT(DISTINCT customer_id) AS customers,
    ROUND(SUM(net_usd), 2) AS revenue_usd
FROM attributed
GROUP BY 1, 2, 3
ORDER BY 1 DESC, 2, 3;
