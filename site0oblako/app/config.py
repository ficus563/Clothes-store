"""Конфигурация приложения.

Все значения читаются из окружения и/или .env. Пути по умолчанию
привязаны к корню репозитория, поэтому проект работает и локально,
и на VPS без правок кода.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- общее ---
    app_env: str = "development"
    public_base_url: str = "http://localhost:8080"
    allowed_origins: str = "http://localhost:8080,http://127.0.0.1:8080"
    serve_static: bool = False
    cookie_name: str = "cloud_sid"
    cookie_secure: bool = False
    session_ttl_seconds: int = 30 * 24 * 3600

    # --- Telegram ---
    telegram_bot_token: str = ""
    telegram_bot_username: str = ""
    admin_tg_id: str = ""
    dev_auth: bool = True

    # --- данные ---
    data_dir: Path = ROOT / "data"
    max_upload_bytes: int = 400 * 1024 * 1024
    storage_quota_bytes: int = 5 * 1024 * 1024 * 1024
    global_storage_cap_bytes: int = 6 * 1024 * 1024 * 1024
    disk_reserve_bytes: int = 512 * 1024 * 1024
    temp_ttl_seconds: int = 24 * 3600

    # --- ИИ ---
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"
    deepseek_max_tokens: int = 8000
    deepseek_timeout: float = 300.0
    deepseek_mock: bool = False
    ai_token_limit: int = 2_000_000
    max_concurrent_generations: int = 1
    ai_price_input_miss: float = 0.27
    ai_price_input_hit: float = 0.07
    ai_price_output: float = 1.10

    # --- шифрование пользовательских ключей ---
    app_encryption_key: str = ""

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def temp_dir(self) -> Path:
        return self.data_dir / "temp_projects"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.allowed_origins.split(",") if o.strip()]

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.files_dir, self.uploads_dir, self.temp_dir):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
