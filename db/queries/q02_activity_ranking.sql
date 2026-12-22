-- Q-02 | Muhammed Eren Yetkin | FR-05, FR-12
-- Proposed and scheduled activities of a trip ranked by vote score (yes votes - no votes).
-- LEFT JOIN keeps activities nobody has answered yet (score 0); FILTER counts
-- each kind of response in one pass; DENSE_RANK gives tied scores the same rank.
-- Ties are listed by how many members are going.
--   psql -d trip_planner -v trip_id=1 -f db/queries/q02_activity_ranking.sql

\if :{?trip_id}
\else
    \set trip_id 1
\endif

SELECT DENSE_RANK() OVER (
           ORDER BY count(r.user_id) FILTER (WHERE r.vote = 'yes')
                  - count(r.user_id) FILTER (WHERE r.vote = 'no') DESC
       ) AS rank,
       a.title,
       a.activity_status,
       u.display_name AS proposed_by,
       count(r.user_id) FILTER (WHERE r.vote = 'yes') AS yes_votes,
       count(r.user_id) FILTER (WHERE r.vote = 'no') AS no_votes,
       count(r.user_id) FILTER (WHERE r.vote = 'yes')
         - count(r.user_id) FILTER (WHERE r.vote = 'no') AS score,
       count(r.user_id) FILTER (WHERE r.participation = 'going') AS going
FROM activities AS a
JOIN users AS u ON u.user_id = a.created_by_user_id
LEFT JOIN activity_responses AS r
  ON r.activity_id = a.activity_id
 AND EXISTS (
     SELECT 1 FROM trip_members AS m
     WHERE m.trip_id = a.trip_id AND m.user_id = r.user_id
       AND m.membership_status = 'active'
 )
WHERE a.trip_id = :trip_id AND a.activity_status IN ('proposed', 'scheduled')
GROUP BY a.activity_id, u.display_name
ORDER BY rank, going DESC, a.title;
