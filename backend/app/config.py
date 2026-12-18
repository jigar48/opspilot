"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for OpsPilot backend."""

    model_config = SettingsConfigDict(
        env_prefix="OPSPILOT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["development", "test", "production"] = "development"
    database_url: str = "sqlite+aiosqlite:///./opspilot.db"
    redis_url: str | None = None

    llm_mode: Literal["mock", "hybrid", "live"] = "hybrid"
    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    ollama_base_url: str | None = None

    max_cost_per_run_usd: float = 0.10
    max_tool_calls_per_run: int = 6
    max_retries: int = 2
    confidence_auto_approve: float = 0.85
    circuit_breaker_threshold: int = 3
    circuit_breaker_cooldown_seconds: int = 60
    seed_demo: bool = True

    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
