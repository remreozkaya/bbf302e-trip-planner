"""Organizer transfer racing with organizer-only requests (two connections, real row locks).

The organizer's request passes the permission check that runs before the trip lock. While it
waits for the lock, another transaction transfers the organizer role and commits. The request
must then be refused (403) and change nothing, because the role is checked again on the
locked row. Without that second check the former organizer could still edit the trip (even
take the role back), delete it, record a payment for somebody else or delete another
member's expense.

Run after db/schema.sql and python db/seed.py:
    python tests/organizer_race.py
It writes test trips, so run python db/seed.py again afterwards to get the clean sample data back.
"""

import sys
import threading
import time
from collections.abc import Callable
from typing import LiteralString
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402
from werkzeug.test import TestResponse  # noqa: E402

from app import create_app  # noqa: E402

PASSWORD = "TripPlanner!2026"  # demo password of the fictional seed accounts (db/seed.sql)
ORGANIZER_EMAIL = "ayla.demir@example.com"
MEMBER_EMAIL = "cem.yildiz@example.com"
LOCK_WAIT_SECONDS = 10

app = create_app()
app.config["TESTING"] = True
DATABASE_URL: str = app.config["DATABASE_URL"]

failures: list[str] = []
checks = 0


def check(cond: bool, label: str) -> None:
    global checks
    checks += 1
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        failures.append(label)


class User:
    def __init__(self, email: str):
        self.c = app.test_client()
        self.c.get("/login")
        r = self.post("/login", {"email": email, "password": PASSWORD})
        if r.status_code != 302:
            sys.exit(f"FAIL login {email}")
        self.c.get("/")  # logging in starts a new session; its CSRF token is made when a form renders

    def post(self, url: str, data: dict[str, object]) -> TestResponse:
        with self.c.session_transaction() as s:
            token = s.get("csrf_token")
        if token is None:
            self.c.get("/login")
            with self.c.session_transaction() as s:
                token = s["csrf_token"]
        return self.c.post(url, data={**data, "csrf_token": token})


db = psycopg.connect(DATABASE_URL, autocommit=True)


def scalar(sql: LiteralString, params: tuple[object, ...]) -> object:
    row = db.execute(sql, params).fetchone()
    return None if row is None else row[0]


def user_id(email: str) -> int:
    found = scalar("SELECT user_id FROM users WHERE email = %s", (email,))
    assert isinstance(found, int), f"seed user {email} is missing: run python db/seed.py"
    return found


def new_trip(organizer: int, member: int) -> int:
    """A trip with two active members; the organizer FK is deferred, so the trip comes first."""
    with db.transaction():
        trip_id = scalar(
            """INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date, currency)
               VALUES (%s, 'Race test', 'Izmir', '2027-05-01', '2027-05-03', 'TRY') RETURNING trip_id""",
            (organizer,))
        db.execute("""INSERT INTO trip_members (trip_id, user_id, membership_status, joined_at)
                      VALUES (%s, %s, 'active', now()), (%s, %s, 'active', now())""",
                   (trip_id, organizer, trip_id, member))
    assert isinstance(trip_id, int)
    return trip_id


def new_expense(trip_id: int, creator: int, other: int) -> int:
    with db.transaction():
        expense_id = scalar(
            """INSERT INTO expenses (trip_id, payer_user_id, created_by_user_id, amount, expense_date,
                                     category, description, split_method)
               VALUES (%s, %s, %s, 30.00, '2027-05-01', 'food', 'Race test dinner', 'equal')
               RETURNING expense_id""",
            (trip_id, creator, creator))
        db.execute("INSERT INTO expense_shares (expense_id, user_id, share_amount) VALUES (%s, %s, 15.00), (%s, %s, 15.00)",
                   (expense_id, creator, expense_id, other))
    assert isinstance(expense_id, int)
    return expense_id


def race(trip_id: int, new_organizer: int, request: Callable[[], TestResponse]) -> TestResponse | None:
    """Send the request while another transaction holds the trip row and moves the organizer role."""
    transfer = psycopg.connect(DATABASE_URL)  # not autocommit: the lock is held until commit()
    try:
        transfer.execute("SELECT trip_id FROM trips WHERE trip_id = %s FOR UPDATE", (trip_id,))
        transfer.execute("UPDATE trips SET organizer_user_id = %s WHERE trip_id = %s", (new_organizer, trip_id))
        result: list[TestResponse] = []
        worker = threading.Thread(target=lambda: result.append(request()))
        worker.start()
        check(waits_for(transfer.info.backend_pid), "  the request waits for the trip lock")
        transfer.commit()
        worker.join(LOCK_WAIT_SECONDS)
        return result[0] if result else None
    finally:
        transfer.close()


def waits_for(blocking_pid: int) -> bool:
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while time.monotonic() < deadline:
        if scalar("SELECT count(*) FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))", (blocking_pid,)):
            return True
        time.sleep(0.05)
    return False


def status(response: TestResponse | None) -> int | None:
    return None if response is None else response.status_code


ayla_id, cem_id = user_id(ORGANIZER_EMAIL), user_id(MEMBER_EMAIL)
ayla, cem = User(ORGANIZER_EMAIL), User(MEMBER_EMAIL)
trip_form = {"name": "Taken back", "destination": "Izmir", "start_date": "2027-05-01",
             "end_date": "2027-05-03", "currency": "TRY", "trip_status": "active"}

print("trip edit: the former organizer tries to take the role back")
trip_id = new_trip(ayla_id, cem_id)
r = race(trip_id, cem_id, lambda: ayla.post(f"/trips/{trip_id}/edit", {**trip_form, "organizer_user_id": ayla_id}))
check(status(r) == 403, "  refused with 403")
row = db.execute("SELECT organizer_user_id, name FROM trips WHERE trip_id = %s", (trip_id,)).fetchone()
check(row == (cem_id, "Race test"), "  organizer and name unchanged")
r = cem.post(f"/trips/{trip_id}/edit", {**trip_form, "name": "Renamed", "organizer_user_id": cem_id})
check(r.status_code == 302, "  the new organizer can edit the trip")

print("trip delete")
trip_id = new_trip(ayla_id, cem_id)
r = race(trip_id, cem_id, lambda: ayla.post(f"/trips/{trip_id}/delete", {}))
check(status(r) == 403, "  refused with 403")
check(scalar("SELECT count(*) FROM trips WHERE trip_id = %s", (trip_id,)) == 1, "  trip still exists")

print("payment recorded for another member (organizer exception)")
trip_id = new_trip(ayla_id, cem_id)
payment = {"sender_user_id": cem_id, "recipient_user_id": ayla_id, "amount": "10.00", "paid_on": "2027-05-02"}
r = race(trip_id, cem_id, lambda: ayla.post(f"/trips/{trip_id}/settlements", payment))
check(status(r) == 403, "  refused with 403")
check(scalar("SELECT count(*) FROM settlements WHERE trip_id = %s", (trip_id,)) == 0, "  no payment saved")

print("another member's expense deleted")
trip_id = new_trip(ayla_id, cem_id)
expense_id = new_expense(trip_id, cem_id, ayla_id)
r = race(trip_id, cem_id, lambda: ayla.post(f"/trips/{trip_id}/expenses/{expense_id}/delete", {}))
check(status(r) == 403, "  refused with 403")
check(scalar("SELECT count(*) FROM expenses WHERE expense_id = %s", (expense_id,)) == 1, "  expense still exists")

db.close()
print(f"\n{checks} checks, {len(failures)} failures")
sys.exit(1 if failures else 0)
