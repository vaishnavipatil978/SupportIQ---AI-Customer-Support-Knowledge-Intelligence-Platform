"""Application configuration, loaded exclusively from environment variables.

Secrets have no defaults: the application refuses to start without them, so a
missing JWT_SECRET cannot silently fall back to an insecure value.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "SupportIQ"
    app_version: str = "0.1.0"
    app_env: Literal["development", "test", "production"] = "development"

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = True

    jwt_secret: SecretStr = Field(min_length=32)

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    database_url: str = "postgresql+asyncpg://supportiq:supportiq@localhost:5432/supportiq"
    redis_url: str = "redis://localhost:6379/0"

    request_id_header: str = "X-Request-ID"

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
