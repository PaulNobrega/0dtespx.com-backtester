"""Application configuration using Pydantic Settings."""

from pathlib import Path
from typing import Literal, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: Repository root (the directory holding .env.example / frontend). Used to anchor
#: the default data paths so starting the server from any other directory does not
#: silently create a second, empty database.
_REPO_ROOT = Path(__file__).resolve().parent.parent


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
    api_concurrency: int = Field(default=8, ge=1, le=64, description="Max concurrent API requests (held only while a request is on the wire, not during retry waits)")

    # Database
    database_path: Path = Field(
        default=_REPO_ROOT / "data" / "backtester.db",
        description="SQLite database file path (default: <repo>/data/backtester.db)",
    )

    # Credentials
    secret_key_file: Path = Field(
        default=_REPO_ROOT / "data" / ".secret.key",
        description="Path to Fernet encryption key file (default: <repo>/data/.secret.key)",
    )

    # Server
    host: str = Field(default="127.0.0.1", description="Server bind host")
    port: int = Field(default=8000, ge=1, le=65535, description="Server port")
    log_level: Literal["debug", "info", "warning", "error"] = Field(default="info")
    #: Directory the app is served under ("" = the origin root), e.g. "/backtester".
    #: Assets, the document root and the WebSocket are published under it, so the
    #: same build serves at "/" and behind a prefix and the proxy only forwards.
    base_path: str = Field(
        default="",
        description="Mount prefix (environment: BASE_PATH), e.g. /backtester",
    )
    #: Origins allowed by CORS. Kept configurable (env ``ALLOWED_ORIGINS`` as a
    #: comma-separated list): the UI calls the backend same-origin, but a reverse
    #: proxy or a second frontend may serve it cross-origin.
    allowed_origins: str = Field(
        default="http://localhost:*,http://127.0.0.1:*",
        description="Comma-separated CORS origins (environment: ALLOWED_ORIGINS)",
    )
    #: `python -m backend.main` only: hand uvicorn its file reloader. Off in
    #: production, where the unit's process manager restarts the server.
    reload: bool = Field(
        default=False,
        description="Enable the uvicorn reloader for `python -m backend.main` (environment: RELOAD)",
    )

    # Sweep defaults
    # One backtest at a time: the platform is a shared queue that may reject
    # parallel previews (too_many_active_backtests). Raise it only if the
    # account allows several active backtests.
    default_concurrency: int = Field(
        default=1, ge=1, le=16,
        description="Default number of platform backtests a sweep runs at the same time, across all its strategies",
    )
    default_budget_pct: float = Field(default=10.0, ge=0.1, le=100.0, description="Default trial budget as % of the search space for optuna/genetic/pareto sweeps that give no n_trials (a grid sweep without budget_pct runs the full grid)")

    # Market data (backend/signals/market_data.py): daily SPX / VIX closes and
    # SPX 5-minute EMA seeds embedded into generated strategies that need
    # prior market data (daily SMA / RSI, IV rank, EMA crossover). The shipped
    # files are read-only; the app refreshes its own copy in MARKET_DATA_DIR.
    market_data_dir: Optional[Path] = Field(
        default=None,
        description="Directory for the refreshed market data (default: market_data next to DATABASE_PATH)",
    )
    market_data_auto_refresh: bool = Field(
        default=True,
        description=(
            "At startup (not with USE_MOCK), refresh the market data in the background when it is "
            "more than one market day behind"
        ),
    )
    market_data_source_dir: Optional[Path] = Field(
        default=None,
        description="Tests / offline only: serve the market data refresh downloads from files in this directory",
    )

    @field_validator("market_data_dir", "market_data_source_dir", mode="before")
    @classmethod
    def _empty_path_is_unset(cls, value):
        """An empty value (``MARKET_DATA_DIR=``) means the default, not the current directory."""
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("database_path", "secret_key_file", mode="before")
    @classmethod
    def _resolve_relative_path(cls, value):
        """Anchor a relative path to the repository root, so the cwd does not create a second database."""
        if isinstance(value, str) and value and not Path(value).is_absolute():
            return _REPO_ROOT / value
        return value

    @field_validator("market_data_dir", mode="before")
    @classmethod
    def _anchor_relative_market_data_dir(cls, value):
        """A set-but-relative ``MARKET_DATA_DIR`` is anchored like the database path."""
        return Settings._resolve_relative_path(value)

    @field_validator("base_path", mode="before")
    @classmethod
    def _normalise_base_path(cls, value):
        """``/`` and a trailing slash mean the origin root: one canonical form, no leading/trailing slash."""
        text = "/" + str(value or "").strip().strip("/")
        return "" if text == "/" else text

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _origins_as_text(cls, value):
        """Comma-separated text, or a list/JSON list, both accepted.

        pydantic-settings attempts a JSON decode for the field, so a JSON list can
        arrive as a real list before this validator sees it.
        """
        if isinstance(value, (list, tuple)):
            return ",".join(str(origin) for origin in value)
        return value

    @property
    def allowed_origins_list(self) -> list[str]:
        """The CORS origins as a list (``ALLOWED_ORIGINS`` is stored as text)."""
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def base_or_root(self) -> str:
        """The prefix with its trailing slash, or ``/`` at the origin root."""
        return f"{self.base_path}/" if self.base_path else "/"

    @property
    def market_data_path(self) -> Path:
        """The runtime market data directory (``MARKET_DATA_DIR``, else ``market_data`` next to the database)."""
        return self.market_data_dir or Path(self.database_path).parent / "market_data"

    @property
    def db_url(self) -> str:
        """SQLite URL for SQLAlchemy-style usage."""
        return f"sqlite+pysqlite:///{Path(self.database_path).as_posix()}"


# Singleton instance
_settings: Settings | None = None


def get_settings() -> Settings:
    """Get or create the global settings instance."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings