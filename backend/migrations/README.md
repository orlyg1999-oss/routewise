# Migrations

Every change to the database structure is a numbered SQL file here. The server applies the pending
files, in order, when it starts, and records them in the `schema_migrations` table.
The folder is inside `backend/` because Railway deploys only that folder.

## Adding a change

1. Create the next number, for example `0004_visit_debt.sql`: `ALTER TABLE route_stops ADD COLUMN found_debt REAL;`
2. Write it in SQLite style. `REAL` and `INTEGER PRIMARY KEY AUTOINCREMENT` are translated for Postgres.
   If the two engines need different SQL, create both `0004_name.sqlite.sql` and `0004_name.postgres.sql`.
3. No `;` or `--` inside string literals (the Postgres runner splits the file on `;`).
4. A new column that references another table also goes in `REFERENCES` in `app/migrate.py`.
5. Run `pytest`, and try it on a separate Neon branch, not on `production`.

**Never edit a file that was already merged**: databases that ran it will not run it again. Add a new file.
If two branches picked the same number, the tests fail; renumber the one merged second.

## Commands (inside `backend/`)

```bash
python -m app.migrate --check   # pending migrations and broken references; changes nothing
python -m app.migrate           # apply now, without starting the server
```

If a migration fails, it is rolled back in full and the server does not start. Before deploying
`0002_foreign_keys` run `--check` on that database: a row that points at a missing parent makes it fail.
