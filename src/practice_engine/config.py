"""Settings, read from ``PE_*`` environment variables. The Anthropic key itself is ``ANTHROPIC_API_KEY``."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PE_", env_file=".env", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8100
    # Quick, cheap turns: chat, corrections, word look-ups, line annotations.
    fast_model: str = "claude-haiku-5-5"
    # Content a learner studies from: reading passages and grammar decks.
    writer_model: str = "claude-sonnet-5-5"
    # At most this many requests to Claude at once, so a burst cannot run up the bill.
    max_concurrency: int = 4
    request_timeout_seconds: float = 75.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
