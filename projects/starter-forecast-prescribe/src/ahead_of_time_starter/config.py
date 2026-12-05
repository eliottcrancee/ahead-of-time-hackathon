"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[4] / ".env")
load_dotenv(override=True)


@dataclass(frozen=True)
class Settings:
    mistral_api_key: str
    mistral_model: str
    timestral_model: str
    timestral_device: str
    clickhouse_mode: str
    chdb_path: Path
    clickhouse_host: str
    clickhouse_port: int
    clickhouse_user: str
    clickhouse_password: str
    clickhouse_database: str
    clickhouse_secure: bool
    langfuse_public_key: str
    langfuse_secret_key: str
    langfuse_base_url: str
    # Read-only ClickHouse identity used by every agent tool (cloud mode).
    agent_clickhouse_user: str = ""
    agent_clickhouse_password: str = ""

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        mistral_api_key=os.getenv("MISTRAL_API_KEY", ""),
        mistral_model=os.getenv("MISTRAL_MODEL", "mistral-large-4"),
        timestral_model=os.getenv("TIMESTRAL_MODEL", "mistralai/Timestral-28M"),
        timestral_device=os.getenv("TIMESTRAL_DEVICE", "cpu"),
        clickhouse_mode=os.getenv("CLICKHOUSE_MODE", "chdb").lower(),
        chdb_path=Path(os.getenv("CHDB_PATH", "./data/chdb")),
        clickhouse_host=os.getenv("CLICKHOUSE_HOST", ""),
        clickhouse_port=int(os.getenv("CLICKHOUSE_PORT", "8443")),
        clickhouse_user=os.getenv("CLICKHOUSE_USER", "default"),
        clickhouse_password=os.getenv("CLICKHOUSE_PASSWORD", ""),
        clickhouse_database=os.getenv("CLICKHOUSE_DATABASE", "default"),
        clickhouse_secure=os.getenv("CLICKHOUSE_SECURE", "true").lower() in {"1", "true", "yes"},
        langfuse_public_key=os.getenv("LANGFUSE_PUBLIC_KEY", ""),
        langfuse_secret_key=os.getenv("LANGFUSE_SECRET_KEY", ""),
        langfuse_base_url=os.getenv("LANGFUSE_BASE_URL", "https://cloud.langfuse.com"),
        agent_clickhouse_user=os.getenv("AGENT_CLICKHOUSE_USER", ""),
        agent_clickhouse_password=os.getenv("AGENT_CLICKHOUSE_PASSWORD", ""),
    )
