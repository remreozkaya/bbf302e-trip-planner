"""Dashboard balances (FR-10) and response time under load (NFR-06).

Target: at least 29 of 30 dashboard requests finish within three seconds, for a trip with
20 members and 1,000 expenses and ten concurrent sessions. The requests go over HTTP to a
local threaded server, so session handling, SQL and templates are all part of the measurement.

Run after db/schema.sql and python db/seed.py:
    python tests/dashboard_performance.py
It writes a large test trip, so run python db/seed.py again afterwards.
"""

import os
import platform
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from decimal import Decimal
from http.cookiejar import CookieJar
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402
from werkzeug.serving import WSGIRequestHandler, make_server  # noqa: E402

from app import create_app  # noqa: E402

PASSWORD = "TripPlanner!2026"  # demo password of the fictional seed accounts (db/seed.sql)
MEMBERS, EXPENSES, SESSIONS, REQUESTS_PER_SESSION = 20, 1000, 10, 3
LIMIT_SECONDS, REQUIRED = 3.0, 29

app = create_app()
db = psycopg.connect(app.config["DATABASE_URL"], autocommit=True)
failures: list[str] = []
checks = 0


def check(cond: bool, label: str) -> None:
    global checks
    checks += 1
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        failures.append(label)


def create_large_trip() -> tuple[int, list[str]]:
    """One trip with 20 members, 1,000 equally split expenses and 100 confirmed payments."""
    people = db.execute("""SELECT user_id, email FROM users WHERE account_status = 'active'
                           ORDER BY user_id LIMIT %s""", (MEMBERS,)).fetchall()
    assert len(people) == MEMBERS, "not enough active users: run python db/seed.py"
    ids = [p[0] for p in people]
    with db.transaction():  # shares and confirmations are checked at COMMIT (deferred triggers)
        new = db.execute("""INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date, currency)
                            VALUES (%s, 'Performance test', 'Izmir', '2027-05-01', '2027-05-10', 'TRY')
                            RETURNING trip_id""", (ids[0],)).fetchone()
        assert new is not None
        trip_id: int = new[0]
        db.execute("""INSERT INTO trip_members (trip_id, user_id, membership_status, joined_at)
                      SELECT %s, unnest(%s::bigint[]), 'active', now()""", (trip_id, ids))
        # The amount is share * members, so every split is exact. The payer rotates through the members.
        db.execute("""INSERT INTO expenses (trip_id, payer_user_id, created_by_user_id, amount, expense_date,
                                            category, description, split_method)
                      SELECT %(trip)s, payer, payer, (1 + n %% 50) * %(members)s, DATE '2027-05-01' + n %% 10,
                             (ARRAY['food', 'transport', 'activities', 'shopping', 'other'])[1 + n %% 5],
                             'Expense ' || n, 'equal'
                      FROM (SELECT n, (%(ids)s::bigint[])[1 + (n * n) %% %(members)s] AS payer
                            FROM generate_series(1, %(expenses)s) AS n) AS numbered""",
                   {"trip": trip_id, "members": MEMBERS, "ids": ids, "expenses": EXPENSES})
        db.execute("""INSERT INTO expense_shares (expense_id, user_id, share_amount)
                      SELECT e.expense_id, m.user_id, e.amount / %s
                      FROM expenses AS e JOIN trip_members AS m USING (trip_id)
                      WHERE e.trip_id = %s""", (MEMBERS, trip_id))
        db.execute("""INSERT INTO settlements (trip_id, sender_user_id, recipient_user_id, recorded_by_user_id, amount, paid_on)
                      SELECT %s, sender, recipient, sender, 5 + n, DATE '2027-05-05'
                      FROM (SELECT n, (%s::bigint[])[1 + n %% 20] AS sender, (%s::bigint[])[1 + (n + 7) %% 20] AS recipient
                            FROM generate_series(1, 100) AS n) AS numbered""", (trip_id, ids, ids))
        db.execute("""INSERT INTO settlement_confirmations (settlement_id, confirmation_status, responded_by_user_id, responded_at)
                      SELECT settlement_id, 'confirmed', recipient_user_id, now() FROM settlements WHERE trip_id = %s""",
                   (trip_id,))
    db.execute("ANALYZE")
    return trip_id, [p[1] for p in people]


class QuietHandler(WSGIRequestHandler):
    def log(self, type: str, message: str, *args: object) -> None:  # no request log between the results
        pass


def open_session(base: str, email: str) -> urllib.request.OpenerDirector:
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    token = re.search(r'name="csrf_token" value="([^"]+)"', opener.open(f"{base}/login").read().decode())
    assert token is not None
    form = urllib.parse.urlencode({"email": email, "password": PASSWORD, "csrf_token": token.group(1)})
    opener.open(f"{base}/login", form.encode()).read()
    return opener


trip_id, emails = create_large_trip()
server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=QuietHandler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"
sessions = [open_session(base, email) for email in emails[:SESSIONS]]

print("dashboard content")
page = sessions[0].open(f"{base}/trips/{trip_id}").read().decode()
table = page[page.find("<h2>Open balances</h2>"):page.find('<details class="sql"')]
shown = [Decimal(v.replace(",", "")) for v in re.findall(r'class="num (?:pos|neg)">(-?[\d,]+\.\d\d) TRY', table)]
check(len(shown) > 1 and sum(shown) == 0, f"{len(shown)} open balances, their sum is zero")
expected = db.execute("""
    SELECT (SELECT coalesce(sum(amount), 0) FROM expenses WHERE trip_id = %(t)s AND payer_user_id = u.user_id)
         - (SELECT coalesce(sum(share_amount), 0) FROM expense_shares JOIN expenses USING (expense_id)
            WHERE trip_id = %(t)s AND user_id = u.user_id)
         + (SELECT coalesce(sum(amount), 0) FROM settlements WHERE trip_id = %(t)s AND sender_user_id = u.user_id)
         - (SELECT coalesce(sum(amount), 0) FROM settlements WHERE trip_id = %(t)s AND recipient_user_id = u.user_id)
    FROM users AS u WHERE u.email = %(email)s""", {"t": trip_id, "email": emails[0]}).fetchone()
assert expected is not None
check(f"{expected[0]:,.2f} TRY" in page[page.find("Your balance"):page.find("<h2>Open balances</h2>")],
      "'Your balance' equals the separately computed balance")

print(f"load: {SESSIONS} sessions, {REQUESTS_PER_SESSION} requests each ({platform.system()}, {os.cpu_count()} CPU cores)")
times: list[float] = []
start_together = threading.Barrier(SESSIONS)


def load(session: urllib.request.OpenerDirector) -> None:
    start_together.wait()
    for _ in range(REQUESTS_PER_SESSION):
        started = time.perf_counter()
        with session.open(f"{base}/trips/{trip_id}", timeout=30) as response:
            body = response.read()
        if b"Open balances" in body:  # a redirect to the login page does not count
            times.append(time.perf_counter() - started)


threads = [threading.Thread(target=load, args=(s,)) for s in sessions]
for t in threads:
    t.start()
for t in threads:
    t.join()
server.shutdown()

times.sort()
fast = sum(t <= LIMIT_SECONDS for t in times)
if times:
    print(f"     median {times[len(times) // 2] * 1000:.0f} ms, slowest {times[-1] * 1000:.0f} ms")
check(fast >= REQUIRED, f"{fast} of {SESSIONS * REQUESTS_PER_SESSION} requests within {LIMIT_SECONDS:.0f} s (required: {REQUIRED})")

db.close()
print(f"\n{checks} checks, {len(failures)} failures")
sys.exit(1 if failures else 0)
