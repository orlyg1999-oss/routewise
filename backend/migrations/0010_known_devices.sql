-- Browsers that have logged in before (app/auth.py). Their failed logins are counted apart from everyone else's,
-- so failing on purpose from another computer does not lock the real user out of their own.
CREATE TABLE IF NOT EXISTS known_devices (
    token_hash TEXT PRIMARY KEY,                   -- sha256 of the device cookie; the raw token is never stored
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL                       -- UTC ISO, compared as text
);
CREATE INDEX IF NOT EXISTS idx_known_devices_user ON known_devices(user_id);
