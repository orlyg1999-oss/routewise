-- Success metrics (PDR, "החלטות הצוות" 1): after "done" the surveyor answers "was a gap found? yes / no",
-- and the assessment manager later enters the debt amount from the paper form.
-- gap_found: 1 = yes, 0 = no, NULL = not answered. gap_at (UTC, like marked_at) tells an answer that belongs
-- to the current "done" from one left over from before an undo: the answer counts only if gap_at >= marked_at.
ALTER TABLE route_stops ADD COLUMN gap_found INTEGER;
ALTER TABLE route_stops ADD COLUMN gap_at TEXT;
ALTER TABLE route_stops ADD COLUMN debt_amount REAL;
-- Visits really made on the route, counted from the paper forms. Adoption = visits marked in the app / this.
ALTER TABLE routes ADD COLUMN actual_visits INTEGER;
