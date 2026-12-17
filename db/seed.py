"""Load the full, reproducible sample dataset (BBF 302E Trip Planner).

1. Runs db/seed.sql, which empties every table and loads the small demo fixture
   (users 1-6, trips 1-2) that the CRUD demos and README examples rely on.
2. Generates further fictional users and trips with Faker and a fixed seed, and
   inserts them with parameterized raw SQL in one transaction, so the deferred
   checks (organizer FK, expense split, settlement confirmation) run at COMMIT.
3. Runs consistency checks and prints row counts next to the Milestone 2 plan.

Same seed, same data: running it again resets the database to the same state.
    python db/seed.py        (reads DATABASE_URL from .env)
"""

from __future__ import annotations

import hashlib
import os
import random
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any, LiteralString

import psycopg
from dotenv import load_dotenv
from faker import Faker
from psycopg import sql
from psycopg.abc import Params, QueryNoTemplate

SEED = 302
TZ = timezone(timedelta(hours=3))
# Fixed "today" so the generated dates do not depend on when the script runs.
REFERENCE_TIME = datetime(2026, 12, 15, 12, 0, tzinfo=TZ)
# Open invitations stay valid through February 2027, so they can still be answered in a demo.
INVITATIONS_EXPIRE_AT = datetime(2027, 2, 28, 23, 59, tzinfo=TZ)

# Sizes of the generated part (the fixture adds 6 users and 2 trips).
GENERATED_USERS = 54
SUSPENDED_USERS = 3
PAST_TRIPS = 20
FUTURE_TRIPS = 8
ARCHIVED_TRIPS = 5  # among the past trips
MEMBERS_PER_TRIP = (6, 15)
ACTIVITIES_PER_TRIP = (4, 7)
RESERVATIONS_PER_TRIP = (2, 4)
EXPENSES_PER_PAST_TRIP = (42, 52)
EXPENSES_PER_FUTURE_TRIP = (4, 8)
SETTLEMENTS_PER_PAST_TRIP = (8, 12)

# Row targets from the Milestone 2 data population plan, printed for comparison.
M2_PLAN = {
    "users": 60, "trips": 30, "trip_members": 300, "activities": 150,
    "activity_responses": 600, "reservations": 90, "expenses": 1000,
    "expense_shares": 4000, "settlements": 200, "settlement_confirmations": 200,
}

CENT = Decimal("0.01")
SEED_SQL = Path(__file__).with_name("seed.sql")

# (city, country, currency): real destinations, currency matching the country.
DESTINATIONS = [
    ("Barcelona", "Spain", "EUR"), ("Paris", "France", "EUR"),
    ("Antalya", "Türkiye", "TRY"), ("New York", "USA", "USD"),
    ("Berlin", "Germany", "EUR"), ("İzmir", "Türkiye", "TRY"),
    ("Lisbon", "Portugal", "EUR"), ("Boston", "USA", "USD"),
    ("Trabzon", "Türkiye", "TRY"), ("Amsterdam", "Netherlands", "EUR"),
    ("Madrid", "Spain", "EUR"), ("Lyon", "France", "EUR"),
    ("Bodrum", "Türkiye", "TRY"), ("Chicago", "USA", "USD"),
    ("Munich", "Germany", "EUR"), ("Fethiye", "Türkiye", "TRY"),
    ("Porto", "Portugal", "EUR"), ("San Francisco", "USA", "USD"),
    ("Eskişehir", "Türkiye", "TRY"), ("Vienna", "Austria", "EUR"),
    ("Athens", "Greece", "EUR"), ("Mardin", "Türkiye", "TRY"),
    ("Florence", "Italy", "EUR"), ("Washington", "USA", "USD"),
    ("Dublin", "Ireland", "EUR"), ("Gaziantep", "Türkiye", "TRY"),
    ("Brussels", "Belgium", "EUR"), ("Seville", "Spain", "EUR"),
    ("Çanakkale", "Türkiye", "TRY"), ("Helsinki", "Finland", "EUR"),
]
TRIP_SUFFIXES = ["Getaway", "Trip", "Weekend", "Holiday", "City Break"]

# Amount ranges in EUR; other currencies are converted with a fixed rate.
CATEGORY_RANGES = {
    "accommodation": (120, 900), "transport": (15, 350), "food": (8, 160),
    "activities": (10, 120), "shopping": (5, 150), "other": (3, 60),
}
RATE_FROM_EUR = {"EUR": Decimal("1"), "USD": Decimal("1.1"), "TRY": Decimal("40")}
PAST_CATEGORY_WEIGHTS = {
    "food": 40, "transport": 20, "activities": 15,
    "shopping": 10, "accommodation": 8, "other": 7,
}
# Before departure only bookings are paid.
FUTURE_CATEGORY_WEIGHTS = {"accommodation": 50, "transport": 40, "other": 10}
EXPENSE_DESCRIPTIONS = {
    "food": ["Dinner at a local restaurant", "Breakfast", "Coffee and pastries",
             "Street food", "Groceries", "Lunch", "Pizza night", "Seafood dinner"],
    "accommodation": ["Hotel booking", "Apartment rental", "Hostel beds", "Extra night"],
    "transport": ["Airport transfer", "Train tickets", "Taxi", "Car rental",
                  "Fuel", "Metro passes", "Ferry tickets"],
    "activities": ["Museum tickets", "Guided tour", "Boat trip", "Concert tickets",
                   "Cooking class"],
    "shopping": ["Souvenirs", "Sunscreen and supplies", "Local snacks to take home"],
    "other": ["Tips", "Phone SIM cards", "Laundry"],
}
ACTIVITY_TITLES = [
    ("Old town walking tour", "Meet at the main square"),
    ("Museum visit", "City museum"),
    ("Group dinner", "Restaurant near the hotel"),
    ("Boat tour", "Harbour pier"),
    ("Cooking class", "Local cooking school"),
    ("Hiking day", "Trailhead outside the city"),
    ("Local market visit", "Central market"),
    ("Live music night", "Concert hall"),
    ("Day trip", "Bus station"),
    ("Sunset viewpoint", "Hilltop viewpoint"),
]
AIRLINES = ["Turkish Airlines", "Pegasus", "AJet", "Lufthansa", "Vueling", "TAP Air Portugal"]

TURKISH_TO_ASCII = str.maketrans("çğıöşüÇĞİÖŞÜâÂ", "cgiosuCGIOSUaA")


@dataclass
class Member:
    user_id: int
    status: str
    invited_by: int | None = None
    token_hash: str | None = None
    expires_at: datetime | None = None
    invited_at: datetime | None = None
    joined_at: datetime | None = None
    departed_at: datetime | None = None


@dataclass
class Trip:
    trip_id: int
    organizer_id: int
    start: date
    end: date
    currency: str
    created_at: datetime
    is_past: bool
    members: list[Member] = field(default_factory=list)

    @property
    def active_ids(self) -> list[int]:
        return sorted(m.user_id for m in self.members if m.status == "active")

    @property
    def ready_at(self) -> datetime:
        """Time by which every active member has joined; trip events come after it."""
        return max(m.joined_at for m in self.members if m.status == "active" and m.joined_at)


def scalar(conn: psycopg.Connection, query: QueryNoTemplate, params: Params | None = None) -> Any:
    """Run a query that must return exactly one value (e.g. INSERT ... RETURNING id)."""
    row = conn.execute(query, params).fetchone()
    if row is None:
        raise RuntimeError(f"Query returned no row: {query!r}")
    return row[0]


class Generator:
    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn
        self.rng = random.Random(SEED)
        Faker.seed(SEED)
        self.fake = Faker(["tr_TR", "en_US"])

    # ---- helpers -------------------------------------------------------------

    def between(self, start: datetime, end: datetime) -> datetime:
        if end <= start:
            return start
        seconds = int((end - start).total_seconds())
        return start + timedelta(seconds=self.rng.randint(0, seconds))

    def at(self, day: date, first_hour: int, last_hour: int) -> datetime:
        return datetime.combine(day, time(self.rng.randint(first_hour, last_hour),
                                          self.rng.choice([0, 15, 30, 45])), TZ)

    def amount(self, category: str, currency: str) -> Decimal:
        low, high = CATEGORY_RANGES[category]
        eur = Decimal(self.rng.randint(low * 100, high * 100)) / 100
        value = eur * RATE_FROM_EUR[currency]
        # Lira prices are whole numbers; EUR/USD keep cents.
        step = Decimal("1") if currency == "TRY" else CENT
        return value.quantize(step, rounding=ROUND_DOWN)

    def weighted(self, weights: dict[str, int]) -> str:
        return self.rng.choices(list(weights), weights=list(weights.values()))[0]

    # ---- users ---------------------------------------------------------------

    def insert_users(self) -> tuple[list[int], list[int], int]:
        """Return (active user ids, suspended user ids, closed user id)."""
        password_hash = scalar(self.conn, "SELECT password_hash FROM users WHERE user_id = 1")
        emails: set[str] = set(
            row[0] for row in self.conn.execute("SELECT email FROM users"))
        active, suspended = [1, 2, 3, 4, 5, 6], []
        closed_id = 0
        for index in range(GENERATED_USERS):
            # First and last name from the same locale, mostly Turkish.
            person = self.fake["tr_TR" if self.rng.random() < 0.7 else "en_US"]
            first, last = person.first_name(), person.last_name()
            # Accounts exist before the earliest generated trip (created from 2025-01).
            created_at = REFERENCE_TIME - timedelta(days=self.rng.randint(700, 820))
            if index == GENERATED_USERS - 1:
                # A closed account is anonymized: no e-mail, no password.
                closed_id = scalar(
                    self.conn,
                    """INSERT INTO users (email, password_hash, display_name, account_status,
                                          created_at, closed_at)
                       VALUES (NULL, NULL, 'Deleted user', 'closed', %s, %s)
                       RETURNING user_id""",
                    (created_at, REFERENCE_TIME - timedelta(days=20)))
                continue
            local = re.sub(r"[^a-z.]", "", f"{first}.{last}".translate(TURKISH_TO_ASCII).lower())
            email, suffix = f"{local}@example.com", 2
            while email in emails:
                email, suffix = f"{local}{suffix}@example.com", suffix + 1
            emails.add(email)
            role = "admin" if index == 0 else "user"
            # The last accounts are suspended; the very last one (above) is closed.
            status = "suspended" if index >= GENERATED_USERS - 1 - SUSPENDED_USERS else "active"
            user_id = scalar(
                self.conn,
                """INSERT INTO users (email, password_hash, display_name, system_role,
                                      account_status, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s) RETURNING user_id""",
                (email, password_hash, f"{first} {last}", role, status, created_at),
            )
            (suspended if status == "suspended" else active).append(user_id)
        return active, suspended, closed_id

    # ---- trips and memberships ----------------------------------------------

    def trip_dates(self, past: bool) -> tuple[date, date]:
        if past:
            first, last = date(2025, 3, 1), date(2026, 10, 15)
        else:
            first, last = date(2027, 1, 20), date(2027, 8, 1)
        start = first + timedelta(days=self.rng.randint(0, (last - first).days))
        return start, start + timedelta(days=self.rng.randint(2, 9))

    def insert_trips(self, active: list[int], suspended: list[int], closed_id: int) -> list[Trip]:
        trips: list[Trip] = []
        destinations = self.rng.sample(DESTINATIONS, PAST_TRIPS + FUTURE_TRIPS)
        for index, (city, country, currency) in enumerate(destinations):
            past = index < PAST_TRIPS
            start, end = self.trip_dates(past)
            created_at = self.at(start - timedelta(days=self.rng.randint(20, 60)), 9, 21)
            created_at = min(created_at, REFERENCE_TIME - timedelta(days=self.rng.randint(3, 10)))
            organizer = self.rng.choice(active)
            trip_id = scalar(
                self.conn,
                """INSERT INTO trips (organizer_user_id, name, destination, start_date, end_date,
                                      currency, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING trip_id""",
                (organizer, f"{city} {self.rng.choice(TRIP_SUFFIXES)}", f"{city}, {country}",
                 start, end, currency, created_at),
            )
            trip = Trip(trip_id, organizer, start, end, currency, created_at, past)
            self.add_members(trip, active + suspended, closed_id if index == 0 else None)
            trips.append(trip)

        rows = [(t.trip_id, m.user_id, m.status, m.invited_by, m.token_hash, m.expires_at,
                 m.invited_at, m.joined_at, m.departed_at)
                for t in trips for m in t.members]
        with self.conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO trip_members (trip_id, user_id, membership_status,
                       invited_by_user_id, invitation_token_hash, invitation_expires_at,
                       invited_at, joined_at, departed_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""", rows)
        return trips

    def add_members(self, trip: Trip, pool: list[int], closed_id: int | None) -> None:
        latest_join = REFERENCE_TIME - timedelta(hours=1)
        trip.members.append(Member(trip.organizer_id, "active", joined_at=trip.created_at))
        others = self.rng.sample([u for u in pool if u != trip.organizer_id],
                                 self.rng.randint(*MEMBERS_PER_TRIP) - 1)
        departed = 1 if trip.is_past and self.rng.random() < 0.6 else 0
        invited = self.rng.randint(1, 2) if not trip.is_past else 0
        for position, user_id in enumerate(others):
            invited_at = self.between(trip.created_at, trip.created_at + timedelta(days=2))
            if position < invited:
                # Open invitation: only the token's hash is stored.
                sent = max(trip.created_at + timedelta(hours=1),
                           REFERENCE_TIME - timedelta(days=self.rng.randint(1, 6)))
                trip.members.append(Member(
                    user_id, "invited", invited_by=trip.organizer_id,
                    token_hash=hashlib.sha256(self.rng.randbytes(32)).hexdigest(),
                    expires_at=INVITATIONS_EXPIRE_AT, invited_at=sent))
                continue
            joined_at = min(invited_at + timedelta(hours=self.rng.randint(1, 48)), latest_join)
            member = Member(user_id, "active", invited_by=trip.organizer_id,
                            invited_at=invited_at, joined_at=joined_at)
            if position < invited + departed:
                # Left before any money was recorded, so the final balance is zero.
                member.status = "departed"
                member.departed_at = joined_at + timedelta(days=self.rng.randint(1, 5))
            trip.members.append(member)
        if closed_id is not None:
            # The closed account left this trip before it was closed.
            invited_at = trip.created_at + timedelta(hours=2)
            trip.members.append(Member(
                closed_id, "departed", invited_by=trip.organizer_id, invited_at=invited_at,
                joined_at=invited_at + timedelta(hours=3),
                departed_at=invited_at + timedelta(days=2)))

    # ---- activities and responses -------------------------------------------

    def insert_activities(self, trips: list[Trip]) -> None:
        responses = []
        for trip in trips:
            window_end = min(datetime.combine(trip.start, time(0), TZ), REFERENCE_TIME)
            statuses = ({"scheduled": 60, "rejected": 20, "cancelled": 10, "proposed": 10}
                        if trip.is_past else {"proposed": 50, "scheduled": 40, "rejected": 10})
            for title, location in self.rng.sample(ACTIVITY_TITLES,
                                                   self.rng.randint(*ACTIVITIES_PER_TRIP)):
                status = self.weighted(statuses)
                starts_at = ends_at = None
                if status == "scheduled" or self.rng.random() < 0.5:
                    day = trip.start + timedelta(days=self.rng.randint(0, (trip.end - trip.start).days))
                    starts_at = self.at(day, 9, 19)
                    ends_at = starts_at + timedelta(hours=self.rng.randint(1, 4))
                created_at = self.between(trip.ready_at, window_end)
                activity_id = scalar(
                    self.conn,
                    """INSERT INTO activities (trip_id, created_by_user_id, title, location,
                           starts_at, ends_at, activity_status, created_at, updated_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING activity_id""",
                    (trip.trip_id, self.rng.choice(trip.active_ids), title, location,
                     starts_at, ends_at, status, created_at, created_at),
                )
                voters = self.rng.sample(trip.active_ids,
                                         self.rng.randint(len(trip.active_ids) // 2,
                                                          len(trip.active_ids)))
                for user_id in voters:
                    vote = self.weighted({"yes": 55, "no": 20, "abstain": 25})
                    participation = {
                        "yes": "going" if self.rng.random() < 0.7 else "undecided",
                        "no": "not_going",
                        "abstain": "undecided",
                    }[vote]
                    answered_at = self.between(created_at, min(created_at + timedelta(days=3),
                                                               REFERENCE_TIME))
                    responses.append((activity_id, user_id, vote, participation,
                                      answered_at, answered_at))
        with self.conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO activity_responses (activity_id, user_id, vote, participation,
                                                   created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s)""", responses)

    # ---- reservations --------------------------------------------------------

    def insert_reservations(self, trips: list[Trip]) -> None:
        rows = []
        for trip in trips:
            window_end = min(datetime.combine(trip.start, time(0), TZ), REFERENCE_TIME)
            statuses = ({"confirmed": 85, "cancelled": 15} if trip.is_past
                        else {"pending": 50, "confirmed": 40, "cancelled": 10})
            kinds = ["accommodation", "transport", "activity", "transport"]
            for kind in kinds[: self.rng.randint(*RESERVATIONS_PER_TRIP)]:
                if kind == "accommodation":
                    title, provider = "Hotel stay", f"Hotel {self.fake.last_name()}"
                    starts_at = datetime.combine(trip.start, time(14), TZ)
                    ends_at: datetime | None = datetime.combine(trip.end, time(11), TZ)
                elif kind == "transport":
                    outbound = not any(r[0] == trip.trip_id and r[2] == "transport" for r in rows)
                    day = trip.start if outbound else trip.end
                    title = "Outbound flight" if outbound else "Return flight"
                    provider = self.rng.choice(AIRLINES)
                    starts_at = self.at(day, 6, 20)
                    ends_at = starts_at + timedelta(hours=self.rng.randint(2, 4))
                else:
                    title, provider = "Attraction tickets", self.fake.company()[:120]
                    day = trip.start + timedelta(days=self.rng.randint(0, (trip.end - trip.start).days))
                    starts_at = self.at(day, 9, 17)
                    # Open-ended entry tickets have no end time.
                    ends_at = None if self.rng.random() < 0.5 else starts_at + timedelta(hours=2)
                created_at = self.between(trip.ready_at, window_end)
                rows.append((trip.trip_id, self.rng.choice(trip.active_ids), kind, title,
                             provider, self.fake.bothify("??####").upper(), starts_at, ends_at,
                             self.weighted(statuses), created_at, created_at))
        rows.extend(self.review_case_reservations(trips, rows))
        with self.conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO reservations (trip_id, created_by_user_id, reservation_type,
                       title, provider, booking_reference, starts_at, ends_at,
                       reservation_status, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""", rows)

    @staticmethod
    def review_case_reservations(trips: list[Trip], rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
        """Two extra bookings for Q-07 in the largest past trip with a confirmed hotel stay:
        a second apartment that overlaps the hotel (flagged for review) and an airport hotel
        that starts exactly when the hotel stay ends (back-to-back, not an overlap).
        No random numbers are drawn, so the rest of the generated data does not change."""
        confirmed_hotels = {r[0] for r in rows if r[2] == "accommodation" and r[8] == "confirmed"}
        candidates = [t for t in trips if t.is_past and t.trip_id in confirmed_hotels]
        if not candidates:
            return []
        trip = max(candidates, key=lambda t: (len(t.active_ids), -t.trip_id))
        creator = trip.active_ids[0]
        hotel_end = datetime.combine(trip.end, time(11), TZ)
        return [
            (trip.trip_id, creator, "accommodation", "Second apartment for the group", "City Flats",
             "AP4821", datetime.combine(trip.start, time(15), TZ),
             datetime.combine(trip.end, time(10), TZ), "confirmed", trip.ready_at, trip.ready_at),
            (trip.trip_id, creator, "accommodation", "Airport hotel, last night", "Airport Inn",
             "AI1907", hotel_end, hotel_end + timedelta(hours=22), "confirmed",
             trip.ready_at, trip.ready_at),
        ]

    # ---- expenses and shares -------------------------------------------------

    def split(self, amount: Decimal, method: str, payer: int,
              members: list[int]) -> dict[int, Decimal]:
        if method == "personal":
            return {payer: amount}
        size = self.rng.randint(2, len(members))
        participants = sorted(self.rng.sample(members, size))
        cents = int(amount * 100)
        if method == "equal":
            # Leftover cents go to participants in ascending user_id order.
            base, leftover = divmod(cents, size)
            return {u: Decimal(base + (1 if i < leftover else 0)) / 100
                    for i, u in enumerate(participants)}
        weights = [self.rng.randint(1, 5) for _ in participants]
        parts = [cents * w // sum(weights) for w in weights]
        parts[-1] += cents - sum(parts)
        return {u: Decimal(p) / 100 for u, p in zip(participants, parts)}

    def insert_expenses(self, trips: list[Trip]) -> dict[int, dict[int, Decimal]]:
        """Insert expenses and shares; return each trip's balance (paid - owed) per member."""
        balances: dict[int, dict[int, Decimal]] = {}
        shares = []
        for trip in trips:
            members = trip.active_ids
            balance = {u: Decimal("0") for u in members}
            if trip.is_past:
                count, weights = self.rng.randint(*EXPENSES_PER_PAST_TRIP), PAST_CATEGORY_WEIGHTS
            else:
                count, weights = self.rng.randint(*EXPENSES_PER_FUTURE_TRIP), FUTURE_CATEGORY_WEIGHTS
            for _ in range(count):
                category = self.weighted(weights)
                if trip.is_past and category not in ("accommodation", "transport"):
                    first_day, last_day = trip.start, trip.end
                elif trip.is_past:
                    first_day, last_day = trip.ready_at.date(), trip.end
                else:
                    first_day, last_day = trip.ready_at.date(), REFERENCE_TIME.date()
                day = first_day + timedelta(days=self.rng.randint(0, (last_day - first_day).days))
                created_at = min(max(self.at(day, 8, 22), trip.ready_at), REFERENCE_TIME)
                # A few members pay most of the time, as in real groups.
                payer = self.rng.choices(members, weights=[3 if i < 2 else 1
                                                           for i in range(len(members))])[0]
                creator = payer if self.rng.random() < 0.8 else self.rng.choice(members)
                method = self.weighted({"equal": 70, "custom": 20, "personal": 10})
                amount = self.amount(category, trip.currency)
                expense_id = scalar(
                    self.conn,
                    """INSERT INTO expenses (trip_id, payer_user_id, created_by_user_id, amount,
                           expense_date, category, description, split_method,
                           created_at, updated_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING expense_id""",
                    (trip.trip_id, payer, creator, amount, day, category,
                     self.rng.choice(EXPENSE_DESCRIPTIONS[category]), method,
                     created_at, created_at),
                )
                balance[payer] += amount
                for user_id, share in self.split(amount, method, payer, members).items():
                    shares.append((expense_id, user_id, share))
                    balance[user_id] -= share
            balances[trip.trip_id] = balance
        with self.conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO expense_shares (expense_id, user_id, share_amount) VALUES (%s, %s, %s)",
                shares)
        return balances

    # ---- settlements and confirmations ---------------------------------------

    def insert_settlements(self, trips: list[Trip],
                           balances: dict[int, dict[int, Decimal]]) -> None:
        confirmations = []
        for trip in (t for t in trips if t.is_past):
            # Debt still open after confirmed and pending payments; rejected ones free it again.
            open_balance = dict(balances[trip.trip_id])
            for _ in range(self.rng.randint(*SETTLEMENTS_PER_PAST_TRIP)):
                debtors = [u for u, b in open_balance.items() if b < 0]
                creditors = [u for u, b in open_balance.items() if b > 0]
                if not debtors or not creditors:
                    break
                sender = self.rng.choice(debtors)
                recipient = max(creditors, key=lambda u: open_balance[u])
                limit = min(-open_balance[sender], open_balance[recipient])
                amount = limit if self.rng.random() < 0.5 else (
                    limit * Decimal(str(round(self.rng.uniform(0.3, 0.8), 2)))
                ).quantize(CENT, rounding=ROUND_DOWN)
                if amount <= 0:
                    continue
                status = self.weighted({"confirmed": 70, "pending": 20, "rejected": 10})
                paid_on = trip.end + timedelta(days=self.rng.randint(0, 14))
                created_at = self.at(paid_on, 9, 22)
                recorder = sender if self.rng.random() < 0.8 else self.rng.choice(trip.active_ids)
                settlement_id = scalar(
                    self.conn,
                    """INSERT INTO settlements (trip_id, sender_user_id, recipient_user_id,
                           recorded_by_user_id, amount, paid_on, note, created_at, updated_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING settlement_id""",
                    (trip.trip_id, sender, recipient, recorder, amount, paid_on,
                     "Bank transfer" if self.rng.random() < 0.6 else "Cash",
                     created_at, created_at),
                )
                if status == "pending":
                    confirmations.append((settlement_id, status, None, None, None))
                else:
                    responded_at = min(created_at + timedelta(days=self.rng.randint(1, 3)),
                                       REFERENCE_TIME)
                    note = None if status == "confirmed" else self.rng.choice(
                        ["Not received yet", "Wrong amount"])
                    confirmations.append((settlement_id, status, recipient, responded_at, note))
                if status != "rejected":
                    open_balance[sender] += amount
                    open_balance[recipient] -= amount
        with self.conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO settlement_confirmations (settlement_id, confirmation_status,
                       responded_by_user_id, responded_at, response_note)
                   VALUES (%s, %s, %s, %s, %s)""", confirmations)

    def archive_old_trips(self, trips: list[Trip]) -> None:
        # Archived after their history exists, as the application would do.
        past = sorted((t for t in trips if t.is_past), key=lambda t: t.end)
        self.conn.execute("UPDATE trips SET trip_status = 'archived' WHERE trip_id = ANY(%s)",
                          ([t.trip_id for t in past[:ARCHIVED_TRIPS]],))

    def run(self) -> None:
        active, suspended, closed_id = self.insert_users()
        trips = self.insert_trips(active, suspended, closed_id)
        self.insert_activities(trips)
        self.insert_reservations(trips)
        balances = self.insert_expenses(trips)
        self.insert_settlements(trips, balances)
        self.archive_old_trips(trips)


# Each check returns the number of violating rows; all must be zero.
CHECKS: dict[str, LiteralString] = {
    "expense shares do not sum to the amount": """
        SELECT count(*) FROM expenses AS e
        WHERE e.amount IS DISTINCT FROM
              (SELECT sum(share_amount) FROM expense_shares WHERE expense_id = e.expense_id)""",
    "settlements without exactly one confirmation": """
        SELECT count(*) FROM settlements AS s
        WHERE (SELECT count(*) FROM settlement_confirmations
               WHERE settlement_id = s.settlement_id) <> 1""",
    "pending confirmations with a responder": """
        SELECT count(*) FROM settlement_confirmations
        WHERE confirmation_status = 'pending'
          AND (responded_by_user_id IS NOT NULL OR responded_at IS NOT NULL)""",
    "trips whose balances do not sum to zero": """
        SELECT count(*) FROM (SELECT trip_id FROM member_balances
                              GROUP BY trip_id HAVING sum(balance) <> 0) AS t""",
    "departed members with a nonzero balance": """
        SELECT count(*) FROM member_balances
        WHERE membership_status = 'departed' AND balance <> 0""",
}

# balance = paid - own shares + confirmed payments sent - confirmed payments received
MEMBER_BALANCES: LiteralString = """
    CREATE TEMP VIEW member_balances AS
    SELECT m.trip_id, m.user_id, m.membership_status,
           coalesce((SELECT sum(amount) FROM expenses
                     WHERE trip_id = m.trip_id AND payer_user_id = m.user_id), 0)
         - coalesce((SELECT sum(s.share_amount) FROM expense_shares AS s
                     JOIN expenses AS e USING (expense_id)
                     WHERE e.trip_id = m.trip_id AND s.user_id = m.user_id), 0)
         + coalesce((SELECT sum(st.amount) FROM settlements AS st
                     JOIN settlement_confirmations AS c USING (settlement_id)
                     WHERE st.trip_id = m.trip_id AND st.sender_user_id = m.user_id
                       AND c.confirmation_status = 'confirmed'), 0)
         - coalesce((SELECT sum(st.amount) FROM settlements AS st
                     JOIN settlement_confirmations AS c USING (settlement_id)
                     WHERE st.trip_id = m.trip_id AND st.recipient_user_id = m.user_id
                       AND c.confirmation_status = 'confirmed'), 0) AS balance
    FROM trip_members AS m"""


def verify(conn: psycopg.Connection) -> None:
    conn.execute(MEMBER_BALANCES)
    failures = []
    for name, check in CHECKS.items():
        violations = scalar(conn, check)
        if violations:
            failures.append(f"{name}: {violations}")
    print(f"{'table':<26}{'rows':>6}{'M2 plan':>9}")
    for table, planned in M2_PLAN.items():
        rows = scalar(conn, sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table)))
        print(f"{table:<26}{rows:>6}{planned:>9}")
    if failures:
        sys.exit("Consistency checks failed:\n  " + "\n  ".join(failures))
    print(f"All {len(CHECKS)} consistency checks passed.")


def main() -> None:
    load_dotenv()
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        sys.exit("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")

    with psycopg.connect(database_url, autocommit=True) as conn:
        # seed.sql manages its own transaction (BEGIN ... COMMIT).
        conn.execute(SEED_SQL.read_bytes())
        with conn.transaction():
            Generator(conn).run()
        verify(conn)


if __name__ == "__main__":
    main()
