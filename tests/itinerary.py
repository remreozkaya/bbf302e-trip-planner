"""Itinerary of scheduled activities and the activity form after an error (FR-05, NFR-03).

Run after db/schema.sql and python db/seed.py:
    python tests/itinerary.py
It writes a test trip, so run python db/seed.py again afterwards.
"""

import html
import sys
from pathlib import Path
from typing import LiteralString

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from app import create_app  # noqa: E402
from app.routes.activities import RANKED_ACTIVITIES_SQL  # noqa: E402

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


def number(sql: LiteralString, *params: object) -> int:
    found = db.execute(sql, params).fetchone()
    assert found is not None and isinstance(found[0], int)
    return found[0]


class User:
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
        return r.status_code, html.unescape(r.get_data(as_text=True))

    def get(self, url: str) -> tuple[int, str]:
        r = self.c.get(url)
        return r.status_code, html.unescape(r.get_data(as_text=True))


ayla, cem, outsider = (User(f"{name}@example.com") for name in ("ayla.demir", "cem.yildiz", "ece.sahin"))
with db.transaction():  # the organizer FK is deferred, so the trip comes first
    trip_id = number("""INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date, currency)
                        VALUES (1, 'Itinerary test', 'Izmir', '2027-05-01', '2027-05-03', 'TRY') RETURNING trip_id""")
    db.execute("""INSERT INTO trip_members (trip_id, user_id, membership_status, joined_at)
                  VALUES (%s, 1, 'active', now()), (%s, 3, 'active', now())""", (trip_id, trip_id))
activities, itinerary = f"/trips/{trip_id}/activities", f"/trips/{trip_id}/itinerary"


def propose(title: str, starts_at: str, ends_at: str) -> int:
    status, _ = cem.post(activities, {"title": title, "location": "Harbour", "starts_at": starts_at, "ends_at": ends_at})
    assert status == 302, f"could not propose {title}"
    return number("SELECT activity_id FROM activities WHERE trip_id = %s AND title = %s", trip_id, title)


print("access")
check(app.test_client().get(itinerary).status_code == 302, "anonymous visitor is sent to the login page")
check(outsider.get(itinerary)[0] == 403, "non-member gets 403")
check(ayla.get("/trips/999999/itinerary")[0] == 404, "unknown trip 404")
status, page = ayla.get(itinerary)
check(status == 200 and "Nothing is scheduled yet" in page, "empty itinerary has a message")

print("content")
late = propose("Evening concert", "2027-05-02T20:00", "2027-05-02T22:30")
early = propose("Morning walk", "2027-05-02T09:00", "2027-05-02T11:00")
midnight = propose("Night ferry", "2027-05-01T00:30", "2027-05-02T01:15")  # 00:30 local is still April 30 in UTC
proposal = propose("Only a proposal", "2027-05-03T10:00", "2027-05-03T11:00")
for activity_id in (late, early, midnight):
    ayla.post(f"{activities}/{activity_id}/status", {"activity_status": "scheduled"})
cem.post(f"{activities}/{early}/respond", {"vote": "yes", "participation": "going"})
ayla.post(f"{activities}/{early}/respond", {"vote": "yes", "participation": "not_going"})
cem.post(f"{activities}/{proposal}/respond", {"vote": "no", "participation": "going"})
page = cem.get(itinerary)[1]
main = page[:page.find('<details class="sql"')]  # without the SQL panel
order = [main.find(text) for text in ("Saturday, 01 May 2027", "Night ferry", "Sunday, 02 May 2027", "Morning walk", "Evening concert")]
check(-1 not in order and order == sorted(order), "days and activities are in time order (local dates)")
check(main.count("<h2>Sunday, 02 May 2027") == 1, "activities of one day share one heading")
check("Only a proposal" not in main, "proposals are not part of the itinerary")
row = main[main.find("Morning walk"):main.find("Evening concert")]
check("Cem" in row and "Ayla" not in row, "only people who are going are listed")
check("2027-05-02 01:15" in main, "an activity that ends on another day shows the end date")


def ranking() -> dict[int, tuple[int, int, int, int, int]]:
    with db.cursor(row_factory=dict_row) as cur:
        cur.execute(RANKED_ACTIVITIES_SQL, (trip_id,))
        return {r["activity_id"]: (r["yes_votes"], r["no_votes"], r["score"], r["going"], r["rank"])
                for r in cur.fetchall()}


before = ranking()
check(before[early] == (2, 0, 2, 1, 1), "scheduled activity counts both active voters")
check(before[proposal] == (0, 1, -1, 1, 3), "a negative vote ranks below unanswered activities")
cem_name = db.execute("SELECT display_name FROM users WHERE user_id = 3").fetchone()
assert cem_name is not None
cem.post(f"/trips/{trip_id}/leave", {})
check(cem_name[0] not in ayla.get(itinerary)[1], "a former member is no longer listed as going")
after = ranking()
check(after.get(early) == (1, 0, 1, 0, 1), "departure removes only Cem's vote and attendance")
check(after.get(proposal) == (0, 0, 0, 0, 2), "a proposal with only former voters remains at score zero")
check(number("SELECT count(*) FROM activity_responses WHERE user_id = 3 AND activity_id IN (%s, %s)",
             early, proposal) == 2, "departure keeps both historical responses")
ayla.post(f"{activities}/{late}/status", {"activity_status": "cancelled"})
page = ayla.get(itinerary)[1]
check("Evening concert" not in page, "a cancelled activity disappears")

print("activity form")
status, page = ayla.post(activities, {"title": "Sunset viewpoint", "location": "Hilltop", "description": "Bring water",
                                      "starts_at": "2027-05-02T19:00", "ends_at": "2027-05-02T18:00"})
check(status == 400 and "The end must be after the start" in page, "end before start: 400 with a message")
check(all(f'value="{v}"' in page for v in ("Sunset viewpoint", "Hilltop", "2027-05-02T19:00", "2027-05-02T18:00"))
      and ">Bring water</textarea>" in page, "the form keeps its input")
check(number("SELECT count(*) FROM activities WHERE title = 'Sunset viewpoint' AND trip_id = %s", trip_id) == 0, "nothing was saved")

db.close()
print(f"\n{checks} checks, {len(failures)} failures")
sys.exit(1 if failures else 0)
