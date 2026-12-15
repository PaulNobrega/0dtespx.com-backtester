from __future__ import annotations

from typing import Any, Optional


class ApiError(Exception):
    """Raised for any 4xx/5xx response."""

    def __init__(self, status: int, message: str, code: Optional[str] = None, body: Any = None):
        super().__init__(f"{status} {code + ': ' if code else ''}{message}")
        self.status = status
        self.message = message
        self.code = code
        self.body = body


class RateLimitError(ApiError):
    """HTTP 429 that was not (or could no longer be) retried."""

    def __init__(self, status: int, message: str, code: Optional[str] = None, body: Any = None,
                 retry_after: Optional[float] = None):
        super().__init__(status, message, code, body)
        self.retry_after = retry_after
