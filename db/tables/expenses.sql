-- expenses | Owner: Efe Arda Demir
-- Loaded by db/schema.sql in dependency order; do not run on its own.

-- Table 7: Efe Arda Demir
CREATE TABLE expenses (
    expense_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trip_id INTEGER NOT NULL REFERENCES trips (trip_id) ON DELETE RESTRICT,
    payer_user_id INTEGER NOT NULL,
    created_by_user_id INTEGER NOT NULL,
    amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0 AND amount <= 9999999999.99),
    expense_date DATE NOT NULL,
    category VARCHAR(15) NOT NULL
        CHECK (category IN ('accommodation', 'transport', 'food', 'activities', 'shopping', 'other')),
    description VARCHAR(200) NOT NULL CHECK (btrim(description) <> ''),
    split_method VARCHAR(10) NOT NULL CHECK (split_method IN ('equal', 'custom', 'personal')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (trip_id, payer_user_id) REFERENCES trip_members (trip_id, user_id),
    FOREIGN KEY (trip_id, created_by_user_id) REFERENCES trip_members (trip_id, user_id)
);

CREATE INDEX expenses_trip_date_idx ON expenses (trip_id, expense_date);
