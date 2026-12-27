import calendar
import json
import os
import re
import sqlite3
from datetime import date, datetime, timedelta

import psycopg
from dotenv import load_dotenv
from flask import g, has_request_context, request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))
DB_PATH = os.environ.get("RENTAL_DB", os.path.join(BASE_DIR, "rental.db"))
SUPABASE_DB_URL = os.environ.get("SUPABASE_DB_URL") or os.environ.get("DATABASE_URL")

DB_TABLES = (
    "activity_log", "users", "login_attempts", "items", "customers", "bookings",
    "booking_items", "work_assignments", "payments", "refund_requests",
    "booking_change_requests", "damages", "staff", "expenses", "attendance",
    "salary_payments",
)
ID_TABLES = tuple(table for table in DB_TABLES if table != "login_attempts")
INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg.IntegrityError)

SCHEMA = """
CREATE TABLE IF NOT EXISTS activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id INTEGER,
    actor_name TEXT NOT NULL,
    action TEXT NOT NULL,
    resource TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('Owner', 'Partner', 'Agent', 'Accounts', 'Staff', 'Worker')),
    active INTEGER NOT NULL DEFAULT 1,
    session_version INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS login_attempts (
    address TEXT PRIMARY KEY,
    failures INTEGER NOT NULL,
    started_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    total_qty INTEGER NOT NULL CHECK (total_qty >= 0),
    rate_per_day REAL NOT NULL CHECK (rate_per_day >= 0),
    deposit REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    address TEXT
);
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    event_type TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Booked',
    discount REAL NOT NULL DEFAULT 0,
    notes TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS booking_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    item_id INTEGER NOT NULL REFERENCES items(id),
    qty INTEGER NOT NULL CHECK (qty > 0),
    rate REAL NOT NULL,
    deposit REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS work_assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    task TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Assigned' CHECK (status IN ('Assigned', 'In progress', 'Done')),
    UNIQUE (booking_id, user_id)
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    amount REAL NOT NULL,
    kind TEXT NOT NULL,
    paid_on TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS refund_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL REFERENCES bookings(id),
    amount REAL NOT NULL CHECK (amount>0),
    method TEXT NOT NULL,
    reference TEXT NOT NULL DEFAULT '',
    requested_by INTEGER NOT NULL REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'Pending',
    reviewed_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS booking_change_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL REFERENCES bookings(id),
    kind TEXT NOT NULL,
    before_snapshot TEXT NOT NULL,
    proposal TEXT NOT NULL,
    reason TEXT NOT NULL,
    requested_by INTEGER NOT NULL REFERENCES users(id),
    requester_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Pending',
    reviewed_by INTEGER REFERENCES users(id),
    reviewer_name TEXT,
    reviewed_at TEXT,
    after_snapshot TEXT
);
CREATE TABLE IF NOT EXISTS damages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES items(id),
    booking_id INTEGER REFERENCES bookings(id) ON DELETE SET NULL,
    qty INTEGER NOT NULL CHECK (qty > 0),
    kind TEXT NOT NULL,
    charge REAL NOT NULL DEFAULT 0,
    note TEXT,
    status TEXT NOT NULL DEFAULT 'Open',
    reported_on TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS staff (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT,
    role TEXT NOT NULL,
    monthly_salary REAL NOT NULL DEFAULT 0,
    join_date TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    salary_type TEXT NOT NULL DEFAULT 'Monthly',
    address TEXT,
    id_type TEXT,
    id_number TEXT
);
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    amount REAL NOT NULL CHECK (amount > 0),
    paid_on TEXT NOT NULL,
    note TEXT,
    item_id INTEGER REFERENCES items(id) ON DELETE SET NULL,
    qty INTEGER
);
CREATE TABLE IF NOT EXISTS attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    staff_id INTEGER NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    status TEXT NOT NULL,
    UNIQUE (staff_id, day)
);
CREATE TABLE IF NOT EXISTS salary_payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    staff_id INTEGER NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    amount REAL NOT NULL CHECK (amount > 0),
    kind TEXT NOT NULL,
    paid_on TEXT NOT NULL,
    note TEXT
);
"""

POSTGRES_SCHEMA = re.sub(
    r"\bREAL\b",
    "DOUBLE PRECISION",
    re.sub(
        r"\bINTEGER\b",
        "BIGINT",
        SCHEMA.replace(
            "INTEGER PRIMARY KEY AUTOINCREMENT",
            "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY",
        ).replace(" COLLATE NOCASE", ""),
    ),
)


class IndexedRow(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


def _indexed_row(cursor):
    if cursor.description is None:
        return lambda values: values
    names = [column.name for column in cursor.description]
    return lambda values: IndexedRow(zip(names, values))


class PostgresCursor:
    def __init__(self, cursor, has_returning_id=False):
        self._cursor = cursor
        self._has_returning_id = has_returning_id
        self._inserted_id = None

    @property
    def lastrowid(self):
        if self._has_returning_id and self._inserted_id is None:
            row = self._cursor.fetchone()
            if row:
                self._inserted_id = row["id"]
        return self._inserted_id

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor)


class PostgresConnection:
    def __init__(self, url):
        self._connection = psycopg.connect(
            url, row_factory=_indexed_row, prepare_threshold=None, connect_timeout=10)

    @property
    def in_transaction(self):
        return self._connection.info.transaction_status != psycopg.pq.TransactionStatus.IDLE

    def execute(self, query, params=()):
        sql = query.strip()
        if sql.upper() == "BEGIN IMMEDIATE":
            cursor = self._connection.execute(
                "SELECT pg_advisory_xact_lock(%s)", (728194031,))
            return PostgresCursor(cursor)

        sql = sql.replace(" IS NOT ?", " IS DISTINCT FROM ?")
        sql = re.sub(
            r"\bMAX\s*\(([^()]*)\)",
            lambda match: ("GREATEST(" if "," in match.group(1) else "MAX(")
            + match.group(1) + ")",
            sql,
            flags=re.IGNORECASE,
        )
        match = re.match(r"INSERT\s+INTO\s+([a-z_]+)", sql, re.IGNORECASE)
        has_returning_id = bool(
            match and match.group(1).lower() in ID_TABLES
            and not re.search(r"\bRETURNING\b", sql, re.IGNORECASE)
        )
        if has_returning_id:
            sql = sql.rstrip(";") + " RETURNING id"
        cursor = self._connection.execute(sql.replace("?", "%s"), params)
        return PostgresCursor(cursor, has_returning_id)

    def executemany(self, query, params_seq):
        sql = re.sub(
            r"\bMAX\s*\(([^()]*)\)",
            lambda match: ("GREATEST(" if "," in match.group(1) else "MAX(")
            + match.group(1) + ")",
            query,
            flags=re.IGNORECASE,
        )
        cursor = self._connection.cursor()
        cursor.executemany(sql.replace("?", "%s"), params_seq)
        return PostgresCursor(cursor)

    def executescript(self, script):
        for statement in script.split(";"):
            if statement.strip():
                self.execute(statement)

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()


ITEM_CATEGORIES = ["Tents & Event Setup", "Cooking & Catering", "Pooja & Rituals"]
LEGACY_ITEM_CATEGORIES = {
    "Tents": ITEM_CATEGORIES[0],
    "Furniture": ITEM_CATEGORIES[0],
    "Decoration": ITEM_CATEGORIES[0],
    "Lighting": ITEM_CATEGORIES[0],
    "Cooking": ITEM_CATEGORIES[1],
}

SAMPLE_ITEMS = [
    ("Tent 10x10 ft", ITEM_CATEGORIES[0], 20, 500, 1000),
    ("Shamiana (Large)", ITEM_CATEGORIES[0], 5, 3000, 5000),
    ("Gas Stove (2 burner)", ITEM_CATEGORIES[1], 10, 150, 500),
    ("Big Cooking Vessel (Deg)", ITEM_CATEGORIES[1], 15, 200, 500),
    ("Gas Cylinder Stand + Burner", ITEM_CATEGORIES[1], 8, 250, 800),
    ("Plastic Chair", ITEM_CATEGORIES[0], 300, 5, 0),
    ("Round Table", ITEM_CATEGORIES[0], 40, 60, 200),
    ("Stage Decoration Set", ITEM_CATEGORIES[0], 4, 2500, 3000),
]

EVENT_TYPES = ["Marriage", "Birthday", "Engagement", "Housewarming", "Party", "Other"]
# PendingConfirmation holds stock but is not yet approved; Delivered means work has started.
STATUSES = ["PendingConfirmation", "Booked", "Delivered", "WorkDone", "Returned", "Cancelled"]
OUT_STATUSES = ("Delivered", "WorkDone")
PAYMENT_KINDS = ["Advance", "Payment", "Deposit refund"]
ATTENDANCE = ["Present", "Half", "Absent", "Leave"]
SALARY_KINDS = ["Salary", "Advance", "Bonus"]
SALARY_TYPES = ["Monthly", "Daily"]
ID_TYPES = ["Aadhaar", "PAN", "Voter ID", "Driving Licence", "Other"]
EXPENSE_CATEGORIES = ["Shop rent", "New stock purchase", "Transport / Fuel", "Repairs",
                      "Electricity & water", "Other"]
STOCK_PURCHASE = "New stock purchase"

# Columns added after the first release; applied to existing databases on start-up.
MIGRATIONS = {
    "users": [("live_revision", "INTEGER NOT NULL DEFAULT 0")],
    "payments": [
        ("method", "TEXT NOT NULL DEFAULT 'Not recorded'"),
        ("reference", "TEXT NOT NULL DEFAULT ''"),
    ],
    "booking_items": [
        ("dispatched_qty", "INTEGER NOT NULL DEFAULT 0"),
        ("returned_qty", "INTEGER NOT NULL DEFAULT 0"),
        ("lost_qty", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "damages": [("booking_item_id", "INTEGER REFERENCES booking_items(id)")],
    "staff": [
        ("salary_type", "TEXT NOT NULL DEFAULT 'Monthly'"),
        ("address", "TEXT"),
        ("id_type", "TEXT"),
        ("id_number", "TEXT"),
    ],
    "bookings": [
        ("travel_charge", "REAL NOT NULL DEFAULT 0"),
        ("labour_charge", "REAL NOT NULL DEFAULT 0"),
        ("damage_charge", "REAL NOT NULL DEFAULT 0"),
        ("cancel_fee", "REAL NOT NULL DEFAULT 0"),
    ],
}

# Filter tabs on the bookings page -> derived status keys
STATUS_TABS = [
    ("all", "All", None),
    ("confirm", "To confirm", ("confirmation",)),
    ("soon", "Starts soon", ("pending", "today", "soon")),
    ("upcoming", "Upcoming", ("upcoming",)),
    ("onwork", "On work", ("onwork", "overdue", "workdone")),
    ("payment", "Payment due", ("payment",)),
    ("done", "Done", ("done",)),
    ("cancelled", "Cancelled", ("cancelled",)),
]


def get_db():
    if "db" not in g:
        if SUPABASE_DB_URL:
            g.db = PostgresConnection(SUPABASE_DB_URL)
        else:
            g.db = sqlite3.connect(DB_PATH)
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def commit_changes(db):
    """Keep the actor record in the same transaction as the business change."""
    if db.in_transaction and has_request_context() and g.get("user"):
        db.execute(
            "INSERT INTO activity_log (actor_id,actor_name,action,resource,created_at) VALUES (?,?,?,?,?)",
            (g.user["id"], g.user["username"], request.endpoint,
             json.dumps(g.get("activity_resource", request.view_args or {}), sort_keys=True),
             datetime.now().isoformat(timespec="seconds")),
        )
        action = request.endpoint or ""
        if action not in {"accounts.login", "accounts.password"}:
            roles = ("Owner", "Partner", "Agent", "Accounts")
            if action.startswith("accounts.") and action not in {
                    "accounts.assign", "accounts.unassign", "accounts.work_update"}:
                roles = ("Owner",)
            elif action in {"booking_payment", "booking_cancel_fee", "operations.review_refund",
                            "expense_new", "expense_delete"}:
                roles = ("Owner", "Partner", "Accounts")
            elif action.startswith("staff."):
                roles = ("Owner", "Partner") if action == "staff.attendance_mark" else (
                    "Owner", "Partner", "Accounts")
            db.execute("UPDATE users SET live_revision=live_revision+1 WHERE active=1 AND role IN ({})".format(
                ",".join("?" * len(roles))), roles)
            resource = g.get("activity_resource", request.view_args or {})
            booking_id = resource.get("booking_id")
            user_id = resource.get("user_id")
            worker_actions = {"booking_new", "booking_status", "operations.movement", "changes.review",
                              "accounts.assign", "accounts.unassign", "accounts.work_update"}
            if booking_id and action in worker_actions:
                db.execute(
                    """UPDATE users SET live_revision=live_revision+1 WHERE role IN ('Staff','Worker')
                       AND id IN (SELECT user_id FROM work_assignments WHERE booking_id=?)""", (booking_id,))
            if user_id:
                db.execute(
                    "UPDATE users SET live_revision=live_revision+1 WHERE id=? AND role IN ('Staff','Worker')",
                    (user_id,))
            worker_ids = resource.get("worker_ids", [])
            if worker_ids:
                db.execute(
                    "UPDATE users SET live_revision=live_revision+1 WHERE id IN ({})".format(
                        ",".join("?" * len(worker_ids))), worker_ids)
    db.commit()


def init_sqlite_connection(db, seed_sample=True):
    db.executescript(SCHEMA)
    db.execute("BEGIN IMMEDIATE")
    migrate_deliveries = "dispatched_qty" not in {
        r[1] for r in db.execute("PRAGMA table_info(booking_items)")}
    for table, columns in MIGRATIONS.items():
        existing = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns:
            if name not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    if migrate_deliveries:
        db.execute("""UPDATE booking_items SET dispatched_qty=qty WHERE booking_id IN
                      (SELECT id FROM bookings WHERE status IN ('Delivered','WorkDone','Returned'))""")
        db.execute("""UPDATE booking_items SET returned_qty=qty WHERE booking_id IN
                      (SELECT id FROM bookings WHERE status='Returned')""")
    if seed_sample and db.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0:
        db.executemany(
            "INSERT INTO items (name, category, total_qty, rate_per_day, deposit) VALUES (?,?,?,?,?)",
            SAMPLE_ITEMS,
        )
    if seed_sample:
        db.executemany("UPDATE items SET category=? WHERE category=?",
                       [(new, old) for old, new in LEGACY_ITEM_CATEGORIES.items()])
    db.commit()


def _init_postgres_db():
    db = PostgresConnection(SUPABASE_DB_URL)
    try:
        db.executescript(POSTGRES_SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        migrate_deliveries = db.execute(
            """SELECT 1 FROM information_schema.columns
               WHERE table_schema=current_schema() AND table_name='booking_items'
                 AND column_name='dispatched_qty'"""
        ).fetchone() is None
        for table, columns in MIGRATIONS.items():
            existing = {
                row["column_name"] for row in db.execute(
                    """SELECT column_name FROM information_schema.columns
                       WHERE table_schema=current_schema() AND table_name=?""", (table,))
            }
            for name, ddl in columns:
                if name not in existing:
                    pg_ddl = re.sub(r"\bINTEGER\b", "BIGINT", ddl)
                    pg_ddl = re.sub(r"\bREAL\b", "DOUBLE PRECISION", pg_ddl)
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {pg_ddl}")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_username_lower_uq ON users (LOWER(username))")
        if migrate_deliveries:
            db.execute("""UPDATE booking_items SET dispatched_qty=qty WHERE booking_id IN
                          (SELECT id FROM bookings WHERE status IN ('Delivered','WorkDone','Returned'))""")
            db.execute("""UPDATE booking_items SET returned_qty=qty WHERE booking_id IN
                          (SELECT id FROM bookings WHERE status='Returned')""")
        db.executemany("UPDATE items SET category=? WHERE category=?",
                       [(new, old) for old, new in LEGACY_ITEM_CATEGORIES.items()])
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db():
    if SUPABASE_DB_URL:
        _init_postgres_db()
        return
    db = sqlite3.connect(DB_PATH)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        init_sqlite_connection(db, seed_sample=True)
    finally:
        db.close()


def export_sqlite_backup(source, target_path):
    target = sqlite3.connect(target_path)
    target.row_factory = sqlite3.Row
    try:
        target.execute("PRAGMA foreign_keys = ON")
        init_sqlite_connection(target, seed_sample=False)
        for table in DB_TABLES:
            rows = source.execute(f"SELECT * FROM {table}").fetchall()
            if not rows:
                continue
            columns = rows[0].keys()
            names = ",".join(columns)
            placeholders = ",".join("?" for _ in columns)
            target.executemany(
                f"INSERT INTO {table} ({names}) VALUES ({placeholders})",
                [tuple(row[column] for column in columns) for row in rows],
            )
        target.commit()
    except Exception:
        target.rollback()
        raise
    finally:
        target.close()


def parse_date(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def parse_month(value):
    try:
        datetime.strptime(value, "%Y-%m")
        return value
    except (TypeError, ValueError):
        return date.today().strftime("%Y-%m")


def shift_month(month, delta):
    y, m = map(int, month.split("-"))
    idx = y * 12 + (m - 1) + delta
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def rental_days(start, end):
    return (end - start).days + 1


# ---------- Stock ----------
def booked_qty(db, item_id, start, end, exclude_booking=None,
               statuses=("PendingConfirmation", "Booked", "Delivered", "WorkDone"),
               quantity="reserved"):
    """Max units of an item unavailable on any single day within [start, end].

    A delivered booking keeps its items out until it is marked returned, so an overdue
    one blocks stock up to today even though its end date has passed.
    """
    expression = {"reserved": "bi.qty-bi.returned_qty-bi.lost_qty",
                  "out": "bi.dispatched_qty-bi.returned_qty-bi.lost_qty",
                  "pending": "bi.qty-bi.dispatched_qty"}[quantity]
    rows = db.execute(
        """SELECT b.start_date, b.end_date, b.status,
                  {} AS qty FROM booking_items bi
           JOIN bookings b ON b.id = bi.booking_id
           WHERE bi.item_id = ? AND b.status IN ({})
             AND b.id IS NOT ?""".format(expression, ",".join("?" * len(statuses))),
        (item_id, *statuses, exclude_booking),
    ).fetchall()
    today = date.today().isoformat()
    spans = []
    for r in rows:
        first, last = r["start_date"], r["end_date"]
        if r["status"] in OUT_STATUSES:
            # Items are physically out from the day work started until they come back.
            first, last = min(first, today), max(last, today)
        if first <= end and last >= start:
            spans.append((first, last, r["qty"]))
    peak = 0
    day, last_day = parse_date(start), parse_date(end)
    while day <= last_day:
        d = day.isoformat()
        peak = max(peak, sum(q for s, e, q in spans if s <= d <= e))
        day += timedelta(days=1)
    return peak


def maximum_booked_qty(db, item_id):
    rows = db.execute(
        """SELECT b.start_date, b.end_date, b.status,
                  bi.qty-bi.returned_qty-bi.lost_qty AS qty
           FROM booking_items bi JOIN bookings b ON b.id=bi.booking_id
           WHERE bi.item_id=? AND b.status IN ('PendingConfirmation','Booked','Delivered','WorkDone')""",
        (item_id,),
    ).fetchall()
    events = {}
    today = date.today().isoformat()
    for row in rows:
        if row["qty"] <= 0:
            continue
        first, last = row["start_date"], row["end_date"]
        if row["status"] in OUT_STATUSES:
            first, last = min(first, today), max(last, today)
        end_exclusive = (parse_date(last) + timedelta(days=1)).isoformat()
        events[first] = events.get(first, 0) + row["qty"]
        events[end_exclusive] = events.get(end_exclusive, 0) - row["qty"]
    active = peak = 0
    for day in sorted(events):
        active += events[day]
        peak = max(peak, active)
    return peak


def damaged_open(db, item_id):
    return db.execute(
        "SELECT COALESCE(SUM(qty), 0) FROM damages WHERE item_id = ? AND status = 'Open'",
        (item_id,),
    ).fetchone()[0]


def available_qty(db, item, start, end, exclude_booking=None):
    return (item["total_qty"] - damaged_open(db, item["id"])
            - booked_qty(db, item["id"], start, end, exclude_booking))


# ---------- Bookings ----------
def status_info(b, today=None):
    """Return (label, css class, key) describing where a booking is in its life."""
    today = today or date.today()
    st = b["status"]
    if st == "Cancelled":
        return "Cancelled", "grey", "cancelled"
    if st == "PendingConfirmation":
        return "Pending confirmation", "orange", "confirmation"
    if st == "Returned":
        if b["balance"] > 0 if "balance" in b.keys() else False:
            return "Payment pending", "orange", "payment"
        return "Done", "green", "done"
    start, end = parse_date(b["start_date"]), parse_date(b["end_date"])
    if st == "WorkDone":
        if end < today:
            return "Overdue return", "red", "overdue"
        return "Work in progress", "blue", "workdone"
    if st == "Delivered":
        if end < today:
            return "Overdue return", "red", "overdue"
        return "Work in progress", "blue", "onwork"
    days = (start - today).days
    if days < 0:
        return "Booking confirmed", "red", "pending"
    if days == 0:
        return "Booking confirmed", "orange", "today"
    if days <= 3:
        return "Booking confirmed", "green", "soon", days
    return "Booking confirmed", "purple", "upcoming"


def booking_reference(booking_id, created_at):
    booked_on = datetime.fromisoformat(created_at)
    return f"{booked_on:%d%m%y}{int(booking_id):02d}"


def booking_totals(db, booking_id):
    b = db.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    days = rental_days(parse_date(b["start_date"]), parse_date(b["end_date"]))
    lines = db.execute(
        """SELECT bi.*, i.name FROM booking_items bi
           JOIN items i ON i.id = bi.item_id WHERE bi.booking_id = ?""",
        (booking_id,),
    ).fetchall()
    damages = db.execute(
        """SELECT d.*, i.name FROM damages d JOIN items i ON i.id = d.item_id
           WHERE d.booking_id = ? ORDER BY d.id""",
        (booking_id,),
    ).fetchall()
    rent = sum(l["qty"] * l["rate"] * days for l in lines)
    deposit = sum(l["qty"] * l["deposit"] for l in lines)
    damage = sum(d["charge"] for d in damages) + b["damage_charge"]
    travel, labour = b["travel_charge"], b["labour_charge"]
    payments = db.execute(
        "SELECT * FROM payments WHERE booking_id = ? ORDER BY id", (booking_id,)
    ).fetchall()
    paid = sum(p["amount"] for p in payments if p["kind"] != "Deposit refund")
    refunded = sum(p["amount"] for p in payments if p["kind"] == "Deposit refund")
    net_rent = max(rent - b["discount"], 0)
    charges = net_rent + damage + travel + labour
    # Deposit is no longer owed once the items are back; it then only appears as a refund.
    returned = b["status"] == "Returned"
    cancelled = b["status"] == "Cancelled"
    if cancelled:
        # Only the cancellation fee the shop keeps is owed; any other money paid is refundable.
        charges = b["cancel_fee"]
    total = charges if cancelled else charges + (0 if returned else deposit)
    net_paid = paid - refunded
    return {
        "days": days, "lines": lines, "damages": damages, "rent": rent,
        "lost_qty": sum(line["lost_qty"] for line in lines),
        "discount": b["discount"], "net_rent": net_rent, "deposit": deposit,
        "damage": damage, "travel": travel, "labour": labour, "charges": charges, "total": total, "paid": paid,
        "refunded": refunded, "net_paid": net_paid, "deposit_returned": returned, "cancelled": cancelled, "cancel_fee": b["cancel_fee"],
        # > 0: customer still owes this; < 0: shop owes the customer a refund
        "balance": total - net_paid, "payments": payments,
    }


def booking_summaries(db, where="", args=()):
    rows = db.execute(
        f"""SELECT b.*, c.name AS customer, c.phone,
                   COALESCE(item_totals.rate_per_day, 0) AS rate_per_day,
                   COALESCE(item_totals.deposit_total, 0) AS deposit_total,
                   COALESCE(damage_totals.damage_total, 0) AS damage_total,
                   COALESCE(payment_totals.paid, 0) AS paid,
                   COALESCE(payment_totals.refunded, 0) AS refunded
            FROM bookings b JOIN customers c ON c.id=b.customer_id
            LEFT JOIN (
                SELECT booking_id, SUM(qty*rate) AS rate_per_day,
                       SUM(qty*deposit) AS deposit_total
                FROM booking_items GROUP BY booking_id
            ) item_totals ON item_totals.booking_id=b.id
            LEFT JOIN (
                SELECT booking_id, SUM(charge) AS damage_total
                FROM damages GROUP BY booking_id
            ) damage_totals ON damage_totals.booking_id=b.id
            LEFT JOIN (
                SELECT booking_id,
                       SUM(CASE WHEN kind!='Deposit refund' THEN amount ELSE 0 END) AS paid,
                       SUM(CASE WHEN kind='Deposit refund' THEN amount ELSE 0 END) AS refunded
                FROM payments GROUP BY booking_id
            ) payment_totals ON payment_totals.booking_id=b.id
            {where} ORDER BY b.start_date""",
        args,
    ).fetchall()
    summaries = []
    for row in rows:
        summary = dict(row)
        rent = row["rate_per_day"] * rental_days(
            parse_date(row["start_date"]), parse_date(row["end_date"]))
        charges = (max(rent - row["discount"], 0) + row["damage_total"] + row["damage_charge"]
                   + row["travel_charge"] + row["labour_charge"])
        cancelled = row["status"] == "Cancelled"
        if cancelled:
            charges = row["cancel_fee"]
        total = charges if cancelled else charges + (
            0 if row["status"] == "Returned" else row["deposit_total"])
        summary["charges"] = charges
        summary["balance"] = total - (row["paid"] - row["refunded"])
        summaries.append(summary)
    return summaries


# ---------- Staff ----------
def salary_summary(db, staff, month):
    y, m = map(int, month.split("-"))
    days_in_month = calendar.monthrange(y, m)[1]
    counts = {s: 0 for s in ATTENDANCE}
    for r in db.execute(
        "SELECT status, COUNT(*) AS c FROM attendance WHERE staff_id = ? AND substr(day,1,7) = ? GROUP BY status",
        (staff["id"], month),
    ):
        counts[r["status"]] = r["c"]
    daily = staff["salary_type"] == "Daily"
    # Daily-wage workers are paid only for days worked; monthly staff also get paid leave.
    paid_days = counts["Present"] + 0.5 * counts["Half"] + (0 if daily else counts["Leave"])
    rate = staff["monthly_salary"]
    earned = rate * paid_days if daily else rate / days_in_month * paid_days
    payments = db.execute(
        "SELECT * FROM salary_payments WHERE staff_id = ? AND month = ? ORDER BY id",
        (staff["id"], month),
    ).fetchall()
    paid = sum(p["amount"] for p in payments if p["kind"] in ("Salary", "Advance"))
    bonus = sum(p["amount"] for p in payments if p["kind"] == "Bonus")
    return {
        "counts": counts, "marked": sum(counts.values()), "days_in_month": days_in_month,
        "paid_days": paid_days, "earned": earned, "paid": paid, "bonus": bonus,
        "due": earned - paid, "payments": payments, "daily": daily, "rate": rate,
    }


# ---------- Finance ----------
def month_finance(db, month, bookings=None):
    """Money in/out for a calendar month (YYYY-MM)."""
    like = month + "%"
    received = db.execute(
        "SELECT COALESCE(SUM(CASE WHEN kind='Deposit refund' THEN -amount ELSE amount END), 0) "
        "FROM payments WHERE paid_on LIKE ?", (like,)).fetchone()[0]
    # Rental income is booked in the month the event starts; deposits are not income.
    if bookings is None:
        bookings = booking_summaries(db, "WHERE b.start_date LIKE ?", (like,))
    revenue = sum(b["charges"] for b in bookings if b["start_date"].startswith(like))
    shop_expenses = db.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE paid_on LIKE ?", (like,)).fetchone()[0]
    salaries = db.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM salary_payments WHERE paid_on LIKE ?", (like,)).fetchone()[0]
    expenses = shop_expenses + salaries
    return {"received": received, "revenue": revenue, "shop_expenses": shop_expenses,
            "salaries": salaries, "expenses": expenses, "profit": revenue - expenses,
            "net_cash": received - expenses}
