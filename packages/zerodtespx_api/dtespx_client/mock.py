"""Mock client for testing without network access."""

from __future__ import annotations

import asyncio
import hashlib
import random
import json
import time
from decimal import Decimal
from typing import Any, Optional

from .models import (
    HealthResponse,
    PreviewRequest,
    PreviewResponse,
    PreviewResults,
    UserResponse,
    ValidationResult,
)


class MockDteSpxClient:
    """Mock client that simulates API responses for testing."""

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
        """Return mock validation result."""
        await self._maybe_fail()
        
        # Simple validation: check for common errors
        errors = []
        if "import " in source:
            errors.append("Starlark does not support imports")
        if "class " in source:
            errors.append("Starlark does not support classes")
        if "try:" in source or "except" in source:
            errors.append("Starlark does not support try/except")
        
        return ValidationResult(
            valid=len(errors) == 0,
            errors=errors,
            warnings=[],
        )

    async def preview_strategy(
        self,
        *,
        source: Optional[str] = None,
        config: Optional[dict] = None,
        abandon_hash: Optional[str] = None,
    ) -> PreviewResponse:
        """Return mock preview response."""
        await self._maybe_fail()
        
        # Generate deterministic hash
        content = json.dumps({"source": source, "config": config}, sort_keys=True)
        source_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
        
        response = PreviewResponse(
            source_hash=source_hash,
            status="processing",
            position_count=0,
        )
        self._previews[source_hash] = response
        
        # Simulate async processing
        asyncio.create_task(self._simulate_preview_processing(source_hash))
        
        return response

    async def _simulate_preview_processing(self, source_hash: str) -> None:
        """Simulate preview processing completion."""
        await asyncio.sleep(0.1)  # Simulate work
        
        # Generate mock results
        self._results[source_hash] = {
            "status": "completed",
            "metrics": {
                "total_pnl": "1234.56",
                "win_rate": "0.65",
                "sharpe_ratio": "1.23",
                "max_drawdown": "-456.78",
                "trade_count": 42,
                "avg_trade_pnl": "29.40",
                "profit_factor": "1.85",
            },
            "daily_pnls": [
                {"date": "2024-01-02", "pnl": "45.67"},
                {"date": "2024-01-03", "pnl": "-23.45"},
                {"date": "2024-01-04", "pnl": "67.89"},
            ],
            "trades": [
                {
                    "entry_time": "09:35:00",
                    "exit_time": "10:15:00",
                    "pnl": "34.56",
                    "direction": "long",
                },
                {
                    "entry_time": "11:20:00",
                    "exit_time": "12:05:00",
                    "pnl": "-12.34",
                    "direction": "short",
                },
            ],
        }

    async def preview_results(self, source_hash: str) -> PreviewResults:
        """Return mock preview results."""
        await self._maybe_fail()
        
        await asyncio.sleep(0.05)  # Simulate processing time
        
        if source_hash not in self._results:
            # Not ready yet
            return PreviewResults(
                status="processing",
                metrics={},
                daily_pnls=[],
                trades=[],
            )
        
        data = self._results[source_hash]
        return PreviewResults(**data)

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