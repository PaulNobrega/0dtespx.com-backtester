"""Typed exceptions for the dtespx_client package."""

from __future__ import annotations

from typing import Any, Optional


class DteSpxError(Exception):
    """Base exception for all dtespx_client errors."""


class AuthError(DteSpxError):
    """Authentication or authorization failure (401/403)."""


class ValidationError(DteSpxError):
    """Server-side validation failure (422) or request construction error."""

    def __init__(self, message: str, details: Optional[Any] = None):
        super().__init__(message)
        self.details = details


class RateLimitError(DteSpxError):
    """HTTP 429 that was not (or could no longer be) retried."""

    def __init__(
        self,
        status: int,
        message: str,
        code: Optional[str] = None,
        body: Any = None,
        retry_after: Optional[float] = None,
    ):
        super().__init__(f"{status} {code + ': ' if code else ''}{message}")
        self.status = status
        self.message = message
        self.code = code
        self.body = body
        self.retry_after = retry_after


class ApiError(DteSpxError):
    """Any non-success response that was not (or could not be) retried."""

    def __init__(
        self,
        status: int,
        message: str,
        code: Optional[str] = None,
        body: Any = None,
    ):
        super().__init__(f"{status} {code + ': ' if code else ''}{message}")
        self.status = status
        self.message = message
        self.code = code
        self.body = body