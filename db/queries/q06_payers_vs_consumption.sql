-- Q-06 | Kıvanç Atasoy | FR-08, FR-10
-- Who pays most for the group compared with their own consumption.
-- Two aggregated subqueries (total paid per payer, total share per participant)
-- are LEFT JOINed from trip_members. ratio = paid / NULLIF(consumed, 0), so a
-- member who consumed nothing gets NULL instead of a division error and is
-- listed last. Top 5.
--   psql -d trip_planner -v trip_id=1 -f db/queries/q06_payers_vs_consumption.sql

\if :{?trip_id}
\else
    \set trip_id 1
\endif

WITH paid AS (
    SELECT payer_user_id AS user_id, sum(amount) AS total_paid
    FROM expenses
    WHERE trip_id = :trip_id
    GROUP BY payer_user_id
),
consumed AS (
    SELECT s.user_id, sum(s.share_amount) AS total_consumed
    FROM expense_shares AS s
    JOIN expenses AS e ON e.expense_id = s.expense_id
    WHERE e.trip_id = :trip_id
    GROUP BY s.user_id
)
SELECT u.display_name AS member,
       m.membership_status,
       coalesce(p.total_paid, 0) AS total_paid,
       coalesce(c.total_consumed, 0) AS total_consumed,
       round(coalesce(p.total_paid, 0) / NULLIF(c.total_consumed, 0), 2) AS paid_to_consumed
FROM trip_members AS m
JOIN users AS u ON u.user_id = m.user_id
LEFT JOIN paid AS p ON p.user_id = m.user_id
LEFT JOIN consumed AS c ON c.user_id = m.user_id
WHERE m.trip_id = :trip_id AND m.joined_at IS NOT NULL
ORDER BY paid_to_consumed DESC NULLS LAST, total_paid DESC, member
LIMIT 5;
