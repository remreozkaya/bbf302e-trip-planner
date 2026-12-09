"""CI smoke test: every page of the Flask app renders without a server error.

Run after db/schema.sql and python db/seed.py:
    python tests/smoke_pages.py

It opens every registered GET route twice: anonymously, and logged in as seed user 1
(Ayla Demir, organizer of trip 1), with 1 for every numeric id in the URL. A page that
only needs a trip id must return 200 for a member, a page without parameters must not
return an error, and a page with other ids may answer 403/404 (the id may belong to
another trip) but never 5xx. Routes of a blueprint are
covered automatically as soon as it is merged, so the test works at every merge stage.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import create_app  # noqa: E402
from app.db import one  # noqa: E402

SEED_USER_ID = 1
MEMBER_TRIP_ID = "1"
INT_PARAM = re.compile(r"<int:\w+>")
OTHER_PARAM = re.compile(r"<[^>]+>")
TRIP_ONLY_PAGE = re.compile(r"^/trips/<int:trip_id>(/[a-z/-]+)?$")


def sample_url(rule: str) -> str:
    return OTHER_PARAM.sub("not-a-real-token", INT_PARAM.sub(MEMBER_TRIP_ID, rule))


def main() -> int:
    app = create_app()
    client = app.test_client()
    pages = sorted(r.rule for r in app.url_map.iter_rules()
                   if "GET" in (r.methods or set()) and r.endpoint != "static")
    failures: list[str] = []

    style = client.get("/static/style.css")
    if style.status_code != 200:
        failures.append(f"/static/style.css -> {style.status_code}")

    for rule in pages:
        status = client.get(sample_url(rule)).status_code
        if status >= 500:
            failures.append(f"anonymous GET {rule} -> {status}")

    with app.app_context():
        user = one("SELECT session_version FROM users WHERE user_id = %s", (SEED_USER_ID,))
    if user is None:
        failures.append(f"seed user {SEED_USER_ID} is missing; run python db/seed.py first")
    else:
        with client.session_transaction() as session:
            session["user_id"] = SEED_USER_ID
            session["session_version"] = user["session_version"]
        for rule in pages:
            status = client.get(sample_url(rule)).status_code
            if TRIP_ONLY_PAGE.match(rule):
                ok = status == 200
            elif "<" not in rule:
                ok = status < 400  # /login and /register redirect a logged-in user
            else:
                ok = status < 500
            if not ok:
                failures.append(f"member GET {rule} -> {status}")

    print(f"{len(pages)} pages checked, {len(failures)} failures")
    for failure in failures:
        print("  FAIL", failure)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
