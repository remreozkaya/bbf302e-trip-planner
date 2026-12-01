"""Trip Planner (BBF 302E) - minimal Flask app for Milestone 3.

Connects to PostgreSQL with psycopg and runs parameterized raw SQL (no ORM).
Start with:  flask --app app run --debug
"""

import os

import psycopg
from dotenv import load_dotenv
from flask import Flask, abort, render_template_string
from psycopg.rows import dict_row

load_dotenv()

DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")

app = Flask(__name__)


def fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    """Run a read-only query with bound parameters and return rows as dicts."""
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        return conn.execute(sql, params).fetchall()


def fetch_one(sql: str, params: tuple = ()) -> dict | None:
    rows = fetch_all(sql, params)
    return rows[0] if rows else None


TRIPS_SQL = """
    SELECT t.trip_id, t.name, t.destination, t.start_date, t.end_date, t.currency,
           count(m.user_id) FILTER (WHERE m.membership_status = 'active') AS active_members
    FROM trips AS t
    LEFT JOIN trip_members AS m ON m.trip_id = t.trip_id
    GROUP BY t.trip_id
    ORDER BY t.start_date
"""

TRIP_SQL = "SELECT trip_id, name, destination, organizer_user_id FROM trips WHERE trip_id = %s"

TRIP_MEMBERS_SQL = """
    SELECT u.user_id, u.display_name, m.membership_status,
           (t.organizer_user_id = u.user_id) AS is_organizer,
           m.joined_at, m.departed_at
    FROM trip_members AS m
    JOIN users AS u ON u.user_id = m.user_id
    JOIN trips AS t ON t.trip_id = m.trip_id
    WHERE m.trip_id = %s
    ORDER BY is_organizer DESC, m.membership_status, u.display_name
"""

PAGE = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{{ title }} · Trip Planner</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 0 auto; max-width: 900px; padding: 16px; color: #1d2733; }
    table { border-collapse: collapse; width: 100%; }
    th, td { border-bottom: 1px solid #d8dee6; padding: 8px; text-align: left; }
    th { background: #eef2f6; }
    pre { background: #f5f7fa; padding: 12px; overflow-x: auto; }
    a { color: #2b5c8a; }
  </style>
</head>
<body>
  <p><a href="{{ url_for('list_trips') }}">All trips</a></p>
  <h1>{{ title }}</h1>
  {{ body | safe }}
  <details><summary>SQL executed by this page</summary><pre>{{ sql }}</pre></details>
</body>
</html>
"""

TRIPS_BODY = """
<table>
  <tr><th>Trip</th><th>Destination</th><th>Dates</th><th>Currency</th><th>Active members</th></tr>
  {% for t in trips %}
  <tr>
    <td><a href="{{ url_for('trip_members', trip_id=t.trip_id) }}">{{ t.name }}</a></td>
    <td>{{ t.destination }}</td>
    <td>{{ t.start_date }} – {{ t.end_date }}</td>
    <td>{{ t.currency }}</td>
    <td>{{ t.active_members }}</td>
  </tr>
  {% endfor %}
</table>
"""

MEMBERS_BODY = """
<p>{{ trip.destination }}</p>
<table>
  <tr><th>Member</th><th>Status</th><th>Role</th><th>Joined</th><th>Departed</th></tr>
  {% for m in members %}
  <tr>
    <td>{{ m.display_name }}</td>
    <td>{{ m.membership_status }}</td>
    <td>{{ 'Organizer' if m.is_organizer else 'Member' }}</td>
    <td>{{ m.joined_at.strftime('%Y-%m-%d') if m.joined_at else '–' }}</td>
    <td>{{ m.departed_at.strftime('%Y-%m-%d') if m.departed_at else '–' }}</td>
  </tr>
  {% endfor %}
</table>
"""


@app.get("/")
def list_trips():
    trips = fetch_all(TRIPS_SQL)
    body = render_template_string(TRIPS_BODY, trips=trips)
    return render_template_string(PAGE, title="Trips", body=body, sql=TRIPS_SQL.strip())


@app.get("/trips/<int:trip_id>/members")
def trip_members(trip_id: int):
    trip = fetch_one(TRIP_SQL, (trip_id,))
    if trip is None:
        abort(404)
    members = fetch_all(TRIP_MEMBERS_SQL, (trip_id,))
    body = render_template_string(MEMBERS_BODY, trip=trip, members=members)
    return render_template_string(
        PAGE, title=f"{trip['name']} – members", body=body, sql=TRIP_MEMBERS_SQL.strip()
    )
