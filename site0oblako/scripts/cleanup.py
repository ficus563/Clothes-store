#!/usr/bin/env python3
"""Обслуживание диска личного облака.

Запускается systemd-таймером (или cron) каждые 5 минут.

1. 'pending'/'generating' старше 2 ч -> failed (сервер перезапускался).
2. temp_projects с expires_at <= now -> удалить zip и каталог.
3. Осиротевшие каталоги/архивы в TEMP_ROOT -> удалить (старше 1 ч).
4. Брошенные .part в uploads/ старше 6 ч -> удалить.
5. Диск >= 85% -> алерт админу; >= 95% и ALLOW_USER_EVICTION=1 ->
   LRU-удаление пользовательских файлов старше 7 дней.

Только stdlib: можно запускать системным python3.
"""
from __future__ import annotations

import argparse
import fcntl
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent

BASE = Path(os.environ.get("CLOUD_DATA_DIR", str(ROOT / "data"))).resolve()
DB_PATH = Path(os.environ.get("CLOUD_DB_PATH", str(BASE / "app.db")))
TEMP_ROOT = Path(os.environ.get("CLOUD_TEMP_DIR", str(BASE / "temp_projects"))).resolve()
FILES_ROOT = Path(os.environ.get("CLOUD_FILES_DIR", str(BASE / "files"))).resolve()
UPLOAD_ROOT = Path(os.environ.get("CLOUD_UPLOAD_DIR", str(BASE / "uploads"))).resolve()
LOCK_PATH = Path(os.environ.get("CLOUD_CLEANUP_LOCK", str(BASE / ".cleanup.lock")))

WATERMARK = float(os.environ.get("DISK_WATERMARK", "0.85"))
HARD_WATERMARK = float(os.environ.get("DISK_HARD_WATERMARK", "0.95"))
STALE_JOB_SECONDS = 2 * 3600
ORPHAN_GRACE_SECONDS = 3600
PART_GRACE_SECONDS = 6 * 3600
ALLOW_USER_EVICTION = os.environ.get("ALLOW_USER_EVICTION", "0") == "1"
EVICT_MIN_AGE_SECONDS = int(os.environ.get("EVICT_MIN_AGE_DAYS", "7")) * 86400
ALERT_COOLDOWN_SECONDS = 6 * 3600
RESERVE_BYTES = int(os.environ.get("DISK_RESERVE_BYTES", str(512 * 1024 * 1024)))

DRY_RUN = False


def log(message: str) -> None:
    print(f"[cleanup] {message}", flush=True)


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def is_within(root: Path, path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root)
    except OSError:
        return False


def _force_remove_onexc(func, path, _exc) -> None:
    try:
        os.chmod(path, 0o700)
        func(path)
    except OSError as exc:
        log(f"не удалось удалить {path}: {exc}")


def _force_remove_onerror(func, path, _exc_info) -> None:
    _force_remove_onexc(func, path, None)


def safe_remove(root: Path, raw: str | None) -> bool:
    """Удаляет файл/каталог, только если он реально внутри root."""
    if not raw:
        return True
    path = Path(raw)
    if not path.is_absolute():
        path = root / path
    if not is_within(root, path):
        log(f"ОТКАЗ: путь вне {root}: {path}")
        return False

    if DRY_RUN:
        log(f"DRY: удалил бы {path}")
        return True

    try:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.is_dir():
            try:
                shutil.rmtree(path, onexc=_force_remove_onexc)
            except TypeError:
                shutil.rmtree(path, onerror=_force_remove_onerror)
    except FileNotFoundError:
        return True
    except OSError as exc:
        log(f"ошибка удаления {path}: {exc}")
        return False
    return True


def mark_stale_jobs(conn: sqlite3.Connection, now: int) -> int:
    cursor = conn.execute(
        "SELECT COUNT(*) FROM temp_projects"
        " WHERE status IN ('pending','generating') AND created_at < ?",
        (now - STALE_JOB_SECONDS,),
    )
    count = int(cursor.fetchone()[0])
    if count and not DRY_RUN:
        conn.execute(
            "UPDATE temp_projects SET status='failed', finished_at=?,"
            " error=COALESCE(error,'generation timeout / server restart')"
            " WHERE status IN ('pending','generating') AND created_at < ?",
            (now, now - STALE_JOB_SECONDS),
        )
    return count


def purge_expired(conn: sqlite3.Connection, now: int) -> int:
    rows = conn.execute(
        "SELECT id, dir_path, zip_path FROM temp_projects"
        " WHERE status IN ('ready','failed','expired') AND expires_at <= ?"
        " ORDER BY expires_at LIMIT 500",
        (now,),
    ).fetchall()

    deleted = 0
    for row in rows:
        ok = safe_remove(TEMP_ROOT, row["zip_path"]) & safe_remove(TEMP_ROOT, row["dir_path"])
        if ok:
            if not DRY_RUN:
                conn.execute(
                    "UPDATE temp_projects SET status='deleted', deleted_at=? WHERE id=?",
                    (now, row["id"]),
                )
            deleted += 1
    return deleted


def purge_orphans(conn: sqlite3.Connection, now: int) -> int:
    known = {row[0] for row in conn.execute("SELECT id FROM temp_projects")}
    removed = 0
    for entry in TEMP_ROOT.iterdir():
        if entry.name.startswith("."):
            continue
        project_id = entry.name.split(".", 1)[0]
        if project_id in known:
            continue
        try:
            age = now - int(entry.lstat().st_mtime)
        except OSError:
            continue
        if age < ORPHAN_GRACE_SECONDS:
            continue
        if safe_remove(TEMP_ROOT, entry.name):
            removed += 1
    return removed


def purge_partials(now: int) -> int:
    if not UPLOAD_ROOT.is_dir():
        return 0
    removed = 0
    for entry in UPLOAD_ROOT.glob("*.part"):
        try:
            if now - int(entry.lstat().st_mtime) < PART_GRACE_SECONDS:
                continue
        except OSError:
            continue
        if safe_remove(UPLOAD_ROOT, entry.name):
            removed += 1
    return removed


def disk_state() -> tuple[int, int, int, float]:
    probe = BASE if BASE.exists() else Path("/")
    usage = shutil.disk_usage(probe)
    ratio = usage.used / usage.total if usage.total else 0.0
    return usage.total, usage.used, usage.free, ratio


def evict_oldest_files(conn: sqlite3.Connection, now: int, target_free: int) -> int:
    """LRU-эвикция пользовательских файлов. Только при явном opt-in."""
    if not FILES_ROOT.is_dir():
        return 0
    rows = conn.execute(
        "SELECT id, user_id, stored_path, size_bytes FROM files"
        " WHERE status='active' AND created_at < ?"
        " ORDER BY created_at ASC LIMIT 2000",
        (now - EVICT_MIN_AGE_SECONDS,),
    ).fetchall()

    freed = 0
    for row in rows:
        if freed >= target_free:
            break
        if not safe_remove(FILES_ROOT, row["stored_path"]):
            continue
        if not DRY_RUN:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE files SET status='deleted', deleted_at=? WHERE id=?",
                    (now, row["id"]),
                )
                conn.execute(
                    "UPDATE users SET storage_used_bytes=MAX(0, storage_used_bytes-?)"
                    " WHERE id=?",
                    (row["size_bytes"], row["user_id"]),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        freed += int(row["size_bytes"])
    return freed


def notify(conn: sqlite3.Connection, text: str, now: int) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("ADMIN_TG_ID")
    if not token or not chat_id or DRY_RUN:
        log(f"ALERT: {text}")
        return

    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key='last_disk_alert'"
        ).fetchone()
        if row and now - int(row[0]) < ALERT_COOLDOWN_SECONDS:
            return
    except sqlite3.Error:
        pass

    try:
        body = urlencode({
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": "true",
        }).encode()
        urlopen(
            Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body),
            timeout=10,
        ).read()
    except Exception as exc:
        log(f"Telegram-алерт не отправлен: {exc}")
        return

    conn.execute(
        "INSERT INTO meta(key,value) VALUES('last_disk_alert',?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(now),),
    )


def main() -> int:
    global DRY_RUN

    parser = argparse.ArgumentParser(description="Очистка временных проектов и диска")
    parser.add_argument("--dry-run", action="store_true", help="только показать действия")
    args = parser.parse_args()
    DRY_RUN = args.dry_run

    TEMP_ROOT.mkdir(parents=True, exist_ok=True)
    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)

    with open(LOCK_PATH, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("уже выполняется другой экземпляр, выходим")
            return 0

        if not DB_PATH.exists():
            log(f"БД не найдена: {DB_PATH}")
            return 1

        conn = connect()
        try:
            now = int(time.time())

            stale = mark_stale_jobs(conn, now)
            expired = purge_expired(conn, now)
            orphans = purge_orphans(conn, now)
            partials = purge_partials(now)

            total, _used, free, ratio = disk_state()
            evicted = 0
            if ratio >= HARD_WATERMARK and ALLOW_USER_EVICTION:
                target_free = int(total * 0.75) - free
                if target_free > 0:
                    evicted = evict_oldest_files(conn, now, target_free)

            if not DRY_RUN:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("PRAGMA incremental_vacuum(256)")

            total, _used, free, ratio = disk_state()
            log(
                f"stale={stale} expired={expired} orphans={orphans} "
                f"partials={partials} evicted={evicted} "
                f"disk={ratio:.1%} free={free / 2**30:.2f}GiB"
                f"{' (dry-run)' if DRY_RUN else ''}"
            )

            if ratio >= WATERMARK or free < RESERVE_BYTES:
                notify(
                    conn,
                    f"cloud.distrohub.space: диск занят {ratio:.1%}, "
                    f"свободно {free / 2**30:.2f} GiB. "
                    f"Удалено temp-проектов: {expired + orphans}, файлов: {evicted}.",
                    now,
                )
            return 0
        finally:
            conn.close()


if __name__ == "__main__":
    sys.exit(main())
