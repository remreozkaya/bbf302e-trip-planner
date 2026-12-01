-- trip_members | Owner: Ramazan Emre Özkaya
-- Loaded by db/schema.sql in dependency order; do not run on its own.

-- Table 2: Ramazan Emre Özkaya
CREATE TABLE trip_members (
    trip_id INTEGER NOT NULL REFERENCES trips (trip_id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users (user_id) ON DELETE RESTRICT,
    membership_status VARCHAR(10) NOT NULL
        CHECK (membership_status IN ('invited', 'active', 'departed')),
    invited_by_user_id INTEGER REFERENCES users (user_id) ON DELETE RESTRICT
        CHECK (invited_by_user_id <> user_id),
    invitation_token_hash CHAR(64) UNIQUE,
    invitation_expires_at TIMESTAMPTZ,
    invited_at TIMESTAMPTZ,
    joined_at TIMESTAMPTZ,
    departed_at TIMESTAMPTZ,
    PRIMARY KEY (trip_id, user_id),
    CONSTRAINT trip_members_invitation_fields CHECK (
        (invitation_token_hash IS NOT NULL) = (membership_status = 'invited')
        AND (invitation_expires_at IS NOT NULL) = (membership_status = 'invited')
        AND (membership_status <> 'invited'
            OR (invited_by_user_id IS NOT NULL AND invited_at IS NOT NULL))
    ),
    CONSTRAINT trip_members_membership_dates CHECK (
        (membership_status = 'active' AND joined_at IS NOT NULL AND departed_at IS NULL)
        OR (membership_status = 'departed' AND joined_at IS NOT NULL AND departed_at IS NOT NULL)
        OR (membership_status = 'invited'
            AND (joined_at IS NOT NULL) = (departed_at IS NOT NULL))
    ),
    CONSTRAINT trip_members_departure_after_join CHECK (departed_at >= joined_at)
);

CREATE INDEX trip_members_user_idx ON trip_members (user_id);
