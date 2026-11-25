"""Файлы: загрузка, список, скачивание, предпросмотр, удаление."""
from __future__ import annotations

import hashlib
import mimetypes
import os
import re
import shutil
import time
from pathlib import Path
from uuid import uuid4

import aiosqlite
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response

from ..config import settings
from ..db import get_db
from ..deps import current_user
from ..security import check_origin, content_disposition

router = APIRouter(prefix="/api/files", tags=["files"])

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
TEXT_EXT = {
    ".txt", ".md", ".py", ".js", ".ts", ".jsx", ".tsx", ".json", ".yaml",
    ".yml", ".html", ".css", ".scss", ".sh", ".bash", ".sql", ".go", ".rs",
    ".java", ".php", ".toml", ".ini", ".cfg", ".conf", ".env", ".log",
    ".csv", ".xml", ".svg", ".c", ".cpp", ".h", ".dockerfile", ".gitignore",
}
ARCHIVE_EXT = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"}


def _safe_ext(name: str) -> str:
    ext = Path(name).suffix.lower()
    return ext if re.fullmatch(r"\.[a-z0-9]{1,10}", ext) else ""


def _kind(name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in TEXT_EXT:
        return "text"
    if ext in ARCHIVE_EXT:
        return "archive"
    return "other"


def _serialize(row: aiosqlite.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["original_name"],
        "size": row["size_bytes"],
        "mime": row["mime"],
        "created_at": row["created_at"],
        "kind": _kind(row["original_name"]),
        "previewable": _kind(row["original_name"]) in ("image", "text"),
    }


@router.get("")
async def list_files(
    q: str = Query(default="", max_length=120),
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    sql = (
        "SELECT * FROM files WHERE user_id=? AND status='active'"
    )
    params: list = [user["id"]]
    if q.strip():
        sql += " AND original_name LIKE ? ESCAPE '\\'"
        escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.append(f"%{escaped}%")
    sql += " ORDER BY created_at DESC LIMIT 300"

    cursor = await db.execute(sql, tuple(params))
    rows = await cursor.fetchall()
    return {"items": [_serialize(row) for row in rows]}


@router.post("", status_code=201)
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    check_origin(request)
    if not file.filename:
        raise HTTPException(status_code=400, detail="Нет имени файла")

    if file.size is not None and file.size > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="Файл больше 400 МБ")

    free = shutil.disk_usage(settings.files_dir).free
    if free < settings.disk_reserve_bytes + (file.size or 0):
        raise HTTPException(status_code=507, detail="На сервере недостаточно места")

    file_id = uuid4().hex
    rel_dir = str(user["id"])
    target_dir = settings.files_dir / rel_dir
    target_dir.mkdir(parents=True, exist_ok=True, mode=0o750)
    stored_rel = f"{rel_dir}/{file_id}{_safe_ext(file.filename)}"
    part = settings.uploads_dir / f"{file_id}.part"
    final = settings.files_dir / stored_rel

    size = 0
    digest = hashlib.sha256()
    try:
        with part.open("xb") as handle:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise HTTPException(status_code=413, detail="Файл больше 400 МБ")
                if size > user["storage_quota_bytes"] - user["storage_used_bytes"]:
                    raise HTTPException(status_code=413, detail="Квота исчерпана")
                digest.update(chunk)
                handle.write(chunk)

        if size == 0:
            raise HTTPException(status_code=400, detail="Пустой файл")

        cursor = await db.execute(
            "SELECT COALESCE(SUM(storage_used_bytes),0) FROM users"
        )
        global_used = int((await cursor.fetchone())[0])
        if global_used + size > settings.global_storage_cap_bytes:
            raise HTTPException(
                status_code=507, detail="Общее хранилище заполнено"
            )

        if shutil.disk_usage(settings.files_dir).free - size < settings.disk_reserve_bytes:
            raise HTTPException(status_code=507, detail="На сервере недостаточно места")

        os.replace(part, final)
        try:
            cursor = await db.execute(
                "UPDATE users SET storage_used_bytes = storage_used_bytes + ?"
                " WHERE id = ? AND storage_used_bytes + ? <= storage_quota_bytes",
                (size, user["id"], size),
            )
            if cursor.rowcount != 1:
                raise HTTPException(status_code=413, detail="Квота исчерпана")

            await db.execute(
                "INSERT INTO files(id,user_id,original_name,stored_path,size_bytes,"
                " sha256,mime,status,created_at)"
                " VALUES(?,?,?,?,?,?,?, 'active', ?)",
                (
                    file_id,
                    user["id"],
                    file.filename[:255],
                    stored_rel,
                    size,
                    digest.hexdigest(),
                    file.content_type,
                    int(time.time()),
                ),
            )
            await db.commit()
        except BaseException:
            await db.rollback()
            final.unlink(missing_ok=True)
            raise

        cursor = await db.execute("SELECT * FROM files WHERE id = ?", (file_id,))
        row = await cursor.fetchone()
        return _serialize(row)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


async def _owned_file(
    file_id: str, user: aiosqlite.Row, db: aiosqlite.Connection
) -> aiosqlite.Row:
    cursor = await db.execute(
        "SELECT * FROM files WHERE id=? AND user_id=? AND status='active'",
        (file_id, user["id"]),
    )
    row = await cursor.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Файл не найден")
    return row


def _physical_path(stored_path: str) -> Path:
    root = settings.files_dir.resolve()
    path = (settings.files_dir / stored_path).resolve()
    if not path.is_relative_to(root):
        raise HTTPException(status_code=400, detail="Некорректный путь")
    return path


@router.get("/{file_id}/download")
async def download_file(
    file_id: str,
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> FileResponse:
    row = await _owned_file(file_id, user, db)
    path = _physical_path(row["stored_path"])
    if not path.is_file():
        raise HTTPException(status_code=410, detail="Файл удалён с сервера")
    return FileResponse(
        path,
        media_type=row["mime"] or "application/octet-stream",
        headers={
            "Content-Disposition": content_disposition(row["original_name"]),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{file_id}/preview")
async def preview_file(
    file_id: str,
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> Response:
    row = await _owned_file(file_id, user, db)
    path = _physical_path(row["stored_path"])
    if not path.is_file():
        raise HTTPException(status_code=410, detail="Файл удалён с сервера")

    kind = _kind(row["original_name"])
    if kind == "image":
        mime = mimetypes.guess_type(row["original_name"])[0] or "application/octet-stream"
        return FileResponse(
            path,
            media_type=mime,
            headers={
                "Content-Disposition": content_disposition(row["original_name"], inline=True),
                "X-Content-Type-Options": "nosniff",
            },
        )

    if kind == "text":
        data = path.read_bytes()[: 256 * 1024]
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(
                status_code=415, detail="Файл не является текстом UTF-8"
            ) from exc
        return Response(
            content=text,
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": content_disposition(row["original_name"], inline=True),
                "X-Content-Type-Options": "nosniff",
            },
        )

    raise HTTPException(status_code=415, detail="Предпросмотр недоступен")


@router.delete("/{file_id}")
async def delete_file(
    file_id: str,
    request: Request,
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    check_origin(request)
    row = await _owned_file(file_id, user, db)

    path = _physical_path(row["stored_path"])
    path.unlink(missing_ok=True)

    await db.execute(
        "UPDATE files SET status='deleted', deleted_at=? WHERE id=?",
        (int(time.time()), file_id),
    )
    await db.execute(
        "UPDATE users SET storage_used_bytes = MAX(0, storage_used_bytes - ?)"
        " WHERE id=?",
        (row["size_bytes"], user["id"]),
    )
    await db.commit()
    return {"ok": True}
