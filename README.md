# bbf302e-trip-planner

Group Travel Expense & Activity Planner | BBF302E Fall 2026 | Group Name: The Boyz - Trip Planner

Flask + PostgreSQL 16 web application. All database access uses raw, parameterized SQL through
psycopg (no ORM, no SQLite).

## Repository layout

| Path | Contents |
|---|---|
| `app/__init__.py` | Flask application factory: configuration from `.env`, blueprints, error pages |
| `app/db.py` | One psycopg connection per request; `query`/`one`/`execute`/`transaction` helpers for raw, parameterized SQL |
| `app/security.py` | Session login, CSRF check, `login_required`, trip membership and organizer checks |
| `app/validation.py` | Form parsing and validation (amounts with at most two decimals, dates, choices) |
| `app/routes/` | Eight Flask blueprints distributed among five team members, with each blueprint responsible for a specific application module: `auth`, `admin`, `members` (Ramazan), `trips`, `reservations` (Yusuf), `activities` (Muhammed), `expenses` (Efe), `settlements` (Kıvanç) |
| `app/templates/`, `app/static/` | Jinja templates (one folder per blueprint) and the stylesheet |
| `db/schema.sql` | Creates the whole schema: loads `db/tables/*.sql` in dependency order, then `db/triggers.sql` |
| `db/tables/` | One file per table (`CREATE TABLE`, table constraints and indexes), owned by its member |
| `db/triggers.sql` | Shared trigger functions and cross-table triggers |
| `db/seed.sql` | Small demo fixture (users 1–6, trips 1–2) used by the CRUD demos |
| `db/seed.py` | Full sample dataset: loads `seed.sql`, generates more data with Faker (fixed seed), checks consistency |
| `db/crud/` | One raw SQL CRUD demo per member (runs in a transaction and rolls back) |
| `db/queries/` | Complex queries (Q-01 … Q-07) |
| `db/checks/` | Constraint verification script |
| `tests/` | Test scripts: every page, every member's flows and denied cases, races between requests. CI runs every file in this folder |
| `.github/workflows/ci.yml` | CI: builds the database and checks the app on every pull request |
| [docs/](docs/) | Project proposal, milestone reports, ER diagrams and final presentation |

## Project documentation

| Milestone | Documents |
|---|---|
| [1. Project proposal](docs/milestone-1/) | [Proposal](docs/milestone-1/Milestone1.pdf) |
| [2. Database design](docs/milestone-2/) | [Report](docs/milestone-2/Milestone2.pdf) and [ER diagram](docs/milestone-2/ER_Diagram.png) |
| [3. SQL and web application](docs/milestone-3/) | [Report](docs/milestone-3/Milestone3.pdf) |
| [4. Final project](docs/milestone-4/) | [Final report](docs/milestone-4/Milestone4.pdf), [presentation](docs/milestone-4/Milestone4%20Presentation.pdf) and [Chen ER diagram](docs/milestone-4/Chen_ER_Diagram.png) |

## Setup

Requirements: Docker Desktop and Python 3.11+.

1. Create your local configuration, choose a database password and set `SECRET_KEY`
   (generate one with `python3 -c "import secrets; print(secrets.token_hex(32))"`):

   ```bash
   cp .env.example .env
   ```

2. Start PostgreSQL:

   ```bash
   docker compose up -d --wait
   ```

3. Create the schema (`\ir` needs `psql`, which runs inside the container):

   ```bash
   docker compose exec -T db psql -U postgres -d trip_planner -v ON_ERROR_STOP=1 -f /db/schema.sql
   ```

4. Install the Python dependencies:

   ```bash
   python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
   ```

5. Load the sample data. The script prints the row count of every table and stops with an error
   if a consistency check fails (shares sum to the amount, trip balances sum to zero, …):

   ```bash
   python db/seed.py
   ```

   For only the small demo fixture, run `seed.sql` instead:

   ```bash
   docker compose exec -T db psql -U postgres -d trip_planner -v ON_ERROR_STOP=1 -f /db/seed.sql
   ```

6. Start Flask (port 5001, because macOS uses 5000 for AirPlay):

   ```bash
   flask --app app run --port 5001 --debug
   ```

   Open <http://127.0.0.1:5001/> and log in with a sample account (see below). Every page has a
   "SQL executed by this page" panel, and the Flask terminal logs each statement.

Both seeds can be re-run at any time; they empty the tables first and always load the same rows.

To rebuild the database from scratch, remove the volume, then create the schema and load the data
again. **This deletes everything in the local database**, including accounts and trips you added:

```bash
docker compose down -v
docker compose up -d --wait
docker compose exec -T db psql -U postgres -d trip_planner -v ON_ERROR_STOP=1 -f /db/schema.sql
python db/seed.py
```

## Demos

Each CRUD demo runs inside `BEGIN … ROLLBACK`, so it can be repeated without changing the seed data:

```bash
docker compose exec -T db psql -U postgres -d trip_planner -v ON_ERROR_STOP=1 -f /db/crud/efe_add_expense_with_shares.sql
```

| Member | Tables | Demo |
|---|---|---|
| Ramazan Emre Özkaya | `users`, `trip_members` | `db/crud/emre_list_trip_members.sql` |
| Muhammed Eren Yetkin | `activities`, `activity_responses` | `db/crud/eren_save_activity_response.sql` |
| Yusuf Kerem Bayraktar | `trips`, `reservations` | `db/crud/yusuf_add_reservation.sql` |
| Efe Arda Demir | `expenses`, `expense_shares` | `db/crud/efe_add_expense_with_shares.sql` |
| Kıvanç Atasoy | `settlements`, `settlement_confirmations` | `db/crud/kivanc_add_settlement.sql` |

Run a complex query for a given trip, for example Q-05:

```bash
docker compose exec -T db psql -U postgres -d trip_planner -v trip_id=1 -f /db/queries/q05_above_average_shares.sql
```

| Query | Owner | Purpose | Flask page |
|---|---|---|---|
| Q-01 `q01_departure_blockers.sql` (`-v user_id=`) | Ramazan | Trips that block a member from leaving | `/trips/<id>/members` |
| Q-02 `q02_activity_ranking.sql` | Muhammed | Activity proposals ranked by vote score | `/trips/<id>/activities` |
| Q-03 `q03_trip_dashboard.sql` | Yusuf | Main trip dashboard statistics in one statement | `/trips/<id>` |
| Q-04 `q04_member_balances.sql` | Kıvanç | Member balances and pending payments | `/trips/<id>/balances` |
| Q-05 `q05_above_average_shares.sql` (`-v min_expenses=`) | Efe | Shares of above-average expenses | `/trips/<id>/reports/above-average` |
| Q-06 `q06_payers_vs_consumption.sql` | Kıvanç | Who pays most compared with own consumption | `/trips/<id>/reports/payers` |
| Q-07 `q07_reservation_overlaps.sql` | Yusuf | Overlapping confirmed reservations | `/trips/<id>/reservations` |

The Flask version of Q-03 returns the balances as arrays (`array_agg`) so that the page can show each
member; the file joins them into one text (`string_agg`) for psql. The dashboard page also runs
separate queries for the calendar, planned items, members, payments to confirm and open votes.

`db/checks/constraint_verification.sql` tries to break every important constraint inside a
transaction that is rolled back, and prints whether each attempt was rejected.

## Continuous integration

Every pull request and every push to `main` runs `.github/workflows/ci.yml` on GitHub Actions
against a fresh PostgreSQL 16 database: pyright, `db/schema.sql`, `python db/seed.py` (with its
consistency checks), the constraint verification (every rule must say PASS), all files in
`db/queries/` and `db/crud/`, and every script in `tests/`, each on freshly seeded data. A red check means
the pull request breaks one of these; open the failed step in the PR's **Checks** tab to see why.
To run a test locally: `python db/seed.py && python tests/e2e_flow.py`. Most tests write test data, so run
`python db/seed.py` again afterwards.

## Sample accounts

All seed accounts are fictional (`*@example.com`) and share the demo password `TripPlanner!2026`.
`ayla.demir@example.com` is the system admin.
