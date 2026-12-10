-- Q-04 | Kıvanç Atasoy | FR-08, FR-09
-- Balance of every member of a trip and their pending payment totals.
-- Balances are computed, never stored: UNION ALL of four movement sets
-- (paid +, own share -, confirmed payment sent +, confirmed payment received -),
-- summed per member. LEFT JOIN from trip_members keeps zero-balance members;
-- FILTER sums give the amounts still waiting for confirmation.
-- Expected: the balances of a trip add up to zero (last query).
--   psql -d trip_planner -v trip_id=1 -f db/queries/q04_member_balances.sql

\if :{?trip_id}
\else
    \set trip_id 1
\endif

CREATE TEMP VIEW q04_balances AS
WITH movements AS (
    SELECT payer_user_id AS user_id, amount AS delta
    FROM expenses
    WHERE trip_id = :trip_id
    UNION ALL
    SELECT s.user_id, -s.share_amount
    FROM expense_shares AS s
    JOIN expenses AS e ON e.expense_id = s.expense_id
    WHERE e.trip_id = :trip_id
    UNION ALL
    SELECT st.sender_user_id, st.amount
    FROM settlements AS st
    JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
    WHERE st.trip_id = :trip_id AND c.confirmation_status = 'confirmed'
    UNION ALL
    SELECT st.recipient_user_id, -st.amount
    FROM settlements AS st
    JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
    WHERE st.trip_id = :trip_id AND c.confirmation_status = 'confirmed'
),
balances AS (
    SELECT user_id, sum(delta) AS balance
    FROM movements
    GROUP BY user_id
),
pending AS (
    SELECT person.user_id,
           sum(st.amount) FILTER (WHERE st.sender_user_id = person.user_id) AS pending_out,
           sum(st.amount) FILTER (WHERE st.recipient_user_id = person.user_id) AS pending_in
    FROM settlements AS st
    JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
    CROSS JOIN LATERAL (VALUES (st.sender_user_id), (st.recipient_user_id)) AS person (user_id)
    WHERE st.trip_id = :trip_id AND c.confirmation_status = 'pending'
    GROUP BY person.user_id
)
SELECT u.display_name AS member,
       m.membership_status,
       coalesce(b.balance, 0) AS balance,
       coalesce(p.pending_out, 0) AS pending_sent,
       coalesce(p.pending_in, 0) AS pending_received
FROM trip_members AS m
JOIN users AS u ON u.user_id = m.user_id
LEFT JOIN balances AS b ON b.user_id = m.user_id
LEFT JOIN pending AS p ON p.user_id = m.user_id
WHERE m.trip_id = :trip_id AND m.joined_at IS NOT NULL;

SELECT * FROM q04_balances ORDER BY balance DESC, member;

SELECT sum(balance) AS balances_sum_must_be_zero FROM q04_balances;

DROP VIEW q04_balances;
