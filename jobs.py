"""Background workflow: a persistent job queue in SQLite plus a worker thread.

Guarantees (see README for the full story):
  * Jobs are enqueued in the SAME transaction as the data change that caused them
    (transactional outbox) - no lost or phantom jobs.
  * At-least-once execution: a crashed/stuck job is re-queued; handlers are idempotent.
  * Failures retry with exponential backoff + jitter; after max_attempts the job
    becomes 'dead' (dead-letter) and can be retried manually from the API/UI.
"""
import json
import logging
import os
import random
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone

from .db import connect, now_iso

log = logging.getLogger("worker")


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


# Read at call time so tests / deployments can tune them via environment variables.
def max_attempts() -> int:
    return int(_env_float("JOB_MAX_ATTEMPTS", 4))


def backoff_base() -> float:
    return _env_float("JOB_BACKOFF_BASE", 5)  # seconds; delay = base * 2^(attempt-1)


STALE_AFTER = timedelta(seconds=60)  # a 'running' job older than this is assumed crashed


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- queue
def enqueue(db: sqlite3.Connection, job_type: str, payload: dict, delay: float = 0,
            dedupe_key: str | None = None) -> int | None:
    """Insert a job using the caller's connection/transaction. Returns None if deduplicated."""
    run_at = _iso(datetime.now(timezone.utc) + timedelta(seconds=delay))
    cur = db.execute(
        """INSERT OR IGNORE INTO jobs(type, payload, max_attempts, run_at, dedupe_key, created_at)
           VALUES (?,?,?,?,?,?)""",
        (job_type, json.dumps(payload), max_attempts(), run_at, dedupe_key, now_iso()),
    )
    return cur.lastrowid if cur.rowcount else None


def _recover_stale(conn: sqlite3.Connection) -> None:
    cutoff = _iso(datetime.now(timezone.utc) - STALE_AFTER)
    conn.execute(
        "UPDATE jobs SET status='pending', locked_at=NULL WHERE status='running' AND locked_at < ?",
        (cutoff,),
    )
    conn.commit()


def _claim(conn: sqlite3.Connection) -> dict | None:
    """Atomically take the next ready job (single UPDATE ... RETURNING = no double pickup)."""
    now = now_iso()
    row = conn.execute(
        """UPDATE jobs SET status='running', attempts=attempts+1, locked_at=?
           WHERE id = (SELECT id FROM jobs WHERE status='pending' AND run_at <= ?
                       ORDER BY run_at, id LIMIT 1)
           RETURNING *""",
        (now, now),
    ).fetchone()
    conn.commit()
    return dict(row) if row else None


def process_one() -> bool:
    """Run at most one job. Returns True if a job was picked up (used by the worker loop and tests)."""
    conn = connect()
    try:
        _recover_stale(conn)
        job = _claim(conn)
        if job is None:
            return False
        try:
            HANDLERS[job["type"]](conn, json.loads(job["payload"]), job)
            conn.execute(
                "UPDATE jobs SET status='done', last_error=NULL, locked_at=NULL, finished_at=? WHERE id=?",
                (now_iso(), job["id"]),
            )
            conn.commit()  # handler writes + 'done' commit atomically
            log.info("job %s (%s) done", job["id"], job["type"])
        except Exception as exc:  # noqa: BLE001 - any handler failure is retryable
            conn.rollback()
            _record_failure(conn, job, exc)
        return True
    finally:
        conn.close()


def _record_failure(conn: sqlite3.Connection, job: dict, exc: Exception) -> None:
    error = f"{type(exc).__name__}: {exc}"[:500]
    if job["attempts"] >= job["max_attempts"]:
        conn.execute(
            "UPDATE jobs SET status='dead', last_error=?, locked_at=NULL, finished_at=? WHERE id=?",
            (error, now_iso(), job["id"]),
        )
        hook = ON_DEAD.get(job["type"])
        if hook:
            hook(conn, json.loads(job["payload"]), error)
        log.error("job %s (%s) dead after %s attempts: %s", job["id"], job["type"], job["attempts"], error)
    else:
        delay = backoff_base() * 2 ** (job["attempts"] - 1) * random.uniform(1.0, 1.2)
        retry_at = _iso(datetime.now(timezone.utc) + timedelta(seconds=delay))
        conn.execute(
            "UPDATE jobs SET status='pending', last_error=?, locked_at=NULL, run_at=? WHERE id=?",
            (error, retry_at, job["id"]),
        )
        log.warning("job %s (%s) failed (attempt %s), retry in %.0fs: %s",
                    job["id"], job["type"], job["attempts"], delay, error)
    conn.commit()


# --------------------------------------------------------------------------- handlers
def send_email(to: str, subject: str, body: str) -> None:
    """Stand-in for an SMTP/API call. NOTIFY_FAIL_RATE (0..1) simulates a flaky provider for demos."""
    if random.random() < _env_float("NOTIFY_FAIL_RATE", 0):
        raise ConnectionError("email provider unavailable (simulated)")
    log.info("EMAIL to=%s subject=%r", to, subject)


def _task_context(conn: sqlite3.Connection, task_id: int):
    return conn.execute(
        """SELECT t.*, s.title AS story_title, p.name AS project_name, u.email AS assignee_email
           FROM tasks t JOIN stories s ON s.id=t.story_id JOIN projects p ON p.id=s.project_id
           LEFT JOIN users u ON u.id=t.assignee_id WHERE t.id=?""",
        (task_id,),
    ).fetchone()


def _notify(conn, job, task, message: str, subject: str) -> None:
    send_email(task["assignee_email"], subject, message)  # may raise -> retried
    conn.execute(  # job_id is UNIQUE: re-running after a crash cannot create a duplicate
        "INSERT OR IGNORE INTO notifications(user_id, message, task_id, job_id, created_at) VALUES (?,?,?,?,?)",
        (task["assignee_id"], message, task["id"], job["id"], now_iso()),
    )


def handle_notify_assignment(conn, payload: dict, job: dict) -> None:
    task = _task_context(conn, payload["task_id"])
    if task is None or task["assignee_id"] != payload["assignee_id"]:
        return  # task deleted or re-assigned since enqueue: nothing to do
    msg = f'{payload["by_name"]} assigned you "{task["title"]}" in {task["project_name"]} / {task["story_title"]}'
    _notify(conn, job, task, msg, "New task assigned")


def handle_due_reminder(conn, payload: dict, job: dict) -> None:
    task = _task_context(conn, payload["task_id"])
    if task is None or task["status"] == "done" or task["due_date"] != payload["due_date"] \
            or task["assignee_id"] is None:
        return  # stale reminder
    msg = f'Reminder: "{task["title"]}" ({task["project_name"]}) is due {task["due_date"]}'
    _notify(conn, job, task, msg, "Task due soon")


def build_report(conn: sqlite3.Connection, project_id: int) -> dict:
    today = date.today().isoformat()
    count = lambda sql, *a: {r[0]: r[1] for r in conn.execute(sql, a)}  # noqa: E731
    stories = count("SELECT status, COUNT(*) FROM stories WHERE project_id=? GROUP BY status", project_id)
    tasks = count("""SELECT t.status, COUNT(*) FROM tasks t JOIN stories s ON s.id=t.story_id
                     WHERE s.project_id=? GROUP BY t.status""", project_id)
    pts = conn.execute(
        "SELECT COALESCE(SUM(points),0), COALESCE(SUM(CASE WHEN status='done' THEN points END),0) "
        "FROM stories WHERE project_id=?", (project_id,)).fetchone()
    overdue = [dict(r) for r in conn.execute(
        """SELECT t.id, t.title, t.due_date, s.title AS story, u.name AS assignee
           FROM tasks t JOIN stories s ON s.id=t.story_id LEFT JOIN users u ON u.id=t.assignee_id
           WHERE s.project_id=? AND t.status!='done' AND t.due_date < ? ORDER BY t.due_date""",
        (project_id, today))]
    workload = [dict(r) for r in conn.execute(
        """SELECT COALESCE(u.name,'Unassigned') AS assignee, COUNT(*) AS open_tasks
           FROM tasks t JOIN stories s ON s.id=t.story_id LEFT JOIN users u ON u.id=t.assignee_id
           WHERE s.project_id=? AND t.status!='done' GROUP BY u.id ORDER BY open_tasks DESC""",
        (project_id,))]
    return {"generated_for": today, "stories_by_status": stories, "tasks_by_status": tasks,
            "points_total": pts[0], "points_done": pts[1], "overdue_tasks": overdue,
            "open_tasks_by_assignee": workload}


def handle_generate_report(conn, payload: dict, job: dict) -> None:
    time.sleep(_env_float("REPORT_DELAY_SECONDS", 2))  # simulate heavy work *before* taking any DB write lock
    result = build_report(conn, payload["project_id"])
    conn.execute("UPDATE reports SET status='done', result=?, error=NULL, completed_at=? WHERE id=?",
                 (json.dumps(result), now_iso(), payload["report_id"]))


def report_dead(conn, payload: dict, error: str) -> None:
    conn.execute("UPDATE reports SET status='failed', error=?, completed_at=? WHERE id=?",
                 (error, now_iso(), payload["report_id"]))


HANDLERS = {
    "notify_assignment": handle_notify_assignment,
    "due_reminder": handle_due_reminder,
    "generate_report": handle_generate_report,
}
ON_DEAD = {"generate_report": report_dead}


# --------------------------------------------------------------------------- scheduler + worker
def schedule_due_reminders(conn: sqlite3.Connection) -> int:
    """Enqueue one reminder per (task, due_date) for open assigned tasks due today/tomorrow."""
    today = date.today()
    rows = conn.execute(
        """SELECT id, due_date FROM tasks
           WHERE status!='done' AND assignee_id IS NOT NULL AND due_date BETWEEN ? AND ?""",
        (today.isoformat(), (today + timedelta(days=1)).isoformat()),
    ).fetchall()
    n = 0
    for r in rows:
        if enqueue(conn, "due_reminder", {"task_id": r["id"], "due_date": r["due_date"]},
                   dedupe_key=f'reminder:{r["id"]}:{r["due_date"]}'):
            n += 1
    conn.commit()
    return n


class Worker(threading.Thread):
    POLL_SECONDS = 1.0

    def __init__(self) -> None:
        super().__init__(daemon=True, name="job-worker")
        self._halt = threading.Event()

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        scan_every = _env_float("REMINDER_SCAN_SECONDS", 300)
        last_scan = float("-inf")
        log.info("worker started")
        while not self._halt.is_set():
            busy = False
            try:
                if time.monotonic() - last_scan >= scan_every:
                    conn = connect()
                    try:
                        schedule_due_reminders(conn)
                    finally:
                        conn.close()
                    last_scan = time.monotonic()
                busy = process_one()
            except Exception:  # noqa: BLE001 - the loop must never die
                log.exception("worker loop error")
            if not busy:
                self._halt.wait(self.POLL_SECONDS)
