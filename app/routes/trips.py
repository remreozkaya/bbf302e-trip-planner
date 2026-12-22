"""Trips: my trips, create, dashboard (Q-03), edit/archive, delete (FR-04, FR-10).
Owner: Yusuf Kerem Bayraktar (trips table)."""

from datetime import date

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from psycopg import errors

from app.db import Row, UserError, error_message, execute, one, query, transaction
from app.security import current_user_id, load_trip, login_required, require_organizer
from app.validation import Form, choice, date_value, int_value, required_text

bp = Blueprint("trips", __name__)

CURRENCIES = ("TRY", "EUR", "USD")
STATUSES = ("active", "archived")

MY_TRIPS_SQL = """
    SELECT t.trip_id, t.name, t.destination, t.start_date, t.end_date, t.currency, t.trip_status,
           (t.organizer_user_id = %(user_id)s) AS is_organizer,
           count(*) FILTER (WHERE everyone.membership_status = 'active') AS active_members
    FROM trips AS t
    JOIN trip_members AS mine
      ON mine.trip_id = t.trip_id AND mine.user_id = %(user_id)s
     AND mine.membership_status = 'active'
    LEFT JOIN trip_members AS everyone ON everyone.trip_id = t.trip_id
    GROUP BY t.trip_id
    ORDER BY t.start_date DESC, t.trip_id DESC
"""

# Q-03 (Yusuf): the whole trip dashboard in one statement. Every panel is aggregated to one
# row per trip before the joins, so no panel multiplies another's totals, and all panels read
# the same snapshot. psql version: db/queries/q03_trip_dashboard.sql
DASHBOARD_SQL = """
    WITH members AS (
        SELECT trip_id,
               count(*) FILTER (WHERE membership_status = 'active') AS active_members,
               count(*) FILTER (WHERE membership_status = 'invited'
                                 AND invitation_expires_at > now()) AS open_invitations
        FROM trip_members
        WHERE trip_id = %(trip_id)s
        GROUP BY trip_id
    ),
    upcoming AS (
        SELECT trip_id,
               count(*) AS scheduled_ahead,
               (array_agg(title ORDER BY starts_at))[1] AS next_title,
               min(starts_at) AS next_start
        FROM activities
        WHERE trip_id = %(trip_id)s AND activity_status = 'scheduled' AND starts_at >= now()
        GROUP BY trip_id
    ),
    reservation_states AS (
        SELECT trip_id,
               count(*) AS total,
               count(*) FILTER (WHERE reservation_status = 'confirmed') AS confirmed,
               count(*) FILTER (WHERE reservation_status = 'pending') AS pending,
               count(*) FILTER (WHERE reservation_status = 'cancelled') AS cancelled
        FROM reservations
        WHERE trip_id = %(trip_id)s
        GROUP BY trip_id
    ),
    category_totals AS (
        SELECT trip_id, category, sum(amount) AS category_total
        FROM expenses
        WHERE trip_id = %(trip_id)s
        GROUP BY trip_id, category
    ),
    spending AS (
        SELECT trip_id,
               sum(category_total) AS total_spent,
               string_agg(category || ' ' || to_char(category_total, 'FM999999990.00'),
                          ', ' ORDER BY category_total DESC, category) AS by_category
        FROM category_totals
        GROUP BY trip_id
    ),
    payments AS (
        SELECT s.trip_id,
               sum(s.amount) FILTER (WHERE c.confirmation_status = 'confirmed') AS confirmed_total,
               sum(s.amount) FILTER (WHERE c.confirmation_status = 'pending') AS pending_total,
               count(*) FILTER (WHERE c.confirmation_status = 'rejected') AS rejected_count
        FROM settlements AS s
        JOIN settlement_confirmations AS c USING (settlement_id)
        WHERE s.trip_id = %(trip_id)s
        GROUP BY s.trip_id
    ),
    -- Balance per member as in Q-04: paid, minus own shares, plus confirmed payments sent,
    -- minus confirmed payments received. Settled members are left out.
    movements AS (
        SELECT payer_user_id AS user_id, amount AS delta
        FROM expenses
        WHERE trip_id = %(trip_id)s
        UNION ALL
        SELECT s.user_id, -s.share_amount
        FROM expense_shares AS s
        JOIN expenses AS e USING (expense_id)
        WHERE e.trip_id = %(trip_id)s
        UNION ALL
        SELECT person.user_id, person.delta
        FROM settlements AS s
        JOIN settlement_confirmations AS c USING (settlement_id)
        CROSS JOIN LATERAL (VALUES (s.sender_user_id, s.amount),
                                   (s.recipient_user_id, -s.amount)) AS person (user_id, delta)
        WHERE s.trip_id = %(trip_id)s AND c.confirmation_status = 'confirmed'
    ),
    member_balances AS (
        SELECT user_id, sum(delta) AS balance
        FROM movements
        GROUP BY user_id
        HAVING sum(delta) <> 0
    ),
    balances AS (
        SELECT array_agg(u.display_name ORDER BY b.balance DESC, u.display_name) AS names,
               array_agg(b.user_id ORDER BY b.balance DESC, u.display_name) AS user_ids,
               array_agg(b.balance ORDER BY b.balance DESC, u.display_name) AS amounts,
               sum(b.balance) FILTER (WHERE b.user_id = %(user_id)s) AS my_balance
        FROM member_balances AS b
        JOIN users AS u USING (user_id)
    )
    SELECT t.name, t.destination, t.start_date, t.end_date, t.currency, t.trip_status,
           organizer.display_name AS organizer,
           coalesce(m.active_members, 0) AS active_members,
           coalesce(m.open_invitations, 0) AS open_invitations,
           coalesce(u.scheduled_ahead, 0) AS activities_ahead,
           u.next_title AS next_activity,
           u.next_start AS next_activity_at,
           coalesce(r.total, 0) AS reservations,
           coalesce(r.confirmed, 0) AS reservations_confirmed,
           coalesce(r.pending, 0) AS reservations_pending,
           coalesce(r.cancelled, 0) AS reservations_cancelled,
           coalesce(sp.total_spent, 0) AS total_spent,
           sp.by_category AS spending_by_category,
           coalesce(p.confirmed_total, 0) AS payments_confirmed,
           coalesce(p.pending_total, 0) AS payments_pending,
           coalesce(p.rejected_count, 0) AS payments_rejected,
           coalesce(b.my_balance, 0) AS my_balance,
           coalesce(b.names, '{}') AS balance_names,
           coalesce(b.user_ids, '{}') AS balance_user_ids,
           coalesce(b.amounts, '{}') AS balance_amounts
    FROM trips AS t
    JOIN users AS organizer ON organizer.user_id = t.organizer_user_id
    LEFT JOIN members AS m USING (trip_id)
    LEFT JOIN upcoming AS u USING (trip_id)
    LEFT JOIN reservation_states AS r USING (trip_id)
    LEFT JOIN spending AS sp USING (trip_id)
    LEFT JOIN payments AS p USING (trip_id)
    CROSS JOIN balances AS b  -- always exactly one row (an aggregate without GROUP BY)
    WHERE t.trip_id = %(trip_id)s
"""

# The trip calendar: one row per day with what was spent on it. generate_series keeps the days
# without expenses; a very long trip shows its first 60 days.
TRIP_DAYS_SQL = """
    SELECT d.day::date AS day, d.day::date = current_date AS is_today, coalesce(sum(e.amount), 0) AS spent
    FROM trips AS t
    CROSS JOIN LATERAL generate_series(t.start_date, least(t.end_date, t.start_date + 59),
                                       interval '1 day') AS d (day)
    LEFT JOIN expenses AS e ON e.trip_id = t.trip_id AND e.expense_date = d.day::date
    WHERE t.trip_id = %s
    GROUP BY d.day
    ORDER BY d.day
"""

# What happens on those days: reservations that are not cancelled and scheduled activities.
# kind uses the names of the expense categories, so the page gives both the same colour.
TRIP_PLAN_SQL = """
    WITH entries AS (
        SELECT CASE reservation_type WHEN 'activity' THEN 'activities' ELSE reservation_type END AS kind,
               reservation_id, title, provider AS place, booking_reference, starts_at, ends_at,
               reservation_status = 'pending' AS is_pending, NULL::bigint AS going
        FROM reservations
        WHERE trip_id = %(trip_id)s AND reservation_status <> 'cancelled'
        UNION ALL
        SELECT 'activities', NULL, a.title, a.location, NULL, a.starts_at, a.ends_at, FALSE,
               (SELECT count(*)
                FROM activity_responses AS r
                JOIN trip_members AS m ON m.trip_id = a.trip_id AND m.user_id = r.user_id
                 AND m.membership_status = 'active'
                WHERE r.activity_id = a.activity_id AND r.participation = 'going')
        FROM activities AS a
        WHERE a.trip_id = %(trip_id)s AND a.activity_status = 'scheduled'
    )
    SELECT e.*, e.starts_at > now() AS is_ahead,
           e.starts_at::date - t.start_date + 1 AS first_column,
           coalesce(e.ends_at, e.starts_at)::date - t.start_date + 1 AS last_column
    FROM entries AS e
    CROSS JOIN trips AS t
    WHERE t.trip_id = %(trip_id)s
    ORDER BY e.starts_at, e.ends_at DESC, e.title
"""

# What waits for the current user: payments to confirm (the sender is still active) and open votes.
TO_CONFIRM_SQL = """
    SELECT s.settlement_id, s.amount, sender.display_name AS sender
    FROM settlements AS s
    JOIN settlement_confirmations AS c USING (settlement_id)
    JOIN users AS sender ON sender.user_id = s.sender_user_id
    JOIN trip_members AS m ON m.trip_id = s.trip_id AND m.user_id = s.sender_user_id
     AND m.membership_status = 'active'
    WHERE s.trip_id = %(trip_id)s AND s.recipient_user_id = %(user_id)s
      AND c.confirmation_status = 'pending'
    ORDER BY s.paid_on, s.settlement_id
"""

TO_VOTE_SQL = """
    SELECT a.title
    FROM activities AS a
    WHERE a.trip_id = %(trip_id)s AND a.activity_status = 'proposed'
      AND NOT EXISTS (SELECT 1 FROM activity_responses AS r
                      WHERE r.activity_id = a.activity_id AND r.user_id = %(user_id)s
                        AND r.vote IS NOT NULL)
    ORDER BY a.created_at, a.activity_id
"""

TRIP_PEOPLE_SQL = """
    SELECT u.display_name
    FROM trip_members AS m
    JOIN users AS u USING (user_id)
    WHERE m.trip_id = %s AND m.membership_status = 'active'
    ORDER BY u.display_name
"""

MY_INVITATIONS_SQL = """
    SELECT t.trip_id, t.name, t.destination, inviter.display_name AS invited_by,
           m.invitation_expires_at
    FROM trip_members AS m
    JOIN trips AS t ON t.trip_id = m.trip_id
    JOIN users AS inviter ON inviter.user_id = m.invited_by_user_id
    WHERE m.user_id = %(user_id)s AND m.membership_status = 'invited'
      AND m.invitation_expires_at > now()
    ORDER BY m.invitation_expires_at
"""

INSERT_TRIP_SQL = """
    INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date, currency)
    VALUES (%(user_id)s, %(name)s, %(destination)s, %(start_date)s, %(end_date)s, %(currency)s)
    RETURNING trip_id
"""

# The organizer FK is DEFERRABLE INITIALLY DEFERRED, so the trip row may be inserted before
# the membership it points to; the database checks the pair at COMMIT.
INSERT_ORGANIZER_SQL = """
    INSERT INTO trip_members (trip_id, user_id, membership_status, joined_at)
    VALUES (%s, %s, 'active', now())
"""

UPDATE_TRIP_SQL = """
    UPDATE trips
    SET name = %(name)s, destination = %(destination)s, start_date = %(start_date)s,
        end_date = %(end_date)s, currency = %(currency)s, trip_status = %(trip_status)s,
        organizer_user_id = %(organizer_user_id)s
    WHERE trip_id = %(trip_id)s
"""

# The organizer condition is part of the DELETE, so the role is checked on the row that is deleted.
DELETE_TRIP_SQL = "DELETE FROM trips WHERE trip_id = %s AND organizer_user_id = %s"

LOCK_TRIP_ROW_SQL = "SELECT trip_id, organizer_user_id, trip_status FROM trips WHERE trip_id = %s FOR UPDATE"

ACTIVE_MEMBERS_SQL = """
    SELECT u.user_id, u.display_name
    FROM trip_members AS m
    JOIN users AS u ON u.user_id = m.user_id
    WHERE m.trip_id = %s AND m.membership_status = 'active'
    ORDER BY u.display_name
"""


def trip_fields(form: Form, trip: Row | None) -> dict[str, object]:
    start = date_value(form, "start_date", "Start date")
    end = date_value(form, "end_date", "End date")
    if end < start:
        raise UserError("The end date cannot be before the start date.")
    fields: dict[str, object] = {
        "name": required_text(form, "name", "Trip name", 100),
        "destination": required_text(form, "destination", "Destination", 120),
        "start_date": start,
        "end_date": end,
        "currency": choice(form, "currency", "Currency", CURRENCIES),
    }
    if trip is None:
        return fields
    # Organizer and status keep their current value when the form does not send them.
    organizer = form.get("organizer_user_id")
    organizer_id = int_value(organizer, "organizer") if organizer else trip["organizer_user_id"]
    if organizer_id != trip["organizer_user_id"] and organizer_id not in active_member_ids(trip["trip_id"]):
        raise UserError("The organizer must be an active member of the trip.")
    status = form.get("trip_status")
    fields["organizer_user_id"] = organizer_id
    fields["trip_status"] = choice(form, "trip_status", "Status", STATUSES) if status else trip["trip_status"]
    return fields


def active_member_ids(trip_id: int) -> set[int]:
    return {m["user_id"] for m in query(ACTIVE_MEMBERS_SQL, (trip_id,))}


def form_page(trip: Row | None, form: object, status_code: int = 200):
    members = query(ACTIVE_MEMBERS_SQL, (trip["trip_id"],)) if trip else []
    page = render_template("trips/form.html", trip=trip, form=form, members=members,
                           currencies=CURRENCIES, statuses=STATUSES)
    return (page, status_code) if status_code != 200 else page


@bp.get("/")
def index():
    if g.user is None:
        return render_template("trips/welcome.html")
    user_id = current_user_id()
    trips = query(MY_TRIPS_SQL, {"user_id": user_id})
    invitations = query(MY_INVITATIONS_SQL, {"user_id": user_id})
    return render_template("trips/list.html", trips=trips, invitations=invitations,
                           today=date.today())


@bp.route("/trips/new", methods=["GET", "POST"])
@login_required
def create():
    if request.method == "GET":
        return form_page(None, {"currency": "TRY"})
    try:
        fields = trip_fields(request.form, None)
        # The trip and its organizer membership belong together: one transaction, one COMMIT.
        with transaction():
            new = one(INSERT_TRIP_SQL, {**fields, "user_id": current_user_id()})
            assert new is not None
            execute(INSERT_ORGANIZER_SQL, (new["trip_id"], current_user_id()))
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return form_page(None, request.form, 400)
    flash("Trip created.", "success")
    return redirect(url_for("trips.overview", trip_id=new["trip_id"]))


def stops_by_day(days: list[Row], plan: list[Row]) -> list[dict[str, object]]:
    """The plan as a list: what starts on each day, and where a stay of several days ends."""
    result: list[dict[str, object]] = []
    for number, day in enumerate(days, start=1):
        stops = [{"entry": e, "at": e["starts_at"], "is_end": False} for e in plan if e["first_column"] == number]
        stops += [{"entry": e, "at": e["ends_at"], "is_end": True} for e in plan
                  if e["last_column"] == number and e["first_column"] != number]
        result.append({**day, "stops": sorted(stops, key=lambda stop: stop["at"])})
    return result


@bp.get("/trips/<int:trip_id>")
@login_required
def overview(trip_id: int):
    load_trip(trip_id)
    who = {"trip_id": trip_id, "user_id": current_user_id()}
    dashboard = one(DASHBOARD_SQL, who)
    if dashboard is None:
        abort(404)  # deleted after the membership check
    balances = [
        {"name": name, "amount": amount, "is_me": user_id == current_user_id()}
        for name, user_id, amount in zip(dashboard["balance_names"], dashboard["balance_user_ids"],
                                         dashboard["balance_amounts"], strict=True)
    ]
    days, plan = query(TRIP_DAYS_SQL, (trip_id,)), query(TRIP_PLAN_SQL, who)
    return render_template("trips/overview.html", dashboard=dashboard, balances=balances,
                           days=stops_by_day(days, plan), plan=plan,
                           people=query(TRIP_PEOPLE_SQL, (trip_id,)), today=date.today(),
                           to_confirm=query(TO_CONFIRM_SQL, who), to_vote=query(TO_VOTE_SQL, who))


@bp.route("/trips/<int:trip_id>/edit", methods=["GET", "POST"])
@login_required
def edit(trip_id: int):
    trip = load_trip(trip_id)
    require_organizer(trip)
    if request.method == "GET":
        return form_page(trip, trip)
    try:
        # Not lock_trip(): it refuses archived trips, and the organizer must still be able to reactivate one.
        with transaction():
            # Locked: a member cannot leave while the new organizer is checked.
            locked = one(LOCK_TRIP_ROW_SQL, (trip_id,))
            if locked is None:
                abort(404)  # deleted while this request waited for the lock
            # The role may have been transferred while this request waited for the lock.
            if locked["organizer_user_id"] != current_user_id():
                abort(403)
            fields = trip_fields(request.form, locked)
            # A trip with financial history keeps its currency: a trigger rejects the change.
            execute(UPDATE_TRIP_SQL, {**fields, "trip_id": trip_id})
    except (UserError, errors.IntegrityError, errors.RaiseException) as exc:
        flash(error_message(exc), "error")
        return form_page(trip, request.form, 400)
    flash("Trip updated.", "success")
    return redirect(url_for("trips.overview", trip_id=trip_id))


@bp.post("/trips/<int:trip_id>/delete")
@login_required
def delete(trip_id: int):
    trip = load_trip(trip_id)
    require_organizer(trip)
    try:
        # Planning rows cascade; a trip that has ever had an expense or a payment is
        # rejected by the trips_protect_finance trigger and must be archived instead.
        deleted = execute(DELETE_TRIP_SQL, (trip_id, current_user_id()))
    except errors.Error as exc:
        flash(error_message(exc), "error")
        return redirect(url_for("trips.overview", trip_id=trip_id))
    if deleted != 1:
        abort(403)  # the organizer role was transferred after the check above
    flash("Trip deleted.", "success")
    return redirect(url_for("trips.index"))
