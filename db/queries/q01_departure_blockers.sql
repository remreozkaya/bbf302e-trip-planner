-- Q-01 | Ramazan Emre Özkaya | FR-01, FR-03
-- Trips that stop a user from leaving (or from closing the account).
-- The user's balance per trip is the sum of four movements: paid expenses (+),
-- own shares (-), confirmed payments sent (+), confirmed payments received (-).
-- A trip blocks if that balance is not zero, a payment involving the user is
-- still pending, or the user is the trip's organizer.
-- An empty result means the user may leave every trip.
-- Without trip_id all of the user's active trips are checked (account closure).
--   psql -d trip_planner -v user_id=3 -f db/queries/q01_departure_blockers.sql
--   psql -d trip_planner -v user_id=3 -v trip_id=1 -f db/queries/q01_departure_blockers.sql

\if :{?user_id}
\else
    \set user_id 3
\endif
\if :{?trip_id}
\else
    \set trip_id NULL
\endif

WITH movements AS (
    SELECT e.trip_id, e.amount AS delta
    FROM expenses AS e
    WHERE e.payer_user_id = :user_id
    UNION ALL
    SELECT e.trip_id, -s.share_amount
    FROM expense_shares AS s
    JOIN expenses AS e ON e.expense_id = s.expense_id
    WHERE s.user_id = :user_id
    UNION ALL
    SELECT st.trip_id, st.amount
    FROM settlements AS st
    JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
    WHERE st.sender_user_id = :user_id AND c.confirmation_status = 'confirmed'
    UNION ALL
    SELECT st.trip_id, -st.amount
    FROM settlements AS st
    JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
    WHERE st.recipient_user_id = :user_id AND c.confirmation_status = 'confirmed'
),
balances AS (
    SELECT trip_id, sum(delta) AS balance
    FROM movements
    GROUP BY trip_id
),
checks AS (
    SELECT t.trip_id, t.name,
           coalesce(b.balance, 0) AS balance,
           EXISTS (
               SELECT 1
               FROM settlements AS st
               JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
               WHERE st.trip_id = t.trip_id AND c.confirmation_status = 'pending'
                 AND :user_id IN (st.sender_user_id, st.recipient_user_id)
           ) AS has_pending,
           (t.organizer_user_id = :user_id) AS is_organizer
    FROM trip_members AS m
    JOIN trips AS t ON t.trip_id = m.trip_id
    LEFT JOIN balances AS b ON b.trip_id = m.trip_id
    WHERE m.user_id = :user_id AND m.membership_status = 'active'
      AND (:trip_id::integer IS NULL OR m.trip_id = :trip_id::integer)
)
SELECT trip_id, name, balance, has_pending, is_organizer
FROM checks
WHERE balance <> 0 OR has_pending OR is_organizer
ORDER BY trip_id;
