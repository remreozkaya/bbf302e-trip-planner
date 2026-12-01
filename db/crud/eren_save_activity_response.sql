-- CRUD demo | Muhammed Eren Yetkin | activities, activity_responses (FR-05, FR-12)
-- Saves a member's vote and participation (insert or update in one statement),
-- shows the vote totals, then withdraws the response. Runs inside BEGIN ... ROLLBACK.
--   psql -v ON_ERROR_STOP=1 -d trip_planner -f db/crud/eren_save_activity_response.sql

\set activity_id 2
\set user_id 2

BEGIN;

-- CREATE / UPDATE: one response per (activity, member); a second save updates it.
INSERT INTO activity_responses (activity_id, user_id, vote, participation)
VALUES (:activity_id, :user_id, 'yes', 'undecided')
ON CONFLICT (activity_id, user_id)
DO UPDATE SET vote = EXCLUDED.vote, participation = EXCLUDED.participation
RETURNING activity_id, user_id, vote, participation;

INSERT INTO activity_responses (activity_id, user_id, vote, participation)
VALUES (:activity_id, :user_id, 'yes', 'going')
ON CONFLICT (activity_id, user_id)
DO UPDATE SET vote = EXCLUDED.vote, participation = EXCLUDED.participation
RETURNING activity_id, user_id, vote, participation, updated_at;

-- READ: vote and participation totals per activity of the trip.
SELECT a.activity_id, a.title, a.activity_status,
       count(r.user_id) FILTER (WHERE r.vote = 'yes') AS yes_votes,
       count(r.user_id) FILTER (WHERE r.vote = 'no')  AS no_votes,
       count(r.user_id) FILTER (WHERE r.participation = 'going') AS going
FROM activities AS a
LEFT JOIN activity_responses AS r ON r.activity_id = a.activity_id
WHERE a.trip_id = (SELECT trip_id FROM activities WHERE activity_id = :activity_id)
GROUP BY a.activity_id, a.title, a.activity_status
ORDER BY a.activity_id;

-- CONSTRAINT: a user who is not an active member of the trip cannot respond.
DO $$
BEGIN
    INSERT INTO activity_responses (activity_id, user_id, vote) VALUES (2, 6, 'yes');
    RAISE EXCEPTION 'demo error: non-member response was accepted';
EXCEPTION WHEN check_violation THEN
    RAISE NOTICE 'Rejected as expected: %', SQLERRM;
END $$;

-- DELETE: the member withdraws the response.
DELETE FROM activity_responses WHERE activity_id = :activity_id AND user_id = :user_id;

ROLLBACK;
