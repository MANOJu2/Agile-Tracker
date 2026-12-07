# Agile Tracker

A small-team agile project tool: **Project → User Story → Task**, a kanban board for stories, per-story task lists with assignees and due dates, and a persistent background-job system that sends assignment notifications, due-date reminders and generates project reports.

**Stack:** Python 3.12 · FastAPI · SQLite (stdlib `sqlite3`) · vanilla JS single-page frontend (no build step) · pytest.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload                         # http://localhost:8000
python scripts/seed.py                                # optional demo data (asha/ben/chen @demo.dev, pw: demo-pass-123)
pytest                                                # run the test suite
```

* App: http://localhost:8000 · Swagger UI: http://localhost:8000/docs · see [docs/API.md](docs/API.md)
* Docker: `docker build -t agile-tracker . && docker run -p 8000:8000 -v $PWD/data:/data agile-tracker`
* Config is via environment variables, listed in [.env.example](.env.example).
* **Try the retry logic:** `NOTIFY_FAIL_RATE=0.6 JOB_BACKOFF_BASE=2 uvicorn app.main:app`, assign tasks, and open **Background jobs** in the UI.

## Features
* Register/sign in (optional team invite code); 3–10 person teams share all projects.
* Projects with archive/delete; stories with priority, points, status; tasks with status, assignee, due date.
* Kanban board of stories with drag-and-drop between columns; progress bars roll up from tasks.
* Story status roll-up: all tasks done → story done; reopening a task reopens the story.
* Notifications (assignment + due-in-24h reminders), async project reports, job queue viewer with manual retry of failed jobs.

## Architecture

```
Browser (static SPA)  ──HTTP/JSON──▶  FastAPI app ──▶ SQLite (app.db, WAL)
                                         │  ▲
              enqueue (same transaction) │  │ claim / complete
                                         ▼  │
                                   jobs table ◀── Worker thread (in-process)
                                                    ├ notify_assignment
                                                    ├ due_reminder   (scheduler scans every 5 min)
                                                    └ generate_report
```

| Path | Responsibility |
|---|---|
| `app/routes.py` | All REST endpoints, small helpers (patching, roll-up). |
| `app/schemas.py` | Pydantic request models and validation limits. |
| `app/security.py` | scrypt password hashing, session tokens, `current_user` dependency. |
| `app/db.py` + `schema.sql` | Connection setup (FK on, WAL), schema. |
| `app/jobs.py` | Queue, worker, handlers, scheduler. |
| `app/main.py` | App wiring, per-request transaction middleware, static hosting. |
| `static/` | Frontend. `tests/` | API + async workflow tests. |

Schema and ER diagram: [docs/DATABASE.md](docs/DATABASE.md).

## Async workflow

Three job types share one persistent queue (`jobs` table):

| Job | Trigger | What it does |
|---|---|---|
| `notify_assignment` | Task created/re-assigned to someone else | "Sends" an email (stubbed `send_email`) and stores an in-app notification. |
| `due_reminder` | Scheduler, every 5 min | For open assigned tasks due today/tomorrow, notifies the assignee once. |
| `generate_report` | `POST /projects/{id}/reports` → `202` | Computes status counts, points, overdue tasks, workload; client polls `GET /reports/{id}`. |

**Design**
* **Transactional outbox:** the job row is inserted in the same DB transaction as the change that caused it, so we never lose a job or enqueue one for a rolled-back change.
* **Safe claiming:** one `UPDATE … WHERE id=(SELECT … LIMIT 1) RETURNING *` marks a job `running` atomically.
* **Retries:** on exception the job goes back to `pending` with `run_at = now + base·2^(attempt−1)` (+0–20 % jitter): 5 s, 10 s, 20 s with defaults, max 4 attempts.
* **Dead-letter:** after the last attempt the job is `dead`, `last_error` is stored, and the owning report (if any) is marked `failed`. Dead jobs are visible in the UI/`GET /jobs` and re-queued with `POST /jobs/{id}/retry`.
* **Crash recovery:** a job stuck in `running` for >60 s (worker killed mid-job) is returned to `pending`.
* **At-least-once + idempotent handlers:** `notifications.job_id` is `UNIQUE` and inserted with `INSERT OR IGNORE`; reminders carry a `dedupe_key` (`reminder:<task>:<date>`), so retries and repeated scans cannot duplicate. Handlers re-check state and skip stale work (task deleted, re-assigned, completed).
* Handler writes and the `done` status commit together, and slow work (the simulated report delay) happens before any write lock is taken.

**Limits (deliberate):** the worker runs inside the web process, so run **one** uvicorn worker process with SQLite. For multi-process/horizontal scale, move to Postgres + a separate worker process (the claim query already works with `FOR UPDATE SKIP LOCKED` semantics) or Celery/RQ.

## Design decisions & trade-offs

| Decision | Why | Trade-off |
|---|---|---|
| FastAPI + raw `sqlite3` | Typed validation and auto-generated OpenAPI with very little code; SQL stays visible. | No ORM/migrations; schema changes need a migration tool (Alembic) later. |
| DB-backed job queue instead of Redis/Celery | Zero extra infrastructure, durable, transactional with the data, inspectable. | Polling (1 s), single-process; not for high throughput. |
| Vanilla JS SPA, no build step | Clone-and-run; small surface to review. | No component framework / type checking; I'd move to React + TypeScript as the UI grows. |
| Flat team model (all users see all projects) | Matches "small team of 3–10". | No per-project roles/membership. |
| `/projects/{id}/tree` endpoint | One request renders the whole board (2 queries, no N+1). | Larger payload for huge projects; would paginate. |
| `position` column + status-based board | Ordering within a column is stored. | Drag-reorder *within* a column isn't in the UI yet (API supports `position`). |
| Server-side story roll-up | Hierarchy stays consistent for every client. | Auto-changes story status, which a team might prefer to control manually. |
| Transaction handled in middleware | Commit happens *before* the response is returned (a `yield` dependency commits after sending, which let a fast client see stale data). | Slightly unusual; documented in `main.py`. |

## Security considerations
* Passwords hashed with salted **scrypt**; verified with constant-time comparison. Login errors don't reveal whether an email exists.
* Bearer tokens are random 256-bit values; only their **SHA-256 hash** is stored; they expire after 7 days and are revoked on logout.
* All SQL uses bound parameters; the few dynamic column names come from fixed Pydantic model fields, never user input.
* Input validated with length/enum/range limits (Pydantic) and again by DB `CHECK` constraints; PATCH rejects `null` for required fields.
* XSS: the frontend escapes all user text before inserting HTML. Same-origin app, so no CORS is enabled.
* Authorization: every endpoint needs a valid token; project deletion is owner-only; notifications are only readable by their recipient (others get 404).
* Optional `TEAM_INVITE_CODE` stops strangers registering on a deployed instance.
* **Known gaps:** token is kept in `localStorage` (an HttpOnly cookie + CSRF protection is safer); no login rate limiting or account lockout; no HTTPS (terminate TLS at a reverse proxy); no per-project permissions; `/jobs` is visible to all team members.

## AI usage
> ⚠️ *Replace this with your own honest account before submitting.* 

I used Claude (Anthropic) as a pair-programming assistant to scaffold the project from the assignment brief: it generated the initial FastAPI backend, job-queue design, tests, frontend and docs. I then reviewed the code, ran the test suite and the app, and checked the design decisions above (e.g., a bug where the DB commit ran after the HTTP response was sent was found by smoke-testing and fixed). Write here what *you* changed, tested and learned.

## What I'd build next
1. Per-project membership and roles; story/task comments and an activity log.
2. Drag-to-reorder within columns, sprints/iterations with burndown chart, and search/filters.
3. Real email delivery (SMTP/provider) with per-user notification preferences.
4. Postgres + Alembic migrations, a separate worker process, and structured logging/metrics for the queue.
5. HttpOnly-cookie sessions with CSRF protection, rate limiting, audit log.
6. Frontend in React + TypeScript with Playwright end-to-end tests; CI (GitHub Actions) running pytest and linting.

## Demo walkthrough (for the screen recording)
1. Run the app + `python scripts/seed.py`; sign in as Asha. 2. Show the project board, drag a story between columns. 3. Open a story: add a task assigned to Ben; mark tasks done and watch the story auto-complete. 4. Sign in as Ben (another window): the **Notifications** badge appears (async). 5. Generate a report and show it moving from *queued* to *done*. 6. Restart with `NOTIFY_FAIL_RATE=0.9`, assign tasks, and show retries/dead jobs in **Background jobs**, then retry one. 7. Show `/docs` and run `pytest`.
