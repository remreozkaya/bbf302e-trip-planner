"""Correcting and deleting payments, correcting an answer, and who may do it (FR-09, BR-08, BR-09).

Run after db/schema.sql and python db/seed.py:
    python tests/payments.py
It writes a test trip, so run python db/seed.py again afterwards.
"""

import html
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import LiteralString

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402

from app import create_app  # noqa: E402

PASSWORD = "TripPlanner!2026"  # demo password of the fictional seed accounts (db/seed.sql)
AYLA, CEM, BARAN = 1, 3, 2  # fixed ids from db/seed.sql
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


def row(sql: LiteralString, *params: object) -> tuple[object, ...] | None:
    return db.execute(sql, params).fetchone()


class User:
    """A logged-in browser; post() returns (status, page text) after following a redirect."""

    def __init__(self, user_id: int) -> None:
        self.c = app.test_client()
        found = row("SELECT email FROM users WHERE user_id = %s", user_id)
        assert found is not None, "seed user is missing: run python db/seed.py"
        if self.post("/login", {"email": found[0], "password": PASSWORD})[0] != 302:
            sys.exit(f"FAIL login {found[0]}")

    def post(self, url: str, data: dict[str, object]) -> tuple[int, str]:
        self.c.get("/login")
        with self.c.session_transaction() as s:
            token = s.get("csrf_token")
        if token is None:  # logging in starts a new session; a page with a form creates its token
            self.c.get("/")
            with self.c.session_transaction() as s:
                token = s["csrf_token"]
        r = self.c.post(url, data={**data, "csrf_token": token})
        status = r.status_code
        if status == 302:
            r = self.c.get(r.headers["Location"], follow_redirects=True)
        return status, html.unescape(r.get_data(as_text=True))

    def get(self, url: str) -> tuple[int, str]:
        r = self.c.get(url)
        return r.status_code, html.unescape(r.get_data(as_text=True))


def new_trip() -> int:
    with db.transaction():  # the organizer FK is deferred, so the trip comes first
        found = row("""INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date, currency)
                       VALUES (1, 'Payment test', 'Izmir', '2027-05-01', '2027-05-03', 'TRY') RETURNING trip_id""")
        assert found is not None and isinstance(found[0], int)
        for user_id in (AYLA, BARAN, CEM):
            db.execute("""INSERT INTO trip_members (trip_id, user_id, membership_status, joined_at)
                          VALUES (%s, %s, 'active', now())""", (found[0], user_id))
    return found[0]


def payment(sender: int, recipient: int, amount: str, note: str = "") -> dict[str, object]:
    return {"sender_user_id": sender, "recipient_user_id": recipient, "amount": amount,
            "paid_on": "2027-05-02", "note": note}


def stored(settlement_id: int) -> tuple[object, ...] | None:
    return row("""SELECT s.sender_user_id, s.recipient_user_id, s.amount, c.confirmation_status, c.responded_by_user_id
                  FROM settlements AS s JOIN settlement_confirmations AS c USING (settlement_id)
                  WHERE s.settlement_id = %s""", settlement_id)


def page_version(user: User, settlement_id: int) -> str:
    """The hidden version field of the answer form, as an open page holds it."""
    page = user.get(f"/trips/{trip_id}/balances")[1]
    found = re.search(rf'/settlements/{settlement_id}/respond".*?name="version" value="([^"]+)"', page, re.S)
    assert found is not None, "the page has no answer form for this payment"
    return found.group(1)


trip_id = new_trip()
url = f"/trips/{trip_id}/settlements"
ayla, baran, cem = User(AYLA), User(BARAN), User(CEM)

print("recording")
status, page = cem.post(url, payment(CEM, AYLA, "12,x", "typed note"))
check(status == 400 and 'value="12,x"' in page and 'value="typed note"' in page, "invalid amount: 400 and the form keeps its input")
check(cem.post(url, payment(CEM, AYLA, "50.00"))[0] == 302, "cem records a payment to ayla")
found = row("SELECT max(settlement_id) FROM settlements WHERE trip_id = %s", trip_id)
assert found is not None and isinstance(found[0], int)
paid = found[0]
one_url = f"{url}/{paid}"

print("correcting")
check(baran.get(f"{one_url}/edit")[0] == 403, "another member cannot open the edit page (403)")
check(baran.post(f"{one_url}/edit", payment(BARAN, AYLA, "1.00"))[0] == 403, "another member cannot edit it (403)")
check(baran.post(f"{one_url}/delete", {})[0] == 403, "another member cannot delete it (403)")
check(cem.get(f"{url}/999999/edit")[0] == 404, "unknown payment 404")
other_trip = row("SELECT min(settlement_id) FROM settlements WHERE trip_id = 1")
assert other_trip is not None
check(ayla.get(f"{url}/{other_trip[0]}/edit")[0] == 404, "payment of another trip 404")
check(ayla.post(f"{one_url}/respond", {"decision": "confirmed"})[0] == 302, "ayla confirms 50.00")
status, page = cem.get(f"{one_url}/edit")
check(status == 200 and 'value="50.00"' in page, "edit page shows the saved values")
old_page = page_version(ayla, paid)
check(cem.post(f"{one_url}/edit", payment(CEM, AYLA, "60.00"))[0] == 302, "recorder corrects the confirmed payment")
check(stored(paid) == (CEM, AYLA, Decimal("60.00"), "pending", None), "it is pending again and the old answer is cleared")
status, page = ayla.post(f"{one_url}/respond", {"decision": "confirmed", "version": old_page})
check("changed or answered in the meantime" in page, "an outdated page cannot confirm the new amount")
check(ayla.post(f"{one_url}/respond", {"decision": "confirmed", "version": page_version(ayla, paid)})[0] == 302
      and stored(paid) == (CEM, AYLA, Decimal("60.00"), "confirmed", AYLA), "ayla confirms 60.00")
check(cem.post(f"{one_url}/edit", payment(CEM, BARAN, "60.00"))[0] == 302
      and stored(paid) == (CEM, BARAN, Decimal("60.00"), "pending", None), "recipient of an answered payment corrected")
check(ayla.post(f"{one_url}/respond", {"decision": "confirmed"})[0] == 403, "the former recipient cannot answer (403)")
check(cem.post(f"{one_url}/edit", payment(BARAN, CEM, "60.00"))[0] == 403, "a member cannot turn it into someone else's payment (403)")
for bad, label in ((payment(CEM, CEM, "5.00"), "sender = recipient"), (payment(CEM, AYLA, "0"), "amount 0"),
                   (payment(CEM, AYLA, "-5"), "negative amount"), (payment(CEM, 6, "5.00"), "recipient outside the trip"),
                   ({**payment(CEM, AYLA, "5.00"), "paid_on": "2027-02-30"}, "impossible date")):
    check(cem.post(f"{one_url}/edit", bad)[0] == 400, f"rejected with 400: {label}")
check(stored(paid) == (CEM, BARAN, Decimal("60.00"), "pending", None), "rejected changes saved nothing")
check(ayla.post(f"{one_url}/edit", payment(CEM, AYLA, "20.00"))[0] == 302, "the organizer can correct it too")

print("the recipient corrects an answer")
pending_page = page_version(ayla, paid)
ayla.post(f"{one_url}/respond", {"decision": "confirmed", "version": pending_page})
confirmed = (CEM, AYLA, Decimal("20.00"), "confirmed", AYLA)
check("in the meantime" in ayla.post(f"{one_url}/respond", {"decision": "rejected", "version": pending_page})[1]
      and stored(paid) == confirmed, "a page from before the answer cannot overwrite it")
check("already answered" in ayla.post(f"{one_url}/respond", {"decision": "rejected"})[1] and stored(paid) == confirmed,
      "a request without a version cannot overwrite it")
confirmed_page = page_version(ayla, paid)
check(cem.post(f"{one_url}/respond", {"decision": "rejected", "version": confirmed_page})[0] == 403, "the sender cannot change it (403)")
change: dict[str, object] = {"decision": "rejected", "version": confirmed_page, "response_note": "Confirmed by mistake"}
check("Payment rejected" in ayla.post(f"{one_url}/respond", change)[1]
      and stored(paid) == (CEM, AYLA, Decimal("20.00"), "rejected", AYLA), "confirmed changed to rejected")
check("Change to confirmed" in ayla.get(f"/trips/{trip_id}/balances")[1], "the page offers the opposite answer")
check("already rejected" in ayla.post(f"{one_url}/respond", {"decision": "rejected", "version": page_version(ayla, paid)})[1],
      "the same answer again is reported")
ayla.post(f"{one_url}/respond", {"decision": "confirmed", "version": page_version(ayla, paid)})
check(stored(paid) == confirmed, "rejected changed back to confirmed")
check("in the meantime" in ayla.post(f"{one_url}/respond", change)[1] and stored(paid) == confirmed,
      "the first form sent again is refused, although the status is the same as when it was opened")
confirmed_page = page_version(ayla, paid)
ayla.post(f"{one_url}/edit", payment(CEM, AYLA, "20.00", "new note"))
ayla.post(f"{one_url}/respond", {"decision": "confirmed", "version": page_version(ayla, paid)})
check("in the meantime" in ayla.post(f"{one_url}/respond", {"decision": "rejected", "version": confirmed_page})[1]
      and stored(paid) == confirmed, "nor a form from before the payment was corrected with the same amount")

print("deleting")
check(cem.post(f"{one_url}/delete", {})[0] == 302 and stored(paid) is None, "recorder deletes the payment")
check(row("SELECT count(*) FROM settlement_confirmations WHERE settlement_id = %s", paid) == (0,), "its confirmation is gone too")
check(cem.post(f"{one_url}/delete", {})[0] == 404, "deleting twice 404")

print("payments of a former member stay fixed")
# cem owes 10.00 and pays it, so his balance is zero and he can leave.
with db.transaction():
    found = row("""INSERT INTO expenses (trip_id, payer_user_id, created_by_user_id, amount, expense_date,
                                         category, description, split_method)
                   VALUES (%s, 1, 1, 10.00, '2027-05-01', 'food', 'Lunch', 'custom') RETURNING expense_id""", trip_id)
    assert found is not None
    db.execute("INSERT INTO expense_shares (expense_id, user_id, share_amount) VALUES (%s, 3, 10.00)", (found[0],))
cem.post(url, payment(CEM, AYLA, "10.00"))
found = row("SELECT max(settlement_id) FROM settlements WHERE trip_id = %s", trip_id)
assert found is not None and isinstance(found[0], int)
paid = found[0]
ayla.post(f"{url}/{paid}/respond", {"decision": "confirmed"})
confirmed_page = page_version(ayla, paid)
cem.post(f"/trips/{trip_id}/leave", {})
check(row("SELECT membership_status FROM trip_members WHERE trip_id = %s AND user_id = 3", trip_id) == ("departed",),
      "cem left with a zero balance")
check("left the trip" in ayla.post(f"{url}/{paid}/delete", {})[1] and stored(paid) is not None, "his payment cannot be deleted")
check("left the trip" in ayla.post(f"{url}/{paid}/respond", {"decision": "rejected", "version": confirmed_page})[1]
      and stored(paid) == (CEM, AYLA, Decimal("10.00"), "confirmed", AYLA), "the answer to his payment cannot be changed")
check(ayla.post(f"{url}/{paid}/edit", payment(BARAN, AYLA, "10.00"))[0] == 400
      and stored(paid) == (CEM, AYLA, Decimal("10.00"), "confirmed", AYLA), "his payment cannot be edited (400)")

print("archived trip")
ayla.post(url, payment(AYLA, BARAN, "5.00"))
found = row("SELECT max(settlement_id) FROM settlements WHERE trip_id = %s", trip_id)
assert found is not None and isinstance(found[0], int)
db.execute("UPDATE trips SET trip_status = 'archived' WHERE trip_id = %s", (trip_id,))
check("archived" in ayla.post(f"{url}/{found[0]}/delete", {})[1] and stored(found[0]) is not None, "payments of an archived trip are read-only")

db.close()
print(f"\n{checks} checks, {len(failures)} failures")
sys.exit(1 if failures else 0)
