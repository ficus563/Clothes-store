"""Настройки пользователя: свой API-ключ DeepSeek."""
from __future__ import annotations

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..crypto import encrypt_secret, key_hint
from ..db import get_db
from ..deps import current_user
from ..security import check_origin

router = APIRouter(prefix="/api/me", tags=["me"])


class ApiKeyIn(BaseModel):
    key: str


@router.put("/api-key")
async def save_api_key(
    body: ApiKeyIn,
    request: Request,
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    check_origin(request)
    key = body.key.strip()
    if not key.startswith("sk-") or len(key) < 20 or any(ch.isspace() for ch in key):
        raise HTTPException(
            status_code=400,
            detail="Ключ DeepSeek должен начинаться с sk- и содержать не менее 20 символов",
        )

    await db.execute(
        "UPDATE users SET api_key_enc=?, api_key_hint=? WHERE id=?",
        (encrypt_secret(key), key_hint(key), user["id"]),
    )
    await db.commit()
    return {"ok": True, "hint": key_hint(key)}


@router.delete("/api-key")
async def delete_api_key(
    request: Request,
    user: aiosqlite.Row = Depends(current_user),
    db: aiosqlite.Connection = Depends(get_db),
) -> dict:
    check_origin(request)
    await db.execute(
        "UPDATE users SET api_key_enc=NULL, api_key_hint=NULL WHERE id=?",
        (user["id"],),
    )
    await db.commit()
    return {"ok": True}
