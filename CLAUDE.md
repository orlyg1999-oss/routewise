# CLAUDE.md

Guidance for Claude Code when working in this repository.

## What this is
RouteWise: prioritized visit routes for field surveyors of the Jerusalem municipality's collection department (אגף הגבייה).
Two users: the assessment manager (מנהל השומה), who uploads properties, sets weights, approves, and reads the report, and the field surveyor (סוקר השטח), who follows the route and marks visits.

- **Source of truth for requirements:** `RouteWise-PDR-מתוקן.md` (the corrected PDR). `PRD.md` is the older version; where they differ, follow the corrected PDR.
- The department has **7 field surveyors** (`DEFAULT_SURVEYORS` in `backend/app/db.py`, seeded once by migration `0008_surveyors_managed`). After that the manager adds, renames, deactivates and deletes them in the "סוקרי שטח" card (`/api/surveyors`); an inactive surveyor can't be assigned, get a login or use an existing one (deactivating ends their sessions; login gives 403), and only a never-used one can be deleted. Separately, the PDR assumes **~7 visits per surveyor per day**; don't mix the two up.
- v1 is a semester MVP. **Synthetic data only.** Do not add real resident data.
- Deferred to the next phase, so don't build unless asked: the AI weights assistant, municipal GIS/system integration. (The live dashboard, rerouting from the current location, the printable route and marks without reception were built on request, ahead of the PDR's plan.)
- The surveyor's location is never stored or tracked over time: it is used only to build or rebuild the route (and kept as the route's start point). The dashboard shows stop statuses, not people.

## Login (`backend/app/auth.py`, `backend/app/api/auth.py`)
- Every API call needs a login except `/api/auth/status|setup|login`. Roles: `manager` (everything) and `surveyor` (linked to one `surveyors` row via `users.surveyor_id`; only that surveyor's routes, enforced in `check_surveyor`).
- First run: while `users` is empty, `login.html` offers to create the first manager (`/api/auth/setup`); afterwards it returns 409. Creating that manager requires `ROUTEWISE_SETUP_CODE` when it is set, and on Railway setup is refused (403) until it is. Managers add users, reset passwords and block users in the "משתמשים" card on the manager page.
- Passwords: salted scrypt. Sessions: random token in an HttpOnly cookie (`rw_session`, 12 h); only its SHA-256 is stored in `auth_tokens`. The cookie is HTTPS-only when `ROUTEWISE_SECURE_COOKIE=1`, and by default on Railway.
- Lockout: 5 failed logins lock the username for 15 minutes. A browser that has logged in before (`rw_device` cookie, 90 days, table `known_devices`) is counted apart, so a stranger can't lock a user out of their own browser. A password reset lifts all locks and forgets the browsers.
- Tests log in with `tests/auth_helpers.py` (`as_manager`).

## Stack
- Python 3.13, FastAPI, openpyxl.
- Storage (`backend/app/db.py`): Postgres on Neon when `DATABASE_URL` is set (env or git-ignored `.env`, see `.env.example`; driver `psycopg`), otherwise stdlib `sqlite3` (`routewise.db`, git-ignored). App code writes SQLite-style SQL with `?` placeholders; `_PgConn` translates it, so keep queries portable (no `INSERT OR REPLACE`, use `ON CONFLICT`). Tests use SQLite unless `TEST_DATABASE_URL` is set. `DB_TRANSPORT=https` switches to Neon's SQL-over-HTTPS endpoint (`_HttpConn`, port 443) for networks that block port 5432; there each `execute` autocommits, so a failed request is not rolled back.
- Schema: numbered files in `backend/migrations/`, applied on startup by `backend/app/migrate.py` (see its README). Never edit a merged migration; add a new one. Deleting a round cascades to everything in it.
- Time (`backend/app/clock.py`): stored times have no zone and always mean UTC; use `clock.now()`, never `datetime.now()`. People see Israel time: `fmtTime` / `formatTime` on the screens, `israel_text` for the CSV and for counting by calendar day.
- `backend/app/retention.py`: manual command that deletes rounds inactive for `--days N` (lists only, unless `--delete`). Not scheduled; the team decided on 12 months (`--days 365`), run by hand after downloading the report CSV.
- Neon: project `autumn-feather-68800660` (WEBBI), branch `production` = `br-crimson-math-bgttv5s4`. `neonctl` (via `npx`) is signed in on this machine.
- Frontend: plain HTML/JS in `frontend/`, Hebrew RTL, Leaflet 1.9.4 from cdnjs with OSM tiles. No Node and no build step.
- Geocoding: lat/lon from the file; otherwise OSM Nominatim (1 req/s across all uploads, cached in the `geocache` table). The upload endpoint is a plain `def`, so geocoding runs in a worker thread and other requests are still answered.

## Deployment (Railway)
- Two folders, two services: `backend/` (FastAPI; `backend/requirements.txt`, `backend/Procfile`, `backend/.python-version`) and `frontend/` (Caddy image from `frontend/Dockerfile` + `frontend/Caddyfile`).
- The frontend serves the pages under `/static` and reverse-proxies `/api/*` to `BACKEND_URL` (`http://${{backend.RAILWAY_PRIVATE_DOMAIN}}:${{backend.PORT}}`) over the private network, so the browser sees one origin. The backend has no public domain.
- Screens are sent with `Cache-Control: no-cache` (Caddyfile, and `main.py` locally), so browsers revalidate and load a new version right after a deploy.
- Environments: `production` deploys from `main`, `dev` from `dev`. Each has its own Neon branch in `DATABASE_URL`. Each service watches only its own folder.
- Locally, the backend also serves `frontend/` under `/static` when that folder exists, so one command still runs everything. Tests run from the repo root (`conftest.py` puts `backend/` on `sys.path`).

## Commands
```bash
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python scripts/make_synthetic.py           # sample_data/properties.xlsx
.venv/Scripts/python -m uvicorn app.main:app --app-dir backend --port 8000  # http://localhost:8000
.venv/Scripts/python -m pytest -q
```
Delete `routewise.db` to reset the data. `.claude/launch.json` defines the `routewise` dev server for the browser preview.

## Layout
- `backend/app/ingest.py`: Excel/CSV parsing and validation. Errors (missing address/neighborhood, duplicate id or address, failed geocode) exclude the row. A non-numeric value is a warning. A numeric column becomes a criterion when at least 80% of its values are numeric.
- `backend/app/scoring.py`: score = expected revenue = P(gap) × amount. Probability criteria are min-max normalized within the round and averaged by weight (optionally inverted); a criterion with the same value everywhere adds 0. Amount criteria are a weighted ₪ sum. Each property keeps a per-criterion breakdown. The score must stay **independent of the surveyor's location**.
- `backend/app/routing.py`: visit order, kept separate from the score. Maximizes Σ score·0.5^(arrival/half_life) − travel_penalty·travel_minutes. Greedy insertion, then relocate + 2-opt. Tunables are in `RouteParams`; they are unvalidated guesses pending the department's input (e.g. ~7 visits/day).
- `backend/app/api/manager.py`: rounds, upload, criteria (rescore), ranking, assignments, approve, report (+ CSV; text that starts like a formula gets a leading apostrophe), and `live` (dashboard: per-route progress and status `active|idle|finished|not_opened`, idle after `IDLE_MINUTES` (90) without a mark, shown as "אין עדכון"; every stop's status; last 30 `visit_events`). The manager page polls it every 15 s while visible.
- `backend/app/api/surveyor.py`: a route is built on first `open`, from the surveyor's GPS (falls back to the neighborhood centroid if it is more than 5 km away). Stop actions: `done`, `not_done` + reason (`locked|no_answer|refused|other`), `skip` (moves the stop to the end), `undo`. A mark may carry `client_mark_id` (unique per press) and `client_ts` (the phone's time, ISO with zone): the same id sent again is recorded once (unique index on `visit_events(route_id, client_mark_id)`; the response then has `mark_result` applied|duplicate|stale), a future or invalid time is 400, and a mark older than the stop's current state (`route_stops.marked_at`) is ignored. `visit_events.ts` stays the server's receipt time. Marks without these fields behave as before. A skip for a stop that is no longer waiting is a 400 only when it is new: a resent one is `duplicate` and an old one `stale`. `reroute` re-orders the pending stops from the current GPS (400 without a location or more than 5 km away); skipped stops stay last, `planned_seq` is untouched, the route's start becomes that position (`start_source='reroute'`), and a `reroute` visit_event is logged against the new first stop.
- `frontend/mark-queue.js` (marks without reception): every press is saved in `localStorage` first (key `rw-marks-queue:<user id>`; only ids, action, reason and time, no addresses), shown as "ממתין לשליחה", and sent in order with the same `client_mark_id` and `client_ts`. A request gets 20 s (headers and body), then it is cancelled and counts as no connection. Network error, 5xx, 408 and 429: kept and retried with a growing delay (2 s up to 60 s). 401: kept until the same user logs in again. Any other 4xx: kept visible as rejected with the server's reason until the surveyor dismisses it, and the next marks go on. `duplicate` and `stale` count as sent. An answer that is not our route JSON (a captive portal's page) counts as no connection. A page that is reloaded while offline opens from the phone (next item). The manager dashboard does not show waiting marks yet.
- Opening the surveyor screen without reception: `frontend/sw.js` (service worker, registered for a surveyor's login only) keeps the screen's own files and Leaflet, network first with a 4 s limit, and never touches `/api`; a file added to `surveyor.html` must be added to its `SHELL`. `frontend/route-cache.js` keeps the user, the route list and opened routes, **addresses included**, in `localStorage` (`rw-route-copy`) for up to 12 h; it is deleted on logout, on a 401, and for a manager. The screen asks the server first and uses the copy only when there is no answer, then refreshes by itself when the connection returns. Map tiles are not saved.
- `backend/app/voice_agent.py`: an experiment with a voice agent, not connected to anything.
- `frontend/manager.*`, `frontend/surveyor.*`, `frontend/common.js`, `frontend/style.css`.

## Branches
- `main` is the stable version; `dev` is for ongoing work.
- Commit to `dev`. Merge into `main` only when `pytest` passes and the flow works.
- CI (`.github/workflows/tests.yml`) runs the suite on every PR and push to `dev`/`main`, twice: on SQLite and on a throwaway Postgres 16 service (`TEST_DATABASE_URL`). No Neon secrets are used in CI.

## Conventions
- UI text is Hebrew (RTL); code, identifiers, and comments are English.
- After approval, the round's weights and assignments are locked (HTTP 409).
- Keep the surveyor UI one-handed and glanceable: big buttons, no findings entry (findings stay on paper). The one approved exception is a yes/no "נמצא פער?" after `done`; the manager enters the debt amount.
- Add or adjust tests in `tests/` for any scoring, routing, validation, or API-flow change. `tests/test_api.py` stubs geocoding and uses a temp DB.
