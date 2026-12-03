-- settlements | Owner: Kıvanç Atasoy
-- Loaded by db/schema.sql in dependency order; do not run on its own.

-- Table 9: Kıvanç Atasoy
CREATE TABLE settlements (
    settlement_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trip_id INTEGER NOT NULL REFERENCES trips (trip_id) ON DELETE RESTRICT,
    sender_user_id INTEGER NOT NULL,
    recipient_user_id INTEGER NOT NULL CHECK (recipient_user_id <> sender_user_id),
    recorded_by_user_id INTEGER NOT NULL,
    amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0 AND amount <= 9999999999.99),
    paid_on DATE NOT NULL,
    note VARCHAR(200),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (trip_id, sender_user_id) REFERENCES trip_members (trip_id, user_id),
    FOREIGN KEY (trip_id, recipient_user_id) REFERENCES trip_members (trip_id, user_id),
    FOREIGN KEY (trip_id, recorded_by_user_id) REFERENCES trip_members (trip_id, user_id),
    UNIQUE (settlement_id, recipient_user_id)
);

CREATE INDEX settlements_trip_idx ON settlements (trip_id);
