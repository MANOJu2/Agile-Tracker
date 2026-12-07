"""Seed demo data through the public API.  Usage: python scripts/seed.py [http://localhost:8000]"""
import json
import sys
import urllib.request
from datetime import date, timedelta

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000") + "/api"


def call(path, body=None, token=None, method=None):
    req = urllib.request.Request(BASE + path, method=method or ("POST" if body is not None else "GET"),
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read() or "null")


def user(name, email):
    try:
        return call("/auth/register", {"name": name, "email": email, "password": "demo-pass-123"})
    except Exception:
        return call("/auth/login", {"email": email, "password": "demo-pass-123"})


asha, ben, chen = user("Asha Rao", "asha@demo.dev"), user("Ben Carter", "ben@demo.dev"), user("Chen Li", "chen@demo.dev")
t = asha["token"]
p = call("/projects", {"name": "Website relaunch", "description": "Q1 marketing site rebuild"}, t)
today = date.today()
plan = [
    ("Visitors can browse the product catalogue", "in_progress", "high", 8,
     [("Design catalogue grid", "done", ben, -2), ("Build product API", "in_progress", chen, 1), ("Add pagination", "todo", ben, 5)]),
    ("Visitors can contact sales", "todo", "medium", 3,
     [("Contact form UI", "todo", chen, 3), ("Send form to CRM", "todo", None, None)]),
    ("Admins can edit banners", "backlog", "low", 5, []),
]
for title, status, prio, pts, tasks in plan:
    s = call(f"/projects/{p['id']}/stories", {"title": title, "status": status, "priority": prio, "points": pts}, t)
    for tt, ts, who, off in tasks:
        call(f"/stories/{s['id']}/tasks", {"title": tt, "status": ts, "assignee_id": who["user"]["id"] if who else None,
                                          "due_date": (today + timedelta(days=off)).isoformat() if off is not None else None}, t)
print("Seeded. Log in as asha@demo.dev / ben@demo.dev / chen@demo.dev, password: demo-pass-123")
