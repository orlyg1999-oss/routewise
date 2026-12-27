-- The manager now adds, renames and deactivates surveyors on the manager screen.
-- An inactive surveyor keeps their history but can't be assigned to new rounds.
ALTER TABLE surveyors ADD COLUMN active INTEGER NOT NULL DEFAULT 1;

-- The department's 7 surveyors (DEFAULT_SURVEYORS in app/db.py), added once per database.
-- This used to run on every startup, which brought back a surveyor the manager had renamed.
-- Running once also lets a database seeded with the older list of 5 catch up.
INSERT INTO surveyors(name) SELECT 'דנה כהן' WHERE NOT EXISTS (SELECT 1 FROM surveyors WHERE name = 'דנה כהן');
INSERT INTO surveyors(name) SELECT 'יוסי לוי' WHERE NOT EXISTS (SELECT 1 FROM surveyors WHERE name = 'יוסי לוי');
INSERT INTO surveyors(name) SELECT 'מיכל אברהם' WHERE NOT EXISTS (SELECT 1 FROM surveyors WHERE name = 'מיכל אברהם');
INSERT INTO surveyors(name) SELECT 'אבי מזרחי' WHERE NOT EXISTS (SELECT 1 FROM surveyors WHERE name = 'אבי מזרחי');
INSERT INTO surveyors(name) SELECT 'רונית פרץ' WHERE NOT EXISTS (SELECT 1 FROM surveyors WHERE name = 'רונית פרץ');
INSERT INTO surveyors(name) SELECT 'נועה ביטון' WHERE NOT EXISTS (SELECT 1 FROM surveyors WHERE name = 'נועה ביטון');
INSERT INTO surveyors(name) SELECT 'עומר שושן' WHERE NOT EXISTS (SELECT 1 FROM surveyors WHERE name = 'עומר שושן');
