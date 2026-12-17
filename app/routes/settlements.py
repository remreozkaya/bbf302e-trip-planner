"""Balances (Q-04), payments (record, correct, delete, confirm) and the payer report (Q-06)
(FR-08, FR-09, FR-10).
Owner: Kıvanç Atasoy (settlements, settlement_confirmations)."""

from datetime import date
from typing import cast

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg import errors

from app.db import Row, UserError, error_message, execute, lock_trip, one, query, transaction
from app.security import current_user_id, load_trip, login_required
from app.validation import Form, amount, choice, date_value, int_value, text

bp = Blueprint("settlements", __name__)

# Q-04 (Kıvanç): every member's balance, computed (never stored) from four movement sets:
# paid expenses (+), own shares (-), confirmed payments sent (+), confirmed payments received (-).
# LEFT JOIN from trip_members keeps zero-balance members; FILTER sums give pending amounts.
# The balances of a trip always add up to zero. psql version: db/queries/q04_member_balances.sql
BALANCES_SQL = """
    WITH movements AS (
        SELECT payer_user_id AS user_id, amount AS delta
        FROM expenses
        WHERE trip_id = %(trip_id)s
        UNION ALL
        SELECT s.user_id, -s.share_amount
        FROM expense_shares AS s
        JOIN expenses AS e ON e.expense_id = s.expense_id
        WHERE e.trip_id = %(trip_id)s
        UNION ALL
        SELECT st.sender_user_id, st.amount
        FROM settlements AS st
        JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
        WHERE st.trip_id = %(trip_id)s AND c.confirmation_status = 'confirmed'
        UNION ALL
        SELECT st.recipient_user_id, -st.amount
        FROM settlements AS st
        JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
        WHERE st.trip_id = %(trip_id)s AND c.confirmation_status = 'confirmed'
    ),
    balances AS (
        SELECT user_id, sum(delta) AS balance
        FROM movements
        GROUP BY user_id
    ),
    pending AS (
        SELECT person.user_id,
               sum(st.amount) FILTER (WHERE st.sender_user_id = person.user_id) AS pending_out,
               sum(st.amount) FILTER (WHERE st.recipient_user_id = person.user_id) AS pending_in
        FROM settlements AS st
        JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
        CROSS JOIN LATERAL (VALUES (st.sender_user_id), (st.recipient_user_id)) AS person (user_id)
        WHERE st.trip_id = %(trip_id)s AND c.confirmation_status = 'pending'
        GROUP BY person.user_id
    )
    SELECT u.user_id, u.display_name, m.membership_status,
           coalesce(b.balance, 0) AS balance,
           coalesce(p.pending_out, 0) AS pending_out,
           coalesce(p.pending_in, 0) AS pending_in
    FROM trip_members AS m
    JOIN users AS u ON u.user_id = m.user_id
    LEFT JOIN balances AS b ON b.user_id = m.user_id
    LEFT JOIN pending AS p ON p.user_id = m.user_id
    WHERE m.trip_id = %(trip_id)s AND m.joined_at IS NOT NULL
    ORDER BY balance DESC, u.display_name
"""

SETTLEMENTS_SQL = """
    SELECT st.settlement_id, st.amount, st.paid_on, st.note, st.sender_user_id, st.recipient_user_id,
           st.recorded_by_user_id, sender.display_name AS sender, recipient.display_name AS recipient,
           recorder.display_name AS recorded_by,
           c.confirmation_status, c.responded_at, c.response_note,
           concat_ws('|', st.updated_at, c.responded_at) AS version
    FROM settlements AS st
    JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
    JOIN users AS sender ON sender.user_id = st.sender_user_id
    JOIN users AS recipient ON recipient.user_id = st.recipient_user_id
    JOIN users AS recorder ON recorder.user_id = st.recorded_by_user_id
    WHERE st.trip_id = %s
    ORDER BY (c.confirmation_status = 'pending') DESC, st.paid_on DESC, st.settlement_id DESC
"""

ACTIVE_MEMBERS_SQL = """
    SELECT u.user_id, u.display_name
    FROM trip_members AS m
    JOIN users AS u ON u.user_id = m.user_id
    WHERE m.trip_id = %s AND m.membership_status = 'active'
    ORDER BY u.display_name
"""

INSERT_SETTLEMENT_SQL = """
    INSERT INTO settlements (trip_id, sender_user_id, recipient_user_id, recorded_by_user_id,
                             amount, paid_on, note)
    VALUES (%(trip_id)s, %(sender)s, %(recipient)s, %(recorded_by)s, %(amount)s, %(paid_on)s, %(note)s)
    RETURNING settlement_id
"""

# Every payment starts unconfirmed; a deferred trigger requires this row at COMMIT.
INSERT_CONFIRMATION_SQL = """
    INSERT INTO settlement_confirmations (settlement_id, confirmation_status)
    VALUES (%s, 'pending')
"""

SETTLEMENT_SQL = """
    SELECT settlement_id, trip_id, sender_user_id, recipient_user_id, recorded_by_user_id,
           amount, paid_on, note
    FROM settlements
    WHERE settlement_id = %s AND trip_id = %s
"""

UPDATE_SETTLEMENT_SQL = """
    UPDATE settlements
    SET sender_user_id = %(sender)s, recipient_user_id = %(recipient)s, amount = %(amount)s,
        paid_on = %(paid_on)s, note = %(note)s
    WHERE settlement_id = %(settlement_id)s AND trip_id = %(trip_id)s
"""

# A corrected payment has to be confirmed again (BR-08). This runs before the UPDATE above:
# the answer points to the old recipient (composite FK), so it has to be cleared first.
RESET_CONFIRMATION_SQL = """
    UPDATE settlement_confirmations
    SET confirmation_status = 'pending', responded_by_user_id = NULL, responded_at = NULL,
        response_note = NULL
    WHERE settlement_id = %s
"""

# The confirmation row is deleted with the payment (ON DELETE CASCADE).
DELETE_SETTLEMENT_SQL = "DELETE FROM settlements WHERE settlement_id = %s AND trip_id = %s"

# version changes with every correction of the payment and with every answer. Comparing only the
# status is not enough: after confirmed -> rejected -> confirmed an old form would fit again.
SETTLEMENT_FOR_RESPONSE_SQL = """
    SELECT st.settlement_id, st.sender_user_id, st.recipient_user_id, c.confirmation_status,
           concat_ws('|', st.updated_at, c.responded_at) AS version
    FROM settlements AS st
    JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
    WHERE st.settlement_id = %s AND st.trip_id = %s
"""

# responded_by_user_id is always the session user (never a form value); the composite FK
# (settlement_id, responded_by_user_id) -> settlements(settlement_id, recipient_user_id)
# also guarantees in the database that only the recipient can answer.
RESPOND_SQL = """
    UPDATE settlement_confirmations
    SET confirmation_status = %(status)s, responded_by_user_id = %(user_id)s,
        responded_at = now(), response_note = %(note)s
    WHERE settlement_id = %(settlement_id)s
"""

# Q-06: who pays most for the group compared with what they consume. Two aggregated subqueries
# LEFT JOINed from trip_members; members who consumed nothing get a NULL ratio and come last.
# psql version: db/queries/q06_payers_vs_consumption.sql
PAYERS_SQL = """
    WITH paid AS (
        SELECT payer_user_id AS user_id, sum(amount) AS total_paid
        FROM expenses
        WHERE trip_id = %(trip_id)s
        GROUP BY payer_user_id
    ),
    consumed AS (
        SELECT s.user_id, sum(s.share_amount) AS total_consumed
        FROM expense_shares AS s
        JOIN expenses AS e ON e.expense_id = s.expense_id
        WHERE e.trip_id = %(trip_id)s
        GROUP BY s.user_id
    )
    SELECT u.display_name, m.membership_status,
           coalesce(p.total_paid, 0) AS total_paid,
           coalesce(c.total_consumed, 0) AS total_consumed,
           round(coalesce(p.total_paid, 0) / NULLIF(c.total_consumed, 0), 2) AS paid_to_consumed
    FROM trip_members AS m
    JOIN users AS u ON u.user_id = m.user_id
    LEFT JOIN paid AS p ON p.user_id = m.user_id
    LEFT JOIN consumed AS c ON c.user_id = m.user_id
    WHERE m.trip_id = %(trip_id)s AND m.joined_at IS NOT NULL
    ORDER BY paid_to_consumed DESC NULLS LAST, total_paid DESC, u.display_name
    LIMIT 5
"""


def balances_page(trip: Row, form: object, status_code: int = 200):
    trip_id = trip["trip_id"]
    return render_template("settlements/balances.html", trip=trip, form=form,
                           rows=query(BALANCES_SQL, {"trip_id": trip_id}),
                           settlements=query(SETTLEMENTS_SQL, (trip_id,)),
                           members=query(ACTIVE_MEMBERS_SQL, (trip_id,))), status_code


@bp.get("/trips/<int:trip_id>/balances")
@login_required
def balances(trip_id: int):
    return balances_page(load_trip(trip_id), {"paid_on": date.today()})


def ensure_may_record(trip: Row, sender: int) -> None:
    """A member records their own payment; the organizer may record one for anybody."""
    if sender != current_user_id() and not trip["is_organizer"]:
        abort(403)


def payment_fields(form: Form) -> dict[str, object]:
    sender = int_value(form.get("sender_user_id"), "sender")
    recipient = int_value(form.get("recipient_user_id"), "recipient")
    if sender == recipient:
        raise UserError("The sender and the recipient must be different people.")
    return {
        "sender": sender, "recipient": recipient,
        "amount": amount(form.get("amount", "")),
        "paid_on": date_value(form, "paid_on", "Payment date"),
        "note": text(form, "note", "Note", 200, required=False),
    }


def ensure_active(trip_id: int, people: set[object], message: str) -> None:
    """Called after the trip lock, so nobody can leave the trip between this check and the write."""
    if not people <= {m["user_id"] for m in query(ACTIVE_MEMBERS_SQL, (trip_id,))}:
        raise UserError(message)


@bp.post("/trips/<int:trip_id>/settlements")
@login_required
def record(trip_id: int):
    trip = load_trip(trip_id)
    try:
        ensure_may_record(trip, int_value(request.form.get("sender_user_id"), "sender"))
        fields = payment_fields(request.form)
        with transaction():
            # The organizer role may have been transferred while this request waited for the lock.
            ensure_may_record(lock_trip(trip_id, current_user_id()), cast(int, fields["sender"]))
            ensure_active(trip_id, {fields["sender"], fields["recipient"]},
                          "Payments are only possible between active members.")
            new = one(INSERT_SETTLEMENT_SQL, {**fields, "trip_id": trip_id, "recorded_by": current_user_id()})
            assert new is not None
            execute(INSERT_CONFIRMATION_SQL, (new["settlement_id"],))
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return balances_page(trip, request.form, 400)  # keeps what was typed
    flash("Payment recorded. It counts in the balances once the recipient confirms it.", "success")
    return redirect(url_for("settlements.balances", trip_id=trip_id))


def load_settlement(trip: Row, settlement_id: int) -> Row:
    """The payment, if the user may correct it: whoever recorded it, or the organizer."""
    settlement = one(SETTLEMENT_SQL, (settlement_id, trip["trip_id"]))
    if settlement is None:
        abort(404)
    if settlement["recorded_by_user_id"] != current_user_id() and not trip["is_organizer"]:
        abort(403)
    return settlement


def lock_for_change(trip_id: int, settlement_id: int) -> Row:
    """Lock the trip, then read the payment and the permission again on the locked data."""
    locked = lock_trip(trip_id, current_user_id())
    settlement = load_settlement({**locked, "trip_id": trip_id}, settlement_id)
    # Changing a former member's payment would change their balance after they left (BR-09).
    ensure_active(trip_id, {settlement["sender_user_id"], settlement["recipient_user_id"]},
                  "This payment involves a member who has left the trip, so it can no longer be changed.")
    return locked


def edit_page(trip: Row, settlement: Row, form: object, status_code: int = 200):
    return render_template("settlements/edit.html", trip=trip, settlement=settlement, form=form,
                           members=query(ACTIVE_MEMBERS_SQL, (trip["trip_id"],))), status_code


@bp.route("/trips/<int:trip_id>/settlements/<int:settlement_id>/edit", methods=["GET", "POST"])
@login_required
def edit(trip_id: int, settlement_id: int):
    trip = load_trip(trip_id)
    settlement = load_settlement(trip, settlement_id)
    if request.method == "GET":
        return edit_page(trip, settlement, settlement)
    try:
        fields = payment_fields(request.form)
        with transaction():
            locked = lock_for_change(trip_id, settlement_id)
            ensure_may_record(locked, cast(int, fields["sender"]))
            ensure_active(trip_id, {fields["sender"], fields["recipient"]},
                          "Payments are only possible between active members.")
            execute(RESET_CONFIRMATION_SQL, (settlement_id,))
            execute(UPDATE_SETTLEMENT_SQL, {**fields, "trip_id": trip_id, "settlement_id": settlement_id})
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return edit_page(trip, settlement, request.form, 400)
    flash("Payment corrected. The recipient has to confirm it again.", "success")
    return redirect(url_for("settlements.balances", trip_id=trip_id))


@bp.post("/trips/<int:trip_id>/settlements/<int:settlement_id>/delete")
@login_required
def delete(trip_id: int, settlement_id: int):
    load_settlement(load_trip(trip_id), settlement_id)
    try:
        with transaction():
            lock_for_change(trip_id, settlement_id)
            execute(DELETE_SETTLEMENT_SQL, (settlement_id, trip_id))
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
    else:
        flash("Payment deleted.", "success")
    return redirect(url_for("settlements.balances", trip_id=trip_id))


def load_for_response(trip_id: int, settlement_id: int) -> Row:
    settlement = one(SETTLEMENT_FOR_RESPONSE_SQL, (settlement_id, trip_id))
    if settlement is None:
        abort(404)
    if settlement["recipient_user_id"] != current_user_id():
        abort(403)  # only the person who received the money can confirm or reject it
    return settlement


@bp.post("/trips/<int:trip_id>/settlements/<int:settlement_id>/respond")
@login_required
def respond(trip_id: int, settlement_id: int):
    load_trip(trip_id)
    load_for_response(trip_id, settlement_id)
    try:
        decision = choice(request.form, "decision", "Decision", ("confirmed", "rejected"))
        with transaction():
            lock_trip(trip_id, current_user_id())
            # Read again under the lock: an outdated page may neither confirm an amount the
            # recipient has not seen nor overwrite a newer answer.
            settlement = load_for_response(trip_id, settlement_id)
            version = request.form.get("version")
            if version is None and settlement["confirmation_status"] != "pending":
                raise UserError("This payment was already answered.")
            if version is not None and version != settlement["version"]:
                raise UserError("This payment was changed or answered in the meantime. Check it and answer again.")
            if settlement["confirmation_status"] == decision:
                raise UserError(f"This payment is already {decision}.")
            # A corrected answer changes both balances, so nobody involved may have left (BR-09).
            ensure_active(trip_id, {settlement["sender_user_id"], settlement["recipient_user_id"]},
                          "This payment involves a member who has left the trip, so the answer can no longer be changed.")
            execute(RESPOND_SQL, {
                "status": decision, "user_id": current_user_id(), "settlement_id": settlement_id,
                "note": text(request.form, "response_note", "Note", 200, required=False),
            })
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
    else:
        flash(f"Payment {decision}.", "success")
    return redirect(url_for("settlements.balances", trip_id=trip_id))


@bp.get("/trips/<int:trip_id>/reports/payers")
@login_required
def payers_report(trip_id: int):
    trip = load_trip(trip_id)
    rows = query(PAYERS_SQL, {"trip_id": trip_id})
    return render_template("settlements/payers.html", trip=trip, rows=rows)
