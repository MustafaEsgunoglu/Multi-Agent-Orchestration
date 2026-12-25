from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_INSECURE_JWT_SECRET = "dev-insecure-jwt-secret-change-in-production-32bytes"
DEFAULT_INSECURE_MASTER_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["development", "staging", "production", "test"] = "development"
    app_name: str = "Multi-Agent Orchestration Platform"
    api_v1_prefix: str = "/api/v1"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    # Database & Redis
    database_url: str = (
        "postgresql+asyncpg://app_user:app_password@localhost:5432/orchestrator"
    )
    redis_url: str = "redis://localhost:6379/0"

    # JWT Auth
    jwt_secret_key: str = "dev-insecure-jwt-secret-change-in-production-32bytes"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60

    # AES-256-GCM Master Key (32-byte key as URL-safe base64 or 64-char hex)
    master_encryption_key: str = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="

    # Execution Safety Guardrails
    default_recursion_limit: int = 25
    max_recursion_limit: int = 50
    allow_stdio_mcp: bool = False
    allowed_stdio_commands: list[str] = Field(default_factory=list)

    # Observability (Optional: Langfuse Cloud)
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    # Optional provider fallback key for local development (never logged)
    deepseek_api_key: str | None = None
    openai_api_key: str | None = None

    # OAuth2 + PKCE Connection Hub
    oauth_callback_base_url: str = "http://localhost:8000"
    oauth_frontend_return_url: str = "http://localhost:3000"
    oauth_google_client_id: str | None = None
    oauth_google_client_secret: str | None = None
    oauth_github_client_id: str | None = None
    oauth_github_client_secret: str | None = None
    oauth_slack_client_id: str | None = None
    oauth_slack_client_secret: str | None = None
    oauth_notion_client_id: str | None = None
    oauth_notion_client_secret: str | None = None

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        if self.app_env in ("staging", "production"):
            if (
                self.jwt_secret_key == DEFAULT_INSECURE_JWT_SECRET
                or len(self.jwt_secret_key) < 32
            ):
                raise ValueError(
                    "JWT_SECRET_KEY must be at least 32 characters and must not use the default dev secret in staging/production."
                )
            if self.master_encryption_key == DEFAULT_INSECURE_MASTER_KEY:
                raise ValueError(
                    "MASTER_ENCRYPTION_KEY must not use the default dev key in staging/production."
                )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
