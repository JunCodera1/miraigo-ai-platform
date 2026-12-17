"""Settings, read from ``PE_*`` environment variables. The Anthropic key is ``ANTHROPIC_API_KEY``, the Gemini key ``GEMINI_API_KEY``."""

from __future__ import annotations

from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PE_", env_file=".env", extra="ignore")

    # Which model family answers: "claude" (ANTHROPIC_API_KEY) or "gemini" (GEMINI_API_KEY).
    provider: str = "claude"
    host: str = "127.0.0.1"
    port: int = 8100
    # Quick, cheap turns: chat, corrections, word look-ups, line annotations.
    fast_model: str = "claude-haiku-5-5"
    # Content a learner studies from: reading passages and grammar decks.
    writer_model: str = "claude-sonnet-5-5"
    # At most this many requests to Claude at once, so a burst cannot run up the bill.
    max_concurrency: int = 4
    request_timeout_seconds: float = 75.0

    @model_validator(mode="after")
    def gemini_defaults(self) -> Settings:
        """With ``PE_PROVIDER=gemini`` the Claude model names make no sense, so fall back to Gemini ones."""
        if self.provider == "gemini":
            if self.fast_model.startswith("claude"):
                self.fast_model = "gemini-2.5-flash"
            if self.writer_model.startswith("claude"):
                self.writer_model = "gemini-2.5-flash"
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
