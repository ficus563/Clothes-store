"""Общие зависимости FastAPI."""
from __future__ import annotations

import time

import aiosqlite
from fastapi import Depends, HTTPException, Request

from .config import settings
from .db import get_db
from .security import hash_token


async def current_user(
    request: Request,
    db: aiosqlite.Connection = Depends(get_db),
) -> aiosqlite.Row:
    token = request.cookies.get(settings.cookie_name)
    if not token:
        raise HTTPException(status_code=401, detail="Требуется вход")

    now = int(time.time())
    cursor = await db.execute(
        "SELECT u.* FROM sessions s "
        "JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND s.expires_at > ? AND u.is_active = 1",
        (hash_token(token), now),
    )
    user = await cursor.fetchone()
    if user is None:
        raise HTTPException(status_code=401, detail="Сессия истекла")

    if not user["last_seen_at"] or now - user["last_seen_at"] > 300:
        await db.execute("UPDATE users SET last_seen_at = ? WHERE id = ?", (now, user["id"]))
        await db.commit()

    return user


def public_user(user: aiosqlite.Row) -> dict:
    name = user["first_name"] or user["username"] or f"ID {user['tg_id']}"
    return {
        "id": user["id"],
        "tg_id": user["tg_id"],
        "username": user["username"],
        "name": name,
        "photo_url": user["photo_url"],
        "role": user["role"],
    }
