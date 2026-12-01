-- activities | Owner: Muhammed Eren Yetkin
-- Loaded by db/schema.sql in dependency order; do not run on its own.

-- Table 3: Muhammed Eren Yetkin
CREATE TABLE activities (
    activity_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trip_id INTEGER NOT NULL REFERENCES trips (trip_id) ON DELETE CASCADE,
    created_by_user_id INTEGER NOT NULL,
    title VARCHAR(120) NOT NULL CHECK (btrim(title) <> ''),
    description TEXT,
    location VARCHAR(150),
    starts_at TIMESTAMPTZ,
    ends_at TIMESTAMPTZ CHECK (ends_at > starts_at),
    activity_status VARCHAR(10) NOT NULL DEFAULT 'proposed'
        CHECK (activity_status IN ('proposed', 'scheduled', 'rejected', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (trip_id, created_by_user_id) REFERENCES trip_members (trip_id, user_id),
    CONSTRAINT activities_scheduled_requires_times CHECK (
        activity_status <> 'scheduled' OR (starts_at IS NOT NULL AND ends_at IS NOT NULL)
    )
);

CREATE INDEX activities_trip_status_idx ON activities (trip_id, activity_status);
