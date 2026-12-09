"""Sessions, CSRF protection and authorization helpers shared by every blueprint."""

import hmac
import secrets
from collections.abc import Callable
from functools import wraps
from typing import Any, ParamSpec, TypeVar

from flask import Flask, abort, g, redirect, request, session, url_for
from werkzeug.routing import BuildError

from app.db import Row, one

P = ParamSpec("P")
R = TypeVar("R")

CURRENT_USER_SQL = """
    SELECT user_id, display_name, email, system_role, account_status, session_version
    FROM users
    WHERE user_id = %s
"""

TRIP_ACCESS_SQL = """
    SELECT t.trip_id, t.name, t.destination, t.start_date, t.end_date, t.currency,
           t.trip_status, t.organizer_user_id, t.has_financial_history,
           m.membership_status
    FROM trips AS t
    LEFT JOIN trip_members AS m ON m.trip_id = t.trip_id AND m.user_id = %s
    WHERE t.trip_id = %s
"""


def current_user() -> Row:
    """The logged-in user's row; only valid inside a @login_required view."""
    return g.user


def current_user_id() -> int:
    return g.user["user_id"]


def log_in(user_id: int, session_version: int) -> None:
    session.clear()  # new session on login (prevents session fixation)
    session["user_id"] = user_id
    session["session_version"] = session_version


def _load_user() -> None:
    """Load the session user; drop the session if the account was suspended, closed or logged out elsewhere."""
    g.user = None
    if request.endpoint == "static":
        return  # the stylesheet needs no user
    user_id = session.get("user_id")
    if user_id is None:
        return
    user = one(CURRENT_USER_SQL, (user_id,))
    if (
        user is None
        or user["account_status"] != "active"
        or user["session_version"] != session.get("session_version")
    ):
        session.clear()
        return
    g.user = user


def csrf_token() -> str:
    token = session.get("csrf_token")
    if token is None:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def _check_csrf() -> None:
    if request.method != "POST":
        return
    sent = request.form.get("csrf_token", "")
    expected = session.get("csrf_token", "")
    if not sent or not expected or not hmac.compare_digest(sent, expected):
        abort(400, description="The form expired or was not sent by this site. Reload the page and try again.")


def login_required(view: Callable[P, R]) -> Callable[P, R]:
    @wraps(view)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        if g.user is None:
            login_url = nav_url("auth.login", next=request.path)
            if login_url is None:
                abort(401)
            return redirect(login_url)  # pyright: ignore[reportReturnType]
        return view(*args, **kwargs)

    return wrapped


def load_trip(trip_id: int) -> Row:
    """Return the trip if the session user is an active member: 404 if it does not exist, 403 otherwise."""
    trip = one(TRIP_ACCESS_SQL, (current_user_id(), trip_id))
    if trip is None:
        abort(404)
    if trip["membership_status"] != "active":
        abort(403)
    trip["is_organizer"] = trip["organizer_user_id"] == current_user_id()
    g.trip = trip  # used by base.html for the trip navigation
    return trip


def require_organizer(trip: Row) -> None:
    if not trip["is_organizer"]:
        abort(403)


def safe_next_url(target: str | None) -> str | None:
    """Only allow redirects to paths on this site (no open redirect)."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return None


def nav_url(endpoint: str, **values: Any) -> str | None:
    """url_for that returns None for routes that are not registered yet, so links can be hidden."""
    try:
        return url_for(endpoint, **values)
    except BuildError:
        return None


def _template_context() -> dict[str, Any]:
    return {"carried_sql": session.pop("action_sql", None)}


def init_app(app: Flask) -> None:
    app.before_request(_check_csrf)
    app.before_request(_load_user)
    app.context_processor(_template_context)
    # Globals (unlike context variables) are also visible inside imported macros (_macros.html).
    app.jinja_env.globals.update(csrf_token=csrf_token, nav_url=nav_url)
