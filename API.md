# API reference

Interactive docs (generated from the code, always in sync): **`/docs`** (Swagger UI) and **`/redoc`**; raw spec at `/openapi.json`.

* Base path: `/api`. JSON in, JSON out.
* Auth: `Authorization: Bearer <token>` on everything except `/api/health`, `/api/auth/register`, `/api/auth/login`.
* Errors: `{"detail": "..."}`: `401` not authenticated, `403` forbidden, `404` not found, `409` conflict, `422` validation.
* Dates: `due_date` is `YYYY-MM-DD`; timestamps are ISO-8601 UTC.

## Auth & users
| Method | Path | Description |
|---|---|---|
| POST | `/auth/register` | `{name, email, password(>=8), invite_code?}` → `201 {token, user}`. `409` if email exists, `403` if `TEAM_INVITE_CODE` is set and wrong. |
| POST | `/auth/login` | `{email, password}` → `{token, user}`. Same `401` for unknown email / wrong password. |
| POST | `/auth/logout` | Revokes the caller's sessions → `204`. |
| GET | `/me` | Current user. |
| GET | `/users` | All team members (for assignee pickers). |

## Projects
| Method | Path | Description |
|---|---|---|
| GET | `/projects?status=active\|archived` | List with `story_count`, `task_count`, `done_task_count`. |
| POST | `/projects` | `{name, description?}` → `201`. |
| GET | `/projects/{id}` | One project. |
| GET | `/projects/{id}/tree` | **Whole hierarchy**: project → `stories[]` → `tasks[]` (with `assignee_name`). |
| PATCH | `/projects/{id}` | Partial update: `name`, `description`, `status` (`active`/`archived`). |
| DELETE | `/projects/{id}` | Owner only → `204`. Cascades to stories, tasks, reports. |

## User stories
| Method | Path | Description |
|---|---|---|
| GET | `/projects/{id}/stories?status=` | List (with `task_count`, `done_task_count`). |
| POST | `/projects/{id}/stories` | `{title, description?, status?(backlog\|todo\|in_progress\|done), priority?(low\|medium\|high), points?(0-100)}` → `201`. |
| GET | `/stories/{id}` | Story with its tasks. |
| PATCH | `/stories/{id}` | Partial update of the fields above plus `position`. `points: null` clears points. |
| DELETE | `/stories/{id}` | `204`; cascades to tasks. |

## Tasks
| Method | Path | Description |
|---|---|---|
| GET | `/stories/{id}/tasks?status=&assignee_id=` | List/filter. |
| POST | `/stories/{id}/tasks` | `{title, description?, status?(todo\|in_progress\|done), assignee_id?, due_date?}` → `201`. Assigning someone else queues a notification job. |
| GET | `/tasks/{id}` | One task. |
| PATCH | `/tasks/{id}` | Partial update (`assignee_id` / `due_date` may be `null`). Changing the assignee queues a notification. |
| DELETE | `/tasks/{id}` | `204`. |

**Roll-up rule:** when every task of a story is `done` the story becomes `done`; reopening any task moves a `done` story back to `in_progress`.

## Asynchronous endpoints
| Method | Path | Description |
|---|---|---|
| POST | `/projects/{id}/reports` | Queues report generation → **`202`** `{id, status:"queued"}`. |
| GET | `/projects/{id}/reports` | Latest 20 reports. |
| GET | `/reports/{id}` | `status`: `queued` → `done` (with `result`) or `failed` (with `error`). Poll this. |
| GET | `/notifications?unread=true` | Caller's notifications (created by the worker). |
| POST | `/notifications/{id}/read` | Mark read. |
| GET | `/jobs?status=` | Queue visibility (payloads hidden). |
| POST | `/jobs/{id}/retry` | Re-queue a `dead` job (`409` otherwise). |

## Example
```bash
TOKEN=$(curl -s -X POST localhost:8000/api/auth/login -H 'content-type: application/json' \
  -d '{"email":"asha@demo.dev","password":"demo-pass-123"}' | python -c "import sys,json;print(json.load(sys.stdin)['token'])")
curl -s localhost:8000/api/projects/1/tree -H "Authorization: Bearer $TOKEN"
curl -s -X PATCH localhost:8000/api/tasks/2 -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' -d '{"status":"done"}'
```
