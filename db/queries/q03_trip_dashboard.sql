-- Q-03 | Yusuf Kerem Bayraktar | FR-10
-- Trip dashboard in one statement: membership, upcoming scheduled activities,
-- reservation states, spending per category and payment progress.
-- Every panel is aggregated to one row per trip before the joins, so no panel
-- multiplies another's totals. Settlements are payments, never spending.
--   psql -d trip_planner -v trip_id=1 -f db/queries/q03_trip_dashboard.sql

\if :{?trip_id}
\else
    \set trip_id 1
\endif

\x on

WITH members AS (
    SELECT trip_id,
           count(*) FILTER (WHERE membership_status = 'active') AS active_members,
           count(*) FILTER (WHERE membership_status = 'invited') AS open_invitations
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
       coalesce(p.rejected_count, 0) AS payments_rejected
FROM trips AS t
LEFT JOIN members AS m USING (trip_id)
LEFT JOIN upcoming AS u USING (trip_id)
LEFT JOIN reservation_states AS r USING (trip_id)
LEFT JOIN spending AS sp USING (trip_id)
LEFT JOIN payments AS p USING (trip_id)
WHERE t.trip_id = :trip_id;
