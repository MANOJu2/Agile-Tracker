from datetime import date, timedelta

from app import jobs
from app.db import connect
from conftest import make_user


def setup_hierarchy(client, h):
    p = client.post("/api/projects", json={"name": "Apollo"}, headers=h).json()
    s = client.post(f"/api/projects/{p['id']}/stories", json={"title": "Login"}, headers=h).json()
    return p, s


def test_requires_auth(client):
    assert client.get("/api/projects").status_code == 401
    assert client.get("/api/projects", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_register_login_and_duplicate_email(client):
    make_user(client)
    dup = client.post("/api/auth/register", json={"name": "X", "email": "ASHA@example.com", "password": "password123"})
    assert dup.status_code == 409
    assert client.post("/api/auth/login", json={"email": "asha@example.com", "password": "bad"}).status_code == 401
    ok = client.post("/api/auth/login", json={"email": "asha@example.com", "password": "password123"})
    assert ok.status_code == 200 and "token" in ok.json()


def test_hierarchy_and_tree(client, auth):
    h, _ = auth
    p, s = setup_hierarchy(client, h)
    t = client.post(f"/api/stories/{s['id']}/tasks", json={"title": "Form"}, headers=h)
    assert t.status_code == 201
    tree = client.get(f"/api/projects/{p['id']}/tree", headers=h).json()
    assert tree["stories"][0]["tasks"][0]["title"] == "Form"
    assert tree["stories"][0]["task_count"] == 1


def test_story_status_rolls_up_from_tasks(client, auth):
    h, _ = auth
    _, s = setup_hierarchy(client, h)
    t1 = client.post(f"/api/stories/{s['id']}/tasks", json={"title": "a"}, headers=h).json()
    t2 = client.post(f"/api/stories/{s['id']}/tasks", json={"title": "b"}, headers=h).json()
    for t in (t1, t2):
        client.patch(f"/api/tasks/{t['id']}", json={"status": "done"}, headers=h)
    assert client.get(f"/api/stories/{s['id']}", headers=h).json()["status"] == "done"
    client.patch(f"/api/tasks/{t2['id']}", json={"status": "in_progress"}, headers=h)
    assert client.get(f"/api/stories/{s['id']}", headers=h).json()["status"] == "in_progress"


def test_validation_and_null_handling(client, auth):
    h, _ = auth
    p, s = setup_hierarchy(client, h)
    assert client.post(f"/api/projects/{p['id']}/stories", json={"title": "  "}, headers=h).status_code == 422
    assert client.patch(f"/api/stories/{s['id']}", json={"status": "bogus"}, headers=h).status_code == 422
    assert client.patch(f"/api/stories/{s['id']}", json={"title": None}, headers=h).status_code == 422
    assert client.post(f"/api/stories/{s['id']}/tasks", json={"title": "x", "assignee_id": 999}, headers=h).status_code == 422
    assert client.get("/api/tasks/12345", headers=h).status_code == 404


def test_cascade_delete_and_owner_only(client, auth):
    h, _ = auth
    other, _ = make_user(client, "Ben", "ben@example.com")
    p, s = setup_hierarchy(client, h)
    client.post(f"/api/stories/{s['id']}/tasks", json={"title": "x"}, headers=h)
    assert client.delete(f"/api/projects/{p['id']}", headers=other).status_code == 403
    assert client.delete(f"/api/projects/{p['id']}", headers=h).status_code == 204
    conn = connect()
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    conn.close()


def test_assignment_creates_notification_via_worker(client, auth):
    h, _ = auth
    ben_h, ben = make_user(client, "Ben", "ben@example.com")
    _, s = setup_hierarchy(client, h)
    client.post(f"/api/stories/{s['id']}/tasks", json={"title": "Review", "assignee_id": ben["id"]}, headers=h)
    assert client.get("/api/notifications", headers=ben_h).json() == []  # async: not yet
    assert jobs.process_one() is True
    notes = client.get("/api/notifications", headers=ben_h).json()
    assert len(notes) == 1 and "Review" in notes[0]["message"]
    assert client.post(f"/api/notifications/{notes[0]['id']}/read", headers=ben_h).json()["read_at"]


def test_retry_then_dead_letter_then_manual_retry(client, auth, monkeypatch):
    h, _ = auth
    ben_h, ben = make_user(client, "Ben", "ben@example.com")
    _, s = setup_hierarchy(client, h)
    client.post(f"/api/stories/{s['id']}/tasks", json={"title": "T", "assignee_id": ben["id"]}, headers=h)

    def boom(*a, **k):
        raise ConnectionError("smtp down")
    monkeypatch.setattr(jobs, "send_email", boom)
    for _ in range(4):  # max_attempts = 4
        assert jobs.process_one()
    assert jobs.process_one() is False  # nothing left: job is dead
    dead = client.get("/api/jobs?status=dead", headers=h).json()
    assert len(dead) == 1 and "smtp down" in dead[0]["last_error"] and dead[0]["attempts"] == 4
    assert client.get("/api/notifications", headers=ben_h).json() == []

    monkeypatch.undo()  # provider recovers
    assert client.post(f"/api/jobs/{dead[0]['id']}/retry", headers=h).json()["status"] == "pending"
    assert jobs.process_one()
    assert len(client.get("/api/notifications", headers=ben_h).json()) == 1


def test_stale_notification_is_skipped_when_reassigned(client, auth):
    h, me = auth
    ben_h, ben = make_user(client, "Ben", "ben@example.com")
    _, s = setup_hierarchy(client, h)
    t = client.post(f"/api/stories/{s['id']}/tasks", json={"title": "T", "assignee_id": ben["id"]}, headers=h).json()
    client.patch(f"/api/tasks/{t['id']}", json={"assignee_id": me["id"]}, headers=h)
    while jobs.process_one():
        pass
    assert client.get("/api/notifications", headers=ben_h).json() == []


def test_report_generation_is_async(client, auth):
    h, _ = auth
    p, s = setup_hierarchy(client, h)
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    client.post(f"/api/stories/{s['id']}/tasks", json={"title": "late", "due_date": yesterday}, headers=h)
    r = client.post(f"/api/projects/{p['id']}/reports", headers=h)
    assert r.status_code == 202 and r.json()["status"] == "queued"
    assert jobs.process_one()
    done = client.get(f"/api/reports/{r.json()['id']}", headers=h).json()
    assert done["status"] == "done"
    assert done["result"]["overdue_tasks"][0]["title"] == "late"


def test_due_reminders_are_deduplicated(client, auth):
    h, me = auth
    _, s = setup_hierarchy(client, h)
    client.post(f"/api/stories/{s['id']}/tasks",
                json={"title": "soon", "assignee_id": me["id"], "due_date": date.today().isoformat()}, headers=h)
    conn = connect()
    assert jobs.schedule_due_reminders(conn) == 1
    assert jobs.schedule_due_reminders(conn) == 0  # same (task, due_date) never queued twice
    conn.close()
    assert jobs.process_one()
    assert len(client.get("/api/notifications", headers=h).json()) == 1
