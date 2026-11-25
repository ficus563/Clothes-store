"""Авторизация: Telegram Login Widget, сессии, безопасные заголовки."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from urllib.parse import quote

from fastapi import HTTPException, Request

from .config import settings


class AuthError(ValueError):
    pass


def verify_telegram_login(payload: dict, bot_token: str, max_age: int = 3600) -> dict:
    """Проверка подписи Telegram Login Widget (HMAC-SHA256).

    Алгоритм: secret = SHA256(bot_token), строка — отсортированные
    key=value через \\n без поля hash.
    """
    if not bot_token:
        raise AuthError("Telegram-авторизация не настроена")

    data = {k: str(v) for k, v in payload.items() if k != "hash"}
    received = str(payload.get("hash", ""))
    if not received:
        raise AuthError("Отсутствует подпись")

    try:
        auth_date = int(data.get("auth_date", "0") or 0)
    except ValueError as exc:
        raise AuthError("Некорректный auth_date") from exc

    now = int(time.time())
    if auth_date <= 0 or now - auth_date > max_age:
        raise AuthError("Сессия Telegram устарела, попробуйте снова")
    if auth_date > now + 300:
        raise AuthError("Некорректное время подписи")

    check_string = "\n".join(f"{k}={data[k]}" for k in sorted(data))
    secret = hashlib.sha256(bot_token.encode()).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected, received):
        raise AuthError("Неверная подпись Telegram")
    if not data.get("id", "").lstrip("-").isdigit():
        raise AuthError("Некорректный Telegram ID")
    return data


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def set_session_cookie(response, token: str) -> None:
    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response) -> None:
    response.delete_cookie(
        key=settings.cookie_name,
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "")[:64]


def check_origin(request: Request) -> None:
    """Простая CSRF-защита для изменяющих запросов."""
    origin = request.headers.get("origin")
    if not origin:
        return
    allowed = set(settings.origins)
    if origin.rstrip("/") in allowed:
        return
    host = request.headers.get("host", "")
    if origin in {f"http://{host}", f"https://{host}"}:
        return
    raise HTTPException(status_code=403, detail="Запрос с недопустимого источника")


_NAME_SAFE = re.compile(r"[^A-Za-z0-9._ -]+")


def content_disposition(name: str, *, inline: bool = False) -> str:
    fallback = _NAME_SAFE.sub("_", name).strip()[:120] or "download"
    disposition = "inline" if inline else "attachment"
    return f"{disposition}; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"
