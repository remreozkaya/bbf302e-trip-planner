-- reservations | Owner: Yusuf Kerem Bayraktar
-- Loaded by db/schema.sql in dependency order; do not run on its own.

-- Table 6: Yusuf Kerem Bayraktar
CREATE TABLE reservations (
    reservation_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trip_id INTEGER NOT NULL REFERENCES trips (trip_id) ON DELETE CASCADE,
    created_by_user_id INTEGER NOT NULL,
    reservation_type VARCHAR(15) NOT NULL
        CHECK (reservation_type IN ('accommodation', 'transport', 'activity')),
    title VARCHAR(120) NOT NULL CHECK (btrim(title) <> ''),
    provider VARCHAR(120),
    booking_reference VARCHAR(60),
    starts_at TIMESTAMPTZ NOT NULL,
    ends_at TIMESTAMPTZ CHECK (ends_at >= starts_at),
    reservation_status VARCHAR(10) NOT NULL DEFAULT 'pending'
        CHECK (reservation_status IN ('pending', 'confirmed', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (trip_id, created_by_user_id) REFERENCES trip_members (trip_id, user_id)
);

-- Supports the chronological reservation list and the trip dashboard.
CREATE INDEX reservations_trip_starts_idx ON reservations (trip_id, starts_at);
