# Database schema

SQLite, defined in [`app/schema.sql`](../app/schema.sql) and applied idempotently at startup.
`PRAGMA foreign_keys=ON` and WAL mode are set on every connection.

```mermaid
erDiagram
    users ||--o{ sessions : has
    users ||--o{ projects : owns
    projects ||--o{ stories : contains
    stories ||--o{ tasks : contains
    users |o--o{ tasks : "assigned to"
    users ||--o{ notifications : receives
    tasks |o--o{ notifications : about
    projects ||--o{ reports : has
```

| Table | Purpose / key columns |
|---|---|
| `users` | `email` unique (case-insensitive), `password_hash` (scrypt, salted). |
| `sessions` | `token_hash` (SHA-256 of bearer token; raw token never stored), `expires_at` (7 days). |
| `projects` | `name`, `status` (`active`/`archived`), `owner_id`. |
| `stories` | `project_id` → CASCADE; `status` (backlog/todo/in_progress/done), `priority`, `points` 0–100, `position`. |
| `tasks` | `story_id` → CASCADE; `status` (todo/in_progress/done), `assignee_id` → SET NULL, `due_date`, `position`. |
| `jobs` | Persistent queue: `type`, JSON `payload`, `status` (pending/running/done/dead), `attempts`/`max_attempts`, `run_at`, `locked_at`, `last_error`, `dedupe_key` UNIQUE. |
| `notifications` | `user_id`, `message`, `task_id`, `job_id` UNIQUE (idempotency), `read_at`. |
| `reports` | `project_id`, `status` (queued/done/failed), JSON `result`, `error`, `job_id`. |

**Integrity:** enum-like columns use `CHECK` constraints so bad data is rejected even if the API is bypassed; deleting a project/story cascades down the hierarchy; deleting a user nulls task assignees.

**Indexes:** `stories(project_id, status, position)` for board loads; `tasks(story_id, position)`; `tasks(assignee_id)`; partial index `tasks(due_date) WHERE status != 'done'` for the reminder scan; `jobs(status, run_at)` for the worker's "next ready job" query.
