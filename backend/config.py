"""Application configuration using Pydantic Settings."""

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment and .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # API configuration
    api_base_url: str = Field(
        default="https://api.0dtespx.com",
        description="0dtespx.com API base URL",
    )
    use_mock: bool = Field(
        default=False,
        description="Use MockDteSpxClient instead of the real API (no network access)",
    )
    api_timeout: float = Field(default=30.0, description="HTTP timeout in seconds")
    api_max_retries: int = Field(default=3, description="Max retries on transient errors")
    api_concurrency: int = Field(default=8, ge=1, le=64, description="Max concurrent API requests")

    # Database
    database_path: Path = Field(
        default=Path("data/backtester.db"),
        description="SQLite database file path",
    )

    # Credentials
    secret_key_file: Path = Field(
        default=Path("data/.secret.key"),
        description="Path to Fernet encryption key file",
    )

    # Server
    host: str = Field(default="127.0.0.1", description="Server bind host")
    port: int = Field(default=8000, ge=1, le=65535, description="Server port")
    log_level: Literal["debug", "info", "warning", "error"] = Field(default="info")

    # Sweep defaults
    default_concurrency: int = Field(default=4, ge=1, le=16, description="Default sweep concurrency")
    default_budget_pct: float = Field(default=10.0, ge=0.1, le=100.0, description="Default budget as % of grid")

    @property
    def db_url(self) -> str:
        """SQLite URL for SQLAlchemy-style usage."""
        return f"sqlite+pysqlite:///{self.database_path}"


# Singleton instance
_settings: Settings | None = None


def get_settings() -> Settings:
    """Get or create the global settings instance."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings