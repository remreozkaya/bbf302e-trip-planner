"""Leaving a trip while someone else adds a debt for the same member (NFR-11, BR-04).

Leaving needs a zero balance. If the check ran without the trip lock, an expense saved at the
same moment could leave a former member with a debt. Here both requests are sent in both
orders: the first one holds the trip lock, the second one has to wait and then sees its result.

Run after db/schema.sql and python db/seed.py:
    python tests/departure_race.py
It writes test trips, so run python db/seed.py again afterwards.
"""

import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import LiteralString

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402

from app import create_app  # noqa: E402

PASSWORD = "TripPlanner!2026"  # demo password of the fictional seed accounts (db/seed.sql)
AYLA, CEM = 1, 3  # fixed ids from db/seed.sql
WAIT_SECONDS = 10
ROUNDS = 10
app = create_app()
app.config["TESTING"] = True
DATABASE_URL: str = app.config["DATABASE_URL"]
db = psycopg.connect(DATABASE_URL, autocommit=True)
failures: list[str] = []
checks = 0


def check(cond: bool, label: str) -> None:
    global checks
    checks += 1
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        failures.append(label)


def scalar(sql: LiteralString, *params: object) -> object:
    found = db.execute(sql, params).fetchone()
    return None if found is None else found[0]


class User:
    def __init__(self, email: str) -> None:
        self.c = app.test_client()
        self.c.get("/login")
        if self.post("/login", {"email": email, "password": PASSWORD}) != 302:
            sys.exit(f"FAIL login {email}")
        self.c.get("/")  # logging in starts a new session; this page creates its CSRF token

    def post(self, url: str, data: dict[str, object]) -> int:
        with self.c.session_transaction() as s:
            token = s["csrf_token"]
        return self.c.post(url, data={**data, "csrf_token": token}).status_code


def new_trip() -> int:
    with db.transaction():  # the organizer FK is deferred, so the trip comes first
        trip_id = scalar("""INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date, currency)
                            VALUES (1, 'Departure race', 'Izmir', '2027-05-01', '2027-05-03', 'TRY') RETURNING trip_id""")
        db.execute("""INSERT INTO trip_members (trip_id, user_id, membership_status, joined_at)
                      VALUES (%s, 1, 'active', now()), (%s, 3, 'active', now())""", (trip_id, trip_id))
    assert isinstance(trip_id, int)
    return trip_id


def membership(trip_id: int) -> object:
    return scalar("SELECT membership_status FROM trip_members WHERE trip_id = %s AND user_id = 3", trip_id)


def run_behind(holder: psycopg.Connection, request: Callable[[], int]) -> None:
    """Start the request, make sure it waits for the holder's lock, commit, let it finish."""
    worker = threading.Thread(target=request)
    worker.start()
    deadline = time.monotonic() + WAIT_SECONDS
    waiting = False
    while not waiting and time.monotonic() < deadline:
        waiting = bool(scalar("SELECT count(*) FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))",
                              holder.info.backend_pid))
        time.sleep(0.02)
    check(waiting, "  the second request waits for the trip lock")
    holder.commit()
    worker.join(WAIT_SECONDS)


def expense(trip_id: int) -> int:
    return ayla.post(f"/trips/{trip_id}/expenses/new", {
        "description": "Late dinner", "expense_date": "2027-05-01", "category": "food", "amount": "40.00",
        "payer_user_id": "1", "split_method": "equal", "participant": ["1", "3"]})


def settlement(trip_id: int) -> int:
    return ayla.post(f"/trips/{trip_id}/settlements", {
        "sender_user_id": "1", "recipient_user_id": "3", "amount": "15.00", "paid_on": "2027-05-02"})


def leave(trip_id: int) -> int:
    return cem.post(f"/trips/{trip_id}/leave", {})


def lock(holder: psycopg.Connection, trip_id: int) -> None:
    holder.execute("SELECT trip_id FROM trips WHERE trip_id = %s FOR UPDATE", (trip_id,))


ayla, cem = User("ayla.demir@example.com"), User("cem.yildiz@example.com")

print("a debt is saved first, the departure waits")
trip_id = new_trip()
with psycopg.connect(DATABASE_URL) as holder:
    lock(holder, trip_id)
    new = holder.execute("""INSERT INTO expenses (trip_id, payer_user_id, created_by_user_id, amount, expense_date,
                                                  category, description, split_method)
                            VALUES (%s, 1, 1, 30.00, '2027-05-01', 'food', 'Dinner', 'custom') RETURNING expense_id""",
                         (trip_id,)).fetchone()
    assert new is not None
    holder.execute("INSERT INTO expense_shares (expense_id, user_id, share_amount) VALUES (%s, 3, 30.00)", (new[0],))
    run_behind(holder, lambda: leave(trip_id))
check(membership(trip_id) == "active", "  cem is still a member because of the new debt")

print("a pending payment is saved first, the departure waits")
trip_id = new_trip()
with psycopg.connect(DATABASE_URL) as holder:
    lock(holder, trip_id)
    new = holder.execute("""INSERT INTO settlements (trip_id, sender_user_id, recipient_user_id, recorded_by_user_id,
                                                     amount, paid_on)
                            VALUES (%s, 1, 3, 1, 15.00, '2027-05-02') RETURNING settlement_id""", (trip_id,)).fetchone()
    assert new is not None
    holder.execute("INSERT INTO settlement_confirmations (settlement_id) VALUES (%s)", (new[0],))
    run_behind(holder, lambda: leave(trip_id))
check(membership(trip_id) == "active", "  cem is still a member because of the pending payment")

for name, write in (("expense", expense), ("payment", settlement)):
    print(f"cem leaves first, the {name} waits")
    trip_id = new_trip()
    with psycopg.connect(DATABASE_URL) as holder:
        lock(holder, trip_id)
        holder.execute("""UPDATE trip_members SET membership_status = 'departed', departed_at = now()
                          WHERE trip_id = %s AND user_id = 3""", (trip_id,))
        run_behind(holder, lambda: write(trip_id))
    saved = scalar("""SELECT (SELECT count(*) FROM expenses WHERE trip_id = %s)
                           + (SELECT count(*) FROM settlements WHERE trip_id = %s)""", trip_id, trip_id)
    check(saved == 0, f"  the {name} with a former member is refused")

print(f"both requests at the same moment, {ROUNDS} rounds each")
for name, write in (("expense", expense), ("payment", settlement)):
    consistent = True
    for _ in range(ROUNDS):
        trip_id = new_trip()
        pair = [threading.Thread(target=leave, args=(trip_id,)), threading.Thread(target=write, args=(trip_id,))]
        for t in pair:
            t.start()
        for t in pair:
            t.join(WAIT_SECONDS)
        saved = scalar("""SELECT (SELECT count(*) FROM expenses WHERE trip_id = %s)
                               + (SELECT count(*) FROM settlements WHERE trip_id = %s)""", trip_id, trip_id)
        # Exactly one of them wins: cem left and nothing was saved, or it was saved and cem stayed.
        consistent &= (membership(trip_id), saved) in (("departed", 0), ("active", 1))
    check(consistent, f"  leaving and the {name}: exactly one succeeds every time")

db.close()
print(f"\n{checks} checks, {len(failures)} failures")
sys.exit(1 if failures else 0)
