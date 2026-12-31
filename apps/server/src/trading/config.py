"""应用配置。所有环境变量均带默认值，便于本地开发与测试。"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TRADING_", env_file=".env", extra="ignore")

    app_name: str = "trading-system"
    environment: str = "development"  # development / research / production
    database_url: str = "postgresql+psycopg://trading:trading@127.0.0.1:55432/trading"
    session_ttl_seconds: int = 12 * 3600
    cookie_secure: bool = False
    cookie_name: str = "trading_session"
    csrf_header: str = "X-CSRF-Token"
    data_dir: Path = Path(os.environ.get("TRADING_DATA_DIR", "/tmp/trading-data"))
    events_retention: int = 5000
    job_lease_seconds: int = 60
    live_enabled: bool = False
    live_credential_dir: Path = Path(os.environ.get("TRADING_LIVE_CREDENTIAL_DIR", "/run/secrets/trading-live"))
    live_heartbeat_max_age_seconds: int = 60
    live_writer_lease_seconds: int = 30
    allow_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    service_name: str = "api"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings() -> None:
    get_settings.cache_clear()
