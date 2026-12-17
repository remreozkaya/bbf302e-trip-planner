"""Administrator pages: account list, suspend and reactivate (FR-11).
Owner: Ramazan Emre Özkaya (users table)."""

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg import errors

from app.db import UserError, error_message, execute, one, query, transaction
from app.routes.auth import ADMIN_LOCK_SQL
from app.security import current_user, current_user_id, login_required
from app.validation import choice

bp = Blueprint("admin", __name__)

PAGE_SIZE = 20
STATUSES = ("active", "suspended", "closed")

# Empty filters match everything; position() avoids LIKE, so % and _ in the search are plain text.
ACCOUNTS_SQL = """
    SELECT user_id, display_name, email, system_role, account_status, created_at,
           count(*) OVER () AS total
    FROM users
    WHERE (%(status)s = '' OR account_status = %(status)s)
      AND position(lower(%(q)s) IN lower(display_name || ' ' || coalesce(email, ''))) > 0
    ORDER BY system_role, display_name, user_id
    LIMIT %(limit)s OFFSET %(offset)s
"""

ACTIVE_ADMIN_SQL = """
    SELECT user_id FROM users
    WHERE user_id = %s AND system_role = 'admin' AND account_status = 'active'
"""

TARGET_SQL = "SELECT display_name, account_status FROM users WHERE user_id = %s FOR UPDATE"

# The new session_version ends every open session of the account (NFR-01).
SET_STATUS_SQL = """
    UPDATE users SET account_status = %s, session_version = session_version + 1
    WHERE user_id = %s
"""


def require_admin() -> None:
    if current_user()["system_role"] != "admin":
        abort(403)


@bp.get("/admin/accounts")
@login_required
def list_accounts():
    require_admin()
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    if status not in STATUSES:
        status = ""
    page = min(max(request.args.get("page", 1, type=int), 1), 10_000)
    accounts = query(ACCOUNTS_SQL, {"q": q, "status": status, "limit": PAGE_SIZE,
                                    "offset": (page - 1) * PAGE_SIZE})
    total = accounts[0]["total"] if accounts else 0
    return render_template("admin/accounts.html", accounts=accounts, q=q, status=status, statuses=STATUSES,
                           page=page, pages=max(-(-total // PAGE_SIZE), 1), total=total)


@bp.post("/admin/accounts/<int:user_id>/status")
@login_required
def set_status(user_id: int):
    require_admin()
    try:
        status = choice(request.form, "account_status", "Status", ("active", "suspended"))
        if user_id == current_user_id():
            raise UserError("You cannot change the status of your own account.")
        with transaction():
            query(ADMIN_LOCK_SQL)
            # Another admin may have suspended this one while the request waited. Because the acting
            # admin is still active and cannot be the target, at least one active admin remains.
            if one(ACTIVE_ADMIN_SQL, (current_user_id(),)) is None:
                abort(403)
            target = one(TARGET_SQL, (user_id,))
            if target is None:
                abort(404)
            if target["account_status"] == "closed":
                raise UserError("A closed account cannot be changed.")
            if target["account_status"] == status:
                raise UserError(f"{target['display_name']} is already {status}.")
            execute(SET_STATUS_SQL, (status, user_id))
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
    else:
        flash(f"{target['display_name']} is now {status}.", "success")
    return redirect(url_for("admin.list_accounts"))
