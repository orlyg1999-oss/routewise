-- When the manager approved the round. Approving sends routes to the surveyors, so it counts as
-- activity when old rounds are cleaned up (app/retention.py). Rounds approved before this column
-- existed keep NULL: their approval time is unknown, so they are never treated as old.
ALTER TABLE rounds ADD COLUMN approved_at TEXT;
