-- Constraint verification | Efe Arda Demir | M3 report, section 3.3
-- Tries to break each important key, CHECK, FK and trigger rule on the seeded
-- database (python db/seed.py) and records whether PostgreSQL rejected it.
-- Every attempt runs in its own subtransaction and the whole script ends with
-- ROLLBACK, so no test row is left behind and the script can be re-run.
-- Deferred rules (split sums, settlement confirmations, organizer FK) are
-- switched to IMMEDIATE so they are checked at the end of each statement.
--   psql -d trip_planner -v ON_ERROR_STOP=1 -f db/checks/constraint_verification.sql
-- Expected: every row says PASS.

BEGIN;
SET CONSTRAINTS ALL IMMEDIATE;

CREATE TEMP TABLE results (
    test_no SERIAL,
    rule TEXT,
    expected_sqlstate TEXT,
    actual_sqlstate TEXT,
    message TEXT
) ON COMMIT DROP;

-- Runs one statement; if it succeeds it is undone and reported as FAIL.
CREATE FUNCTION pg_temp.expect_rejection(rule TEXT, expected TEXT, statement TEXT)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    BEGIN
        EXECUTE statement;
        RAISE EXCEPTION 'statement was accepted' USING ERRCODE = 'P0001';
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO results (rule, expected_sqlstate, actual_sqlstate, message)
        VALUES (rule, expected, SQLSTATE, SQLERRM);
    END;
END;
$$;

-- users
SELECT pg_temp.expect_rejection('users: e-mail unique regardless of case', '23505',
  $q$INSERT INTO users (email, password_hash, display_name)
     VALUES ('ayla.demir@example.com', 'x', 'Copy')$q$);
SELECT pg_temp.expect_rejection('users: e-mail stored lower-case and trimmed', '23514',
  $q$INSERT INTO users (email, password_hash, display_name)
     VALUES ('New.User@Example.com', 'x', 'New')$q$);
SELECT pg_temp.expect_rejection('users: active account needs credentials', '23514',
  $q$INSERT INTO users (email, password_hash, display_name) VALUES (NULL, NULL, 'Ghost')$q$);
SELECT pg_temp.expect_rejection('users: RESTRICT delete of a user with history', '23503',
  $q$DELETE FROM users WHERE user_id = 1$q$);

-- trips
SELECT pg_temp.expect_rejection('trips: end_date >= start_date', '23514',
  $q$UPDATE trips SET end_date = start_date - 1 WHERE trip_id = 1$q$);
SELECT pg_temp.expect_rejection('trips: currency in TRY/EUR/USD', '23514',
  $q$INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date, currency)
     VALUES (1, 'Pound trip', 'London', '2027-01-01', '2027-01-02', 'GBP')$q$);
SELECT pg_temp.expect_rejection('trips: organizer must be a member (deferred FK)', '23503',
  $q$INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date, currency)
     VALUES (1, 'No organizer row', 'Nowhere', '2027-01-01', '2027-01-02', 'EUR')$q$);
SELECT pg_temp.expect_rejection('trips: no delete with financial history (trigger)', '23514',
  $q$DELETE FROM trips WHERE trip_id = 1$q$);
SELECT pg_temp.expect_rejection('trips: currency locked after first expense (trigger)', '23514',
  $q$UPDATE trips SET currency = 'USD' WHERE trip_id = 1$q$);

-- trip_members
SELECT pg_temp.expect_rejection('trip_members: one row per (trip, user) (composite PK)', '23505',
  $q$INSERT INTO trip_members (trip_id, user_id, membership_status, joined_at)
     VALUES (1, 2, 'active', now())$q$);
SELECT pg_temp.expect_rejection('trip_members: user must exist (FK)', '23503',
  $q$INSERT INTO trip_members (trip_id, user_id, membership_status, joined_at)
     VALUES (1, 999999, 'active', now())$q$);
SELECT pg_temp.expect_rejection('trip_members: invitation needs token and expiry', '23514',
  $q$INSERT INTO trip_members (trip_id, user_id, membership_status, invited_by_user_id, invited_at)
     VALUES (1, 6, 'invited', 1, now())$q$);
SELECT pg_temp.expect_rejection('trip_members: active member needs joined_at', '23514',
  $q$INSERT INTO trip_members (trip_id, user_id, membership_status) VALUES (1, 6, 'active')$q$);

-- activities and activity_responses
SELECT pg_temp.expect_rejection('activities: scheduled needs start and end', '23514',
  $q$INSERT INTO activities (trip_id, created_by_user_id, title, activity_status)
     VALUES (1, 1, 'No times', 'scheduled')$q$);
SELECT pg_temp.expect_rejection('activities: proposer must be a trip member (composite FK)', '23503',
  $q$INSERT INTO activities (trip_id, created_by_user_id, title) VALUES (1, 10, 'Outsider idea')$q$);
SELECT pg_temp.expect_rejection('activity_responses: vote in yes/no/abstain', '23514',
  $q$INSERT INTO activity_responses (activity_id, user_id, vote)
     VALUES ((SELECT min(activity_id) FROM activities WHERE trip_id = 1), 1, 'maybe')$q$);
SELECT pg_temp.expect_rejection('activity_responses: only active members vote (trigger)', '23514',
  $q$INSERT INTO activity_responses (activity_id, user_id, vote)
     VALUES ((SELECT min(activity_id) FROM activities WHERE trip_id = 1), 5, 'yes')$q$);

-- reservations
SELECT pg_temp.expect_rejection('reservations: ends_at >= starts_at', '23514',
  $q$INSERT INTO reservations (trip_id, created_by_user_id, reservation_type, title, starts_at, ends_at)
     VALUES (1, 1, 'transport', 'Backwards', '2026-12-20 10:00+03', '2026-12-20 09:00+03')$q$);
SELECT pg_temp.expect_rejection('reservations: creator must be a trip member (composite FK)', '23503',
  $q$INSERT INTO reservations (trip_id, created_by_user_id, reservation_type, title, starts_at)
     VALUES (1, 10, 'transport', 'Outsider bus', '2026-12-20 10:00+03')$q$);

-- expenses and expense_shares
SELECT pg_temp.expect_rejection('expenses: amount > 0', '23514',
  $q$UPDATE expenses SET amount = 0 WHERE expense_id = 1$q$);
SELECT pg_temp.expect_rejection('expenses: payer must be in the same trip (composite FK)', '23503',
  $q$UPDATE expenses SET payer_user_id = 10 WHERE expense_id = 1$q$);
SELECT pg_temp.expect_rejection('expenses: cannot move to another trip (trigger)', '23514',
  $q$UPDATE expenses SET trip_id = 2 WHERE expense_id = 1$q$);
SELECT pg_temp.expect_rejection('expenses: needs shares (deferred trigger)', '23514',
  $q$INSERT INTO expenses (trip_id, payer_user_id, created_by_user_id, amount, expense_date,
                          category, description, split_method)
     VALUES (1, 1, 1, 40.00, '2026-12-19', 'food', 'No shares', 'equal')$q$);
SELECT pg_temp.expect_rejection('expense_shares: shares must add up to the amount (deferred trigger)', '23514',
  $q$WITH e AS (
         INSERT INTO expenses (trip_id, payer_user_id, created_by_user_id, amount, expense_date,
                               category, description, split_method)
         VALUES (1, 1, 1, 100.00, '2026-12-19', 'food', 'Wrong split', 'custom')
         RETURNING expense_id)
     INSERT INTO expense_shares (expense_id, user_id, share_amount)
     SELECT expense_id, 1, 60.00 FROM e UNION ALL SELECT expense_id, 2, 30.00 FROM e$q$);
SELECT pg_temp.expect_rejection('expense_shares: share holder must have joined the trip (trigger)', '23514',
  $q$WITH e AS (
         INSERT INTO expenses (trip_id, payer_user_id, created_by_user_id, amount, expense_date,
                               category, description, split_method)
         VALUES (1, 1, 1, 10.00, '2026-12-19', 'food', 'Invitee share', 'personal')
         RETURNING expense_id)
     INSERT INTO expense_shares (expense_id, user_id, share_amount) SELECT expense_id, 5, 10.00 FROM e$q$);
SELECT pg_temp.expect_rejection('expense_shares: one share per (expense, user) (composite PK)', '23505',
  $q$INSERT INTO expense_shares (expense_id, user_id, share_amount)
     SELECT expense_id, user_id, share_amount FROM expense_shares WHERE expense_id = 1 LIMIT 1$q$);
SELECT pg_temp.expect_rejection('expense_shares: share_amount >= 0', '23514',
  $q$UPDATE expense_shares SET share_amount = -1 WHERE expense_id = 1$q$);

-- settlements and settlement_confirmations
SELECT pg_temp.expect_rejection('settlements: sender <> recipient', '23514',
  $q$INSERT INTO settlements (trip_id, sender_user_id, recipient_user_id, recorded_by_user_id, amount, paid_on)
     VALUES (1, 2, 2, 2, 10.00, '2026-12-21')$q$);
SELECT pg_temp.expect_rejection('settlements: needs a confirmation row (deferred trigger)', '23514',
  $q$INSERT INTO settlements (trip_id, sender_user_id, recipient_user_id, recorded_by_user_id, amount, paid_on)
     VALUES (1, 2, 1, 2, 10.00, '2026-12-21')$q$);
SELECT pg_temp.expect_rejection('settlement_confirmations: only the recipient responds (composite FK)', '23503',
  $q$UPDATE settlement_confirmations
     SET confirmation_status = 'confirmed', responded_by_user_id = 3, responded_at = now()
     WHERE settlement_id = (SELECT min(settlement_id) FROM settlements WHERE trip_id = 1 AND recipient_user_id <> 3)$q$);
SELECT pg_temp.expect_rejection('settlement_confirmations: answered status needs responder and time', '23514',
  $q$UPDATE settlement_confirmations SET confirmation_status = 'rejected', responded_by_user_id = NULL,
         responded_at = NULL
     WHERE settlement_id = (SELECT min(settlement_id) FROM settlements WHERE trip_id = 1)$q$);
SELECT pg_temp.expect_rejection('settlement_confirmations: cannot be deleted alone (deferred trigger)', '23514',
  $q$DELETE FROM settlement_confirmations
     WHERE settlement_id = (SELECT min(settlement_id) FROM settlements WHERE trip_id = 1)$q$);

SELECT test_no AS "#",
       CASE WHEN actual_sqlstate = expected_sqlstate THEN 'PASS' ELSE 'FAIL' END AS result,
       rule,
       actual_sqlstate AS sqlstate,
       left(message, 90) AS database_message
FROM results
ORDER BY test_no;

ROLLBACK;
