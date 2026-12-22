"""Trip Planner (BBF 302E) - Flask application factory.

All database access goes through app/db.py, which runs parameterized raw SQL with psycopg
(no ORM, no SQLite). app/routes/ contains eight Flask blueprints distributed among five team
members, with each blueprint responsible for a specific application module.
Start with:  flask --app app run --port 5001 --debug
"""

import logging
import os

from dotenv import load_dotenv
from flask import Flask, render_template
from werkzeug.exceptions import HTTPException

from app import db, security
from app.routes import activities, admin, auth, expenses, members, reservations, settlements, trips


def required_setting(name: str) -> str:
    """Read a required setting from the environment (.env) and fail fast if it is missing."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set. Copy .env.example to .env and fill it in.")
    return value


def create_app() -> Flask:
    load_dotenv()
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=required_setting("SECRET_KEY"),
        DATABASE_URL=required_setting("DATABASE_URL"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    # INFO level so every executed SQL statement is logged in the Flask terminal.
    app.logger.setLevel(logging.INFO)

    db.init_app(app)
    security.init_app(app)

    for module in (auth, admin, trips, members, activities, reservations, expenses, settlements):
        app.register_blueprint(module.bp)

    @app.errorhandler(HTTPException)
    def show_http_error(error: HTTPException):  # pyright: ignore[reportUnusedFunction]
        return render_template("error.html", error=error), error.code or 500

    return app
