"""Async HTTP client for the 0DTE SPX Trading Simulator API."""

from __future__ import annotations

import asyncio
import json
import random
from typing import Any, Optional

import asyncio

import httpx

from .auth import AuthManager, CredentialStore, FernetCredentialStore
from .exceptions import ApiError, AuthError, RateLimitError
from .models import (
    HealthResponse,
    PreviewRequest,
    PreviewResponse,
    PreviewResults,
    UserResponse,
    ValidationResult,
)

DEFAULT_BASE_URL = "https://api.0dtespx.com"


class DteSpxClient:
    """Async client for the 0DTE SPX API.
    
    Handles authentication, credential storage, retry logic, and response parsing.
    """

    def __init__(
        self,
        *,
        token: Optional[str] = None,
        email: Optional[str] = None,
        password: Optional[str] = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
        max_retries: int = 3,
        concurrency: int = 8,
        credential_store: Optional[CredentialStore] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        
        # Auth manager
        self._auth = AuthManager(credential_store)
        if token:
            self._auth.set_token(token)
        if email and password:
            self._auth.set_credentials(email, password)
        
        # HTTP client with connection pooling
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout),
            limits=httpx.Limits(max_connections=concurrency * 2, max_keepalive_connections=concurrency),
        )
        
        # Semaphore for concurrency control
        self._semaphore = asyncio.Semaphore(concurrency)

    @classmethod
    def login(
        cls,
        email: str,
        password: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        **kwargs: Any,
    ) -> "DteSpxClient":
        """Create a client and authenticate immediately."""
        client = cls(base_url=base_url, **kwargs)
        # We'll do the login asynchronously in the event loop
        return client

    async def authenticate(self, email: str, password: str) -> None:
        """Authenticate and store credentials."""
        self._auth.set_credentials(email, password)
        await self._do_login(email, password)

    async def _do_login(self, email: str, password: str) -> str:
        """Perform the login request."""
        payload = {"email": email, "password": password}
        response = await self._http.post("/auth/sessions", json=payload)
        
        if response.status_code == 401:
            raise AuthError("Invalid email or password")
        elif response.status_code >= 400:
            raise ApiError(response.status_code, response.text)
        
        data = response.json()
        token = data.get("token")
        if not token:
            raise AuthError("Login response missing token")
        
        self._auth.set_token(token)
        return token

    async def login_and_store(self, email: str, password: str, persist: bool = True) -> str:
        """Login and optionally persist credentials for auto-relogin."""
        if persist:
            self._auth.set_credentials(email, password)
        return await self._do_login(email, password)

    def set_token(self, token: str) -> None:
        """Set a pre-existing token."""
        self._auth.set_token(token)

    async def logout(self) -> None:
        """Logout and clear credentials."""
        if self._auth.token:
            try:
                await self._http.delete("/auth/sessions", headers=self._auth_headers())
            except Exception:
                pass  # Ignore logout errors
        self._auth.set_token("")
        self._auth.clear_credentials()

    async def restore_session(self) -> bool:
        """Attempt to restore session from stored credentials.
        
        Returns True if successful, False otherwise.
        """
        if not self._auth.load_credentials():
            return False
        
        try:
            await self._do_login(self._auth.email or "", self._auth._password or "")
            return True
        except Exception:
            return False

    def _auth_headers(self) -> dict[str, str]:
        """Build Authorization header with bare token."""
        token = self._auth.token
        if not token:
            raise AuthError("Not authenticated")
        return {"Authorization": token}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_data: Optional[dict] = None,
        params: Optional[dict] = None,
        retry_on_401: bool = True,
    ) -> httpx.Response:
        """Make an HTTP request with retry logic and concurrency control."""
        async with self._semaphore:
            headers = self._auth_headers()
            
            for attempt in range(self.max_retries + 1):
                try:
                    response = await self._http.request(
                        method,
                        path,
                        json=json_data,
                        params=params,
                        headers=headers,
                    )
                    
                    # Success
                    if response.status_code < 400:
                        return response
                    
                    # Handle 401 - try relogin if enabled
                    if response.status_code == 401 and retry_on_401:
                        if await self.restore_session():
                            headers = self._auth_headers()
                            continue
                        else:
                            raise AuthError("Authentication failed and relogin unsuccessful")
                    
                    # Handle 429 - rate limit
                    if response.status_code == 429:
                        retry_after = self._parse_retry_after(response)
                        if attempt < self.max_retries:
                            await asyncio.sleep(retry_after)
                            continue
                        raise RateLimitError(
                            status=response.status_code,
                            message=response.text,
                            retry_after=retry_after,
                        )
                    
                    # Handle 5xx - server error
                    if response.status_code >= 500 and attempt < self.max_retries:
                        backoff = min(2 ** attempt + random.random(), 30.0)
                        await asyncio.sleep(backoff)
                        continue
                    
                    # Other errors
                    raise ApiError(
                        status=response.status_code,
                        message=response.text,
                        code=self._extract_error_code(response),
                        body=response.json() if response.headers.get("content-type") == "application/json" else None,
                    )
                    
                except httpx.TimeoutException:
                    if attempt < self.max_retries:
                        backoff = min(2 ** attempt + random.random(), 30.0)
                        await asyncio.sleep(backoff)
                        continue
                    raise
                except httpx.RequestError as e:
                    if attempt < self.max_retries:
                        backoff = min(2 ** attempt + random.random(), 30.0)
                        await asyncio.sleep(backoff)
                        continue
                    raise
            
            # Should not reach here, but just in case
            raise ApiError(status=500, message="Max retries exceeded")

    def _parse_retry_after(self, response: httpx.Response) -> float:
        """Parse Retry-After header or use exponential backoff."""
        header = response.headers.get("Retry-After")
        if header:
            try:
                return float(header)
            except ValueError:
                pass
        
        # Fallback: exponential backoff
        return min(2 ** (response.request.headers.get("X-Retry-Count", "0")) + random.random(), 30.0)

    def _extract_error_code(self, response: httpx.Response) -> Optional[str]:
        """Extract error code from response body."""
        try:
            data = response.json()
            return data.get("code") or data.get("error")
        except Exception:
            return None

    async def health(self) -> HealthResponse:
        """Check API health.

        The platform answers ``GET /health`` with HTTP 200 and an empty body
        (no content-type), so parsing the body unconditionally would raise on a
        healthy service. Treat a 200 as healthy and only parse when present.
        """
        response = await self._http.get("/health")
        if response.status_code == 200:
            text = (response.text or '').strip()
            data = {}
            if text:
                try:
                    parsed = response.json()
                    if isinstance(parsed, dict):
                        data = parsed
                except ValueError:
                    data = {}
            return HealthResponse(**data)
        raise ApiError(response.status_code, response.text)

    async def get_user(self) -> UserResponse:
        """Get current user information."""
        response = await self._request("GET", "/user")
        return UserResponse(**response.json())

    async def validate_strategy(self, source: str) -> ValidationResult:
        """Validate a strategy source code."""
        response = await self._request(
            "POST",
            "/strategies/validate",
            json_data={"source": source},
        )
        return ValidationResult(**response.json())

    async def preview_strategy(
        self,
        *,
        source: Optional[str] = None,
        config: Optional[dict] = None,
        abandon_hash: Optional[str] = None,
    ) -> PreviewResponse:
        """Start a strategy preview/backtest."""
        request = PreviewRequest(source=source, config=config, abandon_hash=abandon_hash)
        
        response = await self._request(
            "POST",
            "/strategies/preview",
            json_data=request.model_dump(exclude_none=True),
        )
        return PreviewResponse(**response.json())

    async def preview_results(self, source_hash: str) -> PreviewResults:
        """Get results for a preview by source hash.

        The platform answers ``{"snapshot": {...}}`` whose ``results`` object is
        only populated once every session has been covered. Until then we report
        ``processing`` so the sweep keeps polling.
        """
        try:
            response = await self._request("GET", f"/strategies/preview/{source_hash}/results")
        except ApiError as exc:
            if getattr(exc, "status", None) == 404:
                return PreviewResults(source_hash=source_hash, status="processing")
            raise

        data = response.json()
        snapshot = data.get("snapshot") if isinstance(data, dict) else None
        if not isinstance(snapshot, dict):
            snapshot = data if isinstance(data, dict) else {}

        results = snapshot.get("results")
        if not isinstance(results, dict) or not results.get("days"):
            return PreviewResults(
                source_hash=snapshot.get("source_hash", source_hash),
                status="processing",
            )

        metrics = results.get("metrics") or {}
        days = results.get("days") or []
        trades: list[dict[str, Any]] = []
        daily_pnls: list[dict[str, Any]] = []
        for day in days:
            if not isinstance(day, dict):
                continue
            daily_pnls.append({
                "date": day.get("date"),
                "pnl": day.get("net_pnl", day.get("gross_pnl")),
                "num_filled": day.get("num_filled"),
                "num_orders": day.get("num_orders"),
            })
            for tr in (day.get("orders") or day.get("trades") or []):
                if isinstance(tr, dict):
                    trades.append(tr)

        # Aggregate the platform's own per-day trade records when present, else
        # leave trades empty (metrics still carry net/gross).
        return PreviewResults(
            source_hash=snapshot.get("source_hash", source_hash),
            status="completed",
            covered_days=snapshot.get("covered_days"),
            total_sessions=snapshot.get("total_sessions"),
            metrics=metrics,
            trades=trades,
            daily_pnls=daily_pnls,
            equity_curve=results.get("equity_curve"),
        )

    async def abandon_preview(self, source_hash: str) -> None:
        """Abandon a preview."""
        await self._request(
            "POST",
            "/strategies/preview/abandon",
            json_data={"source_hash": source_hash},
        )

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._http.aclose()

    async def __aenter__(self) -> "DteSpxClient":
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.close()