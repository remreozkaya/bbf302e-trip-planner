-- trips | Owner: Yusuf Kerem Bayraktar
-- Loaded by db/schema.sql in dependency order; do not run on its own.

-- Table 5: Yusuf Kerem Bayraktar
CREATE TABLE trips (
    trip_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organizer_user_id INTEGER NOT NULL,
    name VARCHAR(100) NOT NULL CHECK (btrim(name) <> ''),
    destination VARCHAR(120) NOT NULL CHECK (btrim(destination) <> ''),
    start_date DATE NOT NULL,
    end_date DATE NOT NULL CHECK (end_date >= start_date),
    currency CHAR(3) NOT NULL CHECK (currency IN ('TRY', 'EUR', 'USD')),
    trip_status VARCHAR(10) NOT NULL DEFAULT 'active'
        CHECK (trip_status IN ('active', 'archived')),
    has_financial_history BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The deferred organizer FK is added in db/schema.sql, after trip_members exists.
