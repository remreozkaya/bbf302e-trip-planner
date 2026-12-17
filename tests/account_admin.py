"""Own account (FR-01), administrator actions (FR-11) and removing a member (FR-03).

Run after db/schema.sql and python db/seed.py:
    python tests/account_admin.py
It writes test data, so run python db/seed.py again afterwards.
"""

import html
import re
import sys
import threading
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import LiteralString

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402

from app import create_app  # noqa: E402

PASSWORD = "TripPlanner!2026"  # demo password of the fictional seed accounts (db/seed.sql)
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


class Client:
    """A browser session; post() adds the CSRF token and returns (status, flash messages)."""

    def __init__(self) -> None:
        self.c = app.test_client()

    def get(self, url: str) -> int:
        return self.c.get(url).status_code

    def post(self, url: str, data: Mapping[str, object] | None = None) -> tuple[int, str]:
        self.c.get("/login")
        with self.c.session_transaction() as s:
            token = s.get("csrf_token")
        if token is None:
            self.c.get("/account")
            with self.c.session_transaction() as s:
                token = s["csrf_token"]
        r = self.c.post(url, data={**(data or {}), "csrf_token": token})
        status = r.status_code
        if status == 302:
            r = self.c.get(r.headers["Location"], follow_redirects=True)
        body = r.get_data(as_text=True)
        return status, html.unescape(" ".join(re.findall(r'<div class="flash [a-z]+">(.*?)</div>', body, re.S)))

    def login(self, email: str, password: str = PASSWORD) -> int:
        return self.post("/login", {"email": email, "password": password})[0]


def logged_in(email: str, password: str = PASSWORD) -> Client:
    client = Client()
    if client.login(email, password) != 302:
        sys.exit(f"FAIL login {email}")
    return client


def register(name: str) -> tuple[Client, str, int]:
    email = f"{name}.{uuid.uuid4().hex[:8]}@example.com"
    client = Client()
    client.post("/register", {"display_name": name, "email": email, "password": PASSWORD,
                              "password_confirm": PASSWORD})
    found = row("SELECT user_id FROM users WHERE email = %s", email)
    assert found is not None and isinstance(found[0], int)
    return client, email, found[0]


def state(user_id: int) -> tuple[object, ...] | None:
    return row("SELECT account_status, email, password_hash, display_name FROM users WHERE user_id = %s", user_id)


print("profile and password")
check(Client().get("/account") == 302, "anonymous visitor is sent to the login page")
mert, mert_email, mert_id = register("mert")
check(mert.post("/account", {"display_name": "Mert Yeni", "email": mert_email.upper()})[0] == 302, "profile saved")
check(row("SELECT email FROM users WHERE user_id = %s", mert_id) == (mert_email,), "e-mail stored in lower case")
check(mert.post("/account", {"display_name": "Mert", "email": "AYLA.demir@example.com"})[0] == 400,
      "e-mail of another account rejected (400)")
check(mert.post("/account", {"display_name": " ", "email": mert_email})[0] == 400, "blank name rejected (400)")
other_device = logged_in(mert_email)
new = {"password": "AnotherPass1", "password_confirm": "AnotherPass1"}
check(mert.post("/account/password", {**new, "current_password": "wrong"})[0] == 400, "wrong current password rejected")
check(mert.post("/account/password", {**new, "current_password": PASSWORD, "password_confirm": "x"})[0] == 400,
      "different repeated password rejected")
check(mert.post("/account/password", {**new, "current_password": PASSWORD})[0] == 302, "password changed")
check(mert.get("/account") == 200, "this browser stays logged in")
check(other_device.get("/account") == 302, "the other browser is logged out")
check(Client().login(mert_email) == 401, "old password no longer works")

print("closing an account")
ayla = logged_in("ayla.demir@example.com")  # admin and organizer of trip 1
status, message = ayla.post("/account/close", {"current_password": PASSWORD})
check(status == 400 and "Rome Winter Break" in message, "open matters block closing and are listed")
check(mert.post("/account/close", {"current_password": "wrong"})[0] == 400, "closing needs the password")
check(mert.post("/account/close", {"current_password": "AnotherPass1"})[0] == 302 and state(mert_id) is None,
      "unreferenced account is deleted")
check(mert.get("/account") == 302, "its session is over")

selin, selin_email, selin_id = register("selin")
ayla.post("/trips/new", {"name": "Account test", "destination": "Bursa", "start_date": "2027-03-01",
                         "end_date": "2027-03-03", "currency": "TRY"})
found = row("SELECT max(trip_id) FROM trips")
assert found is not None
trip_id = found[0]
invite = {"email": selin_email}
ayla.post(f"/trips/{trip_id}/members/invite", invite)
selin.post(f"/trips/{trip_id}/invitation", {"action": "accept"})
check(selin.get(f"/trips/{trip_id}") == 200, "selin joined the trip")

print("removing a member")
remove = f"/trips/{trip_id}/members/{selin_id}/remove"
expense: dict[str, object] = {"description": "Bus", "expense_date": "2027-03-01", "category": "transport", "amount": "40",
                              "payer_user_id": "1", "split_method": "equal", "participant": ["1", str(selin_id)]}
ayla.post(f"/trips/{trip_id}/expenses/new", expense)
check("balance is -20.00" in ayla.post(remove)[1], "a member with a debt cannot be removed")
found = row("SELECT max(expense_id) FROM expenses WHERE trip_id = %s", trip_id)
assert found is not None
ayla.post(f"/trips/{trip_id}/expenses/{found[0]}/delete")
check(selin.post(f"/trips/{trip_id}/members/1/remove")[0] == 403, "a member cannot remove anybody (403)")
check("organizer role first" in ayla.post(f"/trips/{trip_id}/members/1/remove")[1], "the organizer cannot remove themself")
check("Member removed" in ayla.post(remove)[1], "member with zero balance removed")
check(selin.get(f"/trips/{trip_id}") == 403, "removed member loses access (403)")
check("not an active member" in ayla.post(remove)[1], "removing twice is reported")

ayla.post(f"/trips/{trip_id}/members/invite", invite)
check(selin.post("/account/close", {"current_password": PASSWORD})[0] == 302, "account with history closed")
check(state(selin_id) == ("closed", None, None, "Deleted user"), "it is anonymized instead of deleted")
check(row("SELECT membership_status, invitation_token_hash FROM trip_members WHERE trip_id = %s AND user_id = %s",
          trip_id, selin_id) == ("departed", None), "its open invitation is withdrawn, the history stays")
check(Client().login(selin_email) == 401, "closed account cannot log in")

print("administrator")
cem = logged_in("cem.yildiz@example.com")
found = row("SELECT user_id FROM users WHERE email = 'cem.yildiz@example.com'")
assert found is not None
cem_status = f"/admin/accounts/{found[0]}/status"
check(Client().get("/admin/accounts") == 302, "anonymous visitor is sent to the login page")
check(cem.get("/admin/accounts") == 403, "regular user gets 403 on the account list")
check(cem.post("/admin/accounts/1/status", {"account_status": "suspended"})[0] == 403, "regular user cannot suspend (403)")
check(ayla.get("/admin/accounts?q=cem&status=active") == 200, "admin searches accounts")
check("own account" in ayla.post("/admin/accounts/1/status", {"account_status": "suspended"})[1],
      "admin cannot suspend their own account")
check("now suspended" in ayla.post(cem_status, {"account_status": "suspended"})[1], "admin suspends an account")
check(cem.get("/trips/1") == 302, "the open session of the suspended user ends at once")
check(Client().login("cem.yildiz@example.com") == 403, "suspended user cannot log in (403)")
check("already suspended" in ayla.post(cem_status, {"account_status": "suspended"})[1], "suspending twice is reported")
check("now active" in ayla.post(cem_status, {"account_status": "active"})[1], "admin reactivates the account")
check(Client().login("cem.yildiz@example.com") == 302, "reactivated user can log in")
check("closed account" in ayla.post(f"/admin/accounts/{selin_id}/status", {"account_status": "active"})[1],
      "a closed account cannot be reopened")
check(ayla.post("/admin/accounts/999999/status", {"account_status": "active"})[0] == 404, "unknown account 404")
found = row("SELECT min(trip_id) FROM trips WHERE trip_id NOT IN (SELECT trip_id FROM trip_members WHERE user_id = 1)")
assert found is not None
check(ayla.get(f"/trips/{found[0]}") == 403, "an admin has no access to other people's trips (403)")

print("two admins suspend each other at the same moment")
deputy, deputy_email, deputy_id = register("deputy")
db.execute("UPDATE users SET system_role = 'admin' WHERE user_id = %s", (deputy_id,))
db.execute("UPDATE users SET account_status = 'suspended' WHERE system_role = 'admin' AND user_id NOT IN (1, %s)", (deputy_id,))
always_one = True
for _ in range(5):
    db.execute("UPDATE users SET account_status = 'active' WHERE user_id IN (1, %s)", (deputy_id,))
    pair = [(logged_in("ayla.demir@example.com"), deputy_id), (logged_in(deputy_email), 1)]
    threads = [threading.Thread(target=admin.post, args=(f"/admin/accounts/{target}/status", {"account_status": "suspended"}))
               for admin, target in pair]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    always_one &= row("SELECT count(*) FROM users WHERE system_role = 'admin' AND account_status = 'active'") == (1,)
check(always_one, "exactly one active admin is left every time")
db.execute("UPDATE users SET account_status = CASE WHEN user_id = 1 THEN 'active' ELSE 'suspended' END "
           "WHERE user_id IN (1, %s)", (deputy_id,))
status, message = logged_in("ayla.demir@example.com").post("/account/close", {"current_password": PASSWORD})
check(status == 400 and "last active admin" in message, "the last active admin cannot close their account")

db.close()
print(f"\n{checks} checks, {len(failures)} failures")
sys.exit(1 if failures else 0)
