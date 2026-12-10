"""Balances (Q-04), payments and their confirmation, and the payer report (Q-06) (FR-08, FR-09, FR-10).
Owner: Kıvanç Atasoy (settlements, settlement_confirmations)."""

from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg import errors

from app.db import Row, UserError, error_message, execute, lock_trip, one, query, transaction
from app.security import current_user_id, load_trip, login_required
from app.validation import amount, choice, date_value, int_value, text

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
           sender.display_name AS sender, recipient.display_name AS recipient,
           recorder.display_name AS recorded_by,
           c.confirmation_status, c.responded_at, c.response_note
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

SETTLEMENT_FOR_RESPONSE_SQL = """
    SELECT st.settlement_id, st.recipient_user_id, c.confirmation_status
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
    WHERE settlement_id = %(settlement_id)s AND confirmation_status = 'pending'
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


@bp.get("/trips/<int:trip_id>/balances")
@login_required
def balances(trip_id: int):
    trip = load_trip(trip_id)
    rows = query(BALANCES_SQL, {"trip_id": trip_id})
    settlements = query(SETTLEMENTS_SQL, (trip_id,))
    members = query(ACTIVE_MEMBERS_SQL, (trip_id,))
    return render_template("settlements/balances.html", trip=trip, rows=rows, settlements=settlements,
                           members=members, today=date.today())


def ensure_may_record(trip: Row, sender: int) -> None:
    """A member records their own payment; the organizer may record one for anybody."""
    if sender != current_user_id() and not trip["is_organizer"]:
        abort(403)


@bp.post("/trips/<int:trip_id>/settlements")
@login_required
def record(trip_id: int):
    trip = load_trip(trip_id)
    try:
        sender = int_value(request.form.get("sender_user_id"), "sender")
        recipient = int_value(request.form.get("recipient_user_id"), "recipient")
        ensure_may_record(trip, sender)
        if sender == recipient:
            raise UserError("The sender and the recipient must be different people.")
        params = {
            "trip_id": trip_id, "sender": sender, "recipient": recipient,
            "recorded_by": current_user_id(),
            "amount": amount(request.form.get("amount", "")),
            "paid_on": date_value(request.form, "paid_on", "Payment date"),
            "note": text(request.form, "note", "Note", 200, required=False),
        }
        with transaction():
            # The organizer role may have been transferred while this request waited for the lock.
            ensure_may_record(lock_trip(trip_id, current_user_id()), sender)
            # Checked after the trip lock, so nobody can leave the trip between check and insert.
            active_ids = {m["user_id"] for m in query(ACTIVE_MEMBERS_SQL, (trip_id,))}
            if not {sender, recipient} <= active_ids:
                raise UserError("Payments are only possible between active members.")
            new = one(INSERT_SETTLEMENT_SQL, params)
            assert new is not None
            execute(INSERT_CONFIRMATION_SQL, (new["settlement_id"],))
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
    else:
        flash("Payment recorded. It counts in the balances once the recipient confirms it.", "success")
    return redirect(url_for("settlements.balances", trip_id=trip_id))


@bp.post("/trips/<int:trip_id>/settlements/<int:settlement_id>/respond")
@login_required
def respond(trip_id: int, settlement_id: int):
    load_trip(trip_id)
    settlement = one(SETTLEMENT_FOR_RESPONSE_SQL, (settlement_id, trip_id))
    if settlement is None:
        abort(404)
    if settlement["recipient_user_id"] != current_user_id():
        abort(403)  # only the person who received the money can confirm or reject it
    try:
        decision = choice(request.form, "decision", "Decision", ("confirmed", "rejected"))
        with transaction():
            lock_trip(trip_id, current_user_id())
            changed = execute(RESPOND_SQL, {
                "status": decision, "user_id": current_user_id(), "settlement_id": settlement_id,
                "note": text(request.form, "response_note", "Note", 200, required=False),
            })
            if changed != 1:
                raise UserError("This payment was already answered.")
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
