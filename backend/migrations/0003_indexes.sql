-- The live dashboard (GET /api/rounds/{id}/live, every 15 seconds) filters routes by round, then reads
-- their stops and latest events. route_stops by route is already covered by its primary key.
CREATE INDEX IF NOT EXISTS idx_routes_round ON routes(round_id);
CREATE INDEX IF NOT EXISTS idx_visit_events_route ON visit_events(route_id, id);
CREATE INDEX IF NOT EXISTS idx_properties_round ON properties(round_id);
-- The surveyor's route list.
CREATE INDEX IF NOT EXISTS idx_routes_surveyor ON routes(surveyor_id);
-- Referencing columns, so that deleting a round, user or surveyor does not scan whole tables.
CREATE INDEX IF NOT EXISTS idx_route_stops_property ON route_stops(property_id);
CREATE INDEX IF NOT EXISTS idx_visit_events_property ON visit_events(property_id);
CREATE INDEX IF NOT EXISTS idx_assignments_surveyor ON assignments(surveyor_id);
CREATE INDEX IF NOT EXISTS idx_users_surveyor ON users(surveyor_id);
CREATE INDEX IF NOT EXISTS idx_auth_tokens_user ON auth_tokens(user_id);
