-- Failed logins per username, for the temporary lockout in app/auth.py.
CREATE TABLE IF NOT EXISTS login_attempts (
    username TEXT PRIMARY KEY,                     -- as typed (lower-case), also for names that don't exist
    failures INTEGER NOT NULL,                     -- failed logins in a row
    last_failed_at TEXT NOT NULL,                  -- UTC ISO
    locked_until TEXT                              -- UTC ISO, logins are refused until then
);
