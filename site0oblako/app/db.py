"""SQLite: подключение, инициализация, зависимости FastAPI."""
from __future__ import annotations

from pathlib import Path
from typing import AsyncIterator

import aiosqlite

from .config import settings

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


async def connect() -> aiosqlite.Connection:
    db = await aiosqlite.connect(settings.db_path)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA foreign_keys=ON")
    await db.execute("PRAGMA busy_timeout=10000")
    return db


async def init_db() -> None:
    settings.ensure_dirs()
    async with aiosqlite.connect(settings.db_path) as db:
        await db.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        await db.commit()


async def get_db() -> AsyncIterator[aiosqlite.Connection]:
    db = await connect()
    try:
        yield db
    finally:
        await db.close()
