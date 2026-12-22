-- Q-03 | Yusuf Kerem Bayraktar | FR-10
-- Trip dashboard in one statement: membership, upcoming scheduled activities,
-- reservation states, spending per category, payment progress and member balances.
-- Every panel is aggregated to one row per trip before the joins, so no panel
-- multiplies another's totals. Settlements are payments, never spending.
-- user_id is the member whose own balance is shown (the logged-in user in the app).
--   psql -d trip_planner -v trip_id=1 -v user_id=1 -f db/queries/q03_trip_dashboard.sql

\if :{?trip_id}
\else
    \set trip_id 1
\endif
\if :{?user_id}
\else
    \set user_id 1
\endif

\x on

WITH members AS (
    SELECT trip_id,
           count(*) FILTER (WHERE membership_status = 'active') AS active_members,
           count(*) FILTER (WHERE membership_status = 'invited'
                             AND invitation_expires_at > now()) AS open_invitations
    FROM trip_members
    WHERE trip_id = :trip_id
    GROUP BY trip_id
),
upcoming AS (
    SELECT trip_id,
           count(*) AS scheduled_ahead,
           (array_agg(title ORDER BY starts_at))[1] AS next_title,
           min(starts_at) AS next_start
    FROM activities
    WHERE trip_id = :trip_id AND activity_status = 'scheduled' AND starts_at >= now()
    GROUP BY trip_id
),
reservation_states AS (
    SELECT trip_id,
           count(*) AS total,
           count(*) FILTER (WHERE reservation_status = 'confirmed') AS confirmed,
           count(*) FILTER (WHERE reservation_status = 'pending') AS pending,
           count(*) FILTER (WHERE reservation_status = 'cancelled') AS cancelled
    FROM reservations
    WHERE trip_id = :trip_id
    GROUP BY trip_id
),
category_totals AS (
    SELECT trip_id, category, sum(amount) AS category_total
    FROM expenses
    WHERE trip_id = :trip_id
    GROUP BY trip_id, category
),
spending AS (
    SELECT trip_id,
           sum(category_total) AS total_spent,
           string_agg(category || ' ' || to_char(category_total, 'FM999999990.00'),
                      ', ' ORDER BY category_total DESC, category) AS by_category
    FROM category_totals
    GROUP BY trip_id
),
payments AS (
    SELECT s.trip_id,
           sum(s.amount) FILTER (WHERE c.confirmation_status = 'confirmed') AS confirmed_total,
           sum(s.amount) FILTER (WHERE c.confirmation_status = 'pending') AS pending_total,
           count(*) FILTER (WHERE c.confirmation_status = 'rejected') AS rejected_count
    FROM settlements AS s
    JOIN settlement_confirmations AS c USING (settlement_id)
    WHERE s.trip_id = :trip_id
    GROUP BY s.trip_id
),
-- Balance per member as in Q-04; settled members are left out.
movements AS (
    SELECT payer_user_id AS user_id, amount AS delta
    FROM expenses
    WHERE trip_id = :trip_id
    UNION ALL
    SELECT s.user_id, -s.share_amount
    FROM expense_shares AS s
    JOIN expenses AS e USING (expense_id)
    WHERE e.trip_id = :trip_id
    UNION ALL
    SELECT person.user_id, person.delta
    FROM settlements AS s
    JOIN settlement_confirmations AS c USING (settlement_id)
    CROSS JOIN LATERAL (VALUES (s.sender_user_id, s.amount),
                               (s.recipient_user_id, -s.amount)) AS person (user_id, delta)
    WHERE s.trip_id = :trip_id AND c.confirmation_status = 'confirmed'
),
member_balances AS (
    SELECT user_id, sum(delta) AS balance
    FROM movements
    GROUP BY user_id
    HAVING sum(delta) <> 0
),
balances AS (
    SELECT string_agg(u.display_name || ' ' || b.balance, ', '
                      ORDER BY b.balance DESC, u.display_name) AS open_balances,
           sum(b.balance) FILTER (WHERE b.user_id = :user_id) AS my_balance
    FROM member_balances AS b
    JOIN users AS u USING (user_id)
)
SELECT t.name AS trip,
       t.destination,
       t.start_date || ' .. ' || t.end_date AS dates,
       t.currency,
       t.trip_status,
       coalesce(m.active_members, 0) AS active_members,
       coalesce(m.open_invitations, 0) AS open_invitations,
       coalesce(u.scheduled_ahead, 0) AS activities_ahead,
       u.next_title AS next_activity,
       u.next_start AS next_activity_at,
       coalesce(r.total, 0) AS reservations,
       coalesce(r.confirmed, 0) AS reservations_confirmed,
       coalesce(r.pending, 0) AS reservations_pending,
       coalesce(r.cancelled, 0) AS reservations_cancelled,
       coalesce(sp.total_spent, 0) AS total_spent,
       sp.by_category AS spending_by_category,
       coalesce(p.confirmed_total, 0) AS payments_confirmed,
       coalesce(p.pending_total, 0) AS payments_pending,
       coalesce(p.rejected_count, 0) AS payments_rejected,
       coalesce(b.my_balance, 0) AS my_balance,
       b.open_balances
FROM trips AS t
LEFT JOIN members AS m USING (trip_id)
LEFT JOIN upcoming AS u USING (trip_id)
LEFT JOIN reservation_states AS r USING (trip_id)
LEFT JOIN spending AS sp USING (trip_id)
LEFT JOIN payments AS p USING (trip_id)
CROSS JOIN balances AS b  -- always exactly one row (an aggregate without GROUP BY)
WHERE t.trip_id = :trip_id;
