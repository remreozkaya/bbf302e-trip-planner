"""Correcting expenses that involve a former member (FR-06, BR-07, BR-09, NFR-12).

A correction is allowed as long as everybody who left the trip keeps a zero balance.

Run after db/schema.sql and python db/seed.py:
    python tests/expense_corrections.py
It writes a test trip, so run python db/seed.py again afterwards.
"""

import html
import sys
from decimal import Decimal
from pathlib import Path
from typing import LiteralString

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402

from app import create_app  # noqa: E402

PASSWORD = "TripPlanner!2026"  # demo password of the fictional seed accounts (db/seed.sql)
AYLA, BARAN, CEM, DENIZ = 1, 2, 3, 4  # fixed ids from db/seed.sql
app = create_app()
app.config["TESTING"] = True
db = psycopg.connect(app.config["DATABASE_URL"], autocommit=True)
failures: list[str] = []
checks = 0


def check(cond: bool, label: str) -> None:
    global checks
    checks += 1
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        failures.append(label)


def number(sql: LiteralString, *params: object) -> int:
    found = db.execute(sql, params).fetchone()
    assert found is not None and isinstance(found[0], int)
    return found[0]


class User:
    """A logged-in browser; post() returns (status, page text) after following a redirect."""

    def __init__(self, email: str) -> None:
        self.c = app.test_client()
        self.c.get("/login")
        if self.post("/login", {"email": email, "password": PASSWORD})[0] != 302:
            sys.exit(f"FAIL login {email}")
        self.c.get("/")  # logging in starts a new session; this page creates its CSRF token

    def post(self, url: str, data: dict[str, object]) -> tuple[int, str]:
        with self.c.session_transaction() as s:
            token = s["csrf_token"]
        r = self.c.post(url, data={**data, "csrf_token": token})
        status = r.status_code
        if status == 302 and url != "/login":
            r = self.c.get(r.headers["Location"], follow_redirects=True)
        return status, html.unescape(r.get_data(as_text=True))

    def get(self, url: str) -> tuple[int, str]:
        r = self.c.get(url)
        return r.status_code, html.unescape(r.get_data(as_text=True))


def form(description: str, amount: str, payer: int, people: list[int], **other: object) -> dict[str, object]:
    return {"description": description, "amount": amount, "payer_user_id": payer, "participant": people,
            "expense_date": "2027-05-01", "category": "food", "split_method": "equal", **other}


def stored(expense_id: int) -> tuple[object, ...] | None:
    """(description, amount, payer, {user: share}) as saved in the database."""
    return db.execute("""SELECT e.description, e.amount, e.payer_user_id, json_object_agg(s.user_id, s.share_amount::text)
                         FROM expenses AS e JOIN expense_shares AS s USING (expense_id)
                         WHERE e.expense_id = %s GROUP BY e.expense_id""", (expense_id,)).fetchone()


ayla, baran, cem = (User(f"{name}@example.com") for name in ("ayla.demir", "baran.kaya", "cem.yildiz"))
with db.transaction():  # the organizer FK is deferred, so the trip comes first
    trip_id = number("""INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date, currency)
                        VALUES (1, 'Correction test', 'Izmir', '2027-05-01', '2027-05-03', 'TRY') RETURNING trip_id""")
    for user_id in (AYLA, BARAN, CEM, DENIZ):
        db.execute("""INSERT INTO trip_members (trip_id, user_id, membership_status, joined_at)
                      VALUES (%s, %s, 'active', now())""", (trip_id, user_id))
expenses = f"/trips/{trip_id}/expenses"


def add(data: dict[str, object]) -> int:
    status, _ = ayla.post(f"{expenses}/new", data)
    assert status == 302, "could not add the expense"
    return number("SELECT max(expense_id) FROM expenses WHERE trip_id = %s", trip_id)


# cem shares a dinner (10.00), pays his share back and leaves with a zero balance.
dinner = add(form("Diner", "30.00", AYLA, [AYLA, BARAN, CEM]))
other = add(form("Taxi", "20.00", AYLA, [AYLA, BARAN]))
cem.post(f"/trips/{trip_id}/settlements", {"sender_user_id": CEM, "recipient_user_id": AYLA, "amount": "10.00", "paid_on": "2027-05-02"})
payment = number("SELECT max(settlement_id) FROM settlements WHERE trip_id = %s", trip_id)
ayla.post(f"/trips/{trip_id}/settlements/{payment}/respond", {"decision": "confirmed"})
cem.post(f"/trips/{trip_id}/leave", {})
check(number("SELECT count(*) FROM trip_members WHERE trip_id = %s AND user_id = 3 AND membership_status = 'departed'", trip_id) == 1,
      "cem left with a zero balance")

print("allowed: his balance stays zero")
url = f"{expenses}/{dinner}/edit"
status, page = ayla.get(url)
check(status == 200 and "(left)" in page and "has left the trip" in page, "the form still lists him, marked as left")
check(ayla.post(url, form("Dinner", "30.00", AYLA, [AYLA, BARAN, CEM], category="activities"))[0] == 302, "description and category corrected")
before = ("Dinner", Decimal("30.00"), AYLA, {"1": "10.00", "2": "10.00", "3": "10.00"})
check(stored(dinner) == before, "saved, with the same shares")
custom: dict[str, object] = {"split_method": "custom", "share_1": "5", "share_2": "20", "share_3": "10"}
check(ayla.post(url, form("Dinner", "35.00", AYLA, [AYLA, BARAN, CEM], **custom))[0] == 302, "amount corrected while his share stays 10.00")
before = ("Dinner", Decimal("35.00"), AYLA, {"1": "5.00", "2": "20.00", "3": "10.00"})
check(stored(dinner) == before, "saved, only the active members' shares changed")

print("refused: his balance would change")
for data, label in ((form("Dinner", "60.00", AYLA, [AYLA, BARAN, CEM]), "a larger amount split equally"),
                    (form("Dinner", "35.00", AYLA, [AYLA, BARAN]), "removing him from the split"),
                    (form("Dinner", "35.00", CEM, [AYLA, BARAN, CEM], **custom), "making him the payer")):
    status, page = ayla.post(url, data)
    check(status == 400 and "Cem Yıldız, who has left the trip, with a balance of" in page, f"{label} (400)")
check("who has left the trip" in ayla.post(f"{expenses}/{dinner}/delete", {})[1], "deleting the expense")
check(stored(dinner) == before, "nothing was changed")
check(number("SELECT count(*) FROM expense_shares WHERE expense_id = %s", dinner) == 3, "the shares are complete after the rollback")

print("other rules stay the same")
check(ayla.post(f"{expenses}/{other}/edit", form("Taxi", "20.00", AYLA, [AYLA, BARAN, CEM]))[0] == 400, "he cannot be added to another expense (400)")
check(ayla.post(f"{expenses}/{other}/edit", form("Taxi", "20.00", CEM, [AYLA, BARAN]))[0] == 400, "nor become its payer (400)")
check(ayla.post(f"{expenses}/new", form("Lunch", "9.00", AYLA, [AYLA, CEM]))[0] == 400, "nor share a new expense (400)")
check(baran.post(url, form("Mine", "35.00", AYLA, [AYLA, BARAN, CEM], **custom))[0] == 403, "a member who did not add the expense cannot correct it (403)")
check(ayla.post(f"{expenses}/{other}/delete", {})[0] == 302 and stored(other) is None, "an expense without him can be deleted")

db.close()
print(f"\n{checks} checks, {len(failures)} failures")
sys.exit(1 if failures else 0)
