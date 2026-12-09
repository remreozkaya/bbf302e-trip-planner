"""Parsing and validation of form input. Every failure raises UserError with a readable message."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from werkzeug.datastructures import MultiDict

from app.db import APP_TIMEZONE, UserError

MAX_AMOUNT = Decimal("9999999999.99")  # NUMERIC(12, 2) upper bound used by the CHECK constraints
LOCAL_TZ = ZoneInfo(APP_TIMEZONE)

Form = MultiDict[str, str]


def text(form: Form, name: str, label: str, max_length: int, required: bool = True) -> str | None:
    value = form.get(name, "").strip()
    if not value:
        if required:
            raise UserError(f"{label} is required.")
        return None
    if len(value) > max_length:
        raise UserError(f"{label} must be at most {max_length} characters.")
    return value


def required_text(form: Form, name: str, label: str, max_length: int) -> str:
    value = text(form, name, label, max_length)
    assert value is not None  # text() raises when a required value is missing
    return value


def choice(form: Form, name: str, label: str, allowed: tuple[str, ...]) -> str:
    value = form.get(name, "")
    if value not in allowed:
        raise UserError(f"Choose a valid {label.lower()}.")
    return value


def amount(raw: str, label: str = "Amount") -> Decimal:
    """A positive money amount with at most two decimals (validated before it reaches NUMERIC(12,2))."""
    try:
        value = Decimal(raw.strip())
    except InvalidOperation:
        raise UserError(f"{label} must be a number, e.g. 45.50.") from None
    if not value.is_finite() or value <= 0:
        raise UserError(f"{label} must be greater than zero.")
    if value > MAX_AMOUNT:
        raise UserError(f"{label} is too large.")
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise UserError(f"{label} can have at most two decimals.")
    return value.quantize(Decimal("0.01"))


def date_value(form: Form, name: str, label: str) -> date:
    try:
        return date.fromisoformat(form.get(name, ""))
    except ValueError:
        raise UserError(f"{label} must be a valid date.") from None


def optional_datetime(form: Form, name: str, label: str) -> datetime | None:
    """A datetime-local input, interpreted in the app's time zone."""
    raw = form.get(name, "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).replace(tzinfo=LOCAL_TZ)
    except ValueError:
        raise UserError(f"{label} must be a valid date and time.") from None


def required_datetime(form: Form, name: str, label: str) -> datetime:
    value = optional_datetime(form, name, label)
    if value is None:
        raise UserError(f"{label} is required.")
    return value


def int_value(raw: str | None, label: str) -> int:
    try:
        return int(raw or "")
    except ValueError:
        raise UserError(f"Choose a valid {label.lower()}.") from None
