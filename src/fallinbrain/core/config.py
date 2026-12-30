"""Application settings, read only from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every field maps to a ``FALLINBRAIN_*`` variable."""

    model_config = SettingsConfigDict(env_prefix="FALLINBRAIN_", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    database_url: str = "postgresql+psycopg://fallinbrain:fallinbrain@localhost:5432/fallinbrain"
    public_url: str = "http://localhost:8000"
    """Where clients reach this server, e.g. https://brain.example.com (no trailing slash)."""
    version: str | None = None
    """Release version reported by /healthz (the container image sets it)."""
    oauth_redirect_hosts: str = "claude.ai,claude.com,localhost,127.0.0.1"
    """Comma-separated hosts OAuth clients may redirect to (loopback may use plain HTTP)."""
    embeddings: Literal["fastembed", "none"] = "fastembed"
    """``none`` turns off vector search and dedupe (full-text search only)."""
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_cache_dir: str | None = None
    """Where fastembed keeps the model files; defaults to a temporary folder."""
    dedupe_duplicate: float = Field(default=0.95, ge=0, le=1)
    """Similarity at or above which a memory adding no new word is a duplicate."""
    dedupe_supersede: float = Field(default=0.82, ge=0, le=1)
    """Similarity at or above which a new memory of the same kind replaces an older one."""


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance."""
    return Settings()
