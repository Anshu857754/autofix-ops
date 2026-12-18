from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore")

    database_url: str
    jwt_secret_key: SecretStr = Field(min_length=32)
    access_token_expire_minutes: int = Field(default=30, ge=5, le=1440)
    github_app_id: str | None = None
    github_installation_id: int | None = Field(default=None, gt=0)
    github_app_private_key: SecretStr | None = None
    github_webhook_secret: SecretStr | None = Field(default=None, min_length=32)
    openrouter_api_key: SecretStr | None = None
    openrouter_model: str = Field(default="openai/gpt-4o-mini", min_length=3, max_length=200)
    openrouter_fallback_model: str | None = Field(default=None, min_length=3, max_length=200)
    openrouter_timeout_seconds: float = Field(default=45, gt=0, le=180)
    openrouter_max_retries: int = Field(default=2, ge=0, le=5)
    openrouter_max_tokens: int = Field(default=2048, ge=1, le=16384)
    openrouter_daily_budget_usd: float = Field(default=5.0, gt=0)


settings = Settings()
