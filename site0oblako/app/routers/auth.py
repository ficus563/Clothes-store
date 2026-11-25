"""Вход через Telegram и локальный dev-вход."""
from __future__ import annotations

import hashlib
import re
import time

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..config import settings
from ..db import get_db
from ..deps import current_user, public_user
from ..security import (
    AuthError,
    check_origin,
    clear_session_cookie,
    client_ip,
    hash_token,
    new_session_token,
    set_session_cookie,
    verify_telegram_login,
)

router = APIRouter(prefix="/api", tags=["auth"])


class DevLogin(BaseModel):
    name: str = Field(min_length=1, max_length=40)


@router.get("/config")
async def public_config() -> dict:
    return {
        "dev_auth": settings.dev_auth,
        "telegram_bot": settings.telegram_bot_username,
        "max_upload_bytes": settings.max_upload_bytes,
        "ai_mock": settings.deepseek_mock,
        "has_shared_key": bool(settings.deepseek_api_key),
    }


async def _open_session(
    db: aiosqlite.Connection,
    request: Request,
    response: Response,
    user_id: int,
) -> None:
    now = int(time.time())
    token = new_session_token()
    await db.execute(
        "INSERT INTO sessions(token_hash,user_id,created_at,expires_at,ip,user_agent)"
        " VALUES(?,?,?,?,?,?)",
        (
            hash_token(token),
            user_id,
            now,
            now + settings.session_ttl_seconds,
            client_ip(request),
            (request.headers.get("user-agent") or "")[:255],
        ),
    )
    await db.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
    await db.commit()
    set_session_cookie(response, token)


@router.post("/auth/telegram")
async def telegram_auth(
    payload: dict,
    request: Request,
    response: Response,
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    check_origin(request)
    try:
        data = verify_telegram_login(payload, settings.telegram_bot_token)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    tg_id = int(data["id"])
    now = int(time.time())
    cursor = await db.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,))
    user = await cursor.fetchone()

    if user is None:
        count = (await (await db.execute("SELECT COUNT(*) FROM users")).fetchone())[0]
        await db.execute(
            "INSERT INTO users(tg_id, username, first_name, last_name, photo_url,"
            " role, storage_quota_bytes, ai_token_limit, created_at, last_seen_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                tg_id,
                data.get("username"),
                data.get("first_name"),
                data.get("last_name"),
                data.get("photo_url"),
                "admin" if count == 0 else "user",
                settings.storage_quota_bytes,
                settings.ai_token_limit,
                now,
                now,
            ),
        )
    else:
        await db.execute(
            "UPDATE users SET username=?, first_name=?, last_name=?, photo_url=?,"
            " last_seen_at=? WHERE id=?",
            (
                data.get("username"),
                data.get("first_name"),
                data.get("last_name"),
                data.get("photo_url"),
                now,
                user["id"],
            ),
        )
    await db.commit()

    cursor = await db.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,))
    user = await cursor.fetchone()
    await _open_session(db, request, response, user["id"])
    return {"ok": True, "user": public_user(user)}


@router.post("/auth/dev")
async def dev_auth(
    body: DevLogin,
    request: Request,
    response: Response,
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    if not settings.dev_auth:
        raise HTTPException(status_code=404, detail="Локальный вход отключён")
    check_origin(request)

    name = " ".join(body.name.split())[:40]
    if not name:
        raise HTTPException(status_code=400, detail="Введите имя")

    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
    tg_id = -int(digest, 16)
    slug = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")[:24] or "guest"
    now = int(time.time())

    cursor = await db.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,))
    user = await cursor.fetchone()
    if user is None:
        count = (await (await db.execute("SELECT COUNT(*) FROM users")).fetchone())[0]
        await db.execute(
            "INSERT INTO users(tg_id, username, first_name, role, storage_quota_bytes,"
            " ai_token_limit, created_at, last_seen_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                tg_id,
                f"dev_{slug}",
                name,
                "admin" if count == 0 else "user",
                settings.storage_quota_bytes,
                settings.ai_token_limit,
                now,
                now,
            ),
        )
        await db.commit()
        cursor = await db.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,))
        user = await cursor.fetchone()

    await _open_session(db, request, response, user["id"])
    return {"ok": True, "user": public_user(user)}


@router.post("/auth/logout")
async def logout(
    request: Request,
    response: Response,
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    token = request.cookies.get(settings.cookie_name)
    if token:
        await db.execute(
            "DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),)
        )
        await db.commit()
    clear_session_cookie(response)
    return {"ok": True}


@router.get("/session")
async def session_info(
    request: Request,
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    """Проверка сессии без 401 — чтобы фронтенд не шумел в консоли."""
    token = request.cookies.get(settings.cookie_name)
    if not token:
        return {"authenticated": False}
    cursor = await db.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id"
        " WHERE s.token_hash = ? AND s.expires_at > ? AND u.is_active = 1",
        (hash_token(token), int(time.time())),
    )
    user = await cursor.fetchone()
    if user is None:
        return {"authenticated": False}
    return {"authenticated": True, "user": public_user(user)}


@router.get("/me")
async def me(
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    now = int(time.time())
    cursor = await db.execute(
        "SELECT"
        " COALESCE(SUM(total_tokens),0) AS spent_total,"
        " COALESCE(SUM(cost_usd_micros),0) AS cost_micros,"
        " COALESCE(SUM(CASE WHEN created_day = date('now')"
        "                  THEN total_tokens END),0) AS spent_today"
        " FROM ai_usage_logs WHERE user_id=? AND status='ok'",
        (user["id"],),
    )
    stats = await cursor.fetchone()

    cursor = await db.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(size_bytes),0) AS used"
        " FROM files WHERE user_id=? AND status='active'",
        (user["id"],),
    )
    storage = await cursor.fetchone()

    spent_total = int(stats["spent_total"])
    limit = int(user["ai_token_limit"])
    remaining = max(limit - spent_total, 0) if limit > 0 else None

    if settings.deepseek_mock:
        key_source = "mock"
    elif user["api_key_enc"]:
        key_source = "user"
    elif settings.deepseek_api_key:
        key_source = "shared"
    else:
        key_source = "none"

    return {
        "user": public_user(user),
        "storage": {
            "used": int(storage["used"]),
            "quota": int(user["storage_quota_bytes"]),
            "files": int(storage["n"]),
        },
        "ai": {
            "spent_total": spent_total,
            "spent_today": int(stats["spent_today"]),
            "limit": limit,
            "remaining": remaining,
            "cost_usd": round(int(stats["cost_micros"]) / 1_000_000, 4),
            "key_source": key_source,
            "key_hint": user["api_key_hint"],
            "has_shared_key": bool(settings.deepseek_api_key),
        },
        "server_time": now,
    }
