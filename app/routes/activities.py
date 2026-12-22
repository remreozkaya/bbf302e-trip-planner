"""Activities: ranked proposals (Q-02), propose/edit/delete, organizer status changes, votes,
participation and the itinerary (FR-05, FR-12). Owner: Muhammed Eren Yetkin (activities, activity_responses)."""

from itertools import groupby

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg import errors

from app.db import Row, UserError, error_message, execute, lock_trip, one, query, transaction
from app.security import current_user_id, load_trip, login_required
from app.validation import Form, choice, optional_datetime, required_text, text

bp = Blueprint("activities", __name__)

VOTES = ("yes", "no", "abstain")
PARTICIPATION = ("going", "not_going", "undecided")
STATUSES = ("proposed", "scheduled", "rejected", "cancelled")

# Q-02 (Muhammed): open proposals ranked by vote score (yes - no). LEFT JOIN keeps activities
# with no responses (score 0); DENSE_RANK gives tied scores the same rank.
# psql version: db/queries/q02_activity_ranking.sql
RANKED_ACTIVITIES_SQL = """
    SELECT a.activity_id, a.title, a.location, a.activity_status, a.starts_at, a.ends_at,
           a.created_by_user_id, u.display_name AS proposed_by,
           count(r.user_id) FILTER (WHERE r.vote = 'yes') AS yes_votes,
           count(r.user_id) FILTER (WHERE r.vote = 'no') AS no_votes,
           count(r.user_id) FILTER (WHERE r.vote = 'yes')
             - count(r.user_id) FILTER (WHERE r.vote = 'no') AS score,
           count(r.user_id) FILTER (WHERE r.participation = 'going') AS going,
           DENSE_RANK() OVER (
               ORDER BY count(r.user_id) FILTER (WHERE r.vote = 'yes')
                      - count(r.user_id) FILTER (WHERE r.vote = 'no') DESC
           ) AS rank
    FROM activities AS a
    JOIN users AS u ON u.user_id = a.created_by_user_id
    LEFT JOIN activity_responses AS r
      ON r.activity_id = a.activity_id
     AND EXISTS (
         SELECT 1 FROM trip_members AS m
         WHERE m.trip_id = a.trip_id AND m.user_id = r.user_id
           AND m.membership_status = 'active'
     )
    WHERE a.trip_id = %s AND a.activity_status IN ('proposed', 'scheduled')
    GROUP BY a.activity_id, u.display_name
    ORDER BY rank, going DESC, a.title
"""

CLOSED_ACTIVITIES_SQL = """
    SELECT a.activity_id, a.title, a.activity_status, a.created_by_user_id, u.display_name AS proposed_by
    FROM activities AS a
    JOIN users AS u ON u.user_id = a.created_by_user_id
    WHERE a.trip_id = %s AND a.activity_status IN ('rejected', 'cancelled')
    ORDER BY a.updated_at DESC
"""

# Only scheduled activities, in time order. starts_at::date uses the session time zone (Istanbul),
# the same one the form input is read in. LEFT JOIN keeps activities nobody has joined yet.
ITINERARY_SQL = """
    SELECT a.activity_id, a.title, a.description, a.location, a.starts_at, a.ends_at,
           a.starts_at::date AS day,
           count(u.user_id) AS going,
           string_agg(u.display_name, ', ' ORDER BY u.display_name) AS going_names
    FROM activities AS a
    LEFT JOIN activity_responses AS r ON r.activity_id = a.activity_id AND r.participation = 'going'
    LEFT JOIN trip_members AS m
      ON m.trip_id = a.trip_id AND m.user_id = r.user_id AND m.membership_status = 'active'
    LEFT JOIN users AS u ON u.user_id = m.user_id
    WHERE a.trip_id = %s AND a.activity_status = 'scheduled'
    GROUP BY a.activity_id
    ORDER BY a.starts_at, a.activity_id
"""

MY_RESPONSES_SQL = """
    SELECT r.activity_id, r.vote, r.participation
    FROM activity_responses AS r
    JOIN activities AS a ON a.activity_id = r.activity_id
    WHERE a.trip_id = %s AND r.user_id = %s
"""

ACTIVITY_SQL = """
    SELECT activity_id, trip_id, created_by_user_id, title, description, location,
           starts_at, ends_at, activity_status
    FROM activities
    WHERE activity_id = %s AND trip_id = %s
"""

INSERT_ACTIVITY_SQL = """
    INSERT INTO activities (trip_id, created_by_user_id, title, description, location, starts_at, ends_at)
    VALUES (%(trip_id)s, %(user_id)s, %(title)s, %(description)s, %(location)s, %(starts_at)s, %(ends_at)s)
"""

UPDATE_ACTIVITY_SQL = """
    UPDATE activities
    SET title = %(title)s, description = %(description)s, location = %(location)s,
        starts_at = %(starts_at)s, ends_at = %(ends_at)s
    WHERE activity_id = %(activity_id)s AND trip_id = %(trip_id)s
"""

UPDATE_STATUS_SQL = """
    UPDATE activities SET activity_status = %s
    WHERE activity_id = %s AND trip_id = %s
"""

DELETE_ACTIVITY_SQL = "DELETE FROM activities WHERE activity_id = %s AND trip_id = %s"

# One response per member and activity (composite PK): a second vote updates the first.
UPSERT_RESPONSE_SQL = """
    INSERT INTO activity_responses (activity_id, user_id, vote, participation)
    VALUES (%(activity_id)s, %(user_id)s, %(vote)s, %(participation)s)
    ON CONFLICT (activity_id, user_id)
    DO UPDATE SET vote = EXCLUDED.vote, participation = EXCLUDED.participation
"""

DELETE_RESPONSE_SQL = "DELETE FROM activity_responses WHERE activity_id = %s AND user_id = %s"


def activity_fields(form: Form) -> dict[str, object]:
    starts_at = optional_datetime(form, "starts_at", "Start")
    ends_at = optional_datetime(form, "ends_at", "End")
    if starts_at and ends_at and ends_at <= starts_at:
        raise UserError("The end must be after the start.")
    return {
        "title": required_text(form, "title", "Title", 120),
        "description": text(form, "description", "Description", 2000, required=False),
        "location": text(form, "location", "Location", 150, required=False),
        "starts_at": starts_at,
        "ends_at": ends_at,
    }


def load_activity(trip_id: int, activity_id: int) -> Row:
    activity = one(ACTIVITY_SQL, (activity_id, trip_id))
    if activity is None:
        abort(404)
    return activity


def can_manage(trip: Row, activity: Row) -> bool:
    """The proposer and the trip organizer may edit or delete an activity."""
    return trip["is_organizer"] or activity["created_by_user_id"] == current_user_id()


def back(trip_id: int):
    return redirect(url_for("activities.list_activities", trip_id=trip_id))


def list_page(trip: Row, form: object, status_code: int = 200):
    trip_id = trip["trip_id"]
    ranked = query(RANKED_ACTIVITIES_SQL, (trip_id,))
    closed = query(CLOSED_ACTIVITIES_SQL, (trip_id,))
    mine = {r["activity_id"]: r for r in query(MY_RESPONSES_SQL, (trip_id, current_user_id()))}
    return render_template("activities/list.html", trip=trip, ranked=ranked, closed=closed, mine=mine,
                           votes=VOTES, participation=PARTICIPATION, form=form), status_code


@bp.get("/trips/<int:trip_id>/activities")
@login_required
def list_activities(trip_id: int):
    return list_page(load_trip(trip_id), {})


@bp.get("/trips/<int:trip_id>/itinerary")
@login_required
def itinerary(trip_id: int):
    trip = load_trip(trip_id)
    # The rows are sorted by start time, so groupby() gives one group per day.
    days = [(day, list(rows)) for day, rows in groupby(query(ITINERARY_SQL, (trip_id,)), key=lambda a: a["day"])]
    return render_template("activities/itinerary.html", trip=trip, days=days)


@bp.post("/trips/<int:trip_id>/activities")
@login_required
def propose(trip_id: int):
    trip = load_trip(trip_id)
    try:
        fields = activity_fields(request.form)
        with transaction():
            lock_trip(trip_id, current_user_id())
            execute(INSERT_ACTIVITY_SQL, {**fields, "trip_id": trip_id, "user_id": current_user_id()})
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return list_page(trip, request.form, 400)  # keeps what was typed
    flash("Activity proposed.", "success")
    return back(trip_id)


@bp.route("/trips/<int:trip_id>/activities/<int:activity_id>/edit", methods=["GET", "POST"])
@login_required
def edit(trip_id: int, activity_id: int):
    trip = load_trip(trip_id)
    activity = load_activity(trip_id, activity_id)
    if not can_manage(trip, activity):
        abort(403)
    if request.method == "GET":
        return render_template("activities/edit.html", trip=trip, activity=activity, form=activity,
                               statuses=STATUSES)
    try:
        fields = activity_fields(request.form)
        with transaction():
            if not can_manage(lock_trip(trip_id, current_user_id()), activity):
                abort(403)  # the organizer role was transferred while this request waited
            # activities_scheduled_requires_times (CHECK) rejects removing the times of a
            # scheduled activity.
            execute(UPDATE_ACTIVITY_SQL, {**fields, "activity_id": activity_id, "trip_id": trip_id})
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return render_template("activities/edit.html", trip=trip, activity=activity, form=request.form,
                               statuses=STATUSES), 400
    flash("Activity updated.", "success")
    return back(trip_id)


@bp.post("/trips/<int:trip_id>/activities/<int:activity_id>/status")
@login_required
def set_status(trip_id: int, activity_id: int):
    trip = load_trip(trip_id)
    if not trip["is_organizer"]:
        abort(403)
    load_activity(trip_id, activity_id)
    try:
        status = choice(request.form, "activity_status", "Status", STATUSES)
        with transaction():
            if not lock_trip(trip_id, current_user_id())["is_organizer"]:
                abort(403)  # the organizer role was transferred while this request waited
            execute(UPDATE_STATUS_SQL, (status, activity_id, trip_id))
    except errors.CheckViolation:
        flash("Add a start and an end time before scheduling this activity.", "error")
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
    else:
        flash(f"Activity marked as {status}.", "success")
    return back(trip_id)


@bp.post("/trips/<int:trip_id>/activities/<int:activity_id>/delete")
@login_required
def delete(trip_id: int, activity_id: int):
    trip = load_trip(trip_id)
    activity = load_activity(trip_id, activity_id)
    if not can_manage(trip, activity):
        abort(403)
    try:
        with transaction():
            if not can_manage(lock_trip(trip_id, current_user_id()), activity):
                abort(403)  # the organizer role was transferred while this request waited
            execute(DELETE_ACTIVITY_SQL, (activity_id, trip_id))  # responses cascade
    except UserError as exc:
        flash(error_message(exc), "error")
    else:
        flash("Activity deleted.", "success")
    return back(trip_id)


@bp.post("/trips/<int:trip_id>/activities/<int:activity_id>/respond")
@login_required
def respond(trip_id: int, activity_id: int):
    load_trip(trip_id)
    load_activity(trip_id, activity_id)
    try:
        params = {
            "activity_id": activity_id,
            "user_id": current_user_id(),
            "vote": choice(request.form, "vote", "Vote", VOTES),
            "participation": choice(request.form, "participation", "Participation", PARTICIPATION),
        }
        with transaction():
            lock_trip(trip_id, current_user_id())
            # The activity_responses_require_membership trigger re-checks active membership.
            execute(UPSERT_RESPONSE_SQL, params)
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
    else:
        flash("Your response was saved.", "success")
    return back(trip_id)


@bp.post("/trips/<int:trip_id>/activities/<int:activity_id>/withdraw")
@login_required
def withdraw(trip_id: int, activity_id: int):
    load_trip(trip_id)
    load_activity(trip_id, activity_id)
    try:
        with transaction():
            lock_trip(trip_id, current_user_id())
            removed = execute(DELETE_RESPONSE_SQL, (activity_id, current_user_id()))
    except UserError as exc:
        flash(error_message(exc), "error")
    else:
        flash("Your response was withdrawn." if removed else "You had not responded yet.", "success")
    return back(trip_id)
