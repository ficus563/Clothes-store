"""Фоновое выполнение генерации проекта."""
from __future__ import annotations

import asyncio
import logging
import time

import aiosqlite

from ..config import settings
from ..crypto import decrypt_secret
from ..db import connect
from .deepseek import DeepSeekError, Usage, generate_project, mock_project
from .packager import build_project_from_markdown

logger = logging.getLogger("cloud.generation")

_semaphore = asyncio.Semaphore(max(1, settings.max_concurrent_generations))
_tasks: dict[str, asyncio.Task] = {}


async def _fetch(db: aiosqlite.Connection, sql: str, params: tuple):
    cursor = await db.execute(sql, params)
    return await cursor.fetchone()


async def _fail(db: aiosqlite.Connection, project_id: str, message: str) -> None:
    await db.execute(
        "UPDATE temp_projects SET status='failed', error=?, finished_at=? WHERE id=?",
        (message[:500], int(time.time()), project_id),
    )
    await db.commit()


def _resolve_key(user: aiosqlite.Row) -> tuple[str | None, str]:
    if settings.deepseek_mock:
        return None, "mock"
    if user["api_key_enc"]:
        try:
            return decrypt_secret(user["api_key_enc"]), "user"
        except ValueError as exc:
            raise DeepSeekError(str(exc), code="bad_stored_key") from exc
    if settings.deepseek_api_key:
        return settings.deepseek_api_key, "shared"
    raise DeepSeekError(
        "Не задан API-ключ DeepSeek. Добавьте свой в настройках.",
        code="no_key",
    )


async def _log_usage(
    db: aiosqlite.Connection,
    *,
    user_id: int,
    project_id: str,
    key_source: str,
    usage: Usage,
    meta: dict,
    status: str = "ok",
    error_code: str | None = None,
    http_status: int | None = None,
) -> None:
    await db.execute(
        "INSERT INTO ai_usage_logs("
        " user_id, temp_project_id, model, key_source,"
        " prompt_tokens, completion_tokens, total_tokens, cache_hit_tokens,"
        " cost_usd_micros, latency_ms, http_status, status, error_code, created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            user_id,
            project_id,
            "mock" if key_source == "mock" else settings.deepseek_model,
            key_source,
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.total_tokens,
            usage.cache_hit_tokens,
            usage.cost_usd_micros,
            meta.get("latency_ms"),
            http_status,
            status,
            error_code,
            int(time.time()),
        ),
    )
    if status == "ok" and usage.total_tokens:
        await db.execute(
            "UPDATE users SET ai_tokens_used = ai_tokens_used + ? WHERE id = ?",
            (usage.total_tokens, user_id),
        )


async def run_generation(project_id: str) -> None:
    async with _semaphore:
        db = await connect()
        try:
            project = await _fetch(
                db, "SELECT * FROM temp_projects WHERE id = ?", (project_id,)
            )
            if project is None or project["status"] != "pending":
                return

            user = await _fetch(
                db, "SELECT * FROM users WHERE id = ?", (project["user_id"],)
            )
            if user is None:
                await _fail(db, project_id, "Пользователь не найден")
                return

            await db.execute(
                "UPDATE temp_projects SET status='generating', started_at=? WHERE id=?",
                (int(time.time()), project_id),
            )
            await db.commit()

            # Проверка лимита до запроса, чтобы не тратить токены впустую.
            cursor = await db.execute(
                "SELECT COALESCE(SUM(total_tokens),0) FROM ai_usage_logs "
                "WHERE user_id=? AND status='ok'",
                (user["id"],),
            )
            spent = int((await cursor.fetchone())[0])
            estimate = len(project["prompt"]) // 2 + 2500 + settings.deepseek_max_tokens
            limit = int(user["ai_token_limit"])
            if limit > 0 and spent + estimate > limit:
                await _fail(db, project_id, "Лимит ИИ-токенов исчерпан")
                return

            try:
                api_key, key_source = _resolve_key(user)
                if key_source == "mock":
                    markdown, usage, meta = mock_project(project["prompt"])
                else:
                    markdown, usage, meta = await generate_project(
                        api_key or "", project["prompt"]
                    )

                artifact = await asyncio.to_thread(
                    build_project_from_markdown,
                    temp_root=settings.temp_dir,
                    project_id=project_id,
                    markdown=markdown,
                    prompt=project["prompt"],
                )
            except Exception as exc:
                code = getattr(exc, "code", None) or type(exc).__name__
                status = getattr(exc, "status", None)
                zero = Usage(0, 0, 0, 0, 0)
                await _log_usage(
                    db,
                    user_id=user["id"],
                    project_id=project_id,
                    key_source="mock" if settings.deepseek_mock else "shared",
                    usage=zero,
                    meta={},
                    status="error",
                    error_code=code,
                    http_status=status,
                )
                await _fail(db, project_id, str(exc) or "Ошибка генерации")
                logger.warning("generation %s failed: %s", project_id, exc)
                return

            await db.execute(
                "UPDATE temp_projects SET status='ready', dir_path=?, zip_path=?,"
                " zip_size_bytes=?, file_count=?, model=?, finished_at=?, error=NULL"
                " WHERE id=?",
                (
                    project_id,
                    f"{project_id}.zip",
                    artifact.zip_bytes,
                    artifact.file_count,
                    "mock" if key_source == "mock" else settings.deepseek_model,
                    int(time.time()),
                    project_id,
                ),
            )
            await _log_usage(
                db,
                user_id=user["id"],
                project_id=project_id,
                key_source=key_source,
                usage=usage,
                meta=meta,
            )
            await db.commit()
            logger.info(
                "generation %s ready: %s files, %s bytes",
                project_id,
                artifact.file_count,
                artifact.zip_bytes,
            )
        except Exception:
            logger.exception("generation %s crashed", project_id)
            try:
                await _fail(db, project_id, "Внутренняя ошибка генератора")
            except Exception:
                pass
        finally:
            await db.close()


def spawn(project_id: str) -> None:
    """Запускает генерацию в фоне, не теряя ссылку на задачу."""
    task = asyncio.create_task(run_generation(project_id))
    _tasks[project_id] = task

    def _done(finished: asyncio.Task) -> None:
        _tasks.pop(project_id, None)
        if not finished.cancelled() and finished.exception():
            logger.error("task %s: %s", project_id, finished.exception())

    task.add_done_callback(_done)


async def recover_stale(max_age_seconds: int = 7200) -> int:
    """Помечает задания, зависшие после рестарта сервиса."""
    db = await connect()
    try:
        cursor = await db.execute(
            "UPDATE temp_projects SET status='failed', finished_at=?,"
            " error=COALESCE(error,'generation timeout / server restart')"
            " WHERE status IN ('pending','generating') AND created_at < ?",
            (int(time.time()), int(time.time()) - max_age_seconds),
        )
        await db.commit()
        return cursor.rowcount
    finally:
        await db.close()
