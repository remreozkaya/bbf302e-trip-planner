-- users | Owner: Ramazan Emre Özkaya
-- Loaded by db/schema.sql in dependency order; do not run on its own.

-- Table 1: Ramazan Emre Özkaya
CREATE TABLE users (
    user_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email VARCHAR(254),
    password_hash VARCHAR(255),
    display_name VARCHAR(80) NOT NULL CHECK (btrim(display_name) <> ''),
    system_role VARCHAR(10) NOT NULL DEFAULT 'user'
        CHECK (system_role IN ('user', 'admin')),
    account_status VARCHAR(10) NOT NULL DEFAULT 'active'
        CHECK (account_status IN ('active', 'suspended', 'closed')),
    session_version INTEGER NOT NULL DEFAULT 0 CHECK (session_version >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at TIMESTAMPTZ,
    CONSTRAINT users_email_normalized CHECK (
        email = lower(btrim(email)) AND email <> ''
    ),
    CONSTRAINT users_credentials_required CHECK (
        account_status = 'closed'
        OR (email IS NOT NULL AND password_hash IS NOT NULL AND btrim(password_hash) <> '')
    ),
    CONSTRAINT users_closed_at_matches_status CHECK (
        (closed_at IS NOT NULL) = (account_status = 'closed')
    )
);

CREATE UNIQUE INDEX users_email_lower_uidx ON users (lower(email));
