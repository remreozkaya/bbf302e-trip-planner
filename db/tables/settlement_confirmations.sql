-- settlement_confirmations | Owner: Kıvanç Atasoy
-- Loaded by db/schema.sql in dependency order; do not run on its own.

-- Table 10: Kıvanç Atasoy
CREATE TABLE settlement_confirmations (
    settlement_id INTEGER PRIMARY KEY REFERENCES settlements (settlement_id) ON DELETE CASCADE,
    confirmation_status VARCHAR(10) NOT NULL DEFAULT 'pending'
        CHECK (confirmation_status IN ('pending', 'confirmed', 'rejected')),
    responded_by_user_id INTEGER REFERENCES users (user_id) ON DELETE RESTRICT,
    responded_at TIMESTAMPTZ,
    response_note VARCHAR(200),
    FOREIGN KEY (settlement_id, responded_by_user_id)
        REFERENCES settlements (settlement_id, recipient_user_id),
    CONSTRAINT settlement_confirmations_response_fields CHECK (
        (confirmation_status = 'pending'
            AND responded_by_user_id IS NULL AND responded_at IS NULL)
        OR (confirmation_status IN ('confirmed', 'rejected')
            AND responded_by_user_id IS NOT NULL AND responded_at IS NOT NULL)
    )
);
