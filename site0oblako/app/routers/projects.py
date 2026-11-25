"""Генератор проектов: постановка задачи, статус, скачивание, удаление."""
from __future__ import annotations

import shutil
import time
from uuid import uuid4

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..config import settings
from ..db import get_db
from ..deps import current_user
from ..security import check_origin, content_disposition
from ..services.generation import spawn

router = APIRouter(prefix="/api/projects", tags=["projects"])


class ProjectIn(BaseModel):
    prompt: str = Field(min_length=10, max_length=4000)


def _serialize(row: aiosqlite.Row) -> dict:
    now = int(time.time())
    return {
        "id": row["id"],
        "title": row["title"],
        "prompt": row["prompt"],
        "status": row["status"],
        "file_count": row["file_count"],
        "zip_size": row["zip_size_bytes"],
        "error": row["error"],
        "model": row["model"],
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
        "expires_at": row["expires_at"],
        "seconds_left": max(int(row["expires_at"]) - now, 0),
        "download_url": (
            f"/api/projects/{row['id']}/download"
            if row["status"] == "ready" and int(row["expires_at"]) > now
            else None
        ),
    }


async def _ai_ready(db: aiosqlite.Connection, user: aiosqlite.Row) -> None:
    if settings.deepseek_mock:
        return
    if not user["api_key_enc"] and not settings.deepseek_api_key:
        raise HTTPException(
            status_code=400,
            detail="Добавьте свой API-ключ DeepSeek в настройках",
        )

    cursor = await db.execute(
        "SELECT COALESCE(SUM(total_tokens),0) FROM ai_usage_logs"
        " WHERE user_id=? AND status='ok'",
        (user["id"],),
    )
    spent = int((await cursor.fetchone())[0])
    limit = int(user["ai_token_limit"])
    if limit > 0 and spent + 2500 + settings.deepseek_max_tokens > limit:
        raise HTTPException(status_code=402, detail="Лимит ИИ-токенов исчерпан")


async def _create(
    db: aiosqlite.Connection, user: aiosqlite.Row, prompt: str
) -> str:
    await _ai_ready(db, user)
    if shutil.disk_usage(settings.data_dir).free < 256 * 1024 * 1024:
        raise HTTPException(status_code=507, detail="На сервере недостаточно места")

    project_id = uuid4().hex
    now = int(time.time())
    title = " ".join(prompt.split())[:70]
    await db.execute(
        "INSERT INTO temp_projects(id,user_id,title,prompt,status,created_at,expires_at)"
        " VALUES(?,?,?,?, 'pending', ?, ?)",
        (project_id, user["id"], title, prompt, now, now + settings.temp_ttl_seconds),
    )
    await db.commit()
    spawn(project_id)
    return project_id


@router.post("", status_code=202)
async def create_project(
    body: ProjectIn,
    request: Request,
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    check_origin(request)
    prompt = body.prompt.strip()
    if len(prompt) < 10:
        raise HTTPException(status_code=400, detail="Опишите задачу подробнее")
    project_id = await _create(db, user, prompt)
    return {"id": project_id, "status": "pending"}


@router.get("")
async def list_projects(
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    cursor = await db.execute(
        "SELECT * FROM temp_projects WHERE user_id=? AND status != 'deleted'"
        " ORDER BY created_at DESC LIMIT 50",
        (user["id"],),
    )
    rows = await cursor.fetchall()
    return {"items": [_serialize(row) for row in rows]}


@router.get("/{project_id}")
async def get_project(
    project_id: str,
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    cursor = await db.execute(
        "SELECT * FROM temp_projects WHERE id=? AND user_id=?",
        (project_id, user["id"]),
    )
    row = await cursor.fetchone()
    if row is None or row["status"] == "deleted":
        raise HTTPException(status_code=404, detail="Проект не найден")
    return _serialize(row)


@router.get("/{project_id}/download")
async def download_project(
    project_id: str,
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> FileResponse:
    cursor = await db.execute(
        "SELECT * FROM temp_projects WHERE id=? AND user_id=?",
        (project_id, user["id"]),
    )
    row = await cursor.fetchone()
    if row is None or row["status"] == "deleted":
        raise HTTPException(status_code=404, detail="Проект не найден")
    if int(row["expires_at"]) <= int(time.time()):
        raise HTTPException(status_code=410, detail="Срок хранения истёк")
    if row["status"] != "ready":
        raise HTTPException(status_code=409, detail="Проект ещё не готов")

    root = settings.temp_dir.resolve()
    path = (settings.temp_dir / (row["zip_path"] or "")).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(status_code=410, detail="Архив уже удалён")

    name = f"{row['title'] or 'project'}.zip"
    return FileResponse(
        path,
        media_type="application/zip",
        headers={
            "Content-Disposition": content_disposition(name),
            "X-Content-Type-Options": "nosniff",
        },
    )


def _remove_artifacts(row: aiosqlite.Row) -> None:
    root = settings.temp_dir.resolve()
    for raw in (row["zip_path"], row["dir_path"]):
        if not raw:
            continue
        path = (settings.temp_dir / raw).resolve()
        if not path.is_relative_to(root):
            continue
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)


@router.delete("/{project_id}")
async def delete_project(
    project_id: str,
    request: Request,
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    check_origin(request)
    cursor = await db.execute(
        "SELECT * FROM temp_projects WHERE id=? AND user_id=?",
        (project_id, user["id"]),
    )
    row = await cursor.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Проект не найден")

    _remove_artifacts(row)
    await db.execute(
        "UPDATE temp_projects SET status='deleted', deleted_at=? WHERE id=?",
        (int(time.time()), project_id),
    )
    await db.commit()
    return {"ok": True}


@router.post("/{project_id}/retry", status_code=202)
async def retry_project(
    project_id: str,
    request: Request,
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    check_origin(request)
    cursor = await db.execute(
        "SELECT prompt FROM temp_projects WHERE id=? AND user_id=?",
        (project_id, user["id"]),
    )
    row = await cursor.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Проект не найден")
    new_id = await _create(db, user, row["prompt"])
    return {"id": new_id, "status": "pending"}
