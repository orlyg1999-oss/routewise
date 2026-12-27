-- Marks from the phone carry their own id and the time the surveyor really pressed the button, so a
-- mark that is sent twice is recorded once and a late one cannot overwrite a newer one (app/api/surveyor.py).
-- visit_events.ts stays the time the server received the mark.
-- Marks without an id (older clients) leave client_mark_id NULL, and NULLs never collide in a unique index.
ALTER TABLE visit_events ADD COLUMN client_mark_id TEXT;
ALTER TABLE visit_events ADD COLUMN client_ts TEXT;
-- When the stop's current state was really set (UTC, fixed format), to tell a late mark from a newer one.
ALTER TABLE route_stops ADD COLUMN marked_at TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_visit_events_client_mark ON visit_events(route_id, client_mark_id);
