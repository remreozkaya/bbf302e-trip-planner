"""Trip membership: member list, invitations, accept/decline/revoke, leaving a trip and removing
a member, both with the Q-01 blocker check (FR-01, FR-03). Owner: Ramazan Emre Özkaya (trip_members table)."""

import hashlib
import secrets

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg import errors

from app.db import Row, UserError, error_message, execute, lock_trip, one, query, transaction
from app.security import current_user_id, load_trip, login_required, require_organizer
from app.validation import required_text

bp = Blueprint("members", __name__)

INVITATION_DAYS = 14

MEMBERS_SQL = """
    SELECT u.user_id, u.display_name, u.email, m.membership_status,
           (t.organizer_user_id = u.user_id) AS is_organizer,
           inviter.display_name AS invited_by, m.invitation_expires_at,
           (m.membership_status = 'invited' AND m.invitation_expires_at <= now()) AS is_expired,
           m.joined_at, m.departed_at
    FROM trip_members AS m
    JOIN users AS u ON u.user_id = m.user_id
    JOIN trips AS t ON t.trip_id = m.trip_id
    LEFT JOIN users AS inviter ON inviter.user_id = m.invited_by_user_id
    WHERE m.trip_id = %s
    ORDER BY is_organizer DESC, m.membership_status, u.display_name
"""

FIND_INVITEE_SQL = """
    SELECT u.user_id, u.display_name, u.account_status, m.membership_status
    FROM users AS u
    LEFT JOIN trip_members AS m ON m.user_id = u.user_id AND m.trip_id = %s
    WHERE lower(u.email) = lower(btrim(%s))
    FOR KEY SHARE OF u  -- waits if this account is being closed right now
"""

INVITE_NEW_SQL = """
    INSERT INTO trip_members (trip_id, user_id, membership_status, invited_by_user_id,
                              invitation_token_hash, invitation_expires_at, invited_at)
    VALUES (%(trip_id)s, %(user_id)s, 'invited', %(invited_by)s,
            %(token_hash)s, now() + make_interval(days => %(days)s), now())
"""

# A former member keeps joined_at/departed_at, so their financial history stays readable.
REINVITE_SQL = """
    UPDATE trip_members
    SET membership_status = 'invited', invited_by_user_id = %(invited_by)s,
        invitation_token_hash = %(token_hash)s,
        invitation_expires_at = now() + make_interval(days => %(days)s), invited_at = now()
    WHERE trip_id = %(trip_id)s AND user_id = %(user_id)s
      AND (membership_status = 'departed'
           OR (membership_status = 'invited' AND invitation_expires_at <= now()))
"""

INVITATION_BY_TOKEN_SQL = """
    SELECT m.trip_id, m.user_id, t.name, t.destination, inviter.display_name AS invited_by,
           m.invitation_expires_at, (m.invitation_expires_at > now()) AS is_valid
    FROM trip_members AS m
    JOIN trips AS t ON t.trip_id = m.trip_id
    JOIN users AS inviter ON inviter.user_id = m.invited_by_user_id
    WHERE m.invitation_token_hash = %s AND m.membership_status = 'invited'
"""

ACCEPT_INVITATION_SQL = """
    UPDATE trip_members
    SET membership_status = 'active', joined_at = now(), departed_at = NULL,
        invitation_token_hash = NULL, invitation_expires_at = NULL
    WHERE trip_id = %s AND user_id = %s
      AND membership_status = 'invited' AND invitation_expires_at > now()
"""

# Declining, revoking or expiring: a first-time invitation (never joined) is deleted,
# a re-invited former member goes back to 'departed' with their history kept.
DELETE_FIRST_INVITATION_SQL = """
    DELETE FROM trip_members
    WHERE trip_id = %s AND user_id = %s AND membership_status = 'invited' AND joined_at IS NULL
"""

RESET_REINVITATION_SQL = """
    UPDATE trip_members
    SET membership_status = 'departed', invitation_token_hash = NULL, invitation_expires_at = NULL
    WHERE trip_id = %s AND user_id = %s AND membership_status = 'invited'
"""

# Q-01 (Ramazan): trips that block a user from leaving or closing the account. The user's
# balance per trip is the sum of four movements (paid +, own share -, confirmed payment sent +,
# confirmed payment received -). A trip blocks if the balance is not zero, a payment involving
# the user is still pending, or the user is its organizer. Empty result = the user may leave.
# psql version: db/queries/q01_departure_blockers.sql
DEPARTURE_BLOCKERS_SQL = """
    WITH movements AS (
        SELECT e.trip_id, e.amount AS delta
        FROM expenses AS e
        WHERE e.payer_user_id = %(user_id)s
        UNION ALL
        SELECT e.trip_id, -s.share_amount
        FROM expense_shares AS s
        JOIN expenses AS e ON e.expense_id = s.expense_id
        WHERE s.user_id = %(user_id)s
        UNION ALL
        SELECT st.trip_id, st.amount
        FROM settlements AS st
        JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
        WHERE st.sender_user_id = %(user_id)s AND c.confirmation_status = 'confirmed'
        UNION ALL
        SELECT st.trip_id, -st.amount
        FROM settlements AS st
        JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
        WHERE st.recipient_user_id = %(user_id)s AND c.confirmation_status = 'confirmed'
    ),
    balances AS (
        SELECT trip_id, sum(delta) AS balance
        FROM movements
        GROUP BY trip_id
    ),
    checks AS (
        SELECT t.trip_id, t.name,
               coalesce(b.balance, 0) AS balance,
               EXISTS (
                   SELECT 1
                   FROM settlements AS st
                   JOIN settlement_confirmations AS c ON c.settlement_id = st.settlement_id
                   WHERE st.trip_id = t.trip_id AND c.confirmation_status = 'pending'
                     AND %(user_id)s IN (st.sender_user_id, st.recipient_user_id)
               ) AS has_pending,
               (t.organizer_user_id = %(user_id)s) AS is_organizer
        FROM trip_members AS m
        JOIN trips AS t ON t.trip_id = m.trip_id
        LEFT JOIN balances AS b ON b.trip_id = m.trip_id
        WHERE m.user_id = %(user_id)s AND m.membership_status = 'active'
          AND (%(trip_id)s::integer IS NULL OR m.trip_id = %(trip_id)s::integer)
    )
    SELECT trip_id, name, balance, has_pending, is_organizer
    FROM checks
    WHERE balance <> 0 OR has_pending OR is_organizer
    ORDER BY trip_id
"""

LEAVE_TRIP_SQL = """
    UPDATE trip_members
    SET membership_status = 'departed', departed_at = now()
    WHERE trip_id = %s AND user_id = %s AND membership_status = 'active'
"""


def hash_token(token: str) -> str:
    """Only the SHA-256 of an invitation token is stored, so a database leak reveals no usable link."""
    return hashlib.sha256(token.encode()).hexdigest()


def blocker_reasons(blocker: Row, subject: str, possessive: str) -> str:
    """The Q-01 result of one trip as text, e.g. "you are the organizer, your balance is 5.00"."""
    reasons = []
    if blocker["is_organizer"]:
        reasons.append(f"{subject} the organizer")
    if blocker["balance"] != 0:
        reasons.append(f"{possessive} balance is {blocker['balance']}")
    if blocker["has_pending"]:
        reasons.append("a payment is still pending")
    return ", ".join(reasons)


def decline_or_revoke(trip_id: int, user_id: int) -> bool:
    if execute(DELETE_FIRST_INVITATION_SQL, (trip_id, user_id)) == 1:
        return True
    return execute(RESET_REINVITATION_SQL, (trip_id, user_id)) == 1


def respond(trip_id: int, user_id: int, action: str, token_hash: str | None = None) -> str:
    """Accept or decline the session user's invitation; returns the message to show."""
    if action not in ("accept", "decline"):
        abort(400)
    with transaction():
        lock_trip_for_invitee(trip_id)
        # A renewal can replace the link while this request waits for the trip lock.
        if token_hash is not None:
            current = one(INVITATION_BY_TOKEN_SQL, (token_hash,))
            if (current is None or not current["is_valid"]
                    or current["user_id"] != user_id or current["trip_id"] != trip_id):
                raise UserError("This invitation is no longer valid.")
        if action == "accept":
            changed = execute(ACCEPT_INVITATION_SQL, (trip_id, user_id)) == 1
        else:
            changed = decline_or_revoke(trip_id, user_id)
        if not changed:
            raise UserError("This invitation is no longer valid.")
    return "You joined the trip." if action == "accept" else "Invitation declined."


def lock_trip_for_invitee(trip_id: int) -> None:
    # Same lock order as other membership changes; the invitee is not an active member yet,
    # so lock_trip() (which requires active membership) cannot be used here.
    if one("SELECT trip_id FROM trips WHERE trip_id = %s FOR UPDATE", (trip_id,)) is None:
        abort(404)


def departure_blockers(user_id: int, trip_id: int | None) -> list[Row]:
    return query(DEPARTURE_BLOCKERS_SQL, {"user_id": user_id, "trip_id": trip_id})


@bp.get("/trips/<int:trip_id>/members")
@login_required
def list_members(trip_id: int):
    trip = load_trip(trip_id)
    members = query(MEMBERS_SQL, (trip_id,))
    blockers = departure_blockers(current_user_id(), trip_id)
    return render_template("members/list.html", trip=trip, members=members, blockers=blockers)


@bp.post("/trips/<int:trip_id>/members/invite")
@login_required
def invite(trip_id: int):
    trip = load_trip(trip_id)
    require_organizer(trip)
    token = secrets.token_urlsafe(32)
    try:
        email = required_text(request.form, "email", "E-mail", 254)
        with transaction():
            require_organizer(lock_trip(trip_id, current_user_id()))  # the role may have moved meanwhile
            invitee = one(FIND_INVITEE_SQL, (trip_id, email))
            if invitee is None or invitee["account_status"] != "active":
                raise UserError("No active account uses this e-mail. Ask them to register first.")
            params = {"trip_id": trip_id, "user_id": invitee["user_id"], "invited_by": current_user_id(),
                      "token_hash": hash_token(token), "days": INVITATION_DAYS}
            status = invitee["membership_status"]
            if status is None:
                execute(INVITE_NEW_SQL, params)
            # The conditional UPDATE only renews expired invitations or re-invites former members.
            elif execute(REINVITE_SQL, params) != 1:
                raise UserError(f"{invitee['display_name']} is already {status} in this trip.")
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return redirect(url_for("members.list_members", trip_id=trip_id))
    link = url_for("members.invitation", token=token, _external=True)
    # The plain token exists only in this message; send the link to the invitee.
    flash(f"Invitation created for {invitee['display_name']}. Share this link (shown once): {link}", "success")
    return redirect(url_for("members.list_members", trip_id=trip_id))


@bp.post("/trips/<int:trip_id>/members/<int:user_id>/revoke")
@login_required
def revoke(trip_id: int, user_id: int):
    trip = load_trip(trip_id)
    require_organizer(trip)
    try:
        with transaction():
            require_organizer(lock_trip(trip_id, current_user_id()))  # the role may have moved meanwhile
            if not decline_or_revoke(trip_id, user_id):
                raise UserError("There is no open invitation for this person.")
    except UserError as exc:
        flash(error_message(exc), "error")
    else:
        flash("Invitation revoked.", "success")
    return redirect(url_for("members.list_members", trip_id=trip_id))


@bp.route("/invitations/<token>", methods=["GET", "POST"])
@login_required
def invitation(token: str):
    token_hash = hash_token(token)
    found = one(INVITATION_BY_TOKEN_SQL, (token_hash,))
    # The link only works for the invited account (the session user), never for whoever holds it.
    if found is None or found["user_id"] != current_user_id():
        abort(404)
    if request.method == "GET":
        return render_template("members/invitation.html", inv=found)
    try:
        flash(respond(found["trip_id"], current_user_id(), request.form.get("action", ""), token_hash), "success")
    except UserError as exc:
        flash(error_message(exc), "error")
    return redirect(url_for("trips.index"))


@bp.post("/trips/<int:trip_id>/invitation")
@login_required
def respond_invitation(trip_id: int):
    """Accept/decline from the 'My trips' page; the session user must be the invitee."""
    try:
        flash(respond(trip_id, current_user_id(), request.form.get("action", "")), "success")
    except UserError as exc:
        flash(error_message(exc), "error")
    return redirect(url_for("trips.index"))


@bp.post("/trips/<int:trip_id>/leave")
@login_required
def leave(trip_id: int):
    load_trip(trip_id)
    try:
        with transaction():
            lock_trip(trip_id, current_user_id())
            blockers = departure_blockers(current_user_id(), trip_id)
            if blockers:
                raise UserError(f"You cannot leave yet: {blocker_reasons(blockers[0], 'you are', 'your')}.")
            execute(LEAVE_TRIP_SQL, (trip_id, current_user_id()))
    except UserError as exc:
        flash(error_message(exc), "error")
        return redirect(url_for("members.list_members", trip_id=trip_id))
    flash("You left the trip.", "success")
    return redirect(url_for("trips.index"))


@bp.post("/trips/<int:trip_id>/members/<int:user_id>/remove")
@login_required
def remove(trip_id: int, user_id: int):
    """The organizer removes an active member; the same Q-01 rules apply as for leaving (BR-04)."""
    trip = load_trip(trip_id)
    require_organizer(trip)
    try:
        with transaction():
            require_organizer(lock_trip(trip_id, current_user_id()))  # the role may have moved meanwhile
            if user_id == current_user_id():
                raise UserError("Transfer the organizer role first, then leave the trip yourself.")
            blockers = departure_blockers(user_id, trip_id)
            if blockers:
                reasons = blocker_reasons(blockers[0], "they are", "their")
                raise UserError(f"This member cannot be removed yet: {reasons}.")
            if execute(LEAVE_TRIP_SQL, (trip_id, user_id)) != 1:
                raise UserError("This person is not an active member of the trip.")
    except UserError as exc:
        flash(error_message(exc), "error")
    else:
        flash("Member removed. Their past records stay in the trip.", "success")
    return redirect(url_for("members.list_members", trip_id=trip_id))
