-- Everything that belongs to a round goes with it when the round is deleted.
-- Surveyors are referenced without a cascade: one that is in use cannot be deleted.
ALTER TABLE properties DROP CONSTRAINT IF EXISTS properties_round_id_fkey;
ALTER TABLE properties ADD CONSTRAINT properties_round_id_fkey
    FOREIGN KEY (round_id) REFERENCES rounds(id) ON DELETE CASCADE;
ALTER TABLE assignments ADD CONSTRAINT assignments_round_id_fkey
    FOREIGN KEY (round_id) REFERENCES rounds(id) ON DELETE CASCADE;
ALTER TABLE assignments ADD CONSTRAINT assignments_surveyor_id_fkey
    FOREIGN KEY (surveyor_id) REFERENCES surveyors(id);
ALTER TABLE routes ADD CONSTRAINT routes_round_id_fkey
    FOREIGN KEY (round_id) REFERENCES rounds(id) ON DELETE CASCADE;
ALTER TABLE routes ADD CONSTRAINT routes_surveyor_id_fkey
    FOREIGN KEY (surveyor_id) REFERENCES surveyors(id);
ALTER TABLE route_stops ADD CONSTRAINT route_stops_route_id_fkey
    FOREIGN KEY (route_id) REFERENCES routes(id) ON DELETE CASCADE;
ALTER TABLE route_stops ADD CONSTRAINT route_stops_property_id_fkey
    FOREIGN KEY (property_id) REFERENCES properties(id) ON DELETE CASCADE;
ALTER TABLE visit_events ADD CONSTRAINT visit_events_route_id_fkey
    FOREIGN KEY (route_id) REFERENCES routes(id) ON DELETE CASCADE;
ALTER TABLE visit_events ADD CONSTRAINT visit_events_property_id_fkey
    FOREIGN KEY (property_id) REFERENCES properties(id) ON DELETE CASCADE;
ALTER TABLE users ADD CONSTRAINT users_surveyor_id_fkey
    FOREIGN KEY (surveyor_id) REFERENCES surveyors(id);
ALTER TABLE auth_tokens ADD CONSTRAINT auth_tokens_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;
