"""Platform client: snapshot parsing, error/stall surfacing and rate limits.

Offline: httpx.MockTransport stands in for api.0dtespx.com.
"""

import asyncio
from decimal import Decimal

import httpx
import pytest

from backend.optimizers.manager import OptimizerManager, PreviewFailed
from packages.zerodtespx_api.dtespx_client import DteSpxClient, MockDteSpxClient, RateLimitError
from packages.zerodtespx_api.dtespx_client.client import (
    CAPACITY_RETRY_SECONDS,
    is_capacity_error,
    parse_preview_payload,
)
from packages.zerodtespx_api.dtespx_client.exceptions import ApiError
from packages.zerodtespx_api.dtespx_client.models import PreviewResults

DAY = {"date": "2024-01-02", "net_pnl": "100", "gross_pnl": "103", "num_filled": 2,
       "num_orders": 2, "nlv": "100100"}


def snapshot(**fields):
    return {"snapshot": {"source_hash": "h1", **fields}}


def client_for(handler, **kwargs):
    client = DteSpxClient(token="t", base_url="https://api.example.invalid", **kwargs)
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     base_url="https://api.example.invalid")
    return client


@pytest.fixture
def no_sleep(monkeypatch):
    slept = []

    async def fake_sleep(seconds, *args, **kwargs):
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return slept


# ---------------------------------------------------------------------------
# parse_preview_payload
# ---------------------------------------------------------------------------


class TestSnapshotParsing:
    def test_complete_snapshot(self):
        payload = snapshot(exec_status="idle", covered_days=1, total_sessions=1,
                           results={"metrics": {"ending_nlv": "100100"}, "days": [DAY]})
        res = parse_preview_payload(payload, "h1")
        assert res.status == "completed"
        assert res.metrics["ending_nlv"] == Decimal("100100")
        assert res.daily_pnls == [DAY]  # rows kept intact (nlv, gross, net)
        assert res.raw == payload

    def test_processing_snapshot_keeps_progress(self):
        # MET-DESIGN-2: coverage and exec_status are reported while in flight.
        res = parse_preview_payload(snapshot(exec_status="running", covered_days=500,
                                             total_sessions=1046, results=None), "h1")
        assert res.status == "processing"
        assert (res.covered_days, res.total_sessions, res.exec_status) == (500, 1046, "running")

    def test_partial_days_are_not_complete(self):
        res = parse_preview_payload(snapshot(covered_days=1, total_sessions=2,
                                             results={"metrics": {}, "days": [DAY]}), "h1")
        assert res.status == "processing"

    def test_missing_coverage_requires_idle_executor(self):
        busy = parse_preview_payload(snapshot(results={"metrics": {}, "days": [DAY]}), "h1")
        assert busy.status == "processing"
        idle = parse_preview_payload(snapshot(exec_status="idle", results={"metrics": {}, "days": [DAY]}), "h1")
        assert idle.status == "completed"

    @pytest.mark.parametrize("fields,text", [
        ({"error": "line 12: undefined name 'foo'"}, "undefined name"),
        ({"error": {"code": "runtime_error", "message": "division by zero", "line": 40}}, "division by zero"),
        ({"exec_status": "error", "message": "strategy crashed"}, "strategy crashed"),
        ({"exec_status": "failed"}, "exec_status='failed'"),
        ({"results": {"error": "bad leg"}}, "bad leg"),
    ])
    def test_platform_errors_become_failed(self, fields, text):
        # MET-8: a platform-side failure is surfaced instead of "processing".
        res = parse_preview_payload(snapshot(covered_days=3, total_sessions=10, **fields), "h1")
        assert res.status == "failed"
        assert text in res.error

    @pytest.mark.parametrize("blank", [
        None, "", "  ", False, 0, {}, [], {"code": None}, {"code": None, "message": ""},
        {"message": "", "line": None, "column": None}, [None, ""], [{}], {"detail": {"message": None}},
    ])
    def test_blank_error_field_does_not_fail_a_complete_snapshot(self, blank):
        # Review R1: "error": {} (or [], or an all-null object) on success must not
        # turn a fully covered backtest into a failed run.
        payload = snapshot(exec_status="idle", covered_days=1, total_sessions=1, error=blank,
                           results={"metrics": {"ending_nlv": "100100"}, "days": [DAY], "error": blank})
        res = parse_preview_payload(payload, "h1")
        assert res.status == "completed"
        assert res.error is None

    def test_blank_error_with_failed_exec_status_still_fails(self):
        res = parse_preview_payload(snapshot(exec_status="error", error={}, covered_days=0,
                                             total_sessions=1), "h1")
        assert res.status == "failed"
        assert "exec_status='error'" in res.error

    @pytest.mark.parametrize("error,text", [
        (["line 3: bad leg", "line 9: bad leg", "line 3: bad leg"], "line 3: bad leg; line 9: bad leg"),
        ([{"message": "division by zero", "line": 4}], "division by zero (line 4)"),
        ({"code": None, "message": "boom", "line": 7}, "boom (line 7)"),
        ({"detail": {"message": "nested"}}, "nested"),
        ({"line": 5}, "without a message (line 5)"),
        ({"reason": "quota"}, '{"reason":"quota"}'),
        (True, "without a message"),
    ])
    def test_non_blank_error_shapes_fail_with_readable_text(self, error, text):
        res = parse_preview_payload(snapshot(exec_status="idle", covered_days=1, total_sessions=1,
                                             error=error, results={"metrics": {}, "days": [DAY]}), "h1")
        assert res.status == "failed"
        assert res.error == text or text in res.error

    def test_null_and_nested_metrics_parse(self):
        # MET-13: these used to raise a ValidationError that was retried for an hour.
        payload = snapshot(covered_days=1, total_sessions=1, results={
            "metrics": {"ending_nlv": "100000", "sharpe_annualized": None,
                        "monthly": {"2024-01": "5"}, "note": "n/a"},
            "days": [DAY]})
        res = parse_preview_payload(payload, "h1")
        assert res.status == "completed"
        assert res.metrics["sharpe_annualized"] is None
        assert res.metrics["monthly"] == {"2024-01": "5"}
        assert res.metrics["note"] == "n/a"

    def test_orders_kept_apart_from_trades(self):
        day = {**DAY, "orders": [{"side": "sell", "price": "1.20"}]}
        res = parse_preview_payload(snapshot(covered_days=1, total_sessions=1,
                                             results={"metrics": {}, "days": [day]}), "h1")
        assert res.trades == []
        assert res.orders == [{"session_date": "2024-01-02", "side": "sell", "price": "1.20"}]
        assert "orders" not in res.daily_pnls[0]

    def test_flat_payload_without_snapshot_wrapper(self):
        res = parse_preview_payload({"covered_days": 1, "total_sessions": 1,
                                     "results": {"metrics": {}, "days": [DAY]}}, "h1")
        assert res.status == "completed"


# ---------------------------------------------------------------------------
# HTTP behaviour
# ---------------------------------------------------------------------------


class TestRateLimit:
    @pytest.mark.asyncio
    async def test_429_without_retry_after_backs_off(self, no_sleep):
        # MET-21: used to raise TypeError (int ** str).
        calls = []

        def handler(request):
            calls.append(request)
            if len(calls) < 3:
                return httpx.Response(429, text="slow down")
            return httpx.Response(200, json=snapshot(exec_status="running", covered_days=0, total_sessions=5))

        client = client_for(handler, max_retries=3)
        res = await client.preview_results("h1")
        assert res.status == "processing"
        assert len(calls) == 3
        assert len(no_sleep) == 2 and all(0 < s <= 30 for s in no_sleep)
        await client.close()

    @pytest.mark.asyncio
    async def test_429_exhausted_raises_rate_limit_error(self, no_sleep):
        client = client_for(lambda r: httpx.Response(429, text="slow down"), max_retries=1)
        with pytest.raises(RateLimitError) as info:
            await client.preview_results("h1")
        assert isinstance(info.value.retry_after, float)
        await client.close()

    def test_retry_after_header_forms(self):
        client = DteSpxClient(token="t")
        req = httpx.Request("GET", "https://x")
        assert client._parse_retry_after(httpx.Response(429, headers={"Retry-After": "7"}, request=req)) == 7.0
        assert client._parse_retry_after(httpx.Response(429, headers={"Retry-After": "9999"}, request=req)) == 120.0
        dated = client._parse_retry_after(
            httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}, request=req))
        assert dated == 0.0  # a date in the past: retry now
        backoff = client._parse_retry_after(httpx.Response(429, request=req), attempt=2)
        assert 4.0 <= backoff < 5.0

    def test_retry_hints_in_the_json_body(self):
        # The platform may say how long to wait in the body instead of a header.
        client = DteSpxClient(token="t")
        req = httpx.Request("GET", "https://x")
        body = lambda **b: httpx.Response(429, json=b, request=req)
        assert client._parse_retry_after(body(retry_after_seconds=12)) == 12.0
        assert client._parse_retry_after(body(retry_after="4.5")) == 4.5
        assert client._parse_retry_after(body(retry_after_seconds=1e9)) == 120.0
        capacity = client._parse_retry_after(body(error="too_many_active_backtests"), attempt=0)
        assert CAPACITY_RETRY_SECONDS <= capacity < 30.0

    @pytest.mark.asyncio
    async def test_a_refused_submission_is_raised_at_once_with_its_code(self, no_sleep):
        # The sweep's back-pressure decides when (and in which order) refused
        # submissions go again, so the client sends one POST per refusal.
        posts = []

        def handler(request):
            posts.append(request)
            return httpx.Response(429, json={"error": "too_many_active_backtests", "message": "3 active"})

        client = client_for(handler, max_retries=3)
        with pytest.raises(RateLimitError) as info:
            await client.preview_strategy(source="A = 1")
        assert len(posts) == 1 and no_sleep == []
        assert info.value.code == "too_many_active_backtests"
        assert info.value.body == {"error": "too_many_active_backtests", "message": "3 active"}
        assert info.value.retry_after >= CAPACITY_RETRY_SECONDS   # the caller's minimum wait
        assert is_capacity_error(info.value)
        stats = client.retry_stats
        assert stats["total"] == 0 and stats["exhausted"] == 0 and client._not_before == 0.0
        await client.close()

    @pytest.mark.asyncio
    async def test_a_capacity_429_on_another_request_is_still_retried(self, no_sleep):
        answers = iter([httpx.Response(429, json={"error": "too_many_active_backtests"}),
                        httpx.Response(200, json={"valid": True})])
        client = client_for(lambda r: next(answers), max_retries=3)
        await client._request("POST", "/strategies/validate", json_data={"source": "A = 1"})
        assert client.retry_stats["by_kind"]["rate_limited"] == 1
        assert no_sleep and no_sleep[0] >= CAPACITY_RETRY_SECONDS
        await client.close()

    @pytest.mark.asyncio
    async def test_a_request_rate_429_on_a_submission_is_still_retried(self, no_sleep):
        answers = iter([httpx.Response(429, headers={"Retry-After": "2"}, json={"error": "rate_limited"}),
                        httpx.Response(200, json={"source_hash": "abc", "status": "processing"})])
        client = client_for(lambda r: next(answers), max_retries=3)
        response = await client.preview_strategy(source="A = 1")
        assert response.source_hash == "abc" and client.retry_stats["by_kind"]["rate_limited"] == 1
        await client.close()

    @pytest.mark.parametrize("exc, capacity", [
        (RateLimitError(429, "slow"), True),
        (ApiError(429, "slow"), True),
        (ApiError(409, "busy", code="too_many_active_backtests"), True),
        (ApiError(400, "busy", body={"error": "too_many_active_backtests"}), True),
        (ApiError(400, "line 3: bad", code="invalid_source"), False),
        (ApiError(500, "boom"), False),
        (ValueError("x"), False),
    ])
    def test_capacity_errors(self, exc, capacity):
        assert is_capacity_error(exc) is capacity


class TestHealthWithoutLogin:
    @pytest.mark.asyncio
    async def test_health_sends_no_auth_header(self):
        seen = {}

        def handler(request):
            seen.update(request.headers)
            return httpx.Response(200)

        client = DteSpxClient(base_url="https://api.example.invalid")
        client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                         base_url="https://api.example.invalid")
        assert (await client.health()).status == "ok"
        assert "authorization" not in seen
        await client.close()


# ---------------------------------------------------------------------------
# OptimizerManager._wait_for_preview
# ---------------------------------------------------------------------------


class _ScriptedClient:
    """Returns the scripted PreviewResults (or raises the scripted exception)."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    async def preview_results(self, source_hash):
        self.calls += 1
        item = self.script[min(self.calls - 1, len(self.script) - 1)]
        if isinstance(item, Exception):
            raise item
        return item


def _results(**fields):
    return PreviewResults(source_hash="h1", **fields)


@pytest.fixture
def manager():
    return OptimizerManager(db=object())


class TestWaitForPreview:
    @pytest.mark.asyncio
    async def test_platform_failure_is_raised_with_its_text(self, manager):
        client = _ScriptedClient([
            _results(status="processing", covered_days=0, total_sessions=10),
            parse_preview_payload(snapshot(exec_status="error", error="NameError: foo"), "h1"),
        ])
        with pytest.raises(PreviewFailed, match="NameError: foo") as info:
            await manager._wait_for_preview(client, "h1", timeout_seconds=5, poll_interval=0)
        assert client.calls == 2
        assert info.value.raw_payload["snapshot"]["error"] == "NameError: foo"

    @pytest.mark.asyncio
    async def test_stalled_coverage_fails_early(self, manager):
        client = _ScriptedClient([_results(status="processing", covered_days=c, total_sessions=10,
                                           exec_status="running") for c in (2, 4, 4)])
        with pytest.raises(PreviewFailed, match=r"stalled at 4/10"):
            await manager._wait_for_preview(client, "h1", timeout_seconds=5, poll_interval=0.01,
                                            stall_seconds=0.05)

    @pytest.mark.asyncio
    async def test_queued_run_is_not_a_stall(self, manager):
        client = _ScriptedClient([_results(status="processing", covered_days=0, total_sessions=10,
                                           exec_status="queued")])
        with pytest.raises(PreviewFailed, match=r"timed out .* at 0/10 sessions \(exec_status='queued'"):
            await manager._wait_for_preview(client, "h1", timeout_seconds=0.2, poll_interval=0.01,
                                            stall_seconds=0.02)

    @pytest.mark.asyncio
    async def test_progressing_run_completes(self, manager):
        done = parse_preview_payload(snapshot(covered_days=2, total_sessions=2,
                                              results={"metrics": {}, "days": [DAY, DAY]}), "h1")
        client = _ScriptedClient([_results(status="processing", covered_days=1, total_sessions=2), done])
        assert await manager._wait_for_preview(client, "h1", timeout_seconds=5, poll_interval=0) is done

    @pytest.mark.asyncio
    async def test_unparseable_payload_is_not_retried(self, manager):
        from pydantic import ValidationError

        try:
            PreviewResults(status=object())
        except ValidationError as exc:
            error = exc
        client = _ScriptedClient([error])
        with pytest.raises(PreviewFailed, match="could not be parsed"):
            await manager._wait_for_preview(client, "h1", timeout_seconds=5, poll_interval=0)
        assert client.calls == 1

    @pytest.mark.asyncio
    async def test_rate_limit_while_polling_keeps_waiting(self, manager):
        done = parse_preview_payload(snapshot(covered_days=1, total_sessions=1,
                                              results={"metrics": {}, "days": [DAY]}), "h1")
        client = _ScriptedClient([RateLimitError(429, "slow", retry_after=0.0), done])
        assert await manager._wait_for_preview(client, "h1", timeout_seconds=5, poll_interval=0) is done

    @pytest.mark.asyncio
    async def test_programming_errors_are_not_swallowed(self, manager):
        client = _ScriptedClient([TypeError("bug")])
        with pytest.raises(TypeError):
            await manager._wait_for_preview(client, "h1", timeout_seconds=5, poll_interval=0)


# ---------------------------------------------------------------------------
# Mock client
# ---------------------------------------------------------------------------


class TestMockClient:
    @pytest.mark.asyncio
    async def test_results_are_deterministic_per_source_and_vary_across_sources(self):
        async def run(source):
            mock = MockDteSpxClient()
            preview = await mock.preview_strategy(source=source)
            return await mock.preview_results(preview.source_hash)

        a1, a2, b = await run("A = 1"), await run("A = 1"), await run("A = 2")
        assert a1.status == a2.status == b.status == "completed"
        assert a1.metrics == a2.metrics and a1.daily_pnls == a2.daily_pnls
        assert a1.metrics["ending_nlv"] != b.metrics["ending_nlv"]
        assert len(a1.daily_pnls) == MockDteSpxClient.MOCK_SESSIONS

    def test_snapshot_is_platform_shaped_and_reconciles(self):
        payload = MockDteSpxClient.synthetic_snapshot("A = 1", "h")
        res = parse_preview_payload(payload, "h")
        total = sum(Decimal(d["net_pnl"]) for d in res.daily_pnls)
        assert res.metrics["ending_nlv"] - Decimal("100000") == total
        assert set(res.metrics) == {"ending_nlv", "total_return", "win_rate", "fees", "n_trading_days"}


class TestMockValidation:
    """UI-27: the mock parses the Starlark it is asked to validate (offline only)."""

    @pytest.mark.asyncio
    async def test_syntax_errors_are_reported_with_their_position(self):
        pytest.importorskip("starlark")
        result = await MockDteSpxClient().validate_strategy("def on_tick(ctx:\n    pass\n")
        assert result.valid is False and result.error == "invalid_source"
        assert "strategy.star:2:5" in result.message and result.errors == [result.message]
        assert result.mock is True

    @pytest.mark.asyncio
    async def test_generated_code_is_valid_and_words_in_comments_are_not_statements(self):
        from backend.starlark_gen import generate_strategy_code

        code = generate_strategy_code("mock_ok", {"STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.1,
                                                  "signal_type": "time"})
        result = await MockDteSpxClient().validate_strategy(code + "\n# everything except imports\n")
        assert result.valid is True and result.errors == []

    def test_fallback_without_the_parser_catches_python_statements(self, monkeypatch):
        import builtins

        from packages.zerodtespx_api.dtespx_client import mock

        real_import = builtins.__import__

        def no_starlark(name, *args, **kwargs):
            if name == "starlark":
                raise ImportError("not installed")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_starlark)
        assert mock._starlark_syntax_errors("import os\nx = 1\n") == ["Starlark does not support imports"]
        assert mock._starlark_syntax_errors("x = 1  # except in a comment\n") == []
        assert mock._starlark_syntax_errors("try:\n    x = 1\nexcept:\n    pass\n") == [
            "Starlark does not support try/except"]
