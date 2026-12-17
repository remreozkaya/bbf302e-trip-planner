"""Accounts: register, log in, log out, edit the profile, change the password, close the account
(FR-01). Owner: Ramazan Emre Özkaya (users table)."""

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for
from psycopg import errors
from werkzeug.security import check_password_hash, generate_password_hash

from app.db import UserError, error_message, execute, one, query, transaction
from app.routes.members import departure_blockers
from app.security import current_user_id, log_in, login_required, safe_next_url
from app.validation import Form, required_text

bp = Blueprint("auth", __name__)

MIN_PASSWORD_LENGTH = 8

REGISTER_SQL = """
    INSERT INTO users (email, password_hash, display_name)
    VALUES (lower(btrim(%s)), %s, %s)
    RETURNING user_id, session_version
"""

LOGIN_SQL = """
    SELECT user_id, password_hash, account_status, session_version
    FROM users
    WHERE lower(email) = lower(btrim(%s))
"""

UPDATE_PROFILE_SQL = """
    UPDATE users SET display_name = %s, email = lower(btrim(%s)) WHERE user_id = %s
"""

# A new session_version logs out every other browser that still uses the old password.
UPDATE_PASSWORD_SQL = """
    UPDATE users SET password_hash = %s, session_version = session_version + 1
    WHERE user_id = %s
    RETURNING session_version
"""

PASSWORD_HASH_SQL = "SELECT password_hash FROM users WHERE user_id = %s"

# Suspending or closing an admin must never leave the system without one. That rule spans
# several rows, so these changes run one at a time under this transaction-level lock.
ADMIN_LOCK_SQL = "SELECT pg_advisory_xact_lock(302011)"

OTHER_ACTIVE_ADMINS_SQL = """
    SELECT count(*) AS admins
    FROM users
    WHERE system_role = 'admin' AND account_status = 'active' AND user_id <> %s
"""

# Lock order for closing an account: the user's trips (ascending id), then the user's row.
LOCK_OWN_TRIPS_SQL = """
    SELECT trip_id
    FROM trips
    WHERE trip_id IN (SELECT trip_id FROM trip_members WHERE user_id = %s)
    ORDER BY trip_id
    FOR UPDATE
"""

LOCK_USER_SQL = "SELECT user_id FROM users WHERE user_id = %s AND account_status = 'active' FOR UPDATE"

LEAVE_ALL_TRIPS_SQL = """
    UPDATE trip_members
    SET membership_status = 'departed', departed_at = now()
    WHERE user_id = %s AND membership_status = 'active'
"""

# Open invitations: a first-time one is deleted, a re-invited former member stays 'departed'.
DELETE_OWN_INVITATIONS_SQL = """
    DELETE FROM trip_members
    WHERE user_id = %s AND membership_status = 'invited' AND joined_at IS NULL
"""

RESET_OWN_REINVITATIONS_SQL = """
    UPDATE trip_members
    SET membership_status = 'departed', invitation_token_hash = NULL, invitation_expires_at = NULL
    WHERE user_id = %s AND membership_status = 'invited'
"""

# Every expense, payment, vote or reservation needs a membership row of its author, so an
# account without memberships is not referenced anywhere and can really be deleted.
DELETE_ACCOUNT_SQL = """
    DELETE FROM users AS u
    WHERE u.user_id = %s
      AND NOT EXISTS (SELECT 1 FROM trip_members AS m WHERE m.user_id = u.user_id)
"""

# Otherwise the row stays for the shared history, without credentials or personal data.
ANONYMIZE_ACCOUNT_SQL = """
    UPDATE users
    SET email = NULL, password_hash = NULL, display_name = 'Deleted user', system_role = 'user',
        account_status = 'closed', closed_at = now(), session_version = session_version + 1
    WHERE user_id = %s
"""


def email_value(form: Form) -> str:
    email = required_text(form, "email", "E-mail", 254)
    if "@" not in email:
        raise UserError("Enter a valid e-mail address.")
    return email


def new_password(form: Form) -> str:
    password = form.get("password", "")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise UserError(f"The password must have at least {MIN_PASSWORD_LENGTH} characters.")
    if password != form.get("password_confirm", ""):
        raise UserError("The two passwords do not match.")
    return password


def check_current_password(form: Form) -> None:
    """Changing the password or closing the account needs the password, not only an open session."""
    user = one(PASSWORD_HASH_SQL, (current_user_id(),))
    if user is None or not check_password_hash(user["password_hash"] or "", form.get("current_password", "")):
        raise UserError("The current password is incorrect.")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if g.user is not None:
        return redirect(url_for("trips.index"))
    if request.method == "GET":
        return render_template("auth/register.html", form={})

    form = request.form
    try:
        display_name = required_text(form, "display_name", "Name", 80)
        email = email_value(form)
        password = new_password(form)
        user = one(REGISTER_SQL, (email, generate_password_hash(password), display_name))
    except errors.UniqueViolation:
        # users_email_lower_uidx: e-mails are unique regardless of letter case.
        flash("This e-mail is already registered. Log in instead.", "error")
        return render_template("auth/register.html", form=form), 400
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return render_template("auth/register.html", form=form), 400

    assert user is not None  # INSERT ... RETURNING always returns the new row
    log_in(user["user_id"], user["session_version"])
    flash("Welcome! Your account was created.", "success")
    return redirect(url_for("trips.index"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(url_for("trips.index"))
    if request.method == "GET":
        return render_template("auth/login.html", email="")

    email = request.form.get("email", "")
    password = request.form.get("password", "")
    user = one(LOGIN_SQL, (email,))
    # Same message for an unknown e-mail and a wrong password, so accounts cannot be probed.
    if user is None or user["password_hash"] is None or not check_password_hash(
        user["password_hash"], password
    ):
        flash("E-mail or password is incorrect.", "error")
        return render_template("auth/login.html", email=email), 401
    if user["account_status"] != "active":
        flash(f"This account is {user['account_status']} and cannot log in.", "error")
        return render_template("auth/login.html", email=email), 403

    log_in(user["user_id"], user["session_version"])
    return redirect(safe_next_url(request.args.get("next")) or url_for("trips.index"))


# The session lives in a signed cookie, so clearing it only removes this
# browser's copy. Bumping session_version also invalidates any copied cookie.
END_SESSIONS_SQL = """
UPDATE users SET session_version = session_version + 1 WHERE user_id = %s
"""


@bp.post("/logout")
def logout():
    if g.user is not None:
        execute(END_SESSIONS_SQL, (g.user["user_id"],))
    session.clear()
    flash("You are logged out.", "success")
    return redirect(url_for("auth.login"))


def account_page(form: object, status_code: int = 200):
    blockers = departure_blockers(current_user_id(), None)
    return render_template("auth/account.html", form=form, blockers=blockers,
                           min_length=MIN_PASSWORD_LENGTH), status_code


@bp.route("/account", methods=["GET", "POST"])
@login_required
def account():
    """Own profile; the user id always comes from the session, so nobody can edit another account."""
    if request.method == "GET":
        return account_page(g.user)
    try:
        display_name = required_text(request.form, "display_name", "Name", 80)
        execute(UPDATE_PROFILE_SQL, (display_name, email_value(request.form), current_user_id()))
    except errors.UniqueViolation:
        flash("This e-mail is already used by another account.", "error")
        return account_page(request.form, 400)
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return account_page(request.form, 400)
    flash("Profile updated.", "success")
    return redirect(url_for("auth.account"))


@bp.post("/account/password")
@login_required
def change_password():
    try:
        check_current_password(request.form)
        user = one(UPDATE_PASSWORD_SQL, (generate_password_hash(new_password(request.form)), current_user_id()))
    except UserError as exc:
        flash(error_message(exc), "error")
        return account_page(g.user, 400)
    assert user is not None  # the row was loaded for this request
    log_in(current_user_id(), user["session_version"])  # only this browser stays logged in
    flash("Password changed. Other devices were logged out.", "success")
    return redirect(url_for("auth.account"))


@bp.post("/account/close")
@login_required
def close_account():
    user_id = current_user_id()
    try:
        check_current_password(request.form)
        with transaction():
            if g.user["system_role"] == "admin":
                query(ADMIN_LOCK_SQL)
                others = one(OTHER_ACTIVE_ADMINS_SQL, (user_id,))
                if others is None or others["admins"] == 0:
                    raise UserError("You are the last active admin, so this account cannot be closed.")
            query(LOCK_OWN_TRIPS_SQL, (user_id,))
            if one(LOCK_USER_SQL, (user_id,)) is None:
                raise UserError("This account is no longer active.")
            # Q-01 again, now under the locks: no open balance, pending payment or organizer role.
            blockers = departure_blockers(user_id, None)
            if blockers:
                names = ", ".join(b["name"] for b in blockers)
                raise UserError(f"You cannot close your account yet. Open matters in: {names}.")
            execute(LEAVE_ALL_TRIPS_SQL, (user_id,))
            execute(DELETE_OWN_INVITATIONS_SQL, (user_id,))
            execute(RESET_OWN_REINVITATIONS_SQL, (user_id,))
            if execute(DELETE_ACCOUNT_SQL, (user_id,)) == 0:
                execute(ANONYMIZE_ACCOUNT_SQL, (user_id,))
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return account_page(g.user, 400)
    session.clear()
    flash("Your account was closed.", "success")
    return redirect(url_for("auth.login"))
