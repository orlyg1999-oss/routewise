-- The schema as it was before migrations existed. IF NOT EXISTS lets databases that already have
-- these tables adopt the migration history without any change.
CREATE TABLE IF NOT EXISTS rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',          -- draft | scored | approved
    criteria_json TEXT NOT NULL DEFAULT '[]',      -- list of criterion configs
    validation_json TEXT NOT NULL DEFAULT '{}'     -- last upload report
);
CREATE TABLE IF NOT EXISTS properties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id INTEGER NOT NULL REFERENCES rounds(id),
    ext_id TEXT,
    address TEXT NOT NULL,
    neighborhood TEXT NOT NULL,
    lat REAL, lon REAL,
    data_json TEXT NOT NULL,                       -- numeric criterion values
    score REAL, prob REAL, amount REAL,
    breakdown_json TEXT,
    rank INTEGER
);
CREATE TABLE IF NOT EXISTS surveyors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS assignments (
    round_id INTEGER NOT NULL,
    neighborhood TEXT NOT NULL,
    surveyor_id INTEGER,
    PRIMARY KEY (round_id, neighborhood)
);
CREATE TABLE IF NOT EXISTS routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id INTEGER NOT NULL,
    surveyor_id INTEGER NOT NULL,
    neighborhood TEXT NOT NULL,
    start_lat REAL, start_lon REAL,
    start_source TEXT,                             -- gps | centroid
    built_at TEXT
);
CREATE TABLE IF NOT EXISTS route_stops (
    route_id INTEGER NOT NULL,
    property_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    planned_seq INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',        -- pending | done | not_done
    reason TEXT,
    skips INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT,
    PRIMARY KEY (route_id, property_id)
);
CREATE TABLE IF NOT EXISTS visit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    route_id INTEGER NOT NULL,
    property_id INTEGER NOT NULL,
    action TEXT NOT NULL,                          -- done | not_done | skip
    reason TEXT,
    ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS geocache (
    address TEXT PRIMARY KEY,
    lat REAL, lon REAL
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,                 -- lower-case
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,                   -- scrypt$n$r$p$salt$hash
    role TEXT NOT NULL DEFAULT 'surveyor',         -- manager | surveyor
    surveyor_id INTEGER,                           -- for role surveyor: which field surveyor this login is
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_tokens (
    token_hash TEXT PRIMARY KEY,                   -- sha256 of the session cookie; the raw token is never stored
    user_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL                       -- UTC ISO, compared as text
);
