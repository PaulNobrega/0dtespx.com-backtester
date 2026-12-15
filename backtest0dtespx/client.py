"""Synchronous client for the 0 DTE SPX Trading Simulator API (https://api.0dtespx.com).

Resources are grouped as attributes::

    api = Client.login("me@example.com", "password")
    s = api.practice.open("2025-01-15")          # a backtest day ($100k sandbox)
    api.practice.set_time(s["id"], "2025-01-15T15:00:00Z")
    api.practice.place_order(s["id"], "market", [leg(...)])

Responses are returned as parsed JSON (dicts/lists); money fields stay decimal strings,
exactly as the API sends them.
"""

from __future__ import annotations

import time as _time
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Union

import httpx

from .errors import ApiError, RateLimitError
from .instruments import rfc3339, snapshot_ts

DEFAULT_BASE_URL = "https://api.0dtespx.com"
Json = Any
TimeLike = Union[datetime, str]


class _Http:
    def __init__(self, token: Optional[str], base_url: str, timeout: float, max_retries: int,
                 transport: Optional[httpx.BaseTransport] = None):
        self.token = token
        self.max_retries = max_retries
        self.http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, transport=transport)

    def request(self, method: str, path: str, *, params: Optional[dict] = None,
                json: Any = None, headers: Optional[dict] = None, raw: bool = False) -> Any:
        hdrs = dict(headers or {})
        if self.token:
            hdrs["Authorization"] = self.token  # bare token, no "Bearer " prefix
        params = {k: v for k, v in (params or {}).items() if v is not None} or None
        attempt = 0
        while True:
            resp = self.http.request(method, path, params=params, json=json, headers=hdrs)
            if resp.status_code == 429 and attempt < self.max_retries:
                wait = _retry_after(resp)
                if wait is not None:
                    attempt += 1
                    _time.sleep(min(wait, 120.0))
                    continue
            break
        if resp.status_code >= 400:
            raise _error(resp)
        if resp.status_code == 204 or not resp.content:
            return None
        if raw:
            return resp.text
        if "json" in resp.headers.get("content-type", ""):
            return resp.json()
        return resp.text

    def close(self) -> None:
        self.http.close()


def _retry_after(resp: httpx.Response) -> Optional[float]:
    header = resp.headers.get("Retry-After")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    try:
        body = resp.json()
        if "retry_after_seconds" in body:
            return float(body["retry_after_seconds"])
        if body.get("error") == "too_many_active_backtests":
            return 3.0
    except Exception:
        pass
    return None


def _error(resp: httpx.Response) -> ApiError:
    code = message = body = None
    try:
        body = resp.json()
        if isinstance(body, dict):
            code = body.get("error")
            message = body.get("message")
    except Exception:
        pass
    message = message or resp.text or resp.reason_phrase
    if resp.status_code == 429:
        return RateLimitError(429, message, code, body, _retry_after(resp))
    return ApiError(resp.status_code, message, code, body)


class _Resource:
    def __init__(self, http: _Http):
        self._h = http


# --------------------------------------------------------------------------- auth / user
class Auth(_Resource):
    def check_email(self, email: str) -> Json:
        return self._h.request("POST", "/auth/check-email", json={"email": email})

    def send_verification_code(self, email: str) -> None:
        self._h.request("POST", "/auth/verify-email", json={"email": email})

    def register(self, email: str, verification_code: str, password: Optional[str] = None) -> str:
        body = {"email": email, "verification_code": verification_code}
        if password:
            body["password"] = password
        return self._h.request("POST", "/auth/register", json=body)["token"]

    def forgot_password(self, email: str) -> None:
        self._h.request("POST", "/auth/forgot-password", json={"email": email})

    def reset_password(self, token: str, new_password: str) -> None:
        self._h.request("POST", "/auth/reset-password",
                        json={"token": token, "new_password": new_password})

    def login(self, email: str, password: Optional[str] = None,
              verification_code: Optional[str] = None) -> str:
        body: Dict[str, Any] = {"email": email}
        if password is not None:
            body["password"] = password
        if verification_code is not None:
            body["verification_code"] = verification_code
        return self._h.request("POST", "/auth/sessions", json=body)["token"]

    def logout(self) -> None:
        self._h.request("DELETE", "/auth/sessions")


class User(_Resource):
    def get(self) -> Json:
        return self._h.request("GET", "/user")

    def update(self, **fields: Any) -> None:
        """PATCH /user: ``slippage``, ``fee_schedule``, ``email``/``password`` + ``verification_code``."""
        self._h.request("PATCH", "/user", json=fields)

    def send_delete_code(self) -> None:
        self._h.request("POST", "/user/delete-code")

    def delete(self, verification_code: str) -> Json:
        return self._h.request("POST", "/user/delete", json={"verification_code": verification_code})


# --------------------------------------------------------------------------- practice (backtests)
class Practice(_Resource):
    """Account-less replay of past trading days — the programmatic backtest surface."""

    def list(self) -> List[Json]:
        return self._h.request("GET", "/practice/sessions")

    def open(self, day: Union[date, str]) -> Json:
        """Open a new independent $100,000 session for a past date; clock starts at the open."""
        return self._h.request("POST", "/practice/sessions", json={"date": str(day)})

    def get(self, session_id: str) -> Json:
        return self._h.request("GET", f"/practice/sessions/{session_id}")

    def set_time(self, session_id: str, time: TimeLike) -> Json:
        """Advance/rewind the replay clock. Reaching ``end_time`` settles the day."""
        return self._h.request("PATCH", f"/practice/sessions/{session_id}",
                               json={"time": rfc3339(time)})

    def delete(self, session_id: str) -> None:
        self._h.request("DELETE", f"/practice/sessions/{session_id}")

    def history(self, session_id: str, interval: Optional[int] = None) -> List[Json]:
        return self._h.request("GET", f"/practice/sessions/{session_id}/history",
                               params={"interval": interval})

    def orders(self, session_id: str) -> List[Json]:
        return self._h.request("GET", f"/practice/sessions/{session_id}/orders")

    def get_order(self, session_id: str, order_id: str) -> Json:
        return self._h.request("GET", f"/practice/sessions/{session_id}/orders/{order_id}")

    def place_order(self, session_id: str, type: str, legs: Iterable[Json], *,
                    price: Optional[Any] = None, price_effect: Optional[str] = None,
                    stop_trigger: Optional[Any] = None) -> Json:
        """Place an order. ``market``/``stop`` must be single-leg; only ``limit`` may be multi-leg."""
        return self._h.request("POST", f"/practice/sessions/{session_id}/orders",
                               json=_order_body(type, legs, price, price_effect, stop_trigger))

    def cancel_order(self, session_id: str, order_id: str) -> None:
        self._h.request("DELETE", f"/practice/sessions/{session_id}/orders/{order_id}")

    def positions(self, session_id: str, at: Optional[TimeLike] = None) -> List[Json]:
        return self._h.request("GET", f"/practice/sessions/{session_id}/positions",
                               params={"at": rfc3339(at) if at else None})

    def transactions(self, session_id: str, at: Optional[TimeLike] = None) -> List[Json]:
        return self._h.request("GET", f"/practice/sessions/{session_id}/transactions",
                               params={"at": rfc3339(at) if at else None})

    def liquidate(self, session_id: str, method: str = "aggressive") -> Json:
        """Close all positions: ``smart`` (re-priced limits) or ``aggressive`` (market)."""
        return self._h.request("POST", f"/practice/sessions/{session_id}/liquidations",
                               json={"method": method})


def _order_body(type, legs, price, price_effect, stop_trigger) -> Dict[str, Any]:
    body: Dict[str, Any] = {"type": type, "legs": list(legs)}
    if price is not None:
        body["price"] = str(price)
    if price_effect is not None:
        body["price_effect"] = price_effect
    if stop_trigger is not None:
        body["stop_trigger"] = str(stop_trigger)
    return body


# --------------------------------------------------------------------------- live accounts
class Accounts(_Resource):
    """Persistent ``live_sim`` paper-trading accounts."""

    def list(self) -> List[Json]:
        return self._h.request("GET", "/accounts")

    def create(self, name: str, engine: str = "live_sim", description: Optional[str] = None) -> Json:
        body = {"name": name, "engine": engine}
        if description:
            body["description"] = description
        return self._h.request("POST", "/accounts", json=body)

    def get(self, account_id: str) -> Json:
        return self._h.request("GET", f"/accounts/{account_id}")

    def update(self, account_id: str, **fields: Any) -> Json:
        return self._h.request("PATCH", f"/accounts/{account_id}", json=fields)

    def delete(self, account_id: str) -> None:
        self._h.request("DELETE", f"/accounts/{account_id}")

    def analytics(self, account_id: str) -> Json:
        return self._h.request("GET", f"/accounts/{account_id}/analytics")

    def days(self, account_id: str) -> List[Json]:
        return self._h.request("GET", f"/accounts/{account_id}/days")

    def current_day(self, account_id: str) -> Optional[Json]:
        return self._h.request("GET", f"/accounts/{account_id}/days/current")

    def day(self, account_id: str, day: Union[date, str]) -> Json:
        return self._h.request("GET", f"/accounts/{account_id}/days/{day}")

    def history(self, account_id: str, day: Optional[Union[date, str]] = None,
                interval: Optional[int] = None) -> List[Json]:
        path = f"/accounts/{account_id}/days/{day}/history" if day else f"/accounts/{account_id}/history"
        return self._h.request("GET", path, params={"interval": interval})

    def orders(self, account_id: str, day: Optional[Union[date, str]] = None) -> List[Json]:
        return self._h.request("GET", _day_path(account_id, day, "orders"))

    def get_order(self, account_id: str, order_id: str) -> Json:
        return self._h.request("GET", f"/accounts/{account_id}/orders/{order_id}")

    def place_order(self, account_id: str, type: str, legs: Iterable[Json], *,
                    price: Optional[Any] = None, price_effect: Optional[str] = None,
                    stop_trigger: Optional[Any] = None, idempotency_key: Optional[str] = None,
                    dry_run: bool = False) -> Json:
        path = f"/accounts/{account_id}/orders" + ("/dry-run" if dry_run else "")
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._h.request("POST", path, headers=headers,
                               json=_order_body(type, legs, price, price_effect, stop_trigger))

    def replace_order(self, account_id: str, order_id: str, price: Any, price_effect: str,
                      idempotency_key: Optional[str] = None) -> Json:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._h.request("PUT", f"/accounts/{account_id}/orders/{order_id}", headers=headers,
                               json={"price": str(price), "price_effect": price_effect})

    def cancel_order(self, account_id: str, order_id: str, idempotency_key: Optional[str] = None) -> Any:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._h.request("DELETE", f"/accounts/{account_id}/orders/{order_id}", headers=headers)

    def positions(self, account_id: str, day: Optional[Union[date, str]] = None,
                  at: Optional[TimeLike] = None) -> List[Json]:
        return self._h.request("GET", _day_path(account_id, day, "positions"),
                               params={"at": rfc3339(at) if at else None})

    def transactions(self, account_id: str, day: Optional[Union[date, str]] = None,
                     at: Optional[TimeLike] = None) -> List[Json]:
        return self._h.request("GET", _day_path(account_id, day, "transactions"),
                               params={"at": rfc3339(at) if at else None})

    def liquidate(self, account_id: str, method: str = "smart",
                  day: Optional[Union[date, str]] = None) -> Json:
        return self._h.request("POST", _day_path(account_id, day, "liquidations"),
                               json={"method": method})

    def current_liquidation(self, account_id: str, day: Optional[Union[date, str]] = None) -> Json:
        return self._h.request("GET", _day_path(account_id, day, "liquidations/current"))


def _day_path(account_id: str, day: Optional[Union[date, str]], tail: str) -> str:
    if day:
        return f"/accounts/{account_id}/days/{day}/{tail}"
    return f"/accounts/{account_id}/{tail}"


# --------------------------------------------------------------------------- market data
class MarketData(_Resource):
    def sessions(self) -> Dict[str, Json]:
        """Map of ``YYYY-MM-DD`` -> ``{start-time, end-time, data-start-time, data-end-time, ...}``."""
        return self._h.request("GET", "/market-data/sessions")

    def strikes(self, day: Union[date, str]) -> List[int]:
        return self._h.request("GET", f"/market-data/strikes/{day}") or []

    def historical(self, day: Union[date, str], series: str = "spx,spxExpectedMove") -> List[Json]:
        """Aggregate series (``spx,vix,spxExpectedMove,spxOTMBids,spxExtrinsic``); 1s rows."""
        return self._h.request("GET", f"/market-data/historical/{day}", params={"series": series})

    def chain(self, timestamp: TimeLike) -> Dict[str, Json]:
        """Option chain at one UTC instant: ``{"put_5900": {bid, ask, delta}, "call_...": ...}``."""
        return self._h.request("GET", f"/market-data/option-chain-snapshots/{snapshot_ts(timestamp)}")

    def chain_range(self, start: TimeLike, end: TimeLike) -> List[Json]:
        """Up to 30 one-second chain snapshots."""
        return self._h.request(
            "GET", f"/market-data/option-chain-snapshots/{snapshot_ts(start)}/{snapshot_ts(end)}")

    def average_expected_move(self) -> List[Json]:
        return self._h.request("GET", "/market-data/average-expected-move")

    def options_prices(self, day: Union[date, str], items: List[Json]) -> List[Json]:
        """Net mid-price series for up to 4 legs: ``{direction, side, strike, quantity}``."""
        return self._h.request("POST", f"/market-data/options-prices/{day}", json={"items": items})


# --------------------------------------------------------------------------- strategies / portfolios / bots
class Strategies(_Resource):
    """Server-side Starlark/builder strategy backtests."""

    def list(self) -> List[Json]:
        return self._h.request("GET", "/strategies")["strategies"]

    def validate(self, source: str) -> Json:
        return self._h.request("POST", "/strategies/validate", json={"source": source})

    def preview(self, *, config: Optional[Json] = None, source: Optional[str] = None,
                abandon_hash: Optional[str] = None) -> Json:
        body: Dict[str, Any] = {}
        if config is not None:
            body["config"] = config
        if source is not None:
            body["source"] = source
        if abandon_hash:
            body["abandon_hash"] = abandon_hash
        return self._h.request("POST", "/strategies/preview", json=body)

    def preview_results(self, source_hash: str) -> Json:
        return self._h.request("GET", f"/strategies/preview/{source_hash}/results")

    def abandon_preview(self, source_hash: str) -> None:
        self._h.request("POST", "/strategies/preview/abandon", json={"source_hash": source_hash})

    def save(self, *, config: Optional[Json] = None, source: Optional[str] = None,
             draft_id: Optional[str] = None, privacy: Optional[str] = None) -> Json:
        body: Dict[str, Any] = {}
        for key, value in (("config", config), ("source", source),
                           ("draft_id", draft_id), ("privacy", privacy)):
            if value is not None:
                body[key] = value
        return self._h.request("POST", "/strategies", json=body)

    def get(self, strategy_id: str) -> Json:
        return self._h.request("GET", f"/strategies/{strategy_id}")

    def update(self, strategy_id: str, **fields: Any) -> Json:
        return self._h.request("PATCH", f"/strategies/{strategy_id}", json=fields)

    def delete(self, strategy_id: str) -> None:
        self._h.request("DELETE", f"/strategies/{strategy_id}")

    def source(self, strategy_id: str) -> Json:
        return self._h.request("GET", f"/strategies/{strategy_id}/source")

    def result_days(self, strategy_id: str) -> Json:
        return self._h.request("GET", f"/strategies/{strategy_id}/results/days")

    def result_days_csv(self, strategy_id: str) -> str:
        return self._h.request("GET", f"/strategies/{strategy_id}/results/days.csv", raw=True)

    def result_day(self, strategy_id: str, day: Union[date, str]) -> Json:
        return self._h.request("GET", f"/strategies/{strategy_id}/results/days/{day}")

    def update_results(self, strategy_id: str) -> Json:
        return self._h.request("POST", f"/strategies/{strategy_id}/results/update")


class Portfolios(_Resource):
    def list(self) -> Json:
        return self._h.request("GET", "/portfolios")

    def create(self, body: Json) -> Json:
        return self._h.request("POST", "/portfolios", json=body)

    def preview(self, body: Json) -> Json:
        return self._h.request("POST", "/portfolios/preview", json=body)

    def get(self, portfolio_id: str) -> Json:
        return self._h.request("GET", f"/portfolios/{portfolio_id}")

    def update(self, portfolio_id: str, **fields: Any) -> Json:
        return self._h.request("PATCH", f"/portfolios/{portfolio_id}", json=fields)

    def delete(self, portfolio_id: str) -> None:
        self._h.request("DELETE", f"/portfolios/{portfolio_id}")

    def update_results(self, portfolio_id: str) -> Json:
        return self._h.request("POST", f"/portfolios/{portfolio_id}/results/update")

    def result_days_csv(self, portfolio_id: str) -> str:
        return self._h.request("GET", f"/portfolios/{portfolio_id}/results/days.csv", raw=True)

    def result_day(self, portfolio_id: str, day: Union[date, str]) -> Json:
        return self._h.request("GET", f"/portfolios/{portfolio_id}/results/days/{day}")


class Bots(_Resource):
    """Live paper-trading bots that run a saved strategy."""

    def list(self) -> Json:
        return self._h.request("GET", "/bots")

    def create(self, strategy_id: str, name: str, **fields: Any) -> Json:
        return self._h.request("POST", "/bots",
                               json={"strategy_id": strategy_id, "name": name, **fields})

    def get(self, bot_id: str) -> Json:
        return self._h.request("GET", f"/bots/{bot_id}")

    def update(self, bot_id: str, **fields: Any) -> Json:
        return self._h.request("PATCH", f"/bots/{bot_id}", json=fields)

    def delete(self, bot_id: str) -> None:
        self._h.request("DELETE", f"/bots/{bot_id}")

    def summary(self, bot_id: str) -> Json:
        return self._h.request("GET", f"/bots/{bot_id}/summary")

    def analytics(self, bot_id: str) -> Json:
        return self._h.request("GET", f"/bots/{bot_id}/analytics")

    def sessions(self, bot_id: str) -> Json:
        return self._h.request("GET", f"/bots/{bot_id}/sessions")

    def session(self, bot_id: str, session_id: str, part: str = "") -> Json:
        """``part`` is '' or one of orders, positions, transactions, trades, financials,
        history, decision-log, liquidations."""
        suffix = f"/{part}" if part else ""
        return self._h.request("GET", f"/bots/{bot_id}/sessions/{session_id}{suffix}")


# --------------------------------------------------------------------------- facade
class Client:
    """Entry point. Build with a token, or use :meth:`login`."""

    def __init__(self, token: Optional[str] = None, *, base_url: str = DEFAULT_BASE_URL,
                 timeout: float = 60.0, max_retries: int = 3,
                 transport: Optional[httpx.BaseTransport] = None):
        self._http = _Http(token, base_url, timeout, max_retries, transport)
        self.auth = Auth(self._http)
        self.user = User(self._http)
        self.practice = Practice(self._http)
        self.accounts = Accounts(self._http)
        self.market_data = MarketData(self._http)
        self.strategies = Strategies(self._http)
        self.portfolios = Portfolios(self._http)
        self.bots = Bots(self._http)

    @classmethod
    def login(cls, email: str, password: str, **kwargs: Any) -> "Client":
        client = cls(None, **kwargs)
        client._http.token = client.auth.login(email, password)
        return client

    @property
    def token(self) -> Optional[str]:
        return self._http.token

    def health(self) -> bool:
        try:
            self._http.request("GET", "/health")
            return True
        except Exception:
            return False

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
