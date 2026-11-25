"""Точка входа FastAPI."""
from __future__ import annotations

import logging
import shutil
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from .config import ROOT, settings
from .db import init_db
from .routers import auth, files, me, projects
from .services.generation import recover_stale

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("cloud")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.ensure_dirs()
    await init_db()
    recovered = await recover_stale()
    if recovered:
        logger.info("stale generations marked as failed: %s", recovered)
    logger.info(
        "data=%s mock=%s dev_auth=%s",
        settings.data_dir,
        settings.deepseek_mock,
        settings.dev_auth,
    )
    yield


app = FastAPI(
    title="облако",
    version="1.0.0",
    docs_url="/api/docs" if settings.app_env != "production" else None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if settings.app_env != "production" else None,
    lifespan=lifespan,
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.get("/healthz")
async def healthz() -> dict:
    usage = shutil.disk_usage(settings.data_dir)
    return {
        "ok": True,
        "disk_total": usage.total,
        "disk_free": usage.free,
        "mock": settings.deepseek_mock,
    }


app.include_router(auth.router)
app.include_router(me.router)
app.include_router(files.router)
app.include_router(projects.router)

# Запасной вариант для запуска без Caddy: SERVE_STATIC=true.
if settings.serve_static:
    static_dir = ROOT / "static"
    if static_dir.is_dir():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
