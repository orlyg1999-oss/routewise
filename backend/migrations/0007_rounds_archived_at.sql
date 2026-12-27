-- When the manager moved the round to the archive (NULL = active). An archived round is read-only,
-- is listed apart on the manager screen, and its routes no longer show on the surveyor's screen.
ALTER TABLE rounds ADD COLUMN archived_at TEXT;
