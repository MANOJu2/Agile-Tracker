import os
import tempfile

import pytest

# Must be set before the app is imported.
os.environ["DATABASE_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["WORKER_ENABLED"] = "0"
os.environ["JOB_BACKOFF_BASE"] = "0"
os.environ["REPORT_DELAY_SECONDS"] = "0"
os.environ.pop("TEAM_INVITE_CODE", None)

from fastapi.testclient import TestClient  # noqa: E402

from app.db import connect, init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(autouse=True)
def clean_db():
    init_db()
    conn = connect()
    for t in ("notifications", "reports", "jobs", "tasks", "stories", "projects", "sessions", "users"):
        conn.execute(f"DELETE FROM {t}")
    conn.commit()
    conn.close()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def make_user(client, name="Asha", email="asha@example.com"):
    r = client.post("/api/auth/register", json={"name": name, "email": email, "password": "password123"})
    assert r.status_code == 201, r.text
    d = r.json()
    return {"Authorization": f"Bearer {d['token']}"}, d["user"]


@pytest.fixture
def auth(client):
    return make_user(client)
