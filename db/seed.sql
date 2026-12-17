-- Small, consistent sample dataset for development and demos.
-- Repeatable: it empties every table and restarts identities, so the IDs used
-- below (users 1-6, trips 1-2, ...) are always the same.
--   psql -v ON_ERROR_STOP=1 -d trip_planner -f db/seed.sql
-- All people and e-mails are fictional. Every account's demo password is
-- TripPlanner!2026 (Werkzeug hash below).
-- One transaction: deferred constraints (organizer FK, expense split, settlement
-- confirmation) are checked at COMMIT, after related rows exist.

BEGIN;

TRUNCATE settlement_confirmations, settlements, expense_shares, expenses,
         reservations, activity_responses, activities, trip_members, trips, users
    RESTART IDENTITY CASCADE;

-- users: ids 1-6; user 1 is the system admin.
INSERT INTO users (email, password_hash, display_name, system_role, created_at) VALUES
    ('ayla.demir@example.com',  'scrypt:32768:8:1$7NtSXKjoohQGrVjL$0f1837bf382beb9cb88e999c7b1b0b228346773b8c49d4af8e2f40f726ef89dec40c0f16cedef17b2338ec5aa34d363449d9a0fb6703a5fb7dac327ae848c9de', 'Ayla Demir',   'admin', '2024-09-01 10:00+03'),
    ('baran.kaya@example.com',  'scrypt:32768:8:1$7NtSXKjoohQGrVjL$0f1837bf382beb9cb88e999c7b1b0b228346773b8c49d4af8e2f40f726ef89dec40c0f16cedef17b2338ec5aa34d363449d9a0fb6703a5fb7dac327ae848c9de', 'Baran Kaya',   'user', '2024-09-01 10:00+03'),
    ('cem.yildiz@example.com',  'scrypt:32768:8:1$7NtSXKjoohQGrVjL$0f1837bf382beb9cb88e999c7b1b0b228346773b8c49d4af8e2f40f726ef89dec40c0f16cedef17b2338ec5aa34d363449d9a0fb6703a5fb7dac327ae848c9de', 'Cem Yıldız',   'user', '2024-09-01 10:00+03'),
    ('deniz.aksoy@example.com', 'scrypt:32768:8:1$7NtSXKjoohQGrVjL$0f1837bf382beb9cb88e999c7b1b0b228346773b8c49d4af8e2f40f726ef89dec40c0f16cedef17b2338ec5aa34d363449d9a0fb6703a5fb7dac327ae848c9de', 'Deniz Aksoy',  'user', '2024-09-01 10:00+03'),
    ('ece.sahin@example.com',   'scrypt:32768:8:1$7NtSXKjoohQGrVjL$0f1837bf382beb9cb88e999c7b1b0b228346773b8c49d4af8e2f40f726ef89dec40c0f16cedef17b2338ec5aa34d363449d9a0fb6703a5fb7dac327ae848c9de', 'Ece Şahin',    'user', '2024-09-01 10:00+03'),
    ('feyza.arslan@example.com','scrypt:32768:8:1$7NtSXKjoohQGrVjL$0f1837bf382beb9cb88e999c7b1b0b228346773b8c49d4af8e2f40f726ef89dec40c0f16cedef17b2338ec5aa34d363449d9a0fb6703a5fb7dac327ae848c9de', 'Feyza Arslan', 'user', '2024-09-01 10:00+03');

-- trips: 1 = Rome (EUR, organizer 1), 2 = Cappadocia (TRY, organizer 2).
-- The organizer FK is deferred, so the memberships below can follow.
INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date, currency, created_at) VALUES
    (1, 'Rome Winter Break',  'Rome, Italy',         '2027-01-22', '2027-01-26', 'EUR', '2026-11-20 10:00+03'),
    (2, 'Cappadocia Weekend', 'Nevşehir, Türkiye',   '2027-02-05', '2027-02-07', 'TRY', '2026-11-22 20:00+03');

-- trip_members: organizers have no inviter; user 5 has an open invitation to
-- trip 1 (valid through February); user 6 joined trip 2 and left before any
-- money was recorded.
INSERT INTO trip_members (trip_id, user_id, membership_status, invited_by_user_id,
                          invitation_token_hash, invitation_expires_at, invited_at,
                          joined_at, departed_at) VALUES
    (1, 1, 'active',   NULL, NULL, NULL, NULL,                    '2026-11-20 10:00+03', NULL),
    (1, 2, 'active',   1,    NULL, NULL, '2026-11-20 10:05+03',   '2026-11-20 11:00+03', NULL),
    (1, 3, 'active',   1,    NULL, NULL, '2026-11-20 10:05+03',   '2026-11-20 12:30+03', NULL),
    (1, 4, 'active',   1,    NULL, NULL, '2026-11-20 10:05+03',   '2026-11-21 09:15+03', NULL),
    (1, 5, 'invited',  1, repeat('a1', 32), '2027-02-28 23:59+03', '2026-11-28 18:00+03', NULL, NULL),
    (2, 2, 'active',   NULL, NULL, NULL, NULL,                    '2026-11-22 20:00+03', NULL),
    (2, 3, 'active',   2,    NULL, NULL, '2026-11-22 20:10+03',   '2026-11-22 21:00+03', NULL),
    (2, 5, 'active',   2,    NULL, NULL, '2026-11-22 20:10+03',   '2026-11-23 08:45+03', NULL),
    (2, 6, 'departed', 2,    NULL, NULL, '2026-11-22 20:10+03',   '2026-11-23 10:00+03', '2026-11-25 17:30+03');

-- activities: ids 1-3 in Rome, 4 in Cappadocia. Activity 3 has no responses.
INSERT INTO activities (trip_id, created_by_user_id, title, description, location,
                        starts_at, ends_at, activity_status) VALUES
    (1, 2, 'Colosseum guided tour', 'Skip-the-line group tour', 'Piazza del Colosseo',
        '2027-01-23 10:00+01', '2027-01-23 13:00+01', 'scheduled'),
    (1, 3, 'Vatican Museums', 'Sistine Chapel and museums', 'Viale Vaticano',
        NULL, NULL, 'proposed'),
    (1, 4, 'Trastevere food walk', 'Evening street-food walk', 'Trastevere',
        NULL, NULL, 'proposed'),
    (2, 3, 'Hot air balloon ride', 'Sunrise flight over Göreme', 'Göreme',
        '2027-02-06 05:30+03', '2027-02-06 08:00+03', 'scheduled');

-- activity_responses: only active members of the activity's trip may respond.
INSERT INTO activity_responses (activity_id, user_id, vote, participation) VALUES
    (1, 1, 'yes',     'going'),
    (1, 2, 'yes',     'going'),
    (1, 3, 'no',      'undecided'),
    (1, 4, 'abstain', 'not_going'),
    (2, 1, 'yes',     'going'),
    (2, 3, 'yes',     'going'),
    (4, 2, 'yes',     'going'),
    (4, 3, 'yes',     'going'),
    (4, 5, 'no',      'not_going');

-- reservations: manual booking records; status never creates an expense.
INSERT INTO reservations (trip_id, created_by_user_id, reservation_type, title, provider,
                          booking_reference, starts_at, ends_at, reservation_status) VALUES
    (1, 1, 'accommodation', 'Hotel Artemide, 3 rooms', 'Hotel Artemide', 'ART-48213',
        '2027-01-22 14:00+01', '2027-01-26 11:00+01', 'confirmed'),
    (1, 2, 'transport', 'IST to FCO flight', 'Turkish Airlines', 'TK1861',
        '2027-01-22 08:30+03', '2027-01-22 09:25+01', 'confirmed'),
    (2, 3, 'activity', 'Balloon flight booking', 'Kapadokya Balloons', NULL,
        '2027-02-06 05:30+03', NULL, 'pending');

-- expenses: ids 1-4 and 7 in Rome (EUR), 5-6 and 8 in Cappadocia (TRY). Both trips
-- are still ahead, so these are bookings and purchases made before departure.
-- Equal splits give leftover cents to the lowest user_id first.
INSERT INTO expenses (trip_id, payer_user_id, created_by_user_id, amount, expense_date,
                      category, description, split_method, created_at, updated_at) VALUES
    (1, 1, 1,  480.00, '2026-12-02', 'accommodation', 'Hotel deposit, 4 nights',   'equal',    '2026-12-02 19:00+03', '2026-12-02 19:00+03'),
    (1, 2, 2,  100.00, '2026-12-03', 'food',          'Trastevere dinner deposit', 'equal',    '2026-12-03 20:15+03', '2026-12-03 20:15+03'),
    (1, 3, 3,   75.00, '2026-12-05', 'activities',    'Colosseum tickets',         'custom',   '2026-12-05 11:30+03', '2026-12-05 11:30+03'),
    (1, 4, 4,   18.50, '2026-12-06', 'shopping',      'Travel adapter',            'personal', '2026-12-06 14:00+03', '2026-12-06 14:00+03'),
    (2, 2, 2, 3000.00, '2026-12-01', 'transport',     'Minivan rental deposit',    'equal',    '2026-12-01 10:00+03', '2026-12-01 10:00+03'),
    (2, 5, 5, 1450.00, '2026-12-04', 'food',          'Testi kebab dinner deposit', 'equal',   '2026-12-04 21:00+03', '2026-12-04 21:00+03'),
    (1, 1, 1,   24.00, '2026-12-06', 'food',          'Snacks at the planning meeting', 'equal', '2026-12-06 18:30+03', '2026-12-06 18:30+03'),
    (2, 3, 3,  600.00, '2026-12-05', 'food',          'Village breakfast, prepaid', 'equal',   '2026-12-05 09:45+03', '2026-12-05 09:45+03');

-- expense_shares: every expense's shares sum exactly to its amount.
INSERT INTO expense_shares (expense_id, user_id, share_amount) VALUES
    (1, 1, 120.00), (1, 2, 120.00), (1, 3, 120.00), (1, 4, 120.00),  -- 480.00 / 4
    (2, 1,  33.34), (2, 2,  33.33), (2, 3,  33.33),                  -- 100.00 / 3
    (3, 2,  30.00), (3, 3,  30.00), (3, 4,  15.00),                  -- custom, 75.00
    (4, 4,  18.50),                                                  -- personal
    (5, 2, 1000.00), (5, 3, 1000.00), (5, 5, 1000.00),               -- 3000.00 / 3
    (6, 2, 483.34), (6, 3, 483.33), (6, 5, 483.33),                  -- 1450.00 / 3
    (7, 1,   6.00), (7, 2,   6.00), (7, 3,   6.00), (7, 4,   6.00),  -- 24.00 / 4
    (8, 2, 200.00), (8, 3, 200.00), (8, 5, 200.00);                  -- 600.00 / 3

-- settlements: 1 confirmed, 2 pending, 3 rejected. Each gets exactly one
-- confirmation row in this transaction; only the recipient can respond.
INSERT INTO settlements (trip_id, sender_user_id, recipient_user_id, recorded_by_user_id,
                         amount, paid_on, note, created_at, updated_at) VALUES
    (1, 4, 1, 4, 135.00, '2026-12-08', 'Bank transfer',  '2026-12-08 12:00+03', '2026-12-08 12:00+03'),
    (1, 2, 1, 2,  83.33, '2026-12-10', 'Cash',           '2026-12-10 18:00+03', '2026-12-10 18:00+03'),
    (2, 5, 2, 5,  33.33, '2026-12-09', 'Mobile payment', '2026-12-09 13:00+03', '2026-12-09 13:00+03');

INSERT INTO settlement_confirmations (settlement_id, confirmation_status, responded_by_user_id,
                                      responded_at, response_note) VALUES
    (1, 'confirmed', 1,    '2026-12-08 21:00+03', NULL),
    (2, 'pending',   NULL, NULL,                  NULL),
    (3, 'rejected',  2,    '2026-12-10 20:00+03', 'Not received yet');

COMMIT;
