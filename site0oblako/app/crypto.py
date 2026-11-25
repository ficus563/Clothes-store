"""Шифрование пользовательских API-ключей (Fernet / AES-128-CBC + HMAC).

Ключ берётся из APP_ENCRYPTION_KEY. Если переменная пуста (локальная
разработка), ключ генерируется один раз и сохраняется в data/.fernet_key
с правами 0600.
"""
from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken

from .config import settings

_cached: Fernet | None = None


def _load_fernet() -> Fernet:
    global _cached
    if _cached is not None:
        return _cached

    if settings.app_encryption_key:
        key = settings.app_encryption_key.encode()
    else:
        path = settings.data_dir / ".fernet_key"
        if path.exists():
            key = path.read_bytes().strip()
        else:
            settings.data_dir.mkdir(parents=True, exist_ok=True)
            key = Fernet.generate_key()
            path.write_bytes(key)
            os.chmod(path, 0o600)
    _cached = Fernet(key)
    return _cached


def encrypt_secret(raw: str) -> bytes:
    return _load_fernet().encrypt(raw.encode("utf-8"))


def decrypt_secret(blob: bytes) -> str:
    try:
        return _load_fernet().decrypt(blob).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Не удалось расшифровать сохранённый ключ") from exc


def key_hint(raw: str) -> str:
    raw = raw.strip()
    return f"…{raw[-4:]}" if len(raw) >= 8 else "…"
