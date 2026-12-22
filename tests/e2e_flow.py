"""End-to-end test of the whole application through Flask's test client and PostgreSQL.

Walks through the main flows of every member's module and checks the denied cases:
log in, create a trip, invite and accept, propose / vote / schedule an activity, add
reservations (Q-07), add / edit / delete expenses with every split method, balances (Q-04),
leaving a trip (Q-01), recording and confirming a payment, archive, register and log out.
At the end the five consistency checks of db/seed.py must still find no violation.

Run after db/schema.sql and python db/seed.py:
    python tests/e2e_flow.py
It writes test data (a new trip and a new account), so run python db/seed.py again afterwards
to get the clean sample data back. CI runs it on a fresh database. If a member's blueprint
has no routes, the test fails at once (exit code 1), so a lost module cannot pass CI.
"""

import html
import importlib
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "db")]

import psycopg  # noqa: E402

from app import create_app  # noqa: E402

seed = importlib.import_module("seed")  # db/seed.py: the same consistency checks as after seeding

PASSWORD = "TripPlanner!2026"  # demo password of the fictional seed accounts (db/seed.sql)
NEW_EMAIL = f"E2E.{uuid.uuid4().hex[:8]}@Example.com"
BLUEPRINTS = ("auth", "trips", "members", "activities", "reservations", "expenses", "settlements")

app = create_app()
app.config["TESTING"] = True
routed = {rule.endpoint.split(".")[0] for rule in app.url_map.iter_rules()}
missing = [name for name in BLUEPRINTS if name not in routed]
if missing:
    print(f"FAIL no routes for {', '.join(missing)}: the e2e flow needs every module")
    sys.exit(1)

failures: list[str] = []
checks = 0


def check(cond: bool, label: str) -> None:
    global checks
    checks += 1
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        failures.append(label)


def must(pattern: str, text: str) -> str:
    """First group of a pattern that has to be on the page; stops the test if it is not."""
    match = re.search(pattern, text)
    if match is None:
        print(f"FAIL pattern not found: {pattern}")
        sys.exit(1)
    return match.group(1)


def flashes(body: str) -> list[str]:
    return [html.unescape(m) for m in re.findall(r'<div class="flash [a-z]+">(.*?)</div>', body, re.S)]


class User:
    def __init__(self, email: str):
        self.c = app.test_client()
        self.c.get("/login")
        r = self.post("/login", {"email": email, "password": PASSWORD})
        check(r.status_code == 302, f"login {email}")

    def get(self, url: str):
        return self.c.get(url)

    def post(self, url: str, data: dict[str, object], follow: bool = False):
        with self.c.session_transaction() as s:
            tok = s.get("csrf_token")
        if tok is None:
            self.c.get("/login")
            with self.c.session_transaction() as s:
                tok = s["csrf_token"]
        return self.c.post(url, data={**data, "csrf_token": tok}, follow_redirects=follow)


anon = app.test_client()
check(anon.get("/").status_code == 200, "anonymous home renders welcome")
r = anon.get("/trips/1")
check(r.status_code == 302 and "/login" in r.headers["Location"], "anonymous trip page redirects to login")
anon.get("/login")
with anon.session_transaction() as s:
    tok = s["csrf_token"]
check(anon.post("/login", data={"email": "ayla.demir@example.com", "password": "wrong", "csrf_token": tok}).status_code == 401,
      "wrong password rejected (401)")
check(anon.post("/login", data={"email": "ayla.demir@example.com", "password": PASSWORD}).status_code == 400,
      "POST without CSRF token rejected (400)")

ayla = User("ayla.demir@example.com")   # user 1, organizer of trip 1
cem = User("cem.yildiz@example.com")    # user 3, member of trip 1

for path in ["/", "/trips/1", "/trips/1/members", "/trips/1/activities", "/trips/1/reservations",
             "/trips/1/expenses", "/trips/1/expenses/1", "/trips/1/balances",
             "/trips/1/reports/above-average?min_expenses=1", "/trips/1/reports/payers", "/trips/1/edit"]:
    check(ayla.get(path).status_code == 200, f"GET {path} 200")
with psycopg.connect(app.config["DATABASE_URL"]) as conn:
    foreign_trip = seed.scalar(conn, """SELECT min(trip_id) FROM trips WHERE trip_id NOT IN
                                        (SELECT trip_id FROM trip_members WHERE user_id = 1)""")
check(ayla.get(f"/trips/{foreign_trip}").status_code == 403, f"non-member gets 403 on trip {foreign_trip}")
check(ayla.get("/trips/999").status_code == 404, "unknown trip 404")
check(cem.get("/trips/1/edit").status_code == 403, "non-organizer cannot edit trip (403)")

# Create a trip (trip + organizer membership in one transaction, deferred FK).
r = ayla.post("/trips/new", {"name": "Smoke Test Trip", "destination": "Bursa", "start_date": "2027-03-01",
                             "end_date": "2027-03-03", "currency": "TRY"})
check(r.status_code == 302, "create trip")
trip_id = int(r.headers["Location"].rsplit("/", 1)[1])
r = ayla.post("/trips/new", {"name": "Bad", "destination": "X", "start_date": "2027-03-05",
                             "end_date": "2027-03-01", "currency": "TRY"})
check(r.status_code == 400, "trip with end before start rejected")

# Invite cem, cem accepts through the token link.
r = ayla.post(f"/trips/{trip_id}/members/invite", {"email": "cem.yildiz@example.com"}, follow=True)
invite_flash = "".join(flashes(r.get_data(as_text=True)))
check(re.search(r"/invitations/[A-Za-z0-9_-]+", invite_flash) is not None, "invitation link shown once")
link = must(r"(/invitations/[A-Za-z0-9_-]+)", invite_flash)
r = ayla.post(f"/trips/{trip_id}/members/invite", {"email": "cem.yildiz@example.com"}, follow=True)
check(any("already invited" in f for f in flashes(r.get_data(as_text=True))), "duplicate invitation rejected")
check(cem.get(f"/trips/{trip_id}").status_code == 403, "invited (not active) user gets 403")
check("Smoke Test Trip" in cem.get("/").get_data(as_text=True), "invitee sees the invitation on the home page")
check(ayla.get(link).status_code == 404, "invitation link does not work for another account")
check(cem.get(link).status_code == 200, "invitee opens invitation page")

# Expire the invitation without waiting 14 days. Only the organizer can renew it.
members_url = f"/trips/{trip_id}/members"
pending_text = "1 invitation has no answer yet"
check(pending_text in ayla.get(f"/trips/{trip_id}").get_data(as_text=True), "dashboard counts a valid invitation")
with psycopg.connect(app.config["DATABASE_URL"]) as conn:
    conn.execute("""UPDATE trip_members SET invitation_expires_at = now() - interval '1 minute'
                    WHERE trip_id = %s AND user_id = 3""", (trip_id,))
check(pending_text not in ayla.get(f"/trips/{trip_id}").get_data(as_text=True), "dashboard excludes expired invitation")
check("Smoke Test Trip" not in cem.get("/").get_data(as_text=True), "expired invitation is hidden from My trips")
members_page = ayla.get(members_url).get_data(as_text=True)
check("Expired" in members_page and ">Renew</button>" in members_page, "organizer sees expiry and renewal action")
check("has expired" in cem.get(link).get_data(as_text=True), "old invitation page shows expiry")
cem.post(link, {"action": "accept"})
check(cem.get(f"/trips/{trip_id}").status_code == 403, "expired invitation cannot be accepted")
invite: dict[str, object] = {"email": "cem.yildiz@example.com"}
check(cem.post(f"{members_url}/invite", invite).status_code == 403, "invitee cannot renew their own invitation")
old_link = link
r = ayla.post(f"{members_url}/invite", invite, follow=True)
link = must(r"(/invitations/[A-Za-z0-9_-]+)", "".join(flashes(r.get_data(as_text=True))))
check(link != old_link and cem.get(old_link).status_code == 404, "renewal replaces the old link")
check(cem.post(old_link, {"action": "decline"}).status_code == 404, "old link cannot decline the replacement")
check(pending_text in ayla.get(f"/trips/{trip_id}").get_data(as_text=True), "renewal restores one open invitation")
r = cem.post(link, {"action": "accept"})
check(r.status_code == 302 and cem.get(f"/trips/{trip_id}").status_code == 200, "invitee accepts and becomes active")

# Activities: propose, vote (upsert twice), schedule without times fails, then with times.
ayla.post(f"/trips/{trip_id}/activities", {"title": "Thermal bath", "location": "Çekirge"})
page = ayla.get(f"/trips/{trip_id}/activities").get_data(as_text=True)
activity_id = int(must(rf"/trips/{trip_id}/activities/(\d+)/respond", page))
cem.post(f"/trips/{trip_id}/activities/{activity_id}/respond", {"vote": "no", "participation": "undecided"})
cem.post(f"/trips/{trip_id}/activities/{activity_id}/respond", {"vote": "yes", "participation": "going"})
ayla.post(f"/trips/{trip_id}/activities/{activity_id}/respond", {"vote": "yes", "participation": "going"})
page = ayla.get(f"/trips/{trip_id}/activities").get_data(as_text=True)
check("<b>2</b>" in page, "vote upsert: score 2 after cem changed no -> yes")
r = ayla.post(f"/trips/{trip_id}/activities/{activity_id}/status", {"activity_status": "scheduled"}, follow=True)
check(any("start and an end" in f for f in flashes(r.get_data(as_text=True))), "scheduling without times rejected by CHECK")
r = cem.post(f"/trips/{trip_id}/activities/{activity_id}/status", {"activity_status": "scheduled"})
check(r.status_code == 403, "member cannot change activity status (403)")
ayla.post(f"/trips/{trip_id}/activities/{activity_id}/edit", {"title": "Thermal bath", "location": "Çekirge",
          "starts_at": "2027-03-02T10:00", "ends_at": "2027-03-02T12:00"})
r = ayla.post(f"/trips/{trip_id}/activities/{activity_id}/status", {"activity_status": "scheduled"}, follow=True)
check(any("marked as scheduled" in f for f in flashes(r.get_data(as_text=True))), "schedule after adding times")
r = cem.post(f"/trips/{trip_id}/activities/{activity_id}/withdraw", {}, follow=True)
check(any("withdrawn" in f for f in flashes(r.get_data(as_text=True))), "withdraw response")

# Reservations: two overlapping confirmed hotels -> Q-07 shows one pair.
for title, start, end in [("Hotel A", "2027-03-01T14:00", "2027-03-03T11:00"),
                          ("Hotel B", "2027-03-02T14:00", "2027-03-03T11:00"),
                          ("Hotel C", "2027-03-03T11:00", "2027-03-04T10:00")]:
    ayla.post(f"/trips/{trip_id}/reservations", {"reservation_type": "accommodation", "title": title,
              "starts_at": start, "ends_at": end, "reservation_status": "confirmed"})
page = ayla.get(f"/trips/{trip_id}/reservations").get_data(as_text=True)
overlap_section = page.split("Overlapping confirmed reservations")[1]
check("Hotel B" in overlap_section and "Hotel C" not in overlap_section.split("Add a reservation")[0],
      "Q-07: A/B overlap flagged, back-to-back C not flagged")

# Expenses.
base = {"description": "Dinner", "expense_date": "2027-03-01", "category": "food", "payer_user_id": "1"}
r = ayla.post(f"/trips/{trip_id}/expenses/new", {**base, "amount": "100", "split_method": "equal",
              "participant": ["1", "3"]})
check(r.status_code == 302, "equal expense added")
expense_id = int(r.headers["Location"].rsplit("/", 1)[1])
r = ayla.post(f"/trips/{trip_id}/expenses/new", {**base, "amount": "10.005", "split_method": "equal", "participant": ["1"]})
check(r.status_code == 400 and any("two decimals" in f for f in flashes(r.get_data(as_text=True))), "3-decimal amount rejected")
r = ayla.post(f"/trips/{trip_id}/expenses/new", {**base, "amount": "90", "split_method": "custom",
              "participant": ["1", "3"], "share_1": "50", "share_3": "30"})
check(r.status_code == 400 and any("add up to 80" in f for f in flashes(r.get_data(as_text=True))), "wrong custom total rejected")
r = ayla.post(f"/trips/{trip_id}/expenses/new", {**base, "amount": "10", "split_method": "personal", "participant": ["1", "3"]})
check(r.status_code == 400, "personal expense with two people rejected")
r = ayla.post(f"/trips/{trip_id}/expenses/new", {**base, "amount": "10", "split_method": "equal", "participant": ["2"]})
check(r.status_code == 400, "share for a non-member rejected")
r = cem.post(f"/trips/{trip_id}/expenses/new", {**base, "description": "Taxi", "amount": "60.01",
             "split_method": "custom", "payer_user_id": "3", "participant": ["1", "3"], "share_1": "30.01", "share_3": "30"})
check(r.status_code == 302, "custom expense added by cem")
taxi_id = int(r.headers["Location"].rsplit("/", 1)[1])
check(ayla.get(f"/trips/{trip_id}/expenses/{taxi_id}/edit").status_code == 200, "organizer may edit others' expense")
r = ayla.post(f"/trips/{trip_id}/expenses/{expense_id}/edit", {**base, "amount": "120", "split_method": "equal",
              "participant": ["1", "3"]})
check(r.status_code == 302, "edit expense to 120 (shares replaced)")
detail = ayla.get(f"/trips/{trip_id}/expenses/{expense_id}").get_data(as_text=True)
check(detail.count("60.00 TRY") == 2, "edited shares are 60 + 60")
r = cem.post(f"/trips/{trip_id}/expenses/{expense_id}/delete", {})
check(r.status_code == 403, "cem cannot delete ayla's expense (403)")
r = ayla.post(f"/trips/{trip_id}/expenses/new", {**base, "description": "Delete me", "amount": "5",
              "split_method": "personal", "participant": ["1"]})
del_id = int(r.headers["Location"].rsplit("/", 1)[1])
r = ayla.post(f"/trips/{trip_id}/expenses/{del_id}/delete", {})
check(r.status_code == 302 and ayla.get(f"/trips/{trip_id}/expenses/{del_id}").status_code == 404, "delete expense")

# Balances: ayla paid 120, share 60 + 30.01 -> +29.99; cem paid 60.01, share 60 + 30 -> -29.99.
page = ayla.get(f"/trips/{trip_id}/balances").get_data(as_text=True)
check("29.99 TRY" in page and "-29.99 TRY" in page and "Sum (always zero)" in page, "Q-04 balances +29.99 / -29.99")

# Leave blocked by balance; currency locked; delete blocked.
r = cem.post(f"/trips/{trip_id}/leave", {}, follow=True)
check(any("cannot leave" in f for f in flashes(r.get_data(as_text=True))), "Q-01 blocks leaving with a balance")
r = ayla.post(f"/trips/{trip_id}/edit", {"name": "Smoke Test Trip", "destination": "Bursa", "start_date": "2027-03-01",
              "end_date": "2027-03-03", "currency": "EUR", "trip_status": "active"})
check(r.status_code == 400 and any("currency" in f for f in flashes(r.get_data(as_text=True))), "currency change blocked by trigger")
r = ayla.post(f"/trips/{trip_id}/delete", {}, follow=True)
check(any("archived instead of deleted" in f for f in flashes(r.get_data(as_text=True))), "delete trip with history blocked")

# Settlement: cem pays ayla 29.99; only ayla (recipient) may confirm.
form = ayla.get(f"/trips/{trip_id}/balances").get_data(as_text=True).split('name="recipient_user_id"')[1]
check('value="1"' in form.split("</select>")[0], "organizer can choose themself as the recipient")
check(re.findall(r'<option value="(\d+)"\s+selected', form.split("</select>")[0]) == ["3"], "default recipient is another member")
r = cem.post(f"/trips/{trip_id}/settlements", {"sender_user_id": "1", "recipient_user_id": "3", "amount": "5", "paid_on": "2027-03-03"})
check(r.status_code == 403, "member cannot record a payment for someone else (403)")
cem.post(f"/trips/{trip_id}/settlements", {"sender_user_id": "3", "recipient_user_id": "1", "amount": "29.99", "paid_on": "2027-03-03"})
page = ayla.get(f"/trips/{trip_id}/balances").get_data(as_text=True)
settlement_id = int(must(rf"/trips/{trip_id}/settlements/(\d+)/respond", page))
r = cem.post(f"/trips/{trip_id}/settlements/{settlement_id}/respond", {"decision": "confirmed"})
check(r.status_code == 403, "sender cannot confirm own payment (403)")
r = ayla.post(f"/trips/{trip_id}/settlements/{settlement_id}/respond", {"decision": "confirmed"}, follow=True)
check(any("Payment confirmed" in f for f in flashes(r.get_data(as_text=True))), "recipient confirms payment")
r = ayla.post(f"/trips/{trip_id}/settlements/{settlement_id}/respond", {"decision": "rejected"}, follow=True)
check(any("already answered" in f for f in flashes(r.get_data(as_text=True))), "second answer rejected")
page = ayla.get(f"/trips/{trip_id}/balances").get_data(as_text=True)
check(page.count("0.00 TRY") >= 4, "balances zero after confirmed payment")

# Now cem may leave; then the expense involving cem can no longer be changed.
r = cem.post(f"/trips/{trip_id}/leave", {}, follow=True)
check(any("You left the trip" in f for f in flashes(r.get_data(as_text=True))), "cem leaves with zero balance")
r = ayla.post(f"/trips/{trip_id}/expenses/{expense_id}/delete", {}, follow=True)
check(any("has left the trip" in f for f in flashes(r.get_data(as_text=True))), "expense of a former member is protected")
check(cem.get(f"/trips/{trip_id}").status_code == 403, "departed member loses access")
r = ayla.post(f"/trips/{trip_id}/settlements", {"sender_user_id": "3", "recipient_user_id": "1", "amount": "1",
              "paid_on": "2027-03-03"}, follow=True)
check(any("only possible between active members" in f for f in flashes(r.get_data(as_text=True))),
      "organizer cannot record a payment from a departed member")

# Re-invite former member and decline -> back to departed (history kept).
r = ayla.post(f"/trips/{trip_id}/members/invite", {"email": "cem.yildiz@example.com"}, follow=True)
check(any("Invitation created" in f for f in flashes(r.get_data(as_text=True))), "re-invite former member")
with psycopg.connect(app.config["DATABASE_URL"]) as conn:
    history = conn.execute("""UPDATE trip_members SET invitation_expires_at = now() - interval '1 minute'
                              WHERE trip_id = %s AND user_id = 3 RETURNING joined_at, departed_at""", (trip_id,)).fetchone()
r = ayla.post(f"{members_url}/invite", invite, follow=True)
check(any("Invitation created" in f for f in flashes(r.get_data(as_text=True))), "renew a former member's invitation")
with psycopg.connect(app.config["DATABASE_URL"]) as conn:
    renewed = conn.execute("""SELECT joined_at, departed_at FROM trip_members
                              WHERE trip_id = %s AND user_id = 3 AND membership_status = 'invited'
                                AND invitation_expires_at > now()""", (trip_id,)).fetchone()
check(history is not None and renewed == history, "renewal preserves former membership dates")
r = cem.post(f"/trips/{trip_id}/invitation", {"action": "decline"}, follow=True)
check(any("declined" in f for f in flashes(r.get_data(as_text=True))), "former member declines re-invitation")

# Archive and check writes are blocked.
ayla.post(f"/trips/{trip_id}/edit", {"name": "Smoke Test Trip", "destination": "Bursa", "start_date": "2027-03-01",
          "end_date": "2027-03-03", "currency": "TRY", "trip_status": "archived"})
r = ayla.post(f"/trips/{trip_id}/activities", {"title": "Late idea"}, follow=True)
check(any("archived" in f for f in flashes(r.get_data(as_text=True))), "archived trip is read-only")

# Register + logout.
new = app.test_client()
new.get("/register")
with new.session_transaction() as s:
    tok = s["csrf_token"]
r = new.post("/register", data={"display_name": "Smoke User", "email": NEW_EMAIL,
             "password": "longenough", "password_confirm": "longenough", "csrf_token": tok})
check(r.status_code == 302, "register new account")
new2 = app.test_client()
new2.get("/register")
with new2.session_transaction() as s:
    tok = s["csrf_token"]
r = new2.post("/register", data={"display_name": "Dup", "email": NEW_EMAIL.lower(),
              "password": "longenough", "password_confirm": "longenough", "csrf_token": tok})
check(r.status_code == 400, "duplicate e-mail (any case) rejected")
new.get("/")
with new.session_transaction() as s:
    tok = s["csrf_token"]
r = new.post("/logout", data={"csrf_token": tok})
check(r.status_code == 302 and new.get("/trips/1").status_code == 302, "logout")

# The data written by all these flows must still pass the seed's consistency checks.
with psycopg.connect(app.config["DATABASE_URL"]) as conn:
    conn.execute(seed.MEMBER_BALANCES)
    for name, query in seed.CHECKS.items():
        check(seed.scalar(conn, query) == 0, f"consistency after the flows: 0 rows for \"{name}\"")

print(f"\n{checks} checks, {len(failures)} failures (test trip_id={trip_id})")
sys.exit(1 if failures else 0)
