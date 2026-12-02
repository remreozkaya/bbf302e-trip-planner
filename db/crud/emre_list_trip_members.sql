-- CRUD demo | Ramazan Emre Özkaya | users, trip_members (FR-01, FR-03)
-- Reads a trip's members and their membership statuses, then accepts an open
-- invitation and shows the change. Runs inside BEGIN ... ROLLBACK.
--   psql -v ON_ERROR_STOP=1 -d trip_planner -f db/crud/emre_list_trip_members.sql

\set trip_id 1
\set invitee_id 5

BEGIN;

-- READ: members of the trip, organizer first.
SELECT u.user_id, u.display_name, u.email, m.membership_status,
       (t.organizer_user_id = u.user_id) AS is_organizer,
       inviter.display_name AS invited_by, m.joined_at, m.departed_at
FROM trip_members AS m
JOIN users AS u ON u.user_id = m.user_id
JOIN trips AS t ON t.trip_id = m.trip_id
LEFT JOIN users AS inviter ON inviter.user_id = m.invited_by_user_id
WHERE m.trip_id = :trip_id
ORDER BY is_organizer DESC, m.membership_status, u.display_name;

-- UPDATE: the invitee accepts; invitation fields are cleared on activation.
UPDATE trip_members
SET membership_status = 'active',
    joined_at = now(),
    invitation_token_hash = NULL,
    invitation_expires_at = NULL
WHERE trip_id = :trip_id AND user_id = :invitee_id AND membership_status = 'invited'
RETURNING trip_id, user_id, membership_status, joined_at;

SELECT membership_status, count(*) AS members
FROM trip_members WHERE trip_id = :trip_id
GROUP BY membership_status ORDER BY membership_status;

ROLLBACK;
