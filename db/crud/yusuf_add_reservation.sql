-- CRUD demo | Yusuf Kerem Bayraktar | trips, reservations (FR-02, FR-04)
-- Creates a trip with its organizer and two reservations, confirms one, shows two
-- rejected updates, then deletes the trip. Runs inside BEGIN ... ROLLBACK.
--   psql -v ON_ERROR_STOP=1 -d trip_planner -f db/crud/yusuf_add_reservation.sql

\set organizer_id 1

BEGIN;

-- CREATE: the organizer FK is deferred, so the trip and its membership go in together.
INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date, currency)
VALUES (:organizer_id, 'Winter in Prague', 'Prague, Czechia', '2027-01-08', '2027-01-13', 'EUR')
RETURNING trip_id AS new_trip_id \gset

INSERT INTO trip_members (trip_id, user_id, membership_status, joined_at)
VALUES (:new_trip_id, :organizer_id, 'active', now());

-- Force the deferred FK to be checked now, to show that it passes.
SET CONSTRAINTS ALL IMMEDIATE;
SET CONSTRAINTS ALL DEFERRED;

INSERT INTO reservations (trip_id, created_by_user_id, reservation_type, title, provider,
                          booking_reference, starts_at, ends_at)
VALUES
    (:new_trip_id, :organizer_id, 'transport', 'IST-PRG flight', 'Turkish Airlines',
     'TK-1767-PRG', '2027-01-08 07:40+03', '2027-01-08 09:20+01'),
    (:new_trip_id, :organizer_id, 'accommodation', 'Old Town apartment', 'Booking.com',
     'BKG-4417-RM', '2027-01-08 15:00+01', '2027-01-13 11:00+01');

-- READ: the trip with its reservations in chronological order.
SELECT t.name AS trip, t.destination, t.currency, t.trip_status,
       r.reservation_type, r.title, r.provider, r.starts_at, r.ends_at,
       r.reservation_status, creator.display_name AS created_by
FROM reservations AS r
JOIN trips AS t ON t.trip_id = r.trip_id
JOIN users AS creator ON creator.user_id = r.created_by_user_id
WHERE r.trip_id = :new_trip_id
ORDER BY r.starts_at;

-- UPDATE: the flight is confirmed and the booking reference is corrected.
UPDATE reservations
SET reservation_status = 'confirmed', booking_reference = 'TK-1767-PRG-OK'
WHERE trip_id = :new_trip_id AND reservation_type = 'transport'
RETURNING reservation_id, reservation_status, booking_reference;

SELECT reservation_status, count(*) AS reservations
FROM reservations WHERE trip_id = :new_trip_id
GROUP BY reservation_status ORDER BY reservation_status;

-- CONSTRAINT: a reservation that ends before it starts is rejected.
DO $$
BEGIN
    UPDATE reservations SET ends_at = starts_at - INTERVAL '1 day'
    WHERE trip_id = (SELECT max(trip_id) FROM trips) AND reservation_type = 'accommodation';
    RAISE EXCEPTION 'demo error: ends_at before starts_at was accepted';
EXCEPTION WHEN check_violation THEN
    RAISE NOTICE 'Rejected as expected: %', SQLERRM;
END $$;

-- CONSTRAINT: the currency list rejects anything outside TRY, EUR and USD.
DO $$
BEGIN
    UPDATE trips SET currency = 'GBP' WHERE trip_id = (SELECT max(trip_id) FROM trips);
    RAISE EXCEPTION 'demo error: unsupported currency was accepted';
EXCEPTION WHEN check_violation THEN
    RAISE NOTICE 'Rejected as expected: %', SQLERRM;
END $$;

-- DELETE: removing the trip removes its reservations (ON DELETE CASCADE).
DELETE FROM trips WHERE trip_id = :new_trip_id;
SELECT count(*) AS remaining_reservations FROM reservations WHERE trip_id = :new_trip_id;

ROLLBACK;
