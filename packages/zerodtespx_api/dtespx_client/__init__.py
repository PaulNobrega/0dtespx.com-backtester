"""dtespx_client - Async client for the 0DTE SPX Trading Simulator API.

This package provides a portable, reusable API client that can be used
in any Python application without coupling to FastAPI, SQLite, or any
specific backend framework.

Example usage:

    from dtespx_client import DteSpxClient

    async with DteSpxClient(email="user@example.com", password="secret") as client:
        await client.authenticate("user@example.com", "secret")
        user = await client.get_user()
        print(f"Usage: {user.usage_percent}%")
"""

__version__ = "0.1.0"

from .auth import AuthManager, CredentialStore, FernetCredentialStore
from .client import DteSpxClient, is_capacity_error
from .exceptions import (
    ApiError,
    AuthError,
    DteSpxError,
    RateLimitError,
    ValidationError,
)
from .mock import MockDteSpxClient
from .models import (
    HealthResponse,
    PreviewRequest,
    PreviewResponse,
    PreviewResults,
    UserResponse,
    ValidationResult,
)

__all__ = [
    "DteSpxClient",
    "MockDteSpxClient",
    "is_capacity_error",
    "AuthManager",
    "CredentialStore",
    "FernetCredentialStore",
    "DteSpxError",
    "AuthError",
    "ValidationError",
    "RateLimitError",
    "ApiError",
    "HealthResponse",
    "PreviewRequest",
    "PreviewResponse",
    "PreviewResults",
    "UserResponse",
    "ValidationResult",
]