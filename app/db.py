"""Database access: one psycopg connection per request and helpers for raw, parameterized SQL.

Every helper takes the SQL text and its parameters separately, so user input is always sent
as a bound parameter (%s / %(name)s) and never formatted into the SQL string.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from textwrap import dedent
from typing import Any, LiteralString

import psycopg
from flask import Flask, Response, current_app, g, request, session
from psycopg import errors
from psycopg.rows import DictRow, dict_row

Params = Sequence[Any] | Mapping[str, Any] | None
Row = DictRow

APP_TIMEZONE = "Europe/Istanbul"
CONNECT_TIMEOUT_SECONDS = 5
# Flask stores the session in a cookie (max ~4 KB), so only this much SQL is carried over.
MAX_CARRIED_SQL_CHARS = 2500
# Statements shown after a form POST: the transaction and the writes, not the page's reads.
WRITE_SQL = re.compile(r"^(BEGIN|COMMIT|ROLLBACK|INSERT|UPDATE|DELETE)\b|FOR UPDATE", re.MULTILINE)


class UserError(Exception):
    """A problem with the user's input or request that is shown to them as a message."""


def get_conn() -> psycopg.Connection[DictRow]:
    """Return this request's connection, opening it on first use.

    Autocommit mode: a plain SELECT does not leave a transaction open, and every
    multi-statement write is wrapped explicitly in transaction().
    """
    if "db_conn" not in g:
        g.db_conn = psycopg.Connection[DictRow].connect(
            current_app.config["DATABASE_URL"],
            row_factory=dict_row,
            autocommit=True,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            options=f"-c TimeZone={APP_TIMEZONE}",
        )
    return g.db_conn


def _record(sql: str, rowcount: int) -> None:
    """Keep the statement for the page's SQL panel and log it to the Flask terminal."""
    text = dedent(sql).strip()
    g.setdefault("sql_log", []).append(text)
    one_line = re.sub(r"\s+", " ", text)
    if rowcount < 0:
        current_app.logger.warning("SQL rejected | %s", one_line[:200])
    else:
        current_app.logger.info("SQL rows=%s | %s", rowcount, one_line[:150])


def _run(sql: LiteralString, params: Params) -> psycopg.Cursor[DictRow]:
    """Execute one statement; a statement the database rejects is still shown in the SQL panel."""
    try:
        return get_conn().execute(sql, params)
    except psycopg.Error as exc:
        _record(f"{sql}\n-- rejected by the database: {exc.diag.message_primary}", -1)
        raise


def query(sql: LiteralString, params: Params = None) -> list[Row]:
    """Run a SELECT (or ... RETURNING) and return every row as a dict."""
    rows = _run(sql, params).fetchall()
    _record(sql, len(rows))
    return rows


def one(sql: LiteralString, params: Params = None) -> Row | None:
    """Run a statement that returns at most one row."""
    cur = _run(sql, params)
    row = cur.fetchone()
    _record(sql, cur.rowcount)
    return row


def execute(sql: LiteralString, params: Params = None) -> int:
    """Run an INSERT/UPDATE/DELETE without RETURNING and return the affected row count."""
    cur = _run(sql, params)
    _record(sql, cur.rowcount)
    return cur.rowcount


def execute_many(sql: LiteralString, params_seq: Sequence[Sequence[Any]]) -> None:
    """Run one statement for every parameter set (e.g. one share row per participant)."""
    with get_conn().cursor() as cur:
        cur.executemany(sql, params_seq)
    _record(sql, len(params_seq))


@contextmanager
def transaction() -> Iterator[None]:
    """BEGIN ... COMMIT, or ROLLBACK if the block raises.

    Deferred constraint triggers (split sums, settlement confirmations, the organizer FK)
    run at COMMIT, so their errors are raised when the block exits.
    """
    _record("BEGIN", 0)
    try:
        with get_conn().transaction():
            yield
    except Exception:
        _record("ROLLBACK", 0)
        raise
    _record("COMMIT", 0)


def lock_trip(trip_id: int, user_id: int) -> Row:
    """Lock the trip row for a write and re-check that the user is still an active member.

    Every financial or membership write takes this lock first (the lock order in the
    report), so two requests cannot change the same trip's balances at the same time.
    The returned row also says whether the user is the organizer *now*: the organizer role
    can be transferred while a request waits for this lock, so a permission that depends on
    the role is checked again on this row, not on the one read before the lock.
    """
    trip = one(
        """
        SELECT t.trip_id, t.trip_status, t.organizer_user_id
        FROM trips AS t
        JOIN trip_members AS m
          ON m.trip_id = t.trip_id AND m.user_id = %s AND m.membership_status = 'active'
        WHERE t.trip_id = %s
        FOR UPDATE OF t
        """,
        (user_id, trip_id),
    )
    if trip is None:
        raise UserError("You are no longer an active member of this trip.")
    if trip["trip_status"] == "archived":
        raise UserError("This trip is archived. The organizer can reopen it from the trip settings.")
    trip["is_organizer"] = trip["organizer_user_id"] == user_id
    return trip


def error_message(exc: Exception) -> str:
    """Turn a validation error or a database constraint error into a message for the user."""
    if isinstance(exc, UserError):
        return str(exc)
    if isinstance(exc, errors.UniqueViolation):
        return "This record already exists."
    if isinstance(exc, errors.ForeignKeyViolation):
        return "A selected person is not a member of this trip."
    if isinstance(exc, psycopg.Error) and exc.diag.message_primary:
        # Our CHECK constraints and triggers raise readable messages (SQLSTATE 23514).
        return f"Rejected by the database: {exc.diag.message_primary}"
    return "The database rejected this change."


def _close_conn(_exc: BaseException | None) -> None:
    conn = g.pop("db_conn", None)
    if conn is not None:
        conn.close()


def _carry_sql_to_next_page(response: Response) -> Response:
    """After a form POST that redirects, show the SQL it ran on the next page (POST-redirect-GET)."""
    writes = [sql for sql in g.get("sql_log", []) if WRITE_SQL.search(sql)]
    if request.method == "POST" and response.status_code in (302, 303) and writes:
        carried = "\n\n".join(writes)
        if len(carried) > MAX_CARRIED_SQL_CHARS:
            carried = carried[:MAX_CARRIED_SQL_CHARS] + "\n-- (truncated)"
        session["action_sql"] = carried
    return response


def init_app(app: Flask) -> None:
    app.teardown_appcontext(_close_conn)
    app.after_request(_carry_sql_to_next_page)
