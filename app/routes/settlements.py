"""Trip balances (Q-04), recorded payments and recipient responses (FR-08/09)."""

from pathlib import Path
from typing import LiteralString, cast

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg import IntegrityError

from app.db import Row, UserError, error_message, execute, lock_trip, one, query, transaction
from app.security import current_user_id, load_trip, login_required
from app.validation import amount, choice, date_value, int_value, text

bp = Blueprint("settlements", __name__)

BALANCES_PATH = Path(__file__).resolve().parents[2] / "db" / "queries" / "q04_member_balances.sql"
# Remove psql directives and translate the fixed marker to a bound psycopg parameter.
BALANCES_SQL = cast(LiteralString, "\n".join(
    line for line in BALANCES_PATH.read_text(encoding="utf-8").splitlines()
    if not line.lstrip().startswith("\\")
).replace(":'trip_id'", "%(trip_id)s"))
PAYMENTS_SQL = """
    SELECT s.settlement_id, s.sender_user_id, s.recipient_user_id, s.recorded_by_user_id,
           s.amount, s.paid_on, s.note,
           sender.display_name AS sender, recipient.display_name AS recipient,
           c.confirmation_status, c.responded_at, c.response_note
    FROM settlements AS s JOIN settlement_confirmations AS c USING (settlement_id)
    JOIN users AS sender ON sender.user_id = s.sender_user_id
    JOIN users AS recipient ON recipient.user_id = s.recipient_user_id
    WHERE s.trip_id = %s
    ORDER BY s.paid_on DESC, s.settlement_id DESC
"""
PAYMENT_SQL = """
    SELECT s.*, c.confirmation_status
    FROM settlements AS s JOIN settlement_confirmations AS c USING (settlement_id)
    WHERE s.trip_id = %s AND s.settlement_id = %s
"""
ACTIVE_MEMBERS_SQL = """
    SELECT m.user_id, u.display_name
    FROM trip_members AS m JOIN users AS u USING (user_id)
    WHERE m.trip_id = %s AND m.membership_status = 'active'
    ORDER BY u.display_name, m.user_id
"""


def payment_for(trip: Row, settlement_id: int) -> Row:
    payment = one(PAYMENT_SQL, (trip["trip_id"], settlement_id))
    if payment is None:
        abort(404)
    return payment


def require_recorder(trip: Row, payment: Row) -> None:
    if trip["organizer_user_id"] != current_user_id() and payment["recorded_by_user_id"] != current_user_id():
        abort(403)


def check_historical_balances(trip_id: int) -> None:
    for member in query(BALANCES_SQL, {"trip_id": trip_id}):
        if member["membership_status"] != "active" and member["balance"] != 0:
            raise UserError("This payment change would give a former member a nonzero balance.")


def payment_fields():
    return (
        amount(request.form.get("amount", "")),
        date_value(request.form, "paid_on", "Payment date"),
        text(request.form, "note", "Note", 200, required=False),
    )


@bp.get("/trips/<int:trip_id>/balances")
@login_required
def balances(trip_id: int):
    trip = load_trip(trip_id)
    return render_template(
        "settlements/balances.html",
        trip=trip,
        members=query(BALANCES_SQL, {"trip_id": trip_id}),
        payments=query(PAYMENTS_SQL, (trip_id,)),
        user_id=current_user_id(),
    )


@bp.route("/trips/<int:trip_id>/settlements/new", methods=["GET", "POST"])
@login_required
def create_payment(trip_id: int):
    trip = load_trip(trip_id)
    user_id = current_user_id()
    if request.method == "POST":
        try:
            fields = payment_fields()
            recipient_id = int_value(request.form.get("recipient_user_id"), "recipient")
            with transaction():
                locked_trip = lock_trip(trip_id, user_id)
                sender_id = user_id
                if locked_trip["organizer_user_id"] == user_id:
                    sender_id = int_value(request.form.get("sender_user_id"), "sender")
                active_ids = {row["user_id"] for row in query(ACTIVE_MEMBERS_SQL, (trip_id,))}
                if sender_id == recipient_id or not {sender_id, recipient_id} <= active_ids:
                    raise UserError("Choose two different active members for this payment.")
                payment = one(
                    """
                    INSERT INTO settlements
                        (trip_id, sender_user_id, recipient_user_id, recorded_by_user_id, amount, paid_on, note)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING settlement_id
                    """,
                    (trip_id, sender_id, recipient_id, user_id, *fields),
                )
                assert payment is not None
                execute("INSERT INTO settlement_confirmations (settlement_id) VALUES (%s)",
                        (payment["settlement_id"],))
        except (UserError, IntegrityError) as exc:
            flash(error_message(exc), "error")
        else:
            flash("Payment recorded. The recipient can now respond.", "success")
            return redirect(url_for(".balances", trip_id=trip_id), code=303)
    values = request.form if request.method == "POST" else {}
    return render_template("settlements/form.html", trip=trip, values=values, payment=None,
                           members=query(ACTIVE_MEMBERS_SQL, (trip_id,)), user_id=user_id)


@bp.route("/trips/<int:trip_id>/settlements/<int:settlement_id>/edit", methods=["GET", "POST"])
@login_required
def edit_payment(trip_id: int, settlement_id: int):
    trip = load_trip(trip_id)
    payment = payment_for(trip, settlement_id)
    require_recorder(trip, payment)
    if request.method == "POST":
        try:
            fields = payment_fields()
            with transaction():
                locked_trip = lock_trip(trip_id, current_user_id())
                require_recorder(locked_trip, payment_for(locked_trip, settlement_id))
                execute(
                    "UPDATE settlements SET amount = %s, paid_on = %s, note = %s "
                    "WHERE trip_id = %s AND settlement_id = %s",
                    (*fields, trip_id, settlement_id),
                )
                execute(
                    """
                    UPDATE settlement_confirmations
                    SET confirmation_status = 'pending', responded_by_user_id = NULL,
                        responded_at = NULL, response_note = NULL
                    WHERE settlement_id = %s
                    """,
                    (settlement_id,),
                )
                check_historical_balances(trip_id)
        except (UserError, IntegrityError) as exc:
            flash(error_message(exc), "error")
        else:
            flash("Payment updated and returned to pending.", "success")
            return redirect(url_for(".balances", trip_id=trip_id), code=303)
    values = request.form if request.method == "POST" else payment
    return render_template("settlements/form.html", trip=trip, values=values, payment=payment)


@bp.post("/trips/<int:trip_id>/settlements/<int:settlement_id>/respond")
@login_required
def respond(trip_id: int, settlement_id: int):
    load_trip(trip_id)
    user_id = current_user_id()
    try:
        status = choice(request.form, "status", "response", ("confirmed", "rejected"))
        note = text(request.form, "response_note", "Response note", 200, required=False)
        with transaction():
            trip = lock_trip(trip_id, user_id)
            payment = payment_for(trip, settlement_id)
            if payment["recipient_user_id"] != user_id:
                abort(403)
            if payment["confirmation_status"] != "pending":
                raise UserError("This payment already has a response.")
            execute(
                """
                UPDATE settlement_confirmations
                SET confirmation_status = %s, responded_by_user_id = %s,
                    responded_at = statement_timestamp(), response_note = %s
                WHERE settlement_id = %s
                """,
                (status, user_id, note, settlement_id),
            )
            check_historical_balances(trip_id)
    except (UserError, IntegrityError) as exc:
        flash(error_message(exc), "error")
    else:
        flash(f"Payment {status}.", "success")
    return redirect(url_for(".balances", trip_id=trip_id), code=303)


@bp.post("/trips/<int:trip_id>/settlements/<int:settlement_id>/delete")
@login_required
def delete_payment(trip_id: int, settlement_id: int):
    load_trip(trip_id)
    try:
        with transaction():
            trip = lock_trip(trip_id, current_user_id())
            require_recorder(trip, payment_for(trip, settlement_id))
            execute("DELETE FROM settlements WHERE trip_id = %s AND settlement_id = %s",
                    (trip_id, settlement_id))
            check_historical_balances(trip_id)
    except (UserError, IntegrityError) as exc:
        flash(error_message(exc), "error")
    else:
        flash("Payment deleted.", "success")
    return redirect(url_for(".balances", trip_id=trip_id), code=303)
