"""SQLite storage: stocks, their alert rules, settings and an event history."""

import json
import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

log = logging.getLogger("stockradar")

RULE_KINDS = ("above", "below", "pct_up", "pct_down")
REFERENCES = ("prev_close", "week")

SCHEMA = """
CREATE TABLE IF NOT EXISTS stocks (
    id           INTEGER PRIMARY KEY,
    ticker       TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL,
    currency     TEXT,
    last_price   REAL,
    prev_close   REAL,
    week_high    REAL,
    week_low     REAL,
    fx_rate      REAL,              -- 1 unit of stock currency in home currency
    active       INTEGER NOT NULL DEFAULT 1,   -- 0 = paused, rules keep their own state
    last_checked TEXT,
    last_error   TEXT,
    created_at   TEXT NOT NULL
);

-- One row per alert condition. A stock can have any number of rules.
--   above / below      : absolute price limits in `currency`
--                        (NULL = the stock's own currency)
--   pct_up / pct_down  : relative move in percent against `reference`
--                        prev_close = previous closing price
--                        week       = low/high of the last 5 trading days
-- auto_adjust = 0 : rule fires once and deactivates itself
-- auto_adjust = 1 : above/below move the limit `adjust_pct` percent past the
--                   current price; pct rules fire at most once per trading day
CREATE TABLE IF NOT EXISTS rules (
    id                 INTEGER PRIMARY KEY,
    stock_id           INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
    kind               TEXT NOT NULL,
    threshold          REAL NOT NULL,
    currency           TEXT,
    reference          TEXT NOT NULL DEFAULT 'prev_close',
    auto_adjust        INTEGER NOT NULL DEFAULT 0,
    adjust_pct         REAL NOT NULL DEFAULT 5,
    active             INTEGER NOT NULL DEFAULT 1,
    last_fired_at      TEXT,
    last_fired_session TEXT,
    created_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    stock_id   INTEGER REFERENCES stocks(id) ON DELETE SET NULL,
    rule_id    INTEGER REFERENCES rules(id) ON DELETE SET NULL,
    kind       TEXT NOT NULL,           -- alert | test
    message    TEXT NOT NULL,
    data       TEXT,                    -- JSON: placeholder values for the request body
    sent       INTEGER NOT NULL DEFAULT 0,
    attempts   INTEGER NOT NULL DEFAULT 0,
    error      TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL                 -- JSON
);

CREATE INDEX IF NOT EXISTS idx_rules_stock ON rules(stock_id);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at);
"""

# Columns added after the first version: (table, column, declaration)
MIGRATIONS = [
    ("stocks", "fx_rate", "REAL"),
    ("stocks", "active", "INTEGER NOT NULL DEFAULT 1"),
    ("rules", "currency", "TEXT"),
    ("events", "data", "TEXT"),
]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- change counter
# The web UI polls this number and reloads when it changes.

_version = 0
_version_lock = threading.Lock()


def bump():
    global _version
    with _version_lock:
        _version += 1


def version():
    return _version


# ---------------------------------------------------------------- connection

def connect():
    con = sqlite3.connect(config.DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


@contextmanager
def tx():
    """Connection with one transaction: commit on success, rollback on error."""
    con = connect()
    try:
        with con:
            yield con
    finally:
        con.close()


class DatabaseError(RuntimeError):
    pass


def _prepare_folder():
    """SQLite creates the file itself, but not its folder, and needs write access to the folder."""
    path = os.path.abspath(config.DB_PATH)
    folder = os.path.dirname(path)
    who = f"user id {os.getuid()}" if hasattr(os, "getuid") else "the current user"
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as e:
        raise DatabaseError(f"Cannot create the database folder {folder}: {e.strerror}") from e
    if not os.access(folder, os.W_OK) or (os.path.exists(path) and not os.access(path, os.W_OK)):
        raise DatabaseError(
            f"No write permission for {path} ({who}). "
            "In Docker: check PUID/PGID in docker-compose.yml, or run `sudo chown -R <uid>:<gid> data` "
            "on the host. Without Docker: set STOCKRADAR_DB to a writable path."
        )
    if not os.path.exists(path):
        log.info("Creating new database %s", path)


def init():
    _prepare_folder()
    con = connect()
    try:
        con.execute("PRAGMA journal_mode = WAL")
        con.executescript(SCHEMA)
        for table, column, decl in MIGRATIONS:
            columns = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        con.commit()
    finally:
        con.close()


# ---------------------------------------------------------------- settings

def load_settings():
    with tx() as con:
        return {r["key"]: json.loads(r["value"]) for r in con.execute("SELECT key, value FROM settings")}


def save_settings(values):
    with tx() as con:
        con.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [(k, json.dumps(v, ensure_ascii=False)) for k, v in values.items()],
        )


# ---------------------------------------------------------------- stocks

def list_stocks():
    with tx() as con:
        stocks = [dict(r) for r in con.execute("SELECT * FROM stocks ORDER BY name COLLATE NOCASE")]
        rules = [dict(r) for r in con.execute("SELECT * FROM rules ORDER BY id")]
    by_stock = {s["id"]: s for s in stocks}
    for s in stocks:
        s["rules"] = []
    for r in rules:
        by_stock[r["stock_id"]]["rules"].append(r)
    return stocks


def get_stock(con, stock_id):
    row = con.execute("SELECT * FROM stocks WHERE id = ?", (stock_id,)).fetchone()
    return dict(row) if row else None


def get_or_create_stock(con, ticker, name, quote=None):
    row = con.execute("SELECT id FROM stocks WHERE ticker = ?", (ticker,)).fetchone()
    if row:
        return row["id"]
    q = quote or {}
    cur = con.execute(
        """INSERT INTO stocks (ticker, name, currency, last_price, prev_close, week_high, week_low,
                               fx_rate, last_checked, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (ticker, name, q.get("currency"), q.get("price"), q.get("prev_close"), q.get("week_high"),
         q.get("week_low"), q.get("fx_rate"), now() if quote else None, now()),
    )
    return cur.lastrowid


def add_rule(con, stock_id, kind, threshold, reference="prev_close", auto_adjust=False,
             adjust_pct=5.0, active=True, currency=None):
    cur = con.execute(
        """INSERT INTO rules (stock_id, kind, threshold, currency, reference, auto_adjust, adjust_pct,
                              active, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (stock_id, kind, threshold, currency, reference, int(bool(auto_adjust)), adjust_pct,
         int(bool(active)), now()),
    )
    return cur.lastrowid


# ---------------------------------------------------------------- events

def add_event(con, kind, message, data=None, stock_id=None, rule_id=None):
    cur = con.execute(
        "INSERT INTO events (created_at, stock_id, rule_id, kind, message, data) VALUES (?, ?, ?, ?, ?, ?)",
        (now(), stock_id, rule_id, kind, message, json.dumps(data or {}, ensure_ascii=False)),
    )
    return cur.lastrowid


def list_events(limit=50):
    with tx() as con:
        return [dict(r) for r in con.execute(
            """SELECT e.id, e.created_at, e.kind, e.message, e.sent, e.attempts, e.error, s.ticker
               FROM events e LEFT JOIN stocks s ON s.id = e.stock_id
               ORDER BY e.id DESC LIMIT ?""", (limit,))]


# ---------------------------------------------------------------- migration

LEGACY_FIELDS = {
    "Ziel_Preis_Hoch": ("above", "prev_close"),
    "Ziel_Preis_Tief": ("below", "prev_close"),
    "Prozent_Woche_Steigt": ("pct_up", "week"),
    "Prozent_Woche_Faellt": ("pct_down", "week"),
}


def import_legacy_json_if_empty(path):
    """One-time import of the old aktien_config.json into an empty database."""
    if not os.path.exists(path):
        return
    with tx() as con:
        if con.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]:
            return
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        count = 0
        for entry in data.get("Aktien", []):
            ticker = str(entry["Ticker"]).strip().upper()
            stock_id = get_or_create_stock(con, ticker, entry.get("Name") or ticker)
            for field, (kind, reference) in LEGACY_FIELDS.items():
                value = entry.get(field)
                if value is None:
                    continue
                add_rule(con, stock_id, kind, float(value), reference, active=entry.get("Aktiv", True))
                count += 1
    log.info("Imported %d rules from %s", count, path)
