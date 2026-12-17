"""Expenses and their split: list, add, detail, edit, delete, and the Q-05 report (FR-06, FR-07).
Owner: Efe Arda Demir (expenses, expense_shares)."""

from decimal import Decimal
from typing import cast

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from psycopg import errors

from app.db import (
    Row, UserError, error_message, execute, execute_many, lock_trip, one, query, transaction,
)
from app.routes.settlements import BALANCES_SQL
from app.security import current_user_id, load_trip, login_required
from app.validation import Form, amount, choice, date_value, int_value, required_text

bp = Blueprint("expenses", __name__)

CATEGORIES = ("accommodation", "transport", "food", "activities", "shopping", "other")
SPLIT_METHODS = ("equal", "custom", "personal")

EXPENSES_SQL = """
    SELECT e.expense_id, e.expense_date, e.category, e.description, e.amount, e.split_method,
           payer.display_name AS payer,
           count(s.user_id) AS participants,
           sum(s.share_amount) FILTER (WHERE s.user_id = %(user_id)s) AS my_share
    FROM expenses AS e
    JOIN users AS payer ON payer.user_id = e.payer_user_id
    LEFT JOIN expense_shares AS s ON s.expense_id = e.expense_id
    WHERE e.trip_id = %(trip_id)s
    GROUP BY e.expense_id, payer.display_name
    ORDER BY e.expense_date DESC, e.expense_id DESC
"""

EXPENSE_SQL = """
    SELECT e.expense_id, e.trip_id, e.payer_user_id, e.created_by_user_id, e.amount, e.expense_date,
           e.category, e.description, e.split_method, e.created_at, e.updated_at,
           payer.display_name AS payer, creator.display_name AS created_by
    FROM expenses AS e
    JOIN users AS payer ON payer.user_id = e.payer_user_id
    JOIN users AS creator ON creator.user_id = e.created_by_user_id
    WHERE e.expense_id = %s AND e.trip_id = %s
"""

SHARES_SQL = """
    SELECT s.user_id, u.display_name, s.share_amount, m.membership_status
    FROM expense_shares AS s
    JOIN users AS u ON u.user_id = s.user_id
    JOIN expenses AS e ON e.expense_id = s.expense_id
    JOIN trip_members AS m ON m.trip_id = e.trip_id AND m.user_id = s.user_id
    WHERE s.expense_id = %s
    ORDER BY u.display_name
"""

# People who can be selected in the form: active members and, when an expense is edited, also
# the people already in it, because they may have left the trip since (BR-07).
SELECTABLE_PEOPLE_SQL = """
    SELECT u.user_id, u.display_name, m.membership_status
    FROM trip_members AS m
    JOIN users AS u ON u.user_id = m.user_id
    WHERE m.trip_id = %(trip_id)s
      AND (m.membership_status = 'active'
           OR m.user_id IN (SELECT payer_user_id FROM expenses WHERE expense_id = %(expense_id)s
                            UNION
                            SELECT user_id FROM expense_shares WHERE expense_id = %(expense_id)s))
    ORDER BY u.display_name
"""

INSERT_EXPENSE_SQL = """
    INSERT INTO expenses (trip_id, payer_user_id, created_by_user_id, amount, expense_date,
                          category, description, split_method)
    VALUES (%(trip_id)s, %(payer_user_id)s, %(user_id)s, %(amount)s, %(expense_date)s,
            %(category)s, %(description)s, %(split_method)s)
    RETURNING expense_id
"""

INSERT_SHARE_SQL = """
    INSERT INTO expense_shares (expense_id, user_id, share_amount)
    VALUES (%s, %s, %s)
"""

UPDATE_EXPENSE_SQL = """
    UPDATE expenses
    SET payer_user_id = %(payer_user_id)s, amount = %(amount)s, expense_date = %(expense_date)s,
        category = %(category)s, description = %(description)s, split_method = %(split_method)s
    WHERE expense_id = %(expense_id)s AND trip_id = %(trip_id)s
"""

DELETE_SHARES_SQL = "DELETE FROM expense_shares WHERE expense_id = %s"

DELETE_EXPENSE_SQL = "DELETE FROM expenses WHERE expense_id = %s AND trip_id = %s"

# Q-05 (Efe): for every category of the trip, the expenses strictly above that category's
# average amount, and per member how many of them they share and the total of their shares.
# Departed members' historical shares are kept. psql version: db/queries/q05_above_average_shares.sql
ABOVE_AVERAGE_SQL = """
    WITH category_average AS (
        SELECT trip_id, category, avg(amount) AS average_amount
        FROM expenses
        WHERE trip_id = %(trip_id)s
        GROUP BY trip_id, category
    ),
    above_average AS (
        SELECT e.expense_id, e.category, e.amount, c.average_amount
        FROM expenses AS e
        JOIN category_average AS c USING (trip_id, category)
        WHERE e.amount > c.average_amount
    )
    SELECT a.category,
           u.display_name AS member,
           count(DISTINCT a.expense_id) AS above_average_expenses,
           sum(s.share_amount) AS share_total,
           round(max(a.average_amount), 2) AS category_average
    FROM above_average AS a
    JOIN expense_shares AS s ON s.expense_id = a.expense_id
    JOIN users AS u ON u.user_id = s.user_id
    GROUP BY a.category, u.user_id, u.display_name
    HAVING count(DISTINCT a.expense_id) >= %(min_expenses)s
    ORDER BY a.category, share_total DESC, member
"""


def split_shares(form: Form, total: Decimal, method: str, allowed_ids: set[int]) -> list[tuple[int, Decimal]]:
    """Turn the participant selection into share rows that add up exactly to the expense amount."""
    selected = sorted({int_value(raw, "participant") for raw in form.getlist("participant")})
    if not selected:
        raise UserError("Choose at least one participant.")
    if not set(selected) <= allowed_ids:
        raise UserError("Only active members of the trip can share an expense.")

    if method == "personal":
        if len(selected) != 1:
            raise UserError("A personal expense belongs to exactly one participant.")
        return [(selected[0], total)]

    if method == "equal":
        # Split in cents; the leftover cents go to the participants with the lowest user_id,
        # so 100.00 / 3 = 33.34 + 33.33 + 33.33 and the shares always add up exactly.
        base, leftover = divmod(int(total * 100), len(selected))
        return [
            (user_id, Decimal(base + (1 if index < leftover else 0)) / 100)
            for index, user_id in enumerate(selected)
        ]

    shares = [(user_id, amount(form.get(f"share_{user_id}", ""), "Each custom share")) for user_id in selected]
    allocated = sum((share for _, share in shares), Decimal("0"))
    if allocated != total:
        raise UserError(f"The custom shares add up to {allocated}, but the expense is {total}.")
    return shares


def expense_fields(form: Form, allowed_ids: set[int]) -> tuple[dict[str, object], list[tuple[int, Decimal]]]:
    total = amount(form.get("amount", ""))
    method = choice(form, "split_method", "Split method", SPLIT_METHODS)
    payer_id = int_value(form.get("payer_user_id"), "payer")
    if payer_id not in allowed_ids:
        raise UserError("The payer must be an active member of the trip.")
    fields: dict[str, object] = {
        "payer_user_id": payer_id,
        "amount": total,
        "expense_date": date_value(form, "expense_date", "Date"),
        "category": choice(form, "category", "Category", CATEGORIES),
        "description": required_text(form, "description", "Description", 200),
        "split_method": method,
    }
    return fields, split_shares(form, total, method, allowed_ids)


def load_expense(trip: Row, expense_id: int, for_change: bool) -> Row:
    expense = one(EXPENSE_SQL, (expense_id, trip["trip_id"]))
    if expense is None:
        abort(404)
    if for_change and not (trip["is_organizer"] or expense["created_by_user_id"] == current_user_id()):
        abort(403)
    return expense


def ensure_former_members_settled(trip_id: int) -> None:
    """Nobody who left the trip may end up with a debt or a credit (BR-09, NFR-12).

    Runs after the change and before COMMIT, with the balances of Q-04: an error here rolls the
    change back. Corrections that keep those balances at zero, e.g. of the description, pass.
    """
    for member in query(BALANCES_SQL, {"trip_id": trip_id}):
        if member["membership_status"] != "active" and member["balance"] != 0:
            raise UserError(f"This change would leave {member['display_name']}, who has left the trip, "
                            f"with a balance of {member['balance']}.")


def form_page(trip: Row, expense: Row | None, form: object, selected: set[int], share_values: dict[int, object]):
    expense_id = expense["expense_id"] if expense else None
    members = query(SELECTABLE_PEOPLE_SQL, {"trip_id": trip["trip_id"], "expense_id": expense_id})
    return render_template("expenses/form.html", trip=trip, expense=expense, form=form, members=members,
                           selected=selected, share_values=share_values,
                           categories=CATEGORIES, split_methods=SPLIT_METHODS)


def submitted_selection(form: Form) -> tuple[set[int], dict[int, object]]:
    selected = {int(raw) for raw in form.getlist("participant") if raw.isdigit()}
    values: dict[int, object] = {
        int(key.removeprefix("share_")): value
        for key, value in form.items()
        if key.startswith("share_") and key.removeprefix("share_").isdigit()
    }
    return selected, values


def selectable_ids(trip_id: int, expense_id: int | None = None) -> set[int]:
    return {m["user_id"] for m in query(SELECTABLE_PEOPLE_SQL, {"trip_id": trip_id, "expense_id": expense_id})}


def ensure_people_still_allowed(trip_id: int, expense_id: int | None, fields: dict[str, object],
                                shares: list[tuple[int, Decimal]]) -> None:
    """Re-check the form's people after lock_trip(): someone may have left since the form was parsed."""
    people = {cast(int, fields["payer_user_id"])} | {user_id for user_id, _ in shares}
    if not people <= selectable_ids(trip_id, expense_id):
        raise UserError("Someone in this expense is no longer an active member of the trip.")


@bp.get("/trips/<int:trip_id>/expenses")
@login_required
def list_expenses(trip_id: int):
    trip = load_trip(trip_id)
    expenses = query(EXPENSES_SQL, {"trip_id": trip_id, "user_id": current_user_id()})
    total = sum((e["amount"] for e in expenses), Decimal("0"))
    return render_template("expenses/list.html", trip=trip, expenses=expenses, total=total)


@bp.route("/trips/<int:trip_id>/expenses/new", methods=["GET", "POST"])
@login_required
def create(trip_id: int):
    trip = load_trip(trip_id)
    if request.method == "GET":
        everyone = selectable_ids(trip_id)
        return form_page(trip, None, {"payer_user_id": current_user_id(), "split_method": "equal"}, everyone, {})
    try:
        fields, shares = expense_fields(request.form, selectable_ids(trip_id))
        # One transaction: the deferred trigger checks at COMMIT that the shares add up to the
        # amount; if anything fails, neither the expense nor its shares are saved.
        with transaction():
            lock_trip(trip_id, current_user_id())
            ensure_people_still_allowed(trip_id, None, fields, shares)
            new = one(INSERT_EXPENSE_SQL, {**fields, "trip_id": trip_id, "user_id": current_user_id()})
            assert new is not None
            execute_many(INSERT_SHARE_SQL, [(new["expense_id"], uid, share) for uid, share in shares])
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return form_page(trip, None, request.form, *submitted_selection(request.form)), 400
    flash("Expense added.", "success")
    return redirect(url_for("expenses.detail", trip_id=trip_id, expense_id=new["expense_id"]))


@bp.get("/trips/<int:trip_id>/expenses/<int:expense_id>")
@login_required
def detail(trip_id: int, expense_id: int):
    trip = load_trip(trip_id)
    expense = load_expense(trip, expense_id, for_change=False)
    shares = query(SHARES_SQL, (expense_id,))
    can_change = trip["is_organizer"] or expense["created_by_user_id"] == current_user_id()
    return render_template("expenses/detail.html", trip=trip, expense=expense, shares=shares,
                           can_change=can_change)


@bp.route("/trips/<int:trip_id>/expenses/<int:expense_id>/edit", methods=["GET", "POST"])
@login_required
def edit(trip_id: int, expense_id: int):
    trip = load_trip(trip_id)
    expense = load_expense(trip, expense_id, for_change=True)
    if request.method == "GET":
        shares = query(SHARES_SQL, (expense_id,))
        return form_page(trip, expense, expense, {s["user_id"] for s in shares},
                         {s["user_id"]: s["share_amount"] for s in shares})
    try:
        fields, shares = expense_fields(request.form, selectable_ids(trip_id, expense_id))
        with transaction():
            # Checked again on the locked row: the organizer role may have moved meanwhile.
            load_expense(lock_trip(trip_id, current_user_id()), expense_id, for_change=True)
            ensure_people_still_allowed(trip_id, expense_id, fields, shares)
            # trip_id is never updated (a trigger also forbids moving an expense to another trip).
            execute(UPDATE_EXPENSE_SQL, {**fields, "expense_id": expense_id, "trip_id": trip_id})
            execute(DELETE_SHARES_SQL, (expense_id,))
            execute_many(INSERT_SHARE_SQL, [(expense_id, uid, share) for uid, share in shares])
            ensure_former_members_settled(trip_id)
    except (UserError, errors.IntegrityError) as exc:
        flash(error_message(exc), "error")
        return form_page(trip, expense, request.form, *submitted_selection(request.form)), 400
    flash("Expense updated.", "success")
    return redirect(url_for("expenses.detail", trip_id=trip_id, expense_id=expense_id))


@bp.post("/trips/<int:trip_id>/expenses/<int:expense_id>/delete")
@login_required
def delete(trip_id: int, expense_id: int):
    trip = load_trip(trip_id)
    load_expense(trip, expense_id, for_change=True)
    try:
        with transaction():
            load_expense(lock_trip(trip_id, current_user_id()), expense_id, for_change=True)
            execute(DELETE_EXPENSE_SQL, (expense_id, trip_id))  # shares cascade
            ensure_former_members_settled(trip_id)
    except UserError as exc:
        flash(error_message(exc), "error")
        return redirect(url_for("expenses.detail", trip_id=trip_id, expense_id=expense_id))
    flash("Expense deleted.", "success")
    return redirect(url_for("expenses.list_expenses", trip_id=trip_id))


@bp.get("/trips/<int:trip_id>/reports/above-average")
@login_required
def above_average_report(trip_id: int):
    trip = load_trip(trip_id)
    min_expenses = request.args.get("min_expenses", "1")
    n = int(min_expenses) if min_expenses.isdigit() and int(min_expenses) >= 1 else 1
    rows = query(ABOVE_AVERAGE_SQL, {"trip_id": trip_id, "min_expenses": n})
    return render_template("expenses/above_average.html", trip=trip, rows=rows, min_expenses=n)
