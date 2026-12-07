// Agile Tracker SPA — vanilla ES modules, no build step.
// All user-supplied text goes through esc() before touching innerHTML (XSS defence).

const STORY_COLS = [["backlog", "Backlog"], ["todo", "To do"], ["in_progress", "In progress"], ["done", "Done"]];
const TASK_STATUS = [["todo", "To do"], ["in_progress", "In progress"], ["done", "Done"]];
const label = (list, v) => (list.find(([k]) => k === v) || [, v])[1];

const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const opts = (list, selected) => list.map(([v, l]) => `<option value="${esc(v)}" ${v === selected ? "selected" : ""}>${esc(l)}</option>`).join("");
const fmt = (iso) => (iso ? new Date(iso).toLocaleString() : "");

const state = { token: localStorage.getItem("token"), user: null, users: [], tree: null, openStory: null, modal: null, poll: null };

// ------------------------------------------------------------------ API client
async function api(path, { method = "GET", body } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  const res = await fetch(`/api${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (res.status === 401 && state.token) { signOut(); throw new Error("Session expired — please sign in again"); }
  if (res.status === 204) return null;
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const d = data?.detail;
    throw new Error(Array.isArray(d) ? d.map((e) => `${e.loc.slice(1).join(".")}: ${e.msg}`).join("; ") : d || res.statusText);
  }
  return data;
}

function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = `show ${bad ? "bad" : ""}`;
  clearTimeout(toast.t); toast.t = setTimeout(() => (t.className = ""), 3000);
}
const guard = (fn) => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message, true); } };

// ------------------------------------------------------------------ session
function signIn({ token, user }) { state.token = token; state.user = user; localStorage.setItem("token", token); route(); }
function signOut() {
  state.token = null; state.user = null; localStorage.removeItem("token"); closeModal(); clearInterval(state.poll); route();
}

// ------------------------------------------------------------------ routing / shell
async function route() {
  if (!state.token) return renderAuth();
  if (!state.user) {
    try { state.user = await api("/me"); } catch { return renderAuth(); }
  }
  state.users = await api("/users");
  const m = location.hash.match(/^#\/projects\/(\d+)/);
  m ? await loadProject(+m[1]) : await renderProjects();
  refreshBell();
  clearInterval(state.poll); state.poll = setInterval(refreshBell, 15000);
}
window.addEventListener("hashchange", guard(route));

function shell(inner) {
  $("#app").innerHTML = `
    <header class="topbar row spread">
      <a class="brand" href="#/">Agile Tracker</a>
      <nav class="row">
        <button class="btn ghost" data-act="open-jobs">Background jobs</button>
        <button class="btn ghost" data-act="open-notes">Notifications<span id="bell" class="badge-dot" hidden></span></button>
        <span class="muted small">${esc(state.user.name)}</span>
        <button class="btn" data-act="logout">Sign out</button>
      </nav>
    </header>
    <main>${inner}</main>`;
}

async function refreshBell() {
  if (!state.token) return;
  try {
    const n = (await api("/notifications?unread=true")).length;
    const b = $("#bell"); if (b) { b.textContent = n; b.hidden = n === 0; }
    if (state.modal === "notes") openNotes();
  } catch { /* ignore transient polling errors */ }
}

// ------------------------------------------------------------------ auth view
function renderAuth(mode = "login") {
  const reg = mode === "register";
  $("#app").innerHTML = `
    <form class="auth stack" data-form="${mode}">
      <h1>${reg ? "Create your account" : "Sign in"}</h1>
      ${reg ? `<label>Name<input name="name" required maxlength="80" autocomplete="name"></label>` : ""}
      <label>Email<input name="email" type="email" required autocomplete="email"></label>
      <label>Password<input name="password" type="password" required minlength="${reg ? 8 : 1}" autocomplete="${reg ? "new-password" : "current-password"}">
        ${reg ? `<span class="small">At least 8 characters</span>` : ""}</label>
      ${reg ? `<label>Team invite code (if your team set one)<input name="invite_code"></label>` : ""}
      <div class="err" id="auth-err"></div>
      <button class="btn primary" style="width:100%">${reg ? "Create account" : "Sign in"}</button>
      <button type="button" class="btn ghost" style="width:100%" data-act="${reg ? "show-login" : "show-register"}">
        ${reg ? "I already have an account" : "Create an account"}</button>
    </form>`;
}

// ------------------------------------------------------------------ projects list
async function renderProjects() {
  state.tree = null;
  const projects = await api("/projects");
  shell(`
    <div class="row spread" style="margin-bottom:1rem"><h1>Projects</h1>
      <button class="btn primary" data-act="new-project">New project</button></div>
    ${projects.length ? `<div class="projects">${projects.map(projectCard).join("")}</div>`
      : `<div class="empty">No projects yet. Create one to start adding user stories.</div>`}`);
}
const pct = (d, t) => (t ? Math.round((d / t) * 100) : 0);
const projectCard = (p) => `
  <a class="card" href="#/projects/${p.id}">
    <div class="row spread"><h2>${esc(p.name)}</h2>${p.status === "archived" ? `<span class="pill">Archived</span>` : ""}</div>
    <p class="muted small">${esc(p.description) || "No description"}</p>
    <div class="small">${p.story_count} stories · ${p.done_task_count}/${p.task_count} tasks done</div>
    <div class="progress"><span style="width:${pct(p.done_task_count, p.task_count)}%"></span></div>
  </a>`;

// ------------------------------------------------------------------ project board
async function loadProject(id) {
  state.tree = await api(`/projects/${id}/tree`);
  renderBoard();
  if (state.openStory) openStoryModal(state.openStory);
}

function renderBoard() {
  const p = state.tree;
  const done = p.stories.flatMap((s) => s.tasks).filter((t) => t.status === "done").length;
  const total = p.stories.reduce((n, s) => n + s.tasks.length, 0);
  shell(`
    <div class="row spread" style="margin-bottom:1rem">
      <div><a class="small" href="#/">← All projects</a>
        <h1>${esc(p.name)} ${p.status === "archived" ? `<span class="pill">Archived</span>` : ""}</h1>
        <div class="muted small">${esc(p.description)}</div>
        <div class="small">${p.stories.length} stories · ${done}/${total} tasks done</div></div>
      <div class="row">
        <button class="btn" data-act="open-reports">Reports</button>
        <button class="btn" data-act="edit-project">Edit</button>
        <button class="btn primary" data-act="new-story">New story</button>
      </div>
    </div>
    <div class="board">${STORY_COLS.map(([k, name]) => {
      const list = p.stories.filter((s) => s.status === k);
      return `<section class="col" data-col="${k}" aria-label="${name}">
        <h3 class="col-head" style="--c:var(--${k})"><span>${name}</span><span class="muted">${list.length}</span></h3>
        ${list.map(storyCard).join("") || `<div class="muted small">Drop a story here</div>`}</section>`;
    }).join("")}</div>`);
}

const storyCard = (s) => `
  <article class="card story" tabindex="0" draggable="true" data-act="open-story" data-id="${s.id}">
    <div><strong>${esc(s.title)}</strong></div>
    <div class="small" style="margin:.3rem 0">
      <span class="pill ${s.priority === "high" ? "high" : ""}">${esc(s.priority)}</span>
      ${s.points != null ? `<span class="pill">${s.points} pts</span>` : ""}
    </div>
    <div class="small muted">${s.task_count ? `${s.done_task_count}/${s.task_count} tasks` : "No tasks yet"}</div>
    <div class="progress"><span style="width:${pct(s.done_task_count, s.task_count)}%"></span></div>
  </article>`;

// ------------------------------------------------------------------ modals
function showModal(kind, html, wide) {
  state.modal = kind;
  const m = $("#modal"); m.hidden = false;
  m.innerHTML = `<div class="overlay" data-act="close-overlay"><div class="dialog" role="dialog" aria-modal="true">${html}</div></div>`;
}
function closeModal() { state.modal = null; state.openStory = null; clearTimeout(state.reportPoll); const m = $("#modal"); m.hidden = true; m.innerHTML = ""; }
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && state.modal) closeModal(); });

const modalHead = (title) => `<div class="row spread" style="margin-bottom:.8rem"><h2>${title}</h2>
  <button class="btn ghost" data-act="close" aria-label="Close">✕</button></div>`;

function projectForm(p) {
  showModal("project", `${modalHead(p ? "Edit project" : "New project")}
    <form class="stack" data-form="${p ? "edit-project" : "new-project"}">
      <label>Name<input name="name" required maxlength="120" value="${esc(p?.name)}"></label>
      <label>Description<textarea name="description" rows="3" maxlength="2000">${esc(p?.description)}</textarea></label>
      ${p ? `<label>Status<select name="status">${opts([["active", "Active"], ["archived", "Archived"]], p.status)}</select></label>` : ""}
      <div class="row spread"><span>${p && p.owner_id === state.user.id ? `<button type="button" class="btn danger" data-act="delete-project">Delete project</button>` : ""}</span>
        <button class="btn primary">${p ? "Save changes" : "Create project"}</button></div>
    </form>`);
}

function storyForm() {
  showModal("story", `${modalHead("New user story")}
    <form class="stack" data-form="new-story">
      <label>Title<input name="title" required maxlength="200" placeholder="As a user, I can …"></label>
      <label>Description<textarea name="description" rows="3" maxlength="4000"></textarea></label>
      <div class="grid2">
        <label>Priority<select name="priority">${opts([["low", "Low"], ["medium", "Medium"], ["high", "High"]], "medium")}</select></label>
        <label>Story points<input name="points" type="number" min="0" max="100"></label>
      </div>
      <div class="row spread"><span></span><button class="btn primary">Create story</button></div>
    </form>`);
}

function openStoryModal(id) {
  const s = state.tree.stories.find((x) => x.id === id);
  if (!s) return closeModal();
  state.openStory = id;
  const userOpts = (sel) => `<option value="">Unassigned</option>` +
    state.users.map((u) => `<option value="${u.id}" ${u.id === sel ? "selected" : ""}>${esc(u.name)}</option>`).join("");
  showModal("story", `${modalHead("User story")}
    <form class="stack" data-form="edit-story" data-id="${s.id}">
      <label>Title<input name="title" required maxlength="200" value="${esc(s.title)}"></label>
      <label>Description<textarea name="description" rows="3" maxlength="4000">${esc(s.description)}</textarea></label>
      <div class="grid2">
        <label>Status<select name="status">${opts(STORY_COLS, s.status)}</select></label>
        <label>Priority<select name="priority">${opts([["low", "Low"], ["medium", "Medium"], ["high", "High"]], s.priority)}</select></label>
        <label>Story points<input name="points" type="number" min="0" max="100" value="${s.points ?? ""}"></label>
      </div>
      <div class="row spread"><button type="button" class="btn danger" data-act="delete-story" data-id="${s.id}">Delete story</button>
        <button class="btn primary">Save story</button></div>
    </form>
    <h3 style="margin:1.2rem 0 .5rem">Tasks (${s.tasks.filter((t) => t.status === "done").length}/${s.tasks.length} done)</h3>
    ${s.tasks.length ? `<div style="overflow-x:auto"><table><thead><tr><th>Task</th><th>Status</th><th>Assignee</th><th>Due</th><th></th></tr></thead><tbody>
      ${s.tasks.map((t) => `<tr class="${t.status === "done" ? "task-done" : ""}">
        <td class="t-title">${esc(t.title)}</td>
        <td><select data-task="${t.id}" data-field="status" aria-label="Status">${opts(TASK_STATUS, t.status)}</select></td>
        <td><select data-task="${t.id}" data-field="assignee_id" aria-label="Assignee">${userOpts(t.assignee_id)}</select></td>
        <td><input type="date" data-task="${t.id}" data-field="due_date" value="${esc(t.due_date)}" aria-label="Due date"></td>
        <td><button class="btn ghost danger" data-act="delete-task" data-id="${t.id}" aria-label="Delete task">✕</button></td></tr>`).join("")}
      </tbody></table></div>` : `<div class="empty">No tasks yet. Break this story into tasks below.</div>`}
    <form class="row" style="margin-top:.8rem" data-form="new-task" data-id="${s.id}">
      <input name="title" required maxlength="200" placeholder="Add a task" style="flex:2 1 180px" aria-label="Task title">
      <select name="assignee_id" style="flex:1 1 120px" aria-label="Assignee">${userOpts(null)}</select>
      <input name="due_date" type="date" style="flex:1 1 130px" aria-label="Due date">
      <button class="btn primary">Add task</button>
    </form>`);
}

// ---- reports (async) ----
async function openReports() {
  const reports = await api(`/projects/${state.tree.id}/reports`);
  showModal("reports", `${modalHead("Project reports")}
    <p class="muted small">Reports are generated in the background. This list refreshes while one is running.</p>
    <button class="btn primary" data-act="new-report">Generate report</button>
    <div class="stack" style="margin-top:1rem">${reports.map(reportCard).join("") || `<div class="empty">No reports yet.</div>`}</div>`);
  clearTimeout(state.reportPoll);
  if (reports.some((r) => r.status === "queued")) state.reportPoll = setTimeout(guard(() => state.modal === "reports" && openReports()), 1500);
}
function reportCard(r) {
  const x = r.result;
  const body = r.status === "queued" ? `<span class="muted">Generating… will retry automatically if something fails.</span>`
    : r.status === "failed" ? `<span style="color:var(--danger)">Failed: ${esc(r.error)} — see Background jobs to retry.</span>`
    : `<div class="small">Stories: ${Object.entries(x.stories_by_status).map(([k, v]) => `${label(STORY_COLS, k)} ${v}`).join(", ") || "none"}<br>
       Tasks: ${Object.entries(x.tasks_by_status).map(([k, v]) => `${label(TASK_STATUS, k)} ${v}`).join(", ") || "none"}<br>
       Points: ${x.points_done}/${x.points_total} done<br>
       Overdue: ${x.overdue_tasks.length ? x.overdue_tasks.map((t) => `${esc(t.title)} (${esc(t.due_date)})`).join(", ") : "none"}<br>
       Open tasks: ${x.open_tasks_by_assignee.map((w) => `${esc(w.assignee)} ${w.open_tasks}`).join(", ") || "none"}</div>`;
  return `<div class="card"><div class="row spread"><strong>Report #${r.id}</strong>
    <span class="pill">${esc(r.status)}</span></div><div class="muted small">${fmt(r.created_at)}</div>${body}</div>`;
}

async function openNotes() {
  const notes = await api("/notifications");
  showModal("notes", `${modalHead("Notifications")}
    <div class="stack">${notes.map((n) => `<div class="card row spread" style="${n.read_at ? "opacity:.65" : ""}">
      <div><div>${esc(n.message)}</div><div class="muted small">${fmt(n.created_at)}</div></div>
      ${n.read_at ? "" : `<button class="btn" data-act="read-note" data-id="${n.id}">Mark read</button>`}</div>`).join("")
      || `<div class="empty">You're all caught up. Assignments and due-date reminders show up here.</div>`}</div>`);
}

async function openJobs() {
  const list = await api("/jobs");
  showModal("jobs", `${modalHead("Background jobs")}
    <p class="muted small">Notifications, reminders and reports run through this queue. Failed jobs retry with backoff; after the last attempt they land here as “dead”.</p>
    <div style="overflow-x:auto"><table><thead><tr><th>#</th><th>Type</th><th>Status</th><th>Attempts</th><th>Last error</th><th></th></tr></thead><tbody>
    ${list.map((j) => `<tr><td>${j.id}</td><td>${esc(j.type)}</td><td>${esc(j.status)}</td><td>${j.attempts}/${j.max_attempts}</td>
      <td class="small">${esc(j.last_error)}</td>
      <td>${j.status === "dead" ? `<button class="btn" data-act="retry-job" data-id="${j.id}">Retry</button>` : ""}</td></tr>`).join("")
      || `<tr><td colspan="6" class="muted">No jobs yet.</td></tr>`}</tbody></table></div>`);
}

// ------------------------------------------------------------------ actions (click delegation)
const reload = () => loadProject(state.tree.id);
const actions = {
  "show-login": () => renderAuth("login"),
  "show-register": () => renderAuth("register"),
  logout: guard(async () => { await api("/auth/logout", { method: "POST" }).catch(() => {}); signOut(); }),
  close: closeModal,
  "close-overlay": (el, e) => { if (e.target === el) closeModal(); },
  "new-project": () => projectForm(null),
  "edit-project": () => projectForm(state.tree),
  "delete-project": guard(async () => {
    if (!confirm("Delete this project and all its stories and tasks?")) return;
    await api(`/projects/${state.tree.id}`, { method: "DELETE" }); closeModal(); location.hash = "#/"; toast("Project deleted");
  }),
  "new-story": storyForm,
  "open-story": (el) => openStoryModal(+el.dataset.id),
  "delete-story": guard(async (el) => {
    if (!confirm("Delete this story and its tasks?")) return;
    await api(`/stories/${el.dataset.id}`, { method: "DELETE" }); closeModal(); await reload(); toast("Story deleted");
  }),
  "delete-task": guard(async (el) => { await api(`/tasks/${el.dataset.id}`, { method: "DELETE" }); await reload(); }),
  "open-reports": guard(openReports),
  "new-report": guard(async () => { await api(`/projects/${state.tree.id}/reports`, { method: "POST" }); await openReports(); }),
  "open-notes": guard(openNotes),
  "read-note": guard(async (el) => { await api(`/notifications/${el.dataset.id}/read`, { method: "POST" }); await openNotes(); refreshBell(); }),
  "open-jobs": guard(openJobs),
  "retry-job": guard(async (el) => { await api(`/jobs/${el.dataset.id}/retry`, { method: "POST" }); toast("Job re-queued"); await openJobs(); }),
};
document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-act]");
  if (el) actions[el.dataset.act]?.(el, e);
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target.matches?.("[data-act=open-story]")) actions["open-story"](e.target);
});

// ------------------------------------------------------------------ forms
const val = (v) => (v === "" ? null : v);
const forms = {
  login: async (f) => { signIn(await api("/auth/login", { method: "POST", body: { email: f.email, password: f.password } })); },
  register: async (f) => { signIn(await api("/auth/register", { method: "POST", body: { ...f, invite_code: val(f.invite_code) } })); },
  "new-project": async (f) => { const p = await api("/projects", { method: "POST", body: f }); closeModal(); location.hash = `#/projects/${p.id}`; },
  "edit-project": async (f) => { await api(`/projects/${state.tree.id}`, { method: "PATCH", body: f }); closeModal(); await reload(); toast("Project saved"); },
  "new-story": async (f) => {
    await api(`/projects/${state.tree.id}/stories`, { method: "POST", body: { ...f, points: f.points === "" ? null : +f.points } });
    closeModal(); await reload(); toast("Story created");
  },
  "edit-story": async (f, form) => {
    await api(`/stories/${form.dataset.id}`, { method: "PATCH", body: { ...f, points: f.points === "" ? null : +f.points } });
    await reload(); toast("Story saved");
  },
  "new-task": async (f, form) => {
    await api(`/stories/${form.dataset.id}/tasks`, { method: "POST", body: { title: f.title, assignee_id: f.assignee_id ? +f.assignee_id : null, due_date: val(f.due_date) } });
    await reload(); toast("Task added");
  },
};
document.addEventListener("submit", async (e) => {
  const form = e.target.closest("[data-form]");
  if (!form) return;
  e.preventDefault();
  const err = $("#auth-err");
  try { await forms[form.dataset.form](Object.fromEntries(new FormData(form)), form); }
  catch (ex) { err ? (err.textContent = ex.message) : toast(ex.message, true); }
});

// inline task edits (status / assignee / due date)
document.addEventListener("change", guard(async (e) => {
  const el = e.target.closest("[data-task]");
  if (!el) return;
  const f = el.dataset.field;
  const v = el.value === "" ? null : f === "assignee_id" ? +el.value : el.value;
  await api(`/tasks/${el.dataset.task}`, { method: "PATCH", body: { [f]: v } });
  await reload();
}));

// drag & drop stories between columns
document.addEventListener("dragstart", (e) => { const c = e.target.closest?.(".story"); if (c) e.dataTransfer.setData("text/plain", c.dataset.id); });
document.addEventListener("dragover", (e) => { const col = e.target.closest?.(".col"); if (col) { e.preventDefault(); col.classList.add("over"); } });
document.addEventListener("dragleave", (e) => e.target.closest?.(".col")?.classList.remove("over"));
document.addEventListener("drop", guard(async (e) => {
  const col = e.target.closest?.(".col");
  if (!col) return;
  e.preventDefault(); col.classList.remove("over");
  const id = e.dataTransfer.getData("text/plain");
  if (id) { await api(`/stories/${id}`, { method: "PATCH", body: { status: col.dataset.col } }); await reload(); }
}));

guard(route)();
