-- Same change as 0002_foreign_keys.postgres.sql. SQLite cannot add a constraint to an existing table,
-- so each table is rebuilt: create the new one, copy the rows, swap.

CREATE TABLE new_properties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id INTEGER NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
    ext_id TEXT,
    address TEXT NOT NULL,
    neighborhood TEXT NOT NULL,
    lat REAL, lon REAL,
    data_json TEXT NOT NULL,
    score REAL, prob REAL, amount REAL,
    breakdown_json TEXT,
    rank INTEGER
);
INSERT INTO new_properties (id, round_id, ext_id, address, neighborhood, lat, lon, data_json, score, prob, amount, breakdown_json, rank)
    SELECT id, round_id, ext_id, address, neighborhood, lat, lon, data_json, score, prob, amount, breakdown_json, rank FROM properties;
DROP TABLE properties;
ALTER TABLE new_properties RENAME TO properties;

CREATE TABLE new_assignments (
    round_id INTEGER NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
    neighborhood TEXT NOT NULL,
    surveyor_id INTEGER REFERENCES surveyors(id),
    PRIMARY KEY (round_id, neighborhood)
);
INSERT INTO new_assignments (round_id, neighborhood, surveyor_id)
    SELECT round_id, neighborhood, surveyor_id FROM assignments;
DROP TABLE assignments;
ALTER TABLE new_assignments RENAME TO assignments;

CREATE TABLE new_routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id INTEGER NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
    surveyor_id INTEGER NOT NULL REFERENCES surveyors(id),
    neighborhood TEXT NOT NULL,
    start_lat REAL, start_lon REAL,
    start_source TEXT,
    built_at TEXT
);
INSERT INTO new_routes (id, round_id, surveyor_id, neighborhood, start_lat, start_lon, start_source, built_at)
    SELECT id, round_id, surveyor_id, neighborhood, start_lat, start_lon, start_source, built_at FROM routes;
DROP TABLE routes;
ALTER TABLE new_routes RENAME TO routes;

CREATE TABLE new_route_stops (
    route_id INTEGER NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    property_id INTEGER NOT NULL REFERENCES properties(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    planned_seq INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT,
    skips INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT,
    PRIMARY KEY (route_id, property_id)
);
INSERT INTO new_route_stops (route_id, property_id, seq, planned_seq, status, reason, skips, updated_at)
    SELECT route_id, property_id, seq, planned_seq, status, reason, skips, updated_at FROM route_stops;
DROP TABLE route_stops;
ALTER TABLE new_route_stops RENAME TO route_stops;

CREATE TABLE new_visit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    route_id INTEGER NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
    property_id INTEGER NOT NULL REFERENCES properties(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    reason TEXT,
    ts TEXT NOT NULL
);
INSERT INTO new_visit_events (id, route_id, property_id, action, reason, ts)
    SELECT id, route_id, property_id, action, reason, ts FROM visit_events;
DROP TABLE visit_events;
ALTER TABLE new_visit_events RENAME TO visit_events;

CREATE TABLE new_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'surveyor',
    surveyor_id INTEGER REFERENCES surveyors(id),
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
INSERT INTO new_users (id, username, full_name, password_hash, role, surveyor_id, active, created_at)
    SELECT id, username, full_name, password_hash, role, surveyor_id, active, created_at FROM users;
DROP TABLE users;
ALTER TABLE new_users RENAME TO users;

CREATE TABLE new_auth_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);
INSERT INTO new_auth_tokens (token_hash, user_id, expires_at)
    SELECT token_hash, user_id, expires_at FROM auth_tokens;
DROP TABLE auth_tokens;
ALTER TABLE new_auth_tokens RENAME TO auth_tokens;
