"""REST API. Resources are nested for creation/listing and flat for item access:
   /projects -> /projects/{id}/stories -> /stories/{id}/tasks ; /tasks/{id}
"""
import json
import os
import sqlite3
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from . import jobs, schemas
from .db import get_db, now_iso
from .security import create_session, current_user, hash_password, verify_password

router = APIRouter(prefix="/api")
Db = Annotated[sqlite3.Connection, Depends(get_db)]
User = Annotated[dict, Depends(current_user)]


# ----------------------------------------------------------------------------- helpers
def rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql, args).fetchall()]


def get_or_404(db, table: str, row_id: int, label: str) -> dict:
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()  # table is a constant
    if row is None:
        raise HTTPException(404, f"{label} not found")
    return dict(row)


def dump(model, **kw) -> dict:
    data = model.model_dump(**kw)
    return {k: (v.isoformat() if isinstance(v, date) else v) for k, v in data.items()}


def patch_data(body, nullable: tuple = ()) -> dict:
    """Only the fields the client sent; explicit null is allowed only for nullable columns."""
    data = dump(body, exclude_unset=True)
    bad = [k for k, v in data.items() if v is None and k not in nullable]
    if bad:
        raise HTTPException(422, f"{', '.join(bad)} cannot be null")
    return data


def update_row(db, table: str, row_id: int, data: dict) -> None:
    # Column names come from pydantic model fields (never from user input), values are bound.
    if data:
        data = {**data, "updated_at": now_iso()}
        sets = ", ".join(f"{k}=?" for k in data)
        db.execute(f"UPDATE {table} SET {sets} WHERE id=?", (*data.values(), row_id))


def next_position(db, table: str, col: str, parent_id: int) -> int:
    return db.execute(f"SELECT COALESCE(MAX(position), -1) + 1 FROM {table} WHERE {col}=?", (parent_id,)).fetchone()[0]


def require_user(db, user_id: int | None) -> None:
    if user_id is not None and db.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone() is None:
        raise HTTPException(422, f"assignee_id {user_id} does not exist")


def sync_story_status(db, story_id: int) -> None:
    """Roll task progress up to the story: all tasks done -> story done; reopening a task reopens the story."""
    total, done = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(status='done'),0) FROM tasks WHERE story_id=?", (story_id,)).fetchone()
    status = db.execute("SELECT status FROM stories WHERE id=?", (story_id,)).fetchone()[0]
    if total and done == total and status != "done":
        update_row(db, "stories", story_id, {"status": "done"})
    elif status == "done" and done < total:
        update_row(db, "stories", story_id, {"status": "in_progress"})


def maybe_notify_assignment(db, task_id: int, assignee_id: int | None, actor: dict) -> None:
    if assignee_id is not None and assignee_id != actor["id"]:
        jobs.enqueue(db, "notify_assignment",
                     {"task_id": task_id, "assignee_id": assignee_id, "by_name": actor["name"]})


STORY_SELECT = """
    SELECT s.*, (SELECT COUNT(*) FROM tasks t WHERE t.story_id=s.id) AS task_count,
           (SELECT COUNT(*) FROM tasks t WHERE t.story_id=s.id AND t.status='done') AS done_task_count
    FROM stories s"""


# ----------------------------------------------------------------------------- auth & users
@router.get("/health", tags=["meta"])
def health():
    return {"status": "ok"}


@router.post("/auth/register", status_code=201, tags=["auth"])
def register(body: schemas.RegisterIn, db: Db):
    code = os.environ.get("TEAM_INVITE_CODE")
    if code and body.invite_code != code:
        raise HTTPException(403, "Invalid invite code")
    try:
        cur = db.execute("INSERT INTO users(name,email,password_hash,created_at) VALUES (?,?,?,?)",
                         (body.name, body.email, hash_password(body.password), now_iso()))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Email already registered")
    return {"token": create_session(db, cur.lastrowid),
            "user": {"id": cur.lastrowid, "name": body.name, "email": body.email}}


@router.post("/auth/login", tags=["auth"])
def login(body: schemas.LoginIn, db: Db):
    user = db.execute("SELECT * FROM users WHERE email=?", (body.email,)).fetchone()
    # Same message for unknown email and wrong password (no account enumeration).
    if user is None or not verify_password(body.password, user["password_hash"]):
        raise HTTPException(401, "Invalid email or password")
    return {"token": create_session(db, user["id"]),
            "user": {"id": user["id"], "name": user["name"], "email": user["email"]}}


@router.post("/auth/logout", status_code=204, tags=["auth"])
def logout(db: Db, user: User):
    db.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))  # revokes all of the user's sessions
    return Response(status_code=204)


@router.get("/me", tags=["auth"])
def me(user: User):
    return user


@router.get("/users", tags=["users"])
def list_users(db: Db, user: User):
    return rows(db, "SELECT id, name, email FROM users ORDER BY name")


# ----------------------------------------------------------------------------- projects
@router.get("/projects", tags=["projects"])
def list_projects(db: Db, user: User, status: Literal["active", "archived"] | None = None):
    return rows(db, """
        SELECT p.*,
          (SELECT COUNT(*) FROM stories s WHERE s.project_id=p.id) AS story_count,
          (SELECT COUNT(*) FROM tasks t JOIN stories s ON s.id=t.story_id WHERE s.project_id=p.id) AS task_count,
          (SELECT COUNT(*) FROM tasks t JOIN stories s ON s.id=t.story_id
             WHERE s.project_id=p.id AND t.status='done') AS done_task_count
        FROM projects p WHERE (? IS NULL OR p.status=?) ORDER BY p.id DESC""", (status, status))


@router.post("/projects", status_code=201, tags=["projects"])
def create_project(body: schemas.ProjectIn, db: Db, user: User):
    now = now_iso()
    cur = db.execute("INSERT INTO projects(name,description,owner_id,created_at,updated_at) VALUES (?,?,?,?,?)",
                     (body.name, body.description, user["id"], now, now))
    return get_or_404(db, "projects", cur.lastrowid, "Project")


@router.get("/projects/{project_id}", tags=["projects"])
def get_project(project_id: int, db: Db, user: User):
    return get_or_404(db, "projects", project_id, "Project")


@router.get("/projects/{project_id}/tree", tags=["projects"])
def project_tree(project_id: int, db: Db, user: User):
    """The whole hierarchy in one call: project -> stories -> tasks (2 queries, no N+1)."""
    project = get_or_404(db, "projects", project_id, "Project")
    stories = rows(db, f"{STORY_SELECT} WHERE s.project_id=? ORDER BY s.position, s.id", (project_id,))
    by_story = {s["id"]: s for s in stories}
    for s in stories:
        s["tasks"] = []
    for t in rows(db, """SELECT t.*, u.name AS assignee_name FROM tasks t JOIN stories s ON s.id=t.story_id
                         LEFT JOIN users u ON u.id=t.assignee_id
                         WHERE s.project_id=? ORDER BY t.position, t.id""", (project_id,)):
        by_story[t["story_id"]]["tasks"].append(t)
    return {**project, "stories": stories}


@router.patch("/projects/{project_id}", tags=["projects"])
def update_project(project_id: int, body: schemas.ProjectPatch, db: Db, user: User):
    get_or_404(db, "projects", project_id, "Project")
    update_row(db, "projects", project_id, patch_data(body))
    return get_or_404(db, "projects", project_id, "Project")


@router.delete("/projects/{project_id}", status_code=204, tags=["projects"])
def delete_project(project_id: int, db: Db, user: User):
    project = get_or_404(db, "projects", project_id, "Project")
    if project["owner_id"] != user["id"]:
        raise HTTPException(403, "Only the project owner can delete a project")
    db.execute("DELETE FROM projects WHERE id=?", (project_id,))  # cascades to stories, tasks, reports
    return Response(status_code=204)


# ----------------------------------------------------------------------------- stories
@router.get("/projects/{project_id}/stories", tags=["stories"])
def list_stories(project_id: int, db: Db, user: User, status: schemas.StoryStatus | None = None):
    get_or_404(db, "projects", project_id, "Project")
    return rows(db, f"{STORY_SELECT} WHERE s.project_id=? AND (? IS NULL OR s.status=?) ORDER BY s.position, s.id",
                (project_id, status, status))


@router.post("/projects/{project_id}/stories", status_code=201, tags=["stories"])
def create_story(project_id: int, body: schemas.StoryIn, db: Db, user: User):
    get_or_404(db, "projects", project_id, "Project")
    now = now_iso()
    cur = db.execute(
        """INSERT INTO stories(project_id,title,description,status,priority,points,position,created_by,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (project_id, body.title, body.description, body.status, body.priority, body.points,
         next_position(db, "stories", "project_id", project_id), user["id"], now, now))
    return dict(db.execute(f"{STORY_SELECT} WHERE s.id=?", (cur.lastrowid,)).fetchone())


@router.get("/stories/{story_id}", tags=["stories"])
def get_story(story_id: int, db: Db, user: User):
    get_or_404(db, "stories", story_id, "Story")
    story = dict(db.execute(f"{STORY_SELECT} WHERE s.id=?", (story_id,)).fetchone())
    story["tasks"] = rows(db, "SELECT * FROM tasks WHERE story_id=? ORDER BY position, id", (story_id,))
    return story


@router.patch("/stories/{story_id}", tags=["stories"])
def update_story(story_id: int, body: schemas.StoryPatch, db: Db, user: User):
    get_or_404(db, "stories", story_id, "Story")
    update_row(db, "stories", story_id, patch_data(body, nullable=("points",)))
    return dict(db.execute(f"{STORY_SELECT} WHERE s.id=?", (story_id,)).fetchone())


@router.delete("/stories/{story_id}", status_code=204, tags=["stories"])
def delete_story(story_id: int, db: Db, user: User):
    get_or_404(db, "stories", story_id, "Story")
    db.execute("DELETE FROM stories WHERE id=?", (story_id,))
    return Response(status_code=204)


# ----------------------------------------------------------------------------- tasks
@router.get("/stories/{story_id}/tasks", tags=["tasks"])
def list_tasks(story_id: int, db: Db, user: User, status: schemas.TaskStatus | None = None,
               assignee_id: int | None = None):
    get_or_404(db, "stories", story_id, "Story")
    return rows(db, """SELECT * FROM tasks WHERE story_id=? AND (? IS NULL OR status=?)
                       AND (? IS NULL OR assignee_id=?) ORDER BY position, id""",
                (story_id, status, status, assignee_id, assignee_id))


@router.post("/stories/{story_id}/tasks", status_code=201, tags=["tasks"])
def create_task(story_id: int, body: schemas.TaskIn, db: Db, user: User):
    get_or_404(db, "stories", story_id, "Story")
    require_user(db, body.assignee_id)
    now = now_iso()
    cur = db.execute(
        """INSERT INTO tasks(story_id,title,description,status,assignee_id,due_date,position,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (story_id, body.title, body.description, body.status, body.assignee_id,
         body.due_date.isoformat() if body.due_date else None,
         next_position(db, "tasks", "story_id", story_id), now, now))
    maybe_notify_assignment(db, cur.lastrowid, body.assignee_id, user)
    sync_story_status(db, story_id)
    return get_or_404(db, "tasks", cur.lastrowid, "Task")


@router.get("/tasks/{task_id}", tags=["tasks"])
def get_task(task_id: int, db: Db, user: User):
    return get_or_404(db, "tasks", task_id, "Task")


@router.patch("/tasks/{task_id}", tags=["tasks"])
def update_task(task_id: int, body: schemas.TaskPatch, db: Db, user: User):
    task = get_or_404(db, "tasks", task_id, "Task")
    data = patch_data(body, nullable=("assignee_id", "due_date"))
    if "assignee_id" in data:
        require_user(db, data["assignee_id"])
    update_row(db, "tasks", task_id, data)
    if "assignee_id" in data and data["assignee_id"] != task["assignee_id"]:
        maybe_notify_assignment(db, task_id, data["assignee_id"], user)
    sync_story_status(db, task["story_id"])
    return get_or_404(db, "tasks", task_id, "Task")


@router.delete("/tasks/{task_id}", status_code=204, tags=["tasks"])
def delete_task(task_id: int, db: Db, user: User):
    task = get_or_404(db, "tasks", task_id, "Task")
    db.execute("DELETE FROM tasks WHERE id=?", (task_id,))
    sync_story_status(db, task["story_id"])
    return Response(status_code=204)


# ----------------------------------------------------------------------------- reports (async)
@router.post("/projects/{project_id}/reports", status_code=202, tags=["reports"])
def request_report(project_id: int, db: Db, user: User):
    """Queue report generation and return immediately; poll GET /reports/{id}."""
    get_or_404(db, "projects", project_id, "Project")
    cur = db.execute("INSERT INTO reports(project_id, requested_by, created_at) VALUES (?,?,?)",
                     (project_id, user["id"], now_iso()))
    job_id = jobs.enqueue(db, "generate_report", {"report_id": cur.lastrowid, "project_id": project_id})
    db.execute("UPDATE reports SET job_id=? WHERE id=?", (job_id, cur.lastrowid))
    return _report(get_or_404(db, "reports", cur.lastrowid, "Report"))


def _report(r: dict) -> dict:
    r["result"] = json.loads(r["result"]) if r["result"] else None
    return r


@router.get("/projects/{project_id}/reports", tags=["reports"])
def list_reports(project_id: int, db: Db, user: User):
    get_or_404(db, "projects", project_id, "Project")
    return [_report(r) for r in rows(db, "SELECT * FROM reports WHERE project_id=? ORDER BY id DESC LIMIT 20",
                                     (project_id,))]


@router.get("/reports/{report_id}", tags=["reports"])
def get_report(report_id: int, db: Db, user: User):
    return _report(get_or_404(db, "reports", report_id, "Report"))


# ----------------------------------------------------------------------------- notifications & jobs
@router.get("/notifications", tags=["notifications"])
def list_notifications(db: Db, user: User, unread: bool = False):
    return rows(db, "SELECT * FROM notifications WHERE user_id=? AND (? = 0 OR read_at IS NULL) "
                    "ORDER BY id DESC LIMIT 50", (user["id"], int(unread)))


@router.post("/notifications/{notification_id}/read", tags=["notifications"])
def mark_read(notification_id: int, db: Db, user: User):
    n = get_or_404(db, "notifications", notification_id, "Notification")
    if n["user_id"] != user["id"]:
        raise HTTPException(404, "Notification not found")  # don't reveal other users' rows
    db.execute("UPDATE notifications SET read_at=COALESCE(read_at, ?) WHERE id=?", (now_iso(), notification_id))
    return get_or_404(db, "notifications", notification_id, "Notification")


@router.get("/jobs", tags=["jobs"])
def list_jobs(db: Db, user: User, status: Annotated[str | None, Query(pattern="^(pending|running|done|dead)$")] = None):
    """Queue visibility for the team (payloads omitted)."""
    return rows(db, """SELECT id,type,status,attempts,max_attempts,run_at,last_error,created_at,finished_at
                       FROM jobs WHERE (? IS NULL OR status=?) ORDER BY id DESC LIMIT 50""", (status, status))


@router.post("/jobs/{job_id}/retry", tags=["jobs"])
def retry_job(job_id: int, db: Db, user: User):
    job = get_or_404(db, "jobs", job_id, "Job")
    if job["status"] != "dead":
        raise HTTPException(409, "Only dead jobs can be retried")
    db.execute("UPDATE jobs SET status='pending', attempts=0, run_at=?, last_error=NULL WHERE id=?",
               (now_iso(), job_id))
    if job["type"] == "generate_report":
        db.execute("UPDATE reports SET status='queued', error=NULL WHERE id=?",
                   (json.loads(job["payload"])["report_id"],))
    return get_or_404(db, "jobs", job_id, "Job")
