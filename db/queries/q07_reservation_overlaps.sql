-- Q-07 | Yusuf Kerem Bayraktar | FR-02, FR-10
-- Confirmed reservations of the same type whose periods overlap, for the organizer to review.
-- Half-open ranges, so a booking that ends exactly when the next one starts does not count;
-- a reservation without an end time is treated as a single instant.
--   psql -d trip_planner -v trip_id=1 -f db/queries/q07_reservation_overlaps.sql

\if :{?trip_id}
\else
    \set trip_id 1
\endif

WITH periods AS (
    SELECT reservation_id, reservation_type, title, provider, created_by_user_id,
           CASE WHEN ends_at IS NULL THEN tstzrange(starts_at, starts_at, '[]')
                ELSE tstzrange(starts_at, ends_at, '[)') END AS period
    FROM reservations
    WHERE trip_id = :trip_id AND reservation_status = 'confirmed'
)
SELECT a.reservation_type,
       a.title AS first_reservation,
       b.title AS second_reservation,
       lower(a.period * b.period) AS overlap_starts,
       upper(a.period * b.period) AS overlap_ends,
       ua.display_name AS first_added_by,
       ub.display_name AS second_added_by
FROM periods AS a
JOIN periods AS b
  ON b.reservation_id > a.reservation_id
 AND b.reservation_type = a.reservation_type
 AND a.period && b.period
JOIN users AS ua ON ua.user_id = a.created_by_user_id
JOIN users AS ub ON ub.user_id = b.created_by_user_id
ORDER BY a.reservation_type, overlap_starts, a.reservation_id, b.reservation_id;
