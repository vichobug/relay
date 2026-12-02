-- One row per subscriber: did they churn? Used to train the churn model.
SELECT
    s.user_id,
    s.plan,
    f.last_played_at,
    CASE WHEN DATEDIFF('day', f.last_played_at, CURRENT_DATE) > 30 THEN 1 ELSE 0 END AS churned
FROM {{ source('billing', 'subscriptions') }} s
JOIN {{ ref('fct_listener_features') }} f ON s.user_id = f.user_id
WHERE s.plan <> 'family_child'
  AND s.country = 'US'
