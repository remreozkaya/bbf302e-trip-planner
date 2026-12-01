# bbf302e-trip-planner

Group Travel Expense & Activity Planner | BBF302E Fall 2026 | Group Name: The Boyz - Trip Planner

Flask + PostgreSQL 16 web application. All database access uses raw, parameterized SQL through
psycopg (no ORM, no SQLite).

## Repository layout

| Path | Contents |
|---|---|
| `app.py` | Flask app; `GET /` lists trips, `GET /trips/<trip_id>/members` lists a trip's members |
| `db/schema.sql` | Creates the whole schema: loads `db/tables/*.sql` in dependency order, then `db/triggers.sql` |
| `db/tables/` | One file per table (`CREATE TABLE`, table constraints and indexes), owned by its member |
| `db/triggers.sql` | Shared trigger functions and cross-table triggers |
| `db/seed.sql` | Small, consistent, repeatable sample dataset |
| `db/crud/` | One raw SQL CRUD demo per member (runs in a transaction and rolls back) |
| `db/queries/` | Complex queries (Q-01 … Q-07) |
| `docs/` | Milestone reports and the ER diagram |

## Setup

Requirements: Docker Desktop and Python 3.11+.

1. Create your local configuration and choose a database password:

   ```bash
   cp .env.example .env
   ```

2. Start PostgreSQL:

   ```bash
   docker compose up -d --wait
   ```

3. Create the schema and load the sample data (`\ir` needs `psql`, which runs inside the container):

   ```bash
   docker compose exec -T db psql -U postgres -d trip_planner -v ON_ERROR_STOP=1 -f /db/schema.sql
   ```

   ```bash
   docker compose exec -T db psql -U postgres -d trip_planner -v ON_ERROR_STOP=1 -f /db/seed.sql
   ```

4. Install the Python dependencies and start Flask:

   ```bash
   python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
   ```

   ```bash
   flask --app app run --debug
   ```

   Open <http://127.0.0.1:5000/> and <http://127.0.0.1:5000/trips/1/members>.

`seed.sql` can be re-run at any time to reset the data. To rebuild the schema from scratch:

```bash
docker compose down -v && docker compose up -d --wait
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

## Sample accounts

All seed accounts are fictional (`*@example.com`) and share the demo password `TripPlanner!2026`.
`ayla.demir@example.com` is the system admin.
