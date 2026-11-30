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
    jwt_access_ttl_minutes: int = Field(default=15, ge=1, le=120)
    jwt_refresh_ttl_days: int = Field(default=14, ge=1, le=90)

    # Account lockout after repeated failed logins (per account, stored in PostgreSQL).
    auth_max_failed_logins: int = Field(default=5, ge=3, le=20)
    auth_lockout_minutes: int = Field(default=15, ge=1, le=1440)

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    database_url: str = "postgresql+asyncpg://supportiq:supportiq@localhost:5432/supportiq"
    redis_url: str = "redis://localhost:6379/0"

    request_id_header: str = "X-Request-ID"

    max_upload_bytes: int = Field(default=20 * 1024 * 1024, ge=1024)

    # Retrieval
    top_k: int = Field(default=8, ge=1, le=50)
    similarity_threshold: float = Field(default=0.25, ge=0.0, le=1.0)
    rerank_top_k: int = Field(default=4, ge=1, le=20)
    max_context_tokens: int = Field(default=1500, ge=200)
    chunk_max_chars: int = Field(default=900, ge=200)
    chunk_overlap_chars: int = Field(default=120, ge=0)
    confidence_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    history_limit_messages: int = Field(default=12, ge=2, le=50)

    # Answer cache
    answer_cache_ttl_seconds: int = Field(default=3600, ge=60)

    # Uploads and ingestion
    upload_dir: str = "uploads"
    ingestion_queue_mode: Literal["celery", "inline"] = "celery"

    # LLM / embeddings (provider-agnostic)
    llm_provider: Literal["openai", "gemini", "openrouter"] = "openai"
    llm_api_key: SecretStr | None = None
    llm_base_url: str | None = None
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    llm_input_price_per_1m: float = Field(default=0.15, ge=0)
    llm_output_price_per_1m: float = Field(default=0.60, ge=0)

    embedding_provider: Literal["openai", "gemini", "openrouter"] = "openai"
    embedding_api_key: SecretStr | None = None
    embedding_base_url: str | None = None
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = Field(default=1536, ge=1, le=3072)
    embedding_batch_size: int = Field(default=64, ge=1, le=512)

    # Rate limiting (requests per minute)
    rate_limit_anonymous: int = Field(default=10, ge=1)
    rate_limit_user: int = Field(default=60, ge=1)
    rate_limit_admin: int = Field(default=300, ge=1)

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
