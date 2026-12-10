"""Reservations and the overlap review (Q-07) (FR-02, FR-10).
Owner: Yusuf Kerem Bayraktar (reservations table)."""

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg import errors

from app.db import Row, UserError, error_message, execute, lock_trip, one, query, transaction
from app.security import current_user_id, load_trip, login_required
from app.validation import Form, choice, optional_datetime, required_datetime, required_text, text

bp = Blueprint("reservations", __name__)

TYPES = ("accommodation", "transport", "activity")
STATUSES = ("pending", "confirmed", "cancelled")

RESERVATIONS_SQL = """
    SELECT r.reservation_id, r.reservation_type, r.title, r.provider, r.booking_reference,
           r.starts_at, r.ends_at, r.reservation_status, u.display_name AS created_by
    FROM reservations AS r
    JOIN users AS u ON u.user_id = r.created_by_user_id
    WHERE r.trip_id = %(trip_id)s
    ORDER BY r.starts_at, r.reservation_id
"""

RESERVATION_SQL = """
    SELECT r.reservation_id, r.trip_id, r.created_by_user_id, r.reservation_type, r.title,
           r.provider, r.booking_reference, r.starts_at, r.ends_at, r.reservation_status,
           r.created_at, r.updated_at, u.display_name AS created_by
    FROM reservations AS r
    JOIN users AS u ON u.user_id = r.created_by_user_id
    WHERE r.reservation_id = %s AND r.trip_id = %s
"""

INSERT_SQL = """
    INSERT INTO reservations (trip_id, created_by_user_id, reservation_type, title, provider,
                              booking_reference, starts_at, ends_at, reservation_status)
    VALUES (%(trip_id)s, %(user_id)s, %(reservation_type)s, %(title)s, %(provider)s,
            %(booking_reference)s, %(starts_at)s, %(ends_at)s, %(reservation_status)s)
    RETURNING reservation_id
"""

# trip_id is never updated: a trigger makes it immutable so a reservation cannot be moved
# to another trip, where its creator may not be a member.
UPDATE_SQL = """
    UPDATE reservations
    SET reservation_type = %(reservation_type)s, title = %(title)s, provider = %(provider)s,
        booking_reference = %(booking_reference)s, starts_at = %(starts_at)s, ends_at = %(ends_at)s,
        reservation_status = %(reservation_status)s
    WHERE reservation_id = %(reservation_id)s AND trip_id = %(trip_id)s
"""

DELETE_SQL = "DELETE FROM reservations WHERE reservation_id = %s AND trip_id = %s"

# Q-07 (Yusuf): confirmed reservations of the same type whose periods overlap, for the
# organizer to review. Half-open ranges, so a check-out at 11:00 and the next check-in at
# 11:00 do not overlap; a reservation without an end time is a single instant.
# psql version: db/queries/q07_reservation_overlaps.sql
OVERLAPS_SQL = """
    WITH periods AS (
        SELECT reservation_id, reservation_type, title, provider, starts_at, ends_at,
               created_by_user_id,
               CASE WHEN ends_at IS NULL THEN tstzrange(starts_at, starts_at, '[]')
                    ELSE tstzrange(starts_at, ends_at, '[)') END AS period
        FROM reservations
        WHERE trip_id = %(trip_id)s AND reservation_status = 'confirmed'
    )
    SELECT a.reservation_type,
           a.reservation_id AS first_id, a.title AS first_title, a.provider AS first_provider,
           b.reservation_id AS second_id, b.title AS second_title, b.provider AS second_provider,
           lower(a.period * b.period) AS overlap_starts,
           upper(a.period * b.period) AS overlap_ends,
           ua.display_name AS first_created_by, ub.display_name AS second_created_by
    FROM periods AS a
    JOIN periods AS b
      ON b.reservation_id > a.reservation_id
     AND b.reservation_type = a.reservation_type
     AND a.period && b.period
    JOIN users AS ua ON ua.user_id = a.created_by_user_id
    JOIN users AS ub ON ub.user_id = b.created_by_user_id
    ORDER BY a.reservation_type, overlap_starts, a.reservation_id, b.reservation_id
"""


def reservation_fields(form: Form) -> dict[str, object]:
    starts_at = required_datetime(form, "starts_at", "Start time")
    ends_at = optional_datetime(form, "ends_at", "End time")
    if ends_at is not None and ends_at < starts_at:
        raise UserError("The end time cannot be before the start time.")
    return {
        "reservation_type": choice(form, "reservation_type", "Reservation type", TYPES),
        "title": required_text(form, "title", "Title", 120),
        "provider": text(form, "provider", "Provider", 120, required=False),
        "booking_reference": text(form, "booking_reference", "Booking reference", 60, required=False),
        "starts_at": starts_at,
        "ends_at": ends_at,
        "reservation_status": choice(form, "reservation_status", "Status", STATUSES),
    }


def load_reservation(trip: Row, reservation_id: int, for_change: bool) -> Row:
    reservation = one(RESERVATION_SQL, (reservation_id, trip["trip_id"]))
    if reservation is None:
        abort(404)
    if for_change and not (trip["is_organizer"] or reservation["created_by_user_id"] == current_user_id()):
        abort(403)
    return reservation


def form_page(trip: Row, reservation: Row | None, form: object, status_code: int = 200):
    action = (url_for("reservations.edit", trip_id=trip["trip_id"], reservation_id=reservation["reservation_id"])
              if reservation else url_for("reservations.list_reservations", trip_id=trip["trip_id"]))
    page = render_template("reservations/form.html", trip=trip, reservation=reservation,
                           form=form, action=action, types=TYPES, statuses=STATUSES)
    return (page, status_code) if status_code != 200 else page


@bp.route("/trips/<int:trip_id>/reservations", methods=["GET", "POST"])
@login_required
def list_reservations(trip_id: int):
    trip = load_trip(trip_id)
    if request.method == "POST":
        return add_reservation(trip)
    return render_template("reservations/list.html", trip=trip,
                           reservations=query(RESERVATIONS_SQL, {"trip_id": trip_id}),
                           overlaps=query(OVERLAPS_SQL, {"trip_id": trip_id}))


def add_reservation(trip: Row):
    try:
        fields = reservation_fields(request.form)
        with transaction():
            lock_trip(trip["trip_id"], current_user_id())  # also refuses writes to an archived trip
            new = one(INSERT_SQL, {**fields, "trip_id": trip["trip_id"], "user_id": current_user_id()})
            assert new is not None
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return form_page(trip, None, request.form, 400)
    flash("Reservation added.", "success")
    return redirect(url_for("reservations.detail", trip_id=trip["trip_id"],
                            reservation_id=new["reservation_id"]))


@bp.get("/trips/<int:trip_id>/reservations/new")
@login_required
def create(trip_id: int):
    trip = load_trip(trip_id)
    return form_page(trip, None, {"reservation_type": "accommodation", "reservation_status": "pending"})


@bp.get("/trips/<int:trip_id>/reservations/<int:reservation_id>")
@login_required
def detail(trip_id: int, reservation_id: int):
    trip = load_trip(trip_id)
    reservation = load_reservation(trip, reservation_id, for_change=False)
    can_change = trip["is_organizer"] or reservation["created_by_user_id"] == current_user_id()
    return render_template("reservations/detail.html", trip=trip, reservation=reservation,
                           can_change=can_change)


@bp.route("/trips/<int:trip_id>/reservations/<int:reservation_id>/edit", methods=["GET", "POST"])
@login_required
def edit(trip_id: int, reservation_id: int):
    trip = load_trip(trip_id)
    reservation = load_reservation(trip, reservation_id, for_change=True)
    if request.method == "GET":
        return form_page(trip, reservation, reservation)
    try:
        fields = reservation_fields(request.form)
        with transaction():
            # Checked again on the locked row: the organizer role may have moved meanwhile.
            load_reservation(lock_trip(trip_id, current_user_id()), reservation_id, for_change=True)
            execute(UPDATE_SQL, {**fields, "reservation_id": reservation_id, "trip_id": trip_id})
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return form_page(trip, reservation, request.form, 400)
    flash("Reservation updated.", "success")
    return redirect(url_for("reservations.detail", trip_id=trip_id, reservation_id=reservation_id))


@bp.post("/trips/<int:trip_id>/reservations/<int:reservation_id>/delete")
@login_required
def delete(trip_id: int, reservation_id: int):
    trip = load_trip(trip_id)
    load_reservation(trip, reservation_id, for_change=True)
    try:
        with transaction():
            load_reservation(lock_trip(trip_id, current_user_id()), reservation_id, for_change=True)
            execute(DELETE_SQL, (reservation_id, trip_id))
    except UserError as exc:
        flash(error_message(exc), "error")
        return redirect(url_for("reservations.detail", trip_id=trip_id, reservation_id=reservation_id))
    flash("Reservation deleted.", "success")
    return redirect(url_for("reservations.list_reservations", trip_id=trip_id))
