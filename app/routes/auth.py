"""Accounts: register, log in, log out (FR-01). Owner: Ramazan Emre Özkaya (users table)."""

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for
from psycopg import errors
from werkzeug.security import check_password_hash, generate_password_hash

from app.db import UserError, error_message, execute, one
from app.security import log_in, safe_next_url
from app.validation import required_text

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


@bp.route("/register", methods=["GET", "POST"])
def register():
    if g.user is not None:
        return redirect(url_for("trips.index"))
    if request.method == "GET":
        return render_template("auth/register.html", form={})

    form = request.form
    try:
        display_name = required_text(form, "display_name", "Name", 80)
        email = required_text(form, "email", "E-mail", 254)
        password = form.get("password", "")
        if "@" not in email:
            raise UserError("Enter a valid e-mail address.")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise UserError(f"The password must have at least {MIN_PASSWORD_LENGTH} characters.")
        if password != form.get("password_confirm", ""):
            raise UserError("The two passwords do not match.")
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
