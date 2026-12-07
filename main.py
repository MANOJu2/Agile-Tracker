import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles

from .db import init_db
from .jobs import Worker
from .routes import router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    worker = None
    if os.environ.get("WORKER_ENABLED", "1") == "1":  # tests drive the worker manually
        worker = Worker()
        worker.start()
    yield
    if worker:
        worker.stop()


app = FastAPI(
    title="Agile Tracker API",
    version="1.0.0",
    description="Project -> User Story -> Task tracking for small teams. Authenticate via "
                "POST /api/auth/login and send `Authorization: Bearer <token>`.",
    lifespan=lifespan,
)


@app.middleware("http")
async def transaction_middleware(request: Request, call_next):
    """Commit on success (<400), roll back on error responses/exceptions, always close."""
    try:
        response = await call_next(request)
    except Exception:
        await _finish(request, ok=False)
        raise
    await _finish(request, ok=response.status_code < 400)
    return response


async def _finish(request: Request, ok: bool) -> None:
    conn = getattr(request.state, "db", None)
    if conn is None:
        return
    try:
        await run_in_threadpool(conn.commit if ok else conn.rollback)
    finally:
        await run_in_threadpool(conn.close)


app.include_router(router)
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")  # SPA; must be last
