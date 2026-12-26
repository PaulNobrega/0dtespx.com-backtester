"""Offline doubles for sweep tests.

* :func:`fake_generate` stands in for the Starlark generator: it embeds the
  candidate's parameters as JSON (plus the volatile ``# Generated:`` header the
  real generator writes), so tests do not depend on the generator's output.
* :class:`ParamPlatform` speaks the preview protocol the manager uses
  (``preview_strategy`` / ``preview_results`` / ``abandon_preview``) and
  returns platform-shaped metrics that are a deterministic function of the
  parameters, so the best candidate is known in advance.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any, Callable, Optional

PARAMS_MARK = "# PARAMS-JSON: "


def fake_generate(strategy_id: str, signal_type: str, params: dict[str, Any], *, variant: str = "") -> str:
    lines = [
        "# Auto-generated Starlark strategy (test double)",
        f"# Strategy ID: {strategy_id}",
        f"# Generated: {time.time()!r}",
        PARAMS_MARK + json.dumps(params, sort_keys=True),
        f"SIGNAL_TYPE = {signal_type!r}",
    ]
    if variant:
        lines.append(f"# generator variant {variant}")
    return "\n".join(lines) + "\n"


def params_of(source: str) -> dict[str, Any]:
    for line in source.splitlines():
        if line.startswith(PARAMS_MARK):
            return json.loads(line[len(PARAMS_MARK):])
    raise AssertionError("source was not produced by fake_generate")


def pnl_of(params: dict[str, Any]) -> float:
    """Total P&L: grows with delta and stop, falls with VIX_MIN."""
    d = float(params.get("SHORT_PUT_DELTA", 0.1))
    sl = float(params.get("STOP_LOSS_PCT", 100))
    vix = float(params.get("VIX_MIN", 12))
    return round(4000 * d + 3 * sl - 10 * vix, 2)


def drawdown_pct_of(params: dict[str, Any]) -> float:
    """Max drawdown %: grows with delta and stop (conflicts with P&L)."""
    d = float(params.get("SHORT_PUT_DELTA", 0.1))
    sl = float(params.get("STOP_LOSS_PCT", 100))
    return round(150 * d * d + 0.02 * sl, 6)


def platform_metrics(params: dict[str, Any]) -> dict[str, Any]:
    pnl = pnl_of(params)
    dd_pct = drawdown_pct_of(params)
    return {
        "starting_capital": "100000",
        "total_pnl": str(pnl),
        "max_drawdown": str(dd_pct / 100),              # platform fraction
        "max_drawdown_amount": str(-dd_pct * 1000),     # platform sends it negative
        "win_rate": str(round(0.3 + float(params.get("SHORT_PUT_DELTA", 0.1)), 4)),
        "sharpe_annualized": str(round(pnl / 1000, 6)),
    }


class ParamPlatform:
    """Preview-protocol double with parameter-dependent results.

    ``fail_when(params)`` makes a candidate fail on the platform; ``gate`` (an
    asyncio.Event) holds every result until set; ``delay`` sleeps per result.
    """

    def __init__(
        self,
        fail_when: Optional[Callable[[dict[str, Any]], bool]] = None,
        gate: Optional[asyncio.Event] = None,
        delay: float = 0.0,
        metrics: Callable[[dict[str, Any]], dict[str, Any]] = platform_metrics,
    ):
        self.fail_when = fail_when
        self.gate = gate
        self.delay = delay
        self.metrics = metrics
        self.submitted: list[str] = []
        self.abandoned: list[str] = []
        self.inflight = 0
        self.max_inflight = 0
        self._sources: dict[str, str] = {}

    @property
    def calls(self) -> int:
        return len(self.submitted)

    def submitted_params(self) -> list[dict[str, Any]]:
        return [params_of(s) for s in self.submitted]

    async def preview_strategy(self, source: Optional[str] = None, **_kwargs):
        self.submitted.append(source)
        source_hash = f"h{len(self.submitted)}"
        self._sources[source_hash] = source
        return SimpleNamespace(source_hash=source_hash)

    async def preview_results(self, source_hash: str):
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.delay:
                await asyncio.sleep(self.delay)
        finally:
            self.inflight -= 1
        params = params_of(self._sources[source_hash])
        if self.fail_when and self.fail_when(params):
            return SimpleNamespace(status="failed", error="synthetic platform error", metrics={},
                                   trades=[], daily_pnls=[], source_hash=source_hash,
                                   raw={"snapshot": {"error": "synthetic platform error"}})
        return SimpleNamespace(status="completed", metrics=self.metrics(params), trades=[], daily_pnls=[],
                               source_hash=source_hash, raw={"fake": True, "params": params})

    async def abandon_preview(self, source_hash: str) -> None:
        self.abandoned.append(source_hash)

    async def close(self) -> None:
        return None


STRATEGY_PARAMS = {
    "SHORT_PUT_DELTA": 0.1,
    "STOP_LOSS_PCT": 200,
    "VIX_MIN": 12,
    "STRUCTURE": "put_credit_spread",
}


def make_strategy(db, strategy_id: str = "sweep-orb", params: Optional[dict[str, Any]] = None,
                  signal_type: str = "orb", name: Optional[str] = None) -> str:
    return db.save_strategy(
        strategy_id=strategy_id,
        name=name or strategy_id,
        signal_type=signal_type,
        signal_config=dict(STRATEGY_PARAMS if params is None else params),
        starlark_code="# stored",
    )


def make_batch(db, strategy_uuids, mode: str = "grid", objectives=None, **kwargs) -> int:
    objectives = objectives or [{"metric": "total_pnl", "direction": "maximize"}]
    return db.create_sweep_batch(
        name=kwargs.pop("name", "test"), strategy_ids=list(strategy_uuids), sweep_mode=mode,
        objective_metric=objectives[0]["metric"], objective_direction=objectives[0]["direction"],
        budget_pct=kwargs.pop("budget_pct", 100), overwrite_existing=kwargs.pop("overwrite_existing", False),
        concurrency=kwargs.pop("concurrency", 1), total_combinations=kwargs.pop("total", 0),
        objectives=objectives, data_source="live",
    )
