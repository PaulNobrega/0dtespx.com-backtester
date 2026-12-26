"""Mock client for testing without network access.

Every result it returns is synthetic. The backend tags runs made with this
client ``data_source="mock"`` so they can never be mistaken for platform data.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from .client import parse_preview_payload
from .models import (
    HealthResponse,
    PreviewResponse,
    PreviewResults,
    UserResponse,
    ValidationResult,
)


#: Generated-code header lines that change on every generation (timestamps).
_VOLATILE_LINE = re.compile(r"^\s*#\s*Generated\s*:.*$", re.IGNORECASE | re.MULTILINE)


def _stable_source(source: Optional[str]) -> Optional[str]:
    """The source without its volatile timestamp line, so the same strategy
    always gets the same synthetic result."""
    if source is None:
        return None
    return _VOLATILE_LINE.sub("", source.replace("\r\n", "\n"))


#: Python statements Starlark has no syntax for (fallback check without a parser).
_PYTHON_ONLY = (
    (re.compile(r"^\s*(import\s|from\s+\S+\s+import\s)", re.MULTILINE), "Starlark does not support imports"),
    (re.compile(r"^\s*class\s", re.MULTILINE), "Starlark does not support classes"),
    (re.compile(r"^\s*(try\s*:|except\b)", re.MULTILINE), "Starlark does not support try/except"),
)


def _starlark_syntax_errors(source: str) -> list[str]:
    """Syntax problems of ``source`` as standard Starlark (empty when it parses)."""
    try:
        import starlark as _starlark  # starlark-pyo3
    except ImportError:
        return [message for pattern, message in _PYTHON_ONLY if pattern.search(source)]
    try:
        _starlark.parse("strategy.star", source, _starlark.Dialect.standard())
    except _starlark.StarlarkError as exc:
        text = str(exc).strip()
        return [text[len("error: "):] if text.startswith("error: ") else text]
    return []


class MockDteSpxClient:
    """Mock client that simulates API responses for testing.

    Results are a deterministic function of the submitted source (ignoring the
    generator's ``# Generated:`` timestamp line), so the same parameters give
    the same synthetic metrics and different parameters give different ones.
    """

    def __init__(self, *, simulate_failures: bool = False, fail_rate: float = 0.1):
        self.simulate_failures = simulate_failures
        self.fail_rate = fail_rate
        self.token = "mock_token_12345"
        self._previews: dict[str, PreviewResponse] = {}
        self._results: dict[str, dict] = {}

    async def authenticate(self, email: str, password: str) -> None:
        """Simulate successful authentication."""
        # No-op

    async def logout(self) -> None:
        """Simulate logout."""
        # No-op

    async def _maybe_fail(self) -> None:
        """Simulate random failures."""
        if self.simulate_failures and random.random() < self.fail_rate:
            raise ConnectionError("Simulated network failure")

    async def health(self) -> HealthResponse:
        """Return mock health status."""
        await self._maybe_fail()
        return HealthResponse(status="ok", version="mock")

    async def get_user(self) -> UserResponse:
        """Return mock user info."""
        await self._maybe_fail()
        return UserResponse(
            email="test@example.com",
            usage_percent=42.5,
            plan="premium",
        )

    async def validate_strategy(self, source: str) -> ValidationResult:
        """Offline syntax check of a strategy (never a platform validation).

        The source is parsed as standard Starlark with ``starlark-pyo3`` when
        it is installed, so a syntax error is reported with its line and
        column like the platform's ``invalid_source`` message. Without the
        parser only Python-only statements (import, class, try/except) are
        caught. Platform-specific checks (the ``ctx`` API, the 24 KB limit
        ...) are not simulated. ``mock=True`` marks the answer.
        """
        await self._maybe_fail()
        errors = _starlark_syntax_errors(source or "")
        return ValidationResult(
            valid=not errors,
            error="invalid_source" if errors else None,
            message=errors[0] if errors else None,
            errors=errors,
            warnings=[],
            mock=True,
        )

    #: Synthetic backtests cover this many business-day sessions from MOCK_START.
    MOCK_SESSIONS = 60
    MOCK_START = date(2024, 1, 2)
    MOCK_STARTING_CAPITAL = Decimal("100000")
    #: Window label and slippage setting as the live snapshot reports them.
    MOCK_WINDOW_LABEL = "all trading sessions"
    MOCK_SLIPPAGE_SETTING = "0.05"

    async def preview_strategy(
        self,
        *,
        source: Optional[str] = None,
        config: Optional[dict] = None,
        abandon_hash: Optional[str] = None,
    ) -> PreviewResponse:
        """Queue a synthetic backtest whose results are a function of the source."""
        await self._maybe_fail()

        content = json.dumps({"source": _stable_source(source), "config": config}, sort_keys=True)
        source_hash = hashlib.sha256(content.encode()).hexdigest()[:16]

        response = PreviewResponse(
            source_hash=source_hash,
            status="processing",
            position_count=0,
        )
        self._previews[source_hash] = response
        self._results[source_hash] = self.synthetic_snapshot(content, source_hash)
        return response

    @classmethod
    def synthetic_snapshot(cls, content: str, source_hash: str) -> dict:
        """A platform-shaped results payload, deterministic in ``content``.

        Different sources produce different (but repeatable) P&L paths, so
        optimizers can be exercised offline. The payload carries the key set seen
        on the live platform (ending_nlv, total_return, win_rate, fees,
        n_trading_days) and day rows with net/gross P&L, fills and NLV, plus
        the live snapshot's window fields: ``date_from`` / ``date_to``,
        ``window_from`` / ``window_to`` (the first / last synthetic session),
        ``window_label`` ("all trading sessions"), ``session_dates``,
        ``update_allowed`` and ``slippage_setting`` ("0.05").
        Everything here is SYNTHETIC; runs produced from it are tagged ``mock``.
        """
        seed = int(hashlib.sha256(content.encode("utf-8")).hexdigest()[:16], 16)
        rng = random.Random(seed)
        edge = rng.uniform(-25.0, 35.0)
        spread = rng.uniform(30.0, 150.0)
        fill_rate = rng.uniform(0.35, 0.95)
        fee_per_fill = Decimal("1.60")

        capital = cls.MOCK_STARTING_CAPITAL
        nlv = capital
        days = []
        wins = losses = 0
        fees_total = Decimal("0")
        day = cls.MOCK_START
        while len(days) < cls.MOCK_SESSIONS:
            if day.weekday() < 5:
                if rng.random() < fill_rate:
                    fills = 2
                    fees = fee_per_fill * fills
                    net = Decimal(str(round(rng.gauss(edge, spread), 2)))
                    gross = net + fees
                    wins += net > 0
                    losses += net < 0
                else:
                    fills, fees, net, gross = 0, Decimal("0"), Decimal("0"), Decimal("0")
                fees_total += fees
                nlv += net
                days.append({
                    "date": day.isoformat(),
                    "net_pnl": str(net),
                    "gross_pnl": str(gross),
                    "fees": str(fees),
                    "num_filled": fills,
                    "num_orders": fills,
                    "nlv": str(nlv),
                })
            day += timedelta(days=1)

        decided = wins + losses
        metrics = {
            "ending_nlv": str(nlv),
            "total_return": str((nlv - capital) / capital),
            "win_rate": str(Decimal(wins) / Decimal(decided)) if decided else "0",
            "fees": str(fees_total),
            "n_trading_days": len(days),
        }
        session_dates = [d["date"] for d in days]
        return {
            "snapshot": {
                "source_hash": source_hash,
                "exec_status": "idle",
                "date_from": session_dates[0],
                "date_to": session_dates[-1],
                "window_from": session_dates[0],
                "window_to": session_dates[-1],
                "window_label": cls.MOCK_WINDOW_LABEL,
                "covered_days": len(days),
                "total_sessions": len(days),
                "session_dates": session_dates,
                "new_sessions_available": 0,
                "update_allowed": False,
                "slippage_setting": cls.MOCK_SLIPPAGE_SETTING,
                "results": {"metrics": metrics, "days": days},
            }
        }

    async def preview_results(self, source_hash: str) -> PreviewResults:
        """Return mock preview results (parsed exactly like the live client)."""
        await self._maybe_fail()

        if source_hash not in self._results:
            return PreviewResults(source_hash=source_hash, status="processing")
        return parse_preview_payload(self._results[source_hash], source_hash)

    async def abandon_preview(self, source_hash: str) -> None:
        """Abandon a preview."""
        await self._maybe_fail()
        self._previews.pop(source_hash, None)
        self._results.pop(source_hash, None)

    async def close(self) -> None:
        """Close client (no-op for mock)."""
        pass

    async def __aenter__(self) -> "MockDteSpxClient":
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.close()