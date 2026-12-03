-- The Boyz | BBF 302E | Group Travel Expense & Activity Planner
-- Creates the whole PostgreSQL 16 schema on an empty database.
-- Run with psql (\ir is a psql command):
--   psql -v ON_ERROR_STOP=1 -d trip_planner -f db/schema.sql
-- Flask owns authorization, membership lifecycle, cent allocation, input scale
-- validation and balance checks. Financial and membership transactions must
-- follow the lock order in the report, including locking the relevant trip.

BEGIN;

\ir tables/users.sql
\ir tables/trips.sql
\ir tables/trip_members.sql

-- trips and trip_members reference each other, so the organizer FK is added
-- once both exist. Deferred: a trip and its organizer membership are inserted
-- in the same transaction.
ALTER TABLE trips
    ADD CONSTRAINT trips_organizer_membership_fk
    FOREIGN KEY (trip_id, organizer_user_id)
    REFERENCES trip_members (trip_id, user_id)
    DEFERRABLE INITIALLY DEFERRED;

\ir tables/activities.sql
\ir tables/activity_responses.sql
\ir tables/reservations.sql
\ir tables/expenses.sql
\ir tables/expense_shares.sql
\ir tables/settlements.sql
\ir tables/settlement_confirmations.sql

\ir triggers.sql

COMMIT;
