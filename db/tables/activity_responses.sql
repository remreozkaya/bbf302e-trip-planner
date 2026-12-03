-- activity_responses | Owner: Muhammed Eren Yetkin
-- Loaded by db/schema.sql in dependency order; do not run on its own.

-- Table 4: Muhammed Eren Yetkin
CREATE TABLE activity_responses (
    activity_id INTEGER NOT NULL REFERENCES activities (activity_id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users (user_id) ON DELETE RESTRICT,
    vote VARCHAR(8) NOT NULL DEFAULT 'abstain' CHECK (vote IN ('yes', 'no', 'abstain')),
    participation VARCHAR(10) NOT NULL DEFAULT 'undecided'
        CHECK (participation IN ('going', 'not_going', 'undecided')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (activity_id, user_id)
);
