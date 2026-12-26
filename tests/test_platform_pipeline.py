"""End to end: platform payload -> client parsing -> metrics -> DB -> /api/runs.

The payload has the live platform's shape (``{"snapshot": {exec_status,
covered_days, total_sessions, results: {metrics, days, equity_curve}}}``, see
data/live_probe.json) and carries the session series of the live baseline
run (tests/fixtures/live_baseline_sessions.json), so the expected numbers are the
ones verified against the platform UI during the audit.
"""

import asyncio
import json
import zlib
from decimal import Decimal
from functools import partial
from pathlib import Path

import httpx
import pytest

from backend.optimizers.manager import OptimizerManager
from packages.zerodtespx_api.dtespx_client.client import DteSpxClient
from sweep_fakes import fake_generate, params_of

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "live_baseline_sessions.json").read_text())
START = Decimal(FIXTURE["starting_capital"])
SESSIONS = [(d, Decimal(p)) for d, p in FIXTURE["sessions"]]
TOTAL = sum(p for _, p in SESSIONS)
FEE = Decimal("2.88")  # per traded session


def live_payload(source_hash, *, covered=None, sessions=SESSIONS):
    days, nlv, fees = [], START, Decimal(0)
    for i, (date, pnl) in enumerate(sessions):
        traded = pnl != 0
        nlv += pnl
        fees += FEE if traded else 0
        day = {
            "date": date,
            "net_pnl": str(pnl),
            "gross_pnl": str(pnl + (FEE if traded else 0)),
            "fees": str(FEE if traded else 0),
            "num_filled": 2 if traded else 0,
            "num_orders": 2 if traded else 0,
            "nlv": str(nlv),
        }
        if i == 0:  # working orders are not trades
            day["orders"] = [{"id": "o1", "status": "filled"}, {"id": "o2", "status": "filled"}]
        days.append(day)
    total_sessions = len(SESSIONS)
    return {
        "snapshot": {
            "source_hash": source_hash,
            "exec_status": "idle" if covered is None else "running",
            "covered_days": total_sessions if covered is None else covered,
            "total_sessions": total_sessions,
            "new_sessions_available": 0,
            "results": {
                "metrics": {
                    "ending_nlv": str(START + TOTAL),
                    "total_return": str(TOTAL / START),
                    "win_rate": "0.3621",
                    "fees": str(fees),
                    "n_trading_days": len(sessions),
                    "sharpe_annualized": "-2.6088",
                    "sortino": "-2.86",
                    "cagr": "-0.031505252051951316",
                    "profit_factor": "0.657",
                    # The platform's drawdown is a fraction; it must never land in USD.
                    "max_drawdown": "0.1123285",
                },
                "days": days,
                "equity_curve": [{"date": d["date"], "nlv": d["nlv"]} for d in days],
            },
        }
    }


class FakePlatform:
    """httpx transport speaking the platform's preview protocol."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)  # one per POST: "ok" | "fail"
        self.posts = []
        self.polls = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == "test-token"  # platform uses a bare token
        if request.method == "POST" and request.url.path == "/strategies/preview":
            source = json.loads(request.content)["source"]
            self.posts.append(source)
            source_hash = f"h{len(self.posts)}"
            self.polls[source_hash] = self.outcomes[len(self.posts) - 1]
            return httpx.Response(200, json={"queued": True, "snapshot": {"backtest_id": source_hash}})
        if request.method == "GET" and request.url.path.endswith("/results"):
            source_hash = request.url.path.split("/")[-2]
            outcome = self.polls[source_hash]
            count = self.polls.setdefault(f"{source_hash}#n", 0) + 1
            self.polls[f"{source_hash}#n"] = count
            if count == 1:
                return httpx.Response(404, json={"detail": "not found"})  # not started yet
            if outcome == "fail":
                return httpx.Response(200, json={"snapshot": {
                    "source_hash": source_hash, "exec_status": "error",
                    "error": "line 3: undefined name FOO", "covered_days": 0,
                    "total_sessions": len(SESSIONS)}})
            if count == 2:  # half-way snapshot: must not be recorded as finished
                return httpx.Response(200, json=live_payload(source_hash, covered=500, sessions=SESSIONS[:500]))
            return httpx.Response(200, json=live_payload(source_hash))
        return httpx.Response(404, json={"detail": f"unexpected {request.method} {request.url.path}"})


def platform_client(platform):
    client = DteSpxClient(token="test-token", base_url="https://platform.test", max_retries=0)
    client._http = httpx.AsyncClient(base_url=client.base_url, transport=httpx.MockTransport(platform))
    return client


def fast_manager(db, client):
    manager = OptimizerManager(api_client_factory=lambda: client, db=db)
    manager._wait_for_preview = partial(OptimizerManager._wait_for_preview, manager, poll_interval=0)
    return manager


def test_live_payload_through_client_metrics_db_and_api(api):
    platform = FakePlatform(["ok"])
    client = platform_client(platform)
    manager = fast_manager(api.db, client)

    async def run():
        try:
            return await manager._run_candidate_preview(
                client, "pcs_baseline", "time", {"SHORT_PUT_DELTA": 0.1}, starlark_code="# baseline source")
        finally:
            await client.close()

    code, results, metrics, trades = asyncio.run(run())
    assert platform.polls["h1#n"] == 3          # 404, partial, complete
    assert trades == [] and len(results.orders) == 2

    # Mapping (USD exact Decimal; percent/ratio floats; contract units)
    assert metrics["total_pnl"] == TOTAL == Decimal("-12498.24")
    assert metrics["max_drawdown"] == Decimal("12774.00")              # USD, from the equity series
    assert metrics["max_drawdown_pct"] == pytest.approx(12.7595, abs=1e-4)
    assert metrics["win_rate"] == pytest.approx(36.21)                 # fraction -> percent once
    assert metrics["sharpe_ratio"] == pytest.approx(-2.6088)           # platform figure wins
    assert metrics["cagr_pct"] == pytest.approx(-3.1505252051951316)
    assert metrics["stats_basis"] == "session"
    assert metrics["trade_count"] == (metrics["winning_trades"] + metrics["losing_trades"]
                                      + metrics["breakeven_trades"])
    assert metrics["fills_count"] == 2 * metrics["trade_count"]
    assert metrics["session_count"] == len(SESSIONS)
    curve = metrics["equity_curve"]
    assert len(curve) == len(SESSIONS)
    # JSON-ready points; cumulated in Decimal, so no float drift over 1051 sessions.
    assert curve[0] == {"date": "2022-06-16", "pnl": -104.88, "cum_pnl": -104.88,
                        "equity": 99895.12, "num_filled": 2}                      # day 1 kept
    assert curve[-1]["cum_pnl"] == -12498.24
    assert curve[-1]["equity"] == float(START + TOTAL)

    run_id = api.db.save_backtest_run(
        batch_id=None, param_hash="baseline", strategy_id="pcs_baseline", params={"SHORT_PUT_DELTA": 0.1},
        starlark_code=code, status="completed", metrics=metrics, raw_response=results.raw,
        data_source="live", source_hash=results.source_hash)

    detail = api.get(f"/api/runs/{run_id}").json()
    assert detail["total_pnl"] == -12498.24
    assert detail["max_drawdown"] == 12774.0
    assert detail["max_drawdown_pct"] == pytest.approx(12.7595, abs=1e-4)
    assert detail["win_rate"] == pytest.approx(36.21)
    assert detail["sharpe_ratio"] == pytest.approx(-2.6088)
    assert detail["starting_capital"] == 100000.0
    assert detail["final_equity"] == pytest.approx(100000 - 12498.24)
    assert detail["data_source"] == "live"
    assert detail["source_hash"] == "h1"
    assert detail["starlark_code"] == "# baseline source"
    assert detail["equity_curve"][0]["pnl"] == -104.88
    assert detail["equity_curve"][-1]["cum_pnl"] == -12498.24
    assert api.get(f"/api/runs/{run_id}/raw").json() == live_payload("h1")  # exactly as received

    # A live-sized payload is stored compact and zlib-compressed (review R1:
    # ~165 KB as text per run), and read back losslessly.
    row = api.db.get_backtest_run(run_id)
    assert row["raw_preview_response_json"] is None
    stored = zlib.decompress(row["raw_preview_response_z"]).decode("utf-8")
    assert ": " not in stored[:200]  # compact JSON
    assert json.loads(stored) == live_payload("h1")
    assert len(row["raw_preview_response_z"]) * 4 < len(stored)
    assert detail["has_raw_response"] is True


def test_sweep_records_code_raw_payload_and_failures(api):
    """run_sweep against the platform protocol: one success, one platform error.

    This checks the pipeline (submit, poll, persist), not the generator's
    definition rules, so the Starlark generator is the offline double used by
    the sweep tests; the recorded code must be exactly what was submitted.
    """
    platform = FakePlatform(["ok", "fail"])
    client = platform_client(platform)
    db = api.db
    strategy_uuid = db.save_strategy(
        strategy_id="pipeline-orb", name="pipeline", signal_type="orb",
        signal_config={"STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.1}, starlark_code="# stored")
    batch_id = db.create_sweep_batch(
        name="pipeline", strategy_ids=[strategy_uuid], sweep_mode="grid",
        objective_metric="total_pnl", objective_direction="maximize", budget_pct=100,
        overwrite_existing=True, concurrency=1, total_combinations=2, data_source="live")
    manager = fast_manager(db, client)
    manager._generate_code = fake_generate

    async def run():
        try:
            await manager.run_sweep(
                batch_id=batch_id, strategy_ids=[strategy_uuid], sweep_mode="grid",
                objective_metric="total_pnl", objective_direction="maximize", budget_pct=100,
                overwrite_existing=True, concurrency=1,
                optimizer_kwargs={"grid_params": {"SHORT_PUT_DELTA": {"values": [0.1, 0.2]}},
                                  "override_only": True})
        finally:
            await client.close()

    asyncio.run(run())

    batch = api.get(f"/api/sweeps/{batch_id}").json()
    assert batch["data_source"] == "live"
    runs = api.get(f"/api/runs?batch_id={batch_id}&sort=id&order=asc").json()["runs"]
    assert [r["status"] for r in runs] == ["completed", "failed"]
    ok, bad = (api.get(f"/api/runs/{r['id']}").json() for r in runs)

    assert ok["total_pnl"] == -12498.24 and ok["data_source"] == "live"
    assert ok["starlark_code"] == platform.posts[0]       # exactly what was backtested
    assert params_of(platform.posts[0])["SHORT_PUT_DELTA"] == 0.1
    assert params_of(platform.posts[1])["SHORT_PUT_DELTA"] == 0.2
    assert api.get(f"/api/runs/{ok['id']}/raw").json() == live_payload("h1")

    assert bad["total_pnl"] is None                     # nothing fabricated for a failure
    assert "line 3: undefined name FOO" in bad["error_message"]
    assert bad["starlark_code"] == platform.posts[1]    # the rejected source is kept
    assert api.get(f"/api/runs/{bad['id']}/raw").json()["snapshot"]["error"] == "line 3: undefined name FOO"
