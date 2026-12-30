"""Application settings, read only from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every field maps to a ``FALLINBRAIN_*`` variable."""

    model_config = SettingsConfigDict(env_prefix="FALLINBRAIN_", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    database_url: str = "postgresql+psycopg://fallinbrain:fallinbrain@localhost:5432/fallinbrain"
    public_url: str = "http://localhost:8000"
    """Where clients reach this server, e.g. https://brain.example.com (no trailing slash)."""


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance."""
    return Settings()
