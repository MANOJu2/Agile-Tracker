"""SQLite access. One short-lived connection per request / per job (SQLite handles the locking)."""
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Request

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


def db_path() -> str:
    return os.environ.get("DATABASE_PATH", "data/app.db")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    path = db_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")  # off by default in SQLite; required for CASCADE
    conn.execute("PRAGMA journal_mode = WAL")  # readers don't block the background worker
    return conn


def init_db() -> None:
    conn = connect()
    try:
        conn.executescript(SCHEMA_FILE.read_text())
        conn.commit()
    finally:
        conn.close()


def get_db(request: Request) -> sqlite3.Connection:
    """FastAPI dependency: one connection per request.

    Commit/rollback/close is done by `transaction_middleware` (main.py) BEFORE the response is
    returned to the client. (Cleanup code after `yield` in a dependency can run after the response
    is sent, which would let a fast client read stale data.)
    """
    conn = connect()
    request.state.db = conn
    return conn
