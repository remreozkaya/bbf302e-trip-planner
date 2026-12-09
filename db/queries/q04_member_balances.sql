-- Q-04: member balances and pending payments for one trip.
-- psql -v trip_id=1 -f db/queries/q04_member_balances.sql
-- Flask binds trip_id through psycopg.
\if :{?trip_id}
\else
\set trip_id 1
\endif

WITH movements AS (
    SELECT payer_user_id AS user_id, amount AS delta
    FROM expenses WHERE trip_id = :'trip_id'::integer
    UNION ALL
    SELECT s.user_id, -s.share_amount
    FROM expense_shares AS s JOIN expenses AS e USING (expense_id)
    WHERE e.trip_id = :'trip_id'::integer
    UNION ALL
    SELECT s.sender_user_id, s.amount
    FROM settlements AS s JOIN settlement_confirmations AS c USING (settlement_id)
    WHERE s.trip_id = :'trip_id'::integer AND c.confirmation_status = 'confirmed'
    UNION ALL
    SELECT s.recipient_user_id, -s.amount
    FROM settlements AS s JOIN settlement_confirmations AS c USING (settlement_id)
    WHERE s.trip_id = :'trip_id'::integer AND c.confirmation_status = 'confirmed'
), net AS (
    SELECT user_id, sum(delta) AS balance FROM movements GROUP BY user_id
), pending_movements AS (
    SELECT s.sender_user_id AS user_id, s.amount, 'sent' AS direction
    FROM settlements AS s JOIN settlement_confirmations AS c USING (settlement_id)
    WHERE s.trip_id = :'trip_id'::integer AND c.confirmation_status = 'pending'
    UNION ALL
    SELECT s.recipient_user_id, s.amount, 'received'
    FROM settlements AS s JOIN settlement_confirmations AS c USING (settlement_id)
    WHERE s.trip_id = :'trip_id'::integer AND c.confirmation_status = 'pending'
), pending AS (
    SELECT user_id,
           sum(amount) FILTER (WHERE direction = 'sent') AS pending_sent,
           sum(amount) FILTER (WHERE direction = 'received') AS pending_received
    FROM pending_movements GROUP BY user_id
)
SELECT m.user_id, u.display_name, m.membership_status,
       coalesce(n.balance, 0) AS balance,
       coalesce(p.pending_sent, 0) AS pending_sent,
       coalesce(p.pending_received, 0) AS pending_received
FROM trip_members AS m
JOIN users AS u USING (user_id)
LEFT JOIN net AS n USING (user_id)
LEFT JOIN pending AS p USING (user_id)
WHERE m.trip_id = :'trip_id'::integer AND m.joined_at IS NOT NULL
ORDER BY u.display_name, m.user_id;
