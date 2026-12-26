"""Async HTTP client for the 0DTE SPX Trading Simulator API."""

from __future__ import annotations

import asyncio
import email.utils
import json
import logging
import random
import time
from typing import Any, Optional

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

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.0dtespx.com"

#: Upper bound for honouring a server-sent Retry-After (seconds). The wait runs
#: outside the request's concurrency slot, but it still delays the caller.
MAX_RETRY_AFTER_SECONDS = 120.0

#: Kinds of retry :meth:`DteSpxClient._request` counts (:attr:`DteSpxClient.retry_stats`).
RETRY_KINDS = ("rate_limited", "server_error", "timeout", "connection_error", "relogin")

#: After a failed re-login, requests that were refused with the same expired
#: token fail at once for this many seconds instead of logging in again each.
RELOGIN_COOLDOWN_SECONDS = 5.0

#: Error code the platform answers when the account already runs as many
#: backtests as it may (back-pressure: wait and submit again, not a failure).
CAPACITY_ERROR_CODE = "too_many_active_backtests"

#: Wait (seconds) after a capacity refusal that does not say how long to wait.
CAPACITY_RETRY_SECONDS = 3.0


def is_capacity_error(exc: BaseException) -> bool:
    """True when ``exc`` means "the platform is busy for this account, retry later".

    That is any 429 (:class:`RateLimitError`) and any error carrying the
    ``too_many_active_backtests`` code, whatever HTTP status it came with.
    """
    if isinstance(exc, RateLimitError):
        return True
    if not isinstance(exc, ApiError):
        return False
    if getattr(exc, "status", None) == 429:
        return True
    return getattr(exc, "code", None) == CAPACITY_ERROR_CODE or _is_capacity_body(getattr(exc, "body", None))


def _is_capacity_body(body: Any) -> bool:
    """True when a JSON error body carries the ``too_many_active_backtests`` code (plain or object-shaped)."""
    if not isinstance(body, dict):
        return False
    return CAPACITY_ERROR_CODE in (_code_text(body.get("error")), _code_text(body.get("code")))


def _code_text(value: Any) -> Optional[str]:
    """An error code as text: a string, or the ``code``/``error`` of an error object."""
    if isinstance(value, dict):
        value = value.get("code") or value.get("error")
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (str, int)):
        text = str(value).strip()
        return text or None
    return None


#: ``exec_status`` values that mean the platform gave up on the backtest.
FAILED_EXEC_STATUSES = frozenset({
    "error", "errored", "failed", "failure", "crashed", "aborted", "cancelled",
    "canceled", "rejected", "timeout", "timed_out", "invalid", "killed",
})
#: ``exec_status`` values that mean the executor is not (or no longer) working.
IDLE_EXEC_STATUSES = frozenset({
    "idle", "done", "complete", "completed", "finished", "succeeded", "success",
})


def _is_blank_error(value: Any) -> bool:
    """True when an ``error`` field carries no error at all.

    The platform's success payloads may spell "no error" as null, ``""``,
    ``false``, ``0``, an empty container, or a container whose fields are all
    such placeholders (``{"code": null, "message": ""}``). None of those may
    turn a complete snapshot into a failure.
    """
    if value is None or value is False:
        return True
    if isinstance(value, bool):  # True: an error flag without a message
        return False
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, dict):
        return all(_is_blank_error(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return all(_is_blank_error(v) for v in value)
    return False


def _error_text(value: Any) -> Optional[str]:
    """Readable text for a platform ``error`` field, or None when it is blank.

    Accepts a string, an object (``code``/``error``/``message``/``detail`` plus
    optional ``line``/``column``), a list of either, or a bare ``true`` flag.
    """
    if _is_blank_error(value):
        return None
    if value is True:
        return "platform reported an error without a message"
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        texts = [t for t in (_error_text(item) for item in value) if t]
        return "; ".join(dict.fromkeys(texts))
    if isinstance(value, dict):
        parts = [_error_text(value[k]) for k in ("code", "error", "message", "detail")
                 if not _is_blank_error(value.get(k))]
        where = [f"{k} {value[k]}" for k in ("line", "column") if not _is_blank_error(value.get(k))]
        if not parts:
            filled = {k: v for k, v in value.items()
                      if k not in ("line", "column") and not _is_blank_error(v)}
            parts = [json.dumps(filled, separators=(",", ":"), default=str) if filled
                     else "platform reported an error without a message"]
        text = ": ".join(dict.fromkeys(parts))
        return f"{text} ({', '.join(where)})" if where else text
    return str(value)


def parse_preview_payload(data: Any, source_hash: str) -> PreviewResults:
    """Turn a ``GET /strategies/preview/{hash}/results`` body into PreviewResults.

    Shared by the real and the mock client so both go through one parser.

    Status mapping:
      * ``failed`` when the snapshot (or its results) carries an error, or
        ``exec_status`` is a failure value;
      * ``completed`` when day rows exist and coverage is complete
        (``covered_days >= total_sessions``). Without coverage fields the run is
        only complete once ``exec_status`` says the executor is idle/finished;
      * ``processing`` otherwise. Coverage and exec_status are reported either way.
    """
    body = data if isinstance(data, dict) else {}
    snapshot = body.get("snapshot") if isinstance(body.get("snapshot"), dict) else body
    results = snapshot.get("results") if isinstance(snapshot.get("results"), dict) else {}

    exec_status = snapshot.get("exec_status", body.get("exec_status"))
    exec_norm = str(exec_status).strip().lower() if exec_status not in (None, "") else None
    covered = snapshot.get("covered_days", body.get("covered_days"))
    total = snapshot.get("total_sessions", body.get("total_sessions"))

    error = (
        _error_text(snapshot.get("error"))
        or _error_text(results.get("error"))
        or (_error_text(body.get("error")) if snapshot is not body else None)
    )
    body_status = str(body.get("status") or snapshot.get("status") or "").strip().lower()
    if error is None and (exec_norm in FAILED_EXEC_STATUSES or body_status in FAILED_EXEC_STATUSES):
        error = (
            _error_text(snapshot.get("message"))
            or _error_text(body.get("message"))
            or f"platform reported exec_status={exec_status!r} status={body_status or None!r}"
        )

    day_rows: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    orders: list[dict[str, Any]] = []
    for day in results.get("days") or []:
        if not isinstance(day, dict):
            continue
        row = {k: v for k, v in day.items() if k not in ("orders", "trades")}
        day_rows.append(row)
        for key, sink in (("trades", trades), ("orders", orders)):
            for item in day.get(key) or []:
                if isinstance(item, dict):
                    sink.append({"session_date": day.get("date"), **item})
    for item in results.get("trades") or []:
        if isinstance(item, dict):
            trades.append(item)

    try:
        covered_i = int(covered) if covered is not None else None
        total_i = int(total) if total is not None else None
    except (TypeError, ValueError):
        covered_i = total_i = None

    if error is not None:
        status = "failed"
    elif day_rows and covered_i is not None and total_i is not None:
        status = "completed" if covered_i >= total_i else "processing"
    elif day_rows and covered_i is None and total_i is None and exec_norm in IDLE_EXEC_STATUSES:
        status = "completed"
    else:
        status = "processing"

    equity_curve = results.get("equity_curve")
    return PreviewResults(
        source_hash=str(snapshot.get("source_hash") or body.get("source_hash") or source_hash),
        status=status,
        error=error,
        exec_status=exec_status,
        covered_days=covered_i,
        total_sessions=total_i,
        metrics=results.get("metrics") if isinstance(results.get("metrics"), dict) else {},
        daily_pnls=day_rows,
        trades=trades,
        orders=orders,
        equity_curve=equity_curve if isinstance(equity_curve, list) else None,
        raw=data,
    )


def _ssl_verify() -> Any:
    """TLS verification config for the platform connection.

    Prefer the operating system's trust store (via ``truststore``) so networks
    that re-sign HTTPS with an internal root CA (corporate TLS inspection) keep
    working with full certificate verification. Falls back to httpx's bundled
    certifi CAs when ``truststore`` is unavailable.
    """
    try:
        import ssl

        import truststore
    except ImportError:
        return True
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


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
            verify=_ssl_verify(),
        )
        
        # Semaphore for concurrency control: held only while a request is on
        # the wire, never during a retry wait or a re-login (see _request).
        self.concurrency = concurrency
        self._semaphore = asyncio.Semaphore(concurrency)

        # Retry bookkeeping (read through retry_stats).
        self._retry_counts: dict[str, int] = dict.fromkeys(RETRY_KINDS, 0)
        self._retries_exhausted = 0
        self._last_retry: Optional[dict[str, Any]] = None

        # Re-login after a 401 is single-flight (see _relogin): one lock per
        # event loop, and the token whose re-login last failed, with when.
        self._relogin_lock: Optional[asyncio.Lock] = None
        self._relogin_lock_loop: Optional[asyncio.AbstractEventLoop] = None
        self._relogin_failed: Optional[tuple[Optional[str], float]] = None
        self.logins = 0  # successful logins of this client (first login and re-logins)

        # Monotonic time before which no request is sent: a request-rate 429's
        # Retry-After applies to every request of this client, not only to the
        # one that received it.
        self._not_before = 0.0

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
        self.logins += 1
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

    @property
    def retry_stats(self) -> dict[str, Any]:
        """Read-only snapshot of this client's retries since it was created.

        ``by_kind`` counts every retry :meth:`_request` made (``rate_limited``
        = 429, ``server_error`` = 5xx, ``timeout``, ``connection_error``,
        ``relogin`` = a successful re-login after a 401; requests that retry
        with the token another request just obtained are not counted again);
        ``exhausted`` counts requests that still failed after their last retry
        (not capacity refusals, which the sweep manager retries itself);
        ``last`` describes the most recent retry (method, path, status, error
        code, wait, time).
        """
        return {
            "total": sum(self._retry_counts.values()),
            "by_kind": dict(self._retry_counts),
            "exhausted": self._retries_exhausted,
            "last": dict(self._last_retry) if self._last_retry else None,
            "concurrency": self.concurrency,
        }

    @staticmethod
    def _log_path(path: str) -> str:
        """``path`` without a query string (nothing secret is ever logged)."""
        return str(path).split("?", 1)[0]

    def _note_retry(
        self,
        kind: str,
        method: str,
        path: str,
        attempt: int,
        wait: float,
        *,
        status: Optional[int] = None,
        code: Optional[str] = None,
        error: Optional[str] = None,
        level: int = logging.WARNING,
    ) -> None:
        """Count one retry and log it (WARNING by default): method, path, status, code, wait."""
        self._retry_counts[kind] = self._retry_counts.get(kind, 0) + 1
        clean_path = self._log_path(path)
        code = str(code)[:80] if code else None
        self._last_retry = {
            "kind": kind, "method": method, "path": clean_path, "status": status, "code": code,
            "error": error, "wait_seconds": round(float(wait), 3), "at": time.time(),
        }
        what = f"HTTP {status}" if status is not None else (error or kind)
        if code:
            what += f" {code}"
        action = "logged in again, retrying" if kind == "relogin" else f"retrying in {wait:.1f}s"
        logger.log(
            level,
            "Platform API retry (%s): %s %s -> %s; attempt %d of %d, %s (%s retries so far: %d, all kinds: %d)",
            kind, method, clean_path, what, attempt + 1, self.max_retries + 1, action,
            kind, self._retry_counts[kind], sum(self._retry_counts.values()),
        )

    def _note_exhausted(self, method: str, path: str, what: str) -> None:
        """Count (and log) a request that still failed after its last retry."""
        if self.max_retries <= 0:
            return  # retries are off: nothing was retried
        self._retries_exhausted += 1
        logger.warning("Platform API: %s %s still failing after %d retr%s (%s); giving up",
                       method, self._log_path(path), self.max_retries,
                       "y" if self.max_retries == 1 else "ies", what)

    @staticmethod
    def _backoff(attempt: int) -> float:
        """Exponential back-off with jitter for 5xx, timeouts and connection errors."""
        return min(2 ** attempt + random.random(), 30.0)

    def _relogin_guard(self) -> asyncio.Lock:
        """The single-flight re-login lock of the running event loop."""
        loop = asyncio.get_running_loop()
        if self._relogin_lock is None or self._relogin_lock_loop is not loop:
            self._relogin_lock = asyncio.Lock()
            self._relogin_lock_loop = loop
        return self._relogin_lock

    async def _relogin(self, used_token: Optional[str], method: str, path: str, attempt: int) -> bool:
        """Answer a 401 for a request sent with ``used_token``: True when it may retry.

        Single-flight: concurrent 401s queue on one lock and only the first
        logs in. A request that gets the lock after another one refreshed the
        token retries with the new token without logging in. After a failed
        re-login, requests refused with the same token fail at once for
        RELOGIN_COOLDOWN_SECONDS, so a login problem never becomes a storm of
        login attempts on the account.
        """
        async with self._relogin_guard():
            current = self._auth.token
            if current and current != used_token:
                logger.debug("Platform API: %s %s -> HTTP 401; retrying with the token of a newer login",
                             method, self._log_path(path))
                return True
            failed = self._relogin_failed
            if (failed is not None and failed[0] == used_token
                    and time.monotonic() - failed[1] < RELOGIN_COOLDOWN_SECONDS):
                return False
            if await self.restore_session():
                self._relogin_failed = None
                self._note_retry("relogin", method, path, attempt, 0.0, status=401)
                return True
            self._relogin_failed = (used_token, time.monotonic())
            logger.warning("Platform API: %s %s -> HTTP 401 and logging in again failed",
                           method, self._log_path(path))
            return False

    def _hold_off(self, seconds: float) -> None:
        """Send no request of this client for ``seconds`` (a request-rate 429's Retry-After)."""
        self._not_before = max(self._not_before, time.monotonic() + max(0.0, seconds))

    async def _wait_not_before(self) -> None:
        wait = self._not_before - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_data: Optional[dict] = None,
        params: Optional[dict] = None,
        retry_on_401: bool = True,
        retry_capacity: bool = True,
    ) -> httpx.Response:
        """Make an HTTP request with retry logic and concurrency control.

        Up to ``max_retries`` retries on 429 (waiting ``Retry-After``, see
        :meth:`_parse_retry_after`), 5xx, timeouts and connection errors
        (exponential back-off with jitter); a 401 logs in again with the
        stored credentials (once for all concurrent 401s, see
        :meth:`_relogin`) and repeats the request, unless it was the last
        attempt. Each attempt holds one of the ``concurrency`` slots only
        while it is on the wire: the waits between attempts and the re-login
        run outside it, so a throttled request never blocks the slots of
        other requests (polls of other backtests). A request-rate 429 holds
        back every request of this client until its Retry-After has passed; a
        capacity refusal (``too_many_active_backtests``) only delays its own
        retry, and is logged at INFO because the sweep manager retries it
        anyway. With ``retry_capacity=False`` (backtest submissions, see
        :meth:`preview_strategy`) a capacity refusal is not retried here at
        all: it is raised as :class:`RateLimitError` on its first 429, so the
        caller hears of every refusal and decides who submits next (one POST
        per refusal). Every other retry is logged at WARNING; all are counted
        (:attr:`retry_stats`). The headers are rebuilt for every attempt, so
        a retry always carries the newest token.
        """
        for attempt in range(self.max_retries + 1):
            last = attempt >= self.max_retries
            await self._wait_not_before()
            headers = self._auth_headers()
            used_token = self._auth.token
            try:
                async with self._semaphore:
                    response = await self._http.request(
                        method,
                        path,
                        json=json_data,
                        params=params,
                        headers=headers,
                    )
            except httpx.TimeoutException as exc:
                if last:
                    self._note_exhausted(method, path, type(exc).__name__)
                    raise
                backoff = self._backoff(attempt)
                self._note_retry("timeout", method, path, attempt, backoff, error=type(exc).__name__)
                await asyncio.sleep(backoff)
                continue
            except httpx.RequestError as exc:
                if last:
                    self._note_exhausted(method, path, type(exc).__name__)
                    raise
                backoff = self._backoff(attempt)
                self._note_retry("connection_error", method, path, attempt, backoff, error=type(exc).__name__)
                await asyncio.sleep(backoff)
                continue

            status = response.status_code
            # Success
            if status < 400:
                return response

            # Handle 401 - log in again (single-flight) and retry, if an attempt is left
            if status == 401 and retry_on_401:
                if last:
                    self._note_exhausted(method, path, "HTTP 401")
                    raise AuthError("The platform still answered 401 (not authenticated) on the last attempt")
                if await self._relogin(used_token, method, path, attempt):
                    continue
                raise AuthError("Authentication failed and relogin unsuccessful")

            # Handle 429 - rate limit, or the account at its backtest capacity
            if status == 429:
                retry_after = self._parse_retry_after(response, attempt)
                code = self._extract_error_code(response)
                capacity = _is_capacity_body(self._json_body(response))
                if capacity and not retry_capacity:
                    # Back-pressure for the caller (the sweep's retry queue): not retried, not counted
                    # as a retry, no client-wide hold-off (the other requests are not throttled).
                    logger.info("Platform API: %s %s -> HTTP 429 %s; not retried here, the caller decides when "
                                "to submit again", method, self._log_path(path), code)
                    raise RateLimitError(
                        status=status,
                        message=response.text,
                        code=code,
                        body=self._json_body(response),
                        retry_after=retry_after,
                    )
                if not last:
                    if capacity:
                        self._note_retry("rate_limited", method, path, attempt, retry_after, status=status,
                                         code=code, level=logging.INFO)
                        await asyncio.sleep(retry_after)
                    else:
                        self._hold_off(retry_after)  # every request waits for it (top of the loop)
                        self._note_retry("rate_limited", method, path, attempt, retry_after, status=status, code=code)
                    continue
                if capacity:
                    logger.info("Platform API: %s %s -> HTTP 429 %s after %d retr%s; the caller decides when to "
                                "submit again", method, self._log_path(path), code, self.max_retries,
                                "y" if self.max_retries == 1 else "ies")
                else:
                    self._hold_off(retry_after)
                    self._note_exhausted(method, path, f"HTTP 429 {code}" if code else "HTTP 429")
                raise RateLimitError(
                    status=status,
                    message=response.text,
                    code=code,
                    body=self._json_body(response),
                    retry_after=retry_after,
                )

            # Handle 5xx - server error
            if status >= 500:
                code = self._extract_error_code(response)
                if not last:
                    backoff = self._backoff(attempt)
                    self._note_retry("server_error", method, path, attempt, backoff, status=status, code=code)
                    await asyncio.sleep(backoff)
                    continue
                self._note_exhausted(method, path, f"HTTP {status} {code}" if code else f"HTTP {status}")

            # Other errors
            raise ApiError(
                status=status,
                message=response.text,
                code=self._extract_error_code(response),
                body=self._json_body(response),
            )

        # Unreachable: the last attempt always returns or raises.
        raise ApiError(status=500, message="Max retries exceeded")

    def _parse_retry_after(self, response: httpx.Response, attempt: int = 0) -> float:
        """Seconds to wait after a 429.

        Honours ``Retry-After`` (delta-seconds or an HTTP date), then a JSON
        body's ``retry_after_seconds``/``retry_after`` (all capped at
        MAX_RETRY_AFTER_SECONDS); a ``too_many_active_backtests`` refusal
        without either waits CAPACITY_RETRY_SECONDS at least. Otherwise:
        exponential backoff on the retry loop's own attempt counter.
        """
        header = (response.headers.get("Retry-After") or "").strip()
        if header:
            try:
                return min(max(0.0, float(header)), MAX_RETRY_AFTER_SECONDS)
            except ValueError:
                try:
                    when = email.utils.parsedate_to_datetime(header)
                    delay = when.timestamp() - time.time()
                    return min(max(0.0, delay), MAX_RETRY_AFTER_SECONDS)
                except (TypeError, ValueError, IndexError, OverflowError):
                    pass

        body = self._json_body(response)
        if isinstance(body, dict):
            for key in ("retry_after_seconds", "retry_after"):
                try:
                    value = float(body.get(key))
                except (TypeError, ValueError):
                    continue
                if value == value:  # not NaN
                    return min(max(0.0, value), MAX_RETRY_AFTER_SECONDS)

        # Fallback: exponential backoff with jitter
        backoff = min(2 ** max(0, int(attempt)) + random.random(), 30.0)
        if _is_capacity_body(body):
            backoff = max(backoff, CAPACITY_RETRY_SECONDS)
        return backoff

    @staticmethod
    def _json_body(response: httpx.Response) -> Any:
        content_type = response.headers.get("content-type", "")
        if "json" not in content_type:
            return None
        try:
            return response.json()
        except ValueError:
            return None

    def _extract_error_code(self, response: httpx.Response) -> Optional[str]:
        """Error code of a JSON error body as text (``code``, else ``error``), or None.

        An object-shaped field (``{"error": {"code": ...}}``) yields its inner
        code, so the code is always a string.
        """
        try:
            data = response.json()
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        return _code_text(data.get("code")) or _code_text(data.get("error"))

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
        """Start a strategy preview/backtest.

        A capacity refusal (HTTP 429 ``too_many_active_backtests``: the account
        already runs as many backtests as it may) is raised at once as
        :class:`RateLimitError`, without the client's own retries: the sweep
        manager's back-pressure (``_submit_preview`` / ``_PlatformSlots``)
        decides when, and in which order, refused submissions are sent again.
        Request-rate 429s, 5xx, timeouts and 401s are retried as for every
        request (:meth:`_request`).
        """
        request = PreviewRequest(source=source, config=config, abandon_hash=abandon_hash)

        response = await self._request(
            "POST",
            "/strategies/preview",
            json_data=request.model_dump(exclude_none=True),
            retry_capacity=False,
        )
        return PreviewResponse(**response.json())

    async def preview_results(self, source_hash: str) -> PreviewResults:
        """Get results for a preview by source hash.

        The platform answers ``{"snapshot": {...}}`` whose ``results`` object is
        only complete once every session has been covered. See
        :func:`parse_preview_payload` for the status mapping. A 404 means the
        backtest is not known yet (still queued) and is reported as processing.
        """
        try:
            response = await self._request("GET", f"/strategies/preview/{source_hash}/results")
        except ApiError as exc:
            if getattr(exc, "status", None) == 404:
                return PreviewResults(source_hash=source_hash, status="processing")
            raise

        return parse_preview_payload(response.json(), source_hash)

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