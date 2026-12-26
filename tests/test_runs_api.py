"""HTTP contract of the runs/metrics/health endpoints (FastAPI TestClient)."""

import csv
import io
import json
from decimal import Decimal

import pytest

from backend import main
from backend.metrics import METRIC_DEFINITIONS, compute_run_metrics

DAYS = [
    {"date": "2024-01-02", "net_pnl": "100", "gross_pnl": "103", "num_filled": 2, "nlv": "100100"},
    {"date": "2024-01-03", "net_pnl": "-50", "gross_pnl": "-47", "num_filled": 2, "nlv": "100050"},
    {"date": "2024-01-04", "net_pnl": "0", "gross_pnl": "0", "num_filled": 0, "nlv": "100050"},
    {"date": "2024-01-05", "net_pnl": "200", "gross_pnl": "203", "num_filled": 2, "nlv": "100250"},
]


def metrics_for(scale=1, win_rate=None):
    days = [{**d, "net_pnl": str(Decimal(d["net_pnl"]) * scale)} for d in DAYS]
    platform = {"starting_capital": "100000", "fees": "6"}
    if win_rate is not None:
        platform["win_rate"] = win_rate
    return compute_run_metrics(platform_metrics=platform, days=days)


def seed(db, param_hash, *, status="completed", scale=1, batch_id=None, strategy_id="strat_a",
         data_source="live", win_rate=None, raw=None):
    return db.save_backtest_run(
        batch_id=batch_id, param_hash=param_hash, strategy_id=strategy_id,
        params={"SHORT_PUT_DELTA": 0.1, "SCALE": scale}, starlark_code=f"# code {param_hash}",
        status=status, metrics=metrics_for(scale, win_rate) if status == "completed" else None,
        raw_response=raw if raw is not None else {"snapshot": {"source_hash": param_hash}},
        error_message=None if status == "completed" else "platform said no",
        data_source=data_source,
    )


def make_batch(db, name="b"):
    return db.create_sweep_batch(name=name, strategy_ids=["s"], sweep_mode="grid",
                                 objective_metric="total_pnl", objective_direction="maximize",
                                 budget_pct=100, overwrite_existing=False, concurrency=1,
                                 total_combinations=1, data_source="live")


class TestListAndDetail:
    def test_summary_omits_heavy_fields_detail_has_them(self, api):
        run_id = seed(api.db, "h1")
        listed = api.get("/api/runs").json()
        row = listed["runs"][0]
        assert listed["total"] == 1 and listed["limit"] == 100 and listed["offset"] == 0
        for heavy in ("equity_curve", "seasonality_daily", "starlark_code", "raw_preview_response"):
            assert heavy not in row
        detail = api.get(f"/api/runs/{run_id}").json()
        assert detail["starlark_code"] == "# code h1"
        assert len(detail["equity_curve"]) == 4
        assert detail["equity_curve"][0] == {"date": "2024-01-02", "pnl": 100.0, "cum_pnl": 100.0,
                                             "equity": 100100.0, "num_filled": 2}
        assert detail["seasonality_daily"]["2024-01-05"] == 200.0
        assert detail["has_raw_response"] is True

    def test_units_and_types(self, api):
        run_id = seed(api.db, "h1", win_rate="0.005")
        d = api.get(f"/api/runs/{run_id}").json()
        assert d["total_pnl"] == 250.0 and isinstance(d["total_pnl"], float)  # USD as JSON number
        assert d["net_pnl"] == 250.0
        assert d["max_drawdown"] == 50.0          # USD magnitude
        assert d["max_drawdown_pct"] == pytest.approx(50 / 100_100 * 100)
        assert d["win_rate"] == pytest.approx(0.5)  # 0.5 %, not 50 %
        assert d["stats_basis"] == "session"
        assert d["trade_count"] == d["winning_trades"] + d["losing_trades"] + d["breakeven_trades"] == 3
        assert d["fills_count"] == 6
        assert d["data_source"] == "live"
        assert d["warnings"] == []

    def test_raw_endpoint(self, api):
        raw = {"snapshot": {"source_hash": "h1", "results": {"metrics": {"ending_nlv": "100250"}}}}
        run_id = seed(api.db, "h1", raw=raw)
        assert api.get(f"/api/runs/{run_id}/raw").json() == raw
        assert api.get("/api/runs/999/raw").status_code == 404

    def test_detail_404(self, api):
        assert api.get("/api/runs/12345").status_code == 404


class TestFiltersSortPagination:
    def test_filters(self, api):
        b1, b2 = make_batch(api.db, "b1"), make_batch(api.db, "b2")
        r1 = seed(api.db, "a", batch_id=b1, scale=1)
        r2 = seed(api.db, "b", batch_id=b1, scale=2, strategy_id="strat_b")
        r3 = seed(api.db, "c", batch_id=b2, status="failed")
        api.db.link_run_to_batch(b2, r1, cached=True)  # served from cache for b2

        ids = lambda q: sorted(r["id"] for r in api.get(f"/api/runs?{q}").json()["runs"])
        assert ids(f"batch_id={b1}") == [r1, r2]
        assert ids(f"batch_id={b2}") == [r1, r3]
        assert ids(f"batch_id={b2}&status=failed") == [r3]
        assert ids("strategy_id=strat_b") == [r2]
        assert api.get(f"/api/runs?batch_id={b2}").json()["total"] == 2

    def test_sort_and_pagination(self, api):
        a = seed(api.db, "a", scale=1)
        b = seed(api.db, "b", scale=3)
        c = seed(api.db, "c", status="failed")
        d = seed(api.db, "d", scale=-1)
        order = lambda q: [r["id"] for r in api.get(f"/api/runs?{q}").json()["runs"]]
        assert order("sort=total_pnl&order=desc") == [b, a, d, c]  # nulls last
        assert order("sort=total_pnl&order=asc") == [d, a, b, c]
        assert order("sort=total_pnl&order=desc&limit=2&offset=1") == [a, d]
        assert order("sort=id&order=asc") == [a, b, c, d]
        page = api.get("/api/runs?limit=1000").json()
        assert page["limit"] == 1000 and page["total"] == 4

    def test_invalid_parameters(self, api):
        assert api.get("/api/runs?limit=1001").status_code == 422
        assert api.get("/api/runs?order=sideways").status_code == 422
        bad = api.get("/api/runs?sort=evil")
        assert bad.status_code == 422 and "Allowed" in bad.json()["detail"]
        assert api.get("/api/runs?pareto_only=1").status_code == 422

    def test_default_order_is_most_recently_run_first(self, api):
        first = seed(api.db, "a")
        second = seed(api.db, "b")
        seed(api.db, "a", scale=5)  # re-run of the first parameter set
        assert [r["id"] for r in api.get("/api/runs").json()["runs"]] == [first, second]


class TestRobustness:
    def test_one_odd_row_does_not_break_the_list(self, api):
        good = seed(api.db, "good")
        api.db.conn.execute(
            "INSERT INTO backtest_runs (param_hash, strategy_id, params_json, status, created_at, data_source)"
            " VALUES ('odd', 's', '{}', 'cancelled', '2024-01-01T00:00:00', 'live')")
        api.db.conn.execute(
            "INSERT INTO backtest_runs (param_hash, strategy_id, params_json, status, created_at, total_pnl)"
            " VALUES ('corrupt', 's', '{not json', 'completed', '2024-01-01T00:00:00', 'abc')")
        api.db.conn.commit()
        response = api.get("/api/runs")
        assert response.status_code == 200
        rows = {r["param_hash"]: r for r in response.json()["runs"]}
        assert rows["odd"]["status"] == "cancelled"
        assert "could not be decoded" in rows["corrupt"]["error_message"]
        assert rows["good"]["id"] == good
        corrupt_id = rows["corrupt"]["id"]
        assert api.get(f"/api/runs/{corrupt_id}").status_code == 200

    def test_legacy_rows_are_flagged_not_relabelled(self, api):
        api.db.conn.execute(
            "INSERT INTO backtest_runs (param_hash, strategy_id, params_json, status, created_at, total_pnl)"
            " VALUES ('legacy', 's', '{}', 'completed', '2024-01-01T00:00:00', '1234.56')")
        api.db.conn.commit()
        row = api.get("/api/runs").json()["runs"][0]
        assert row["data_source"] == "unknown"
        assert any("older backtester version" in w for w in row["warnings"])


class TestDataSource:
    def test_mock_runs_are_mock_everywhere(self, api):
        run_id = seed(api.db, "m", data_source="mock")
        assert api.get("/api/runs").json()["runs"][0]["data_source"] == "mock"
        assert api.get(f"/api/runs/{run_id}").json()["data_source"] == "mock"  # MET-11


def _comparable(run):
    return {k: v for k, v in run.items() if k not in main._EXPORT_LOCAL_ONLY}


class TestExportImport:
    def export(self, api, **body):
        response = api.post("/api/runs/export", json={"format": "json", **body})
        assert response.status_code == 200
        return response.json()

    def test_round_trip_is_lossless(self, api):
        seed(api.db, "live", win_rate="0.005")
        seed(api.db, "mock", data_source="mock", scale=2)
        seed(api.db, "fail", status="failed")
        before = self.export(api)
        assert before["count"] == 3 and before["format_version"] == 2
        live = next(r for r in before["runs"] if r["param_hash"] == "live")
        for key in ("equity_curve", "seasonality_weekday", "seasonality_daily", "raw_preview_response",
                    "avg_winning_trade", "avg_losing_trade", "largest_trade_pct", "stats_basis"):
            assert live[key] not in (None, [], {}), key

        assert api.delete("/api/runs").json()["deleted"] == 3
        result = api.post("/api/runs/import", json={"runs": before["runs"]}).json()
        assert result == {"imported": 3, "skipped": 0, "errors": []}

        after = self.export(api)
        by_hash = lambda doc: {r["param_hash"]: _comparable(r) for r in doc["runs"]}
        assert by_hash(after) == by_hash(before)
        assert {r["param_hash"]: r["data_source"] for r in after["runs"]}["mock"] == "mock"
        assert {r["param_hash"]: r["win_rate"] for r in after["runs"]}["live"] == pytest.approx(0.5)

    def test_export_is_not_capped_and_filters_in_sql(self, api):
        ids = [seed(api.db, f"r{i}") for i in range(505)]
        assert self.export(api)["count"] == 505
        oldest = self.export(api, run_ids=[ids[0]])
        assert [r["id"] for r in oldest["runs"]] == [ids[0]]

    def test_export_by_batch_includes_cached_members(self, api):
        batch = make_batch(api.db)
        own = seed(api.db, "own", batch_id=batch)
        cached = seed(api.db, "cached")
        api.db.link_run_to_batch(batch, cached, cached=True)
        seed(api.db, "other")
        assert sorted(r["id"] for r in self.export(api, batch_id=batch)["runs"]) == sorted([own, cached])

    def test_import_requires_data_source_and_valid_status(self, api):
        base = {"param_hash": "x", "strategy_id": "s", "params": {}, "status": "completed", "total_pnl": "5"}
        r = api.post("/api/runs/import", json={"runs": [base]}).json()
        assert r["imported"] == 0 and "data_source" in r["errors"][0]
        r = api.post("/api/runs/import", json={"runs": [{**base, "data_source": "live", "status": "cancelled"}]}).json()
        assert r["imported"] == 0 and "status" in r["errors"][0]
        r = api.post("/api/runs/import", json={"runs": [{**base, "total_pnl": "abc", "data_source": "live"}]}).json()
        assert r["imported"] == 0 and "total_pnl" in r["errors"][0]
        r = api.post("/api/runs/import", json={"runs": [base], "default_data_source": "mock"}).json()
        assert r["imported"] == 1
        assert api.get("/api/runs").json()["runs"][0]["data_source"] == "mock"

    def test_bare_list_body_and_foreign_batch_ids(self, api):
        row = {"param_hash": "y", "strategy_id": "s", "params": {"A": 1}, "status": "completed",
               "data_source": "live", "batch_id": 77, "total_pnl": 10}
        assert api.post("/api/runs/import", json=[row]).json()["imported"] == 1
        assert api.get("/api/runs").json()["runs"][0]["batch_id"] is None  # UI-V4

    def test_legacy_export_names_are_read(self, api):
        legacy = {"param_hash": "z", "strategy_id": "s", "params_json": '{"A": 1}', "status": "completed",
                  "data_source": "mock",
                  "equity_curve_json": [{"date": "2024-01-02", "pnl": "5", "nlv": "100005"},
                                        {"date": "2024-01-03", "pnl": "n/a"}, "junk"],
                  "seasonality_hourly_json": {"09:00": 5.0}, "raw_preview_response_json": '{"k": 1}'}
        assert api.post("/api/runs/import", json={"runs": [legacy]}).json()["imported"] == 1
        run_id = api.get("/api/runs").json()["runs"][0]["id"]
        detail = api.get(f"/api/runs/{run_id}").json()
        assert detail["params"] == {"A": 1}
        # Old point shapes are typed, extra keys kept, unreadable values None (never invented).
        assert detail["equity_curve"] == [
            {"date": "2024-01-02", "pnl": 5.0, "cum_pnl": None, "equity": None, "num_filled": None,
             "nlv": "100005"},
            {"date": "2024-01-03", "pnl": None, "cum_pnl": None, "equity": None, "num_filled": None},
        ]
        assert detail["seasonality_hourly"] == {"09:00": 5.0}
        assert api.get(f"/api/runs/{run_id}/raw").json() == {"k": 1}

    def test_import_overwrite_never_downgrades_completed(self, api):
        seed(api.db, "h")
        failed = {"param_hash": "h", "strategy_id": "s", "params": {}, "status": "failed",
                  "data_source": "live", "error_message": "nope"}
        api.post("/api/runs/import", json={"runs": [failed], "overwrite": True})
        row = api.get("/api/runs").json()["runs"][0]
        assert row["status"] == "completed" and row["total_pnl"] == 250.0

    def test_csv_export(self, api):
        seed(api.db, "c1")
        seed(api.db, "c2", status="failed")
        response = api.post("/api/runs/export", json={"format": "csv"})
        assert response.headers["content-type"].startswith("text/csv")
        rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
        assert len(rows) == 2
        by_hash = {r["param_hash"]: r for r in rows}
        assert json.loads(by_hash["c1"]["params"]) == {"SHORT_PUT_DELTA": 0.1, "SCALE": 1}
        assert json.loads(by_hash["c1"]["equity_curve"])[0]["date"] == "2024-01-02"
        assert by_hash["c2"]["total_pnl"] == ""            # null -> empty cell, not "None"
        assert "None" not in response.content.decode("utf-8-sig")

    def test_bad_export_format(self, api):
        assert api.post("/api/runs/export", json={"format": "xml"}).status_code == 422
        assert api.post("/api/runs/export", json={"include_raw": "no"}).status_code == 422
        assert api.post("/api/runs/export", json={"batch_id": "first"}).status_code == 422
        assert api.post("/api/runs/export", json={"batch_id": "1"}).status_code == 200

    def test_large_raw_payloads_are_compressed_and_export_losslessly(self, api):
        # Review R1: raw payloads are stored compressed and decompressed for
        # /raw and the export; the round trip is still exact.
        big = {"snapshot": {"source_hash": "big", "results": {"days": [
            {"date": f"2024-01-{i % 28 + 1:02d}", "net_pnl": "1.5", "nlv": str(100000 + i)} for i in range(1500)]}}}
        run_id = seed(api.db, "big", raw=big)
        assert api.db.get_backtest_run(run_id)["raw_preview_response_json"] is None  # compressed
        assert api.get(f"/api/runs/{run_id}/raw").json() == big
        assert api.get(f"/api/runs/{run_id}").json()["has_raw_response"] is True

        exported = self.export(api)
        assert exported["runs"][0]["raw_preview_response"] == big
        api.delete("/api/runs")
        assert api.post("/api/runs/import", json={"runs": exported["runs"]}).json()["imported"] == 1
        new_id = api.get("/api/runs").json()["runs"][0]["id"]
        assert api.get(f"/api/runs/{new_id}/raw").json() == big
        assert api.db.get_backtest_run(new_id)["raw_preview_response_json"] is None

    def test_export_streams_pages_and_can_leave_out_raw_payloads(self, api, monkeypatch):
        monkeypatch.setattr(main, "_EXPORT_PAGE_SIZE", 2)
        for i in range(5):
            seed(api.db, f"s{i}", raw={"days": ["x" * 40] * 200})
        response = api.post("/api/runs/export", json={"format": "json", "include_raw": False})
        assert response.status_code == 200
        assert response.headers["x-total-count"] == "5"
        assert "attachment" in response.headers["content-disposition"]
        doc = response.json()
        assert doc["count"] == 5 and len(doc["runs"]) == 5
        assert all("raw_preview_response" not in r for r in doc["runs"])
        assert len(response.content) < 5 * 8000  # the payloads were not written
        with_raw = self.export(api)
        assert all(r["raw_preview_response"] == {"days": ["x" * 40] * 200} for r in with_raw["runs"])

    def test_empty_exports_are_valid(self, api):
        doc = self.export(api)
        assert doc["count"] == 0 and doc["runs"] == [] and doc["format_version"] == 2
        response = api.post("/api/runs/export", json={"format": "csv"})
        header = next(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        assert header == main._export_columns()
        assert response.headers["x-total-count"] == "0"

    def test_unreadable_raw_payload(self, api):
        run_id = seed(api.db, "bad", raw={"days": ["x" * 40] * 200})
        api.db.conn.execute("UPDATE backtest_runs SET raw_preview_response_z = ? WHERE id = ?", (b"junk", run_id))
        api.db.conn.commit()
        response = api.get(f"/api/runs/{run_id}/raw")
        assert response.status_code == 500 and "unreadable" in response.json()["detail"]
        assert self.export(api)["runs"][0]["raw_preview_response"] is None  # unavailable, not invented

    def test_import_without_param_hash_uses_the_sweep_identity(self, api):
        # Review R1: the fallback key is params.param_hash (canonical params,
        # code fingerprint, data source), so 12 and 12.0 are one run.
        from backend.optimizers.params import code_fingerprint, param_hash

        base = {"strategy_id": "s", "signal_type": "orb", "status": "completed", "data_source": "live",
                "starlark_code": "# code v1\nX = 1\n", "total_pnl": "5"}
        assert api.post("/api/runs/import", json={"runs": [{**base, "params": {"VIX_MIN": 12}}]}).json()["imported"] == 1
        again = api.post("/api/runs/import", json={"runs": [{**base, "params": {"VIX_MIN": 12.0}}]}).json()
        assert again == {"imported": 0, "skipped": 1, "errors": []}
        stored = api.db.get_backtest_runs()[0]
        assert stored["param_hash"] == param_hash("s", "orb", {"VIX_MIN": 12},
                                                  code_fingerprint(base["starlark_code"]), "live")
        assert stored["code_fingerprint"] is None  # stored as exported (derivable from the code)
        # A different data source or code is a different run.
        mock = api.post("/api/runs/import", json={"runs": [{**base, "params": {"VIX_MIN": 12}, "data_source": "mock"}]})
        other = api.post("/api/runs/import", json={"runs": [{**base, "params": {"VIX_MIN": 12},
                                                             "starlark_code": "# code v2\n"}]})
        assert mock.json()["imported"] == 1 and other.json()["imported"] == 1


class TestMetricsEndpoint:
    def test_shape(self, api):
        body = api.get("/api/metrics").json()
        assert body["metrics"] == METRIC_DEFINITIONS
        keys = {m["key"] for m in body["metrics"]}
        assert {"total_pnl", "max_drawdown", "max_drawdown_pct", "win_rate", "sharpe_ratio"} <= keys
        assert set(body["metrics"][0]) == {"key", "label", "unit", "direction", "objective"}


class TestHealth:
    def test_mock_mode(self, api):
        body = api.get("/api/health").json()
        assert body["mode"] == "mock"
        assert body["api_reachable"] is None      # the platform is not used
        assert body["authenticated"] is True

    def test_live_mode_probes_without_login(self, api, monkeypatch):
        from packages.zerodtespx_api.dtespx_client.client import DteSpxClient

        calls = []

        async def fake_health(self):
            calls.append(self._auth.token)
            return None

        monkeypatch.setattr(main.settings, "use_mock", False)
        monkeypatch.setattr(main.app.state, "api_client", None, raising=False)
        monkeypatch.setattr(main.app.state, "logged_in", False, raising=False)
        monkeypatch.setattr(DteSpxClient, "health", fake_health)
        monkeypatch.setitem(main._platform_health, "checked_at", None)
        body = api.get("/api/health").json()
        assert body == {"status": "ok", "version": "1.0.0", "api_reachable": True,
                        "authenticated": False, "mode": "live"}
        assert calls == [None]  # no token needed
        api.get("/api/health")
        assert len(calls) == 1  # cached

    def test_live_mode_unreachable(self, api, monkeypatch):
        from packages.zerodtespx_api.dtespx_client.client import DteSpxClient

        async def down(self):
            raise ConnectionError("no route")

        monkeypatch.setattr(main.settings, "use_mock", False)
        monkeypatch.setattr(DteSpxClient, "health", down)
        monkeypatch.setitem(main._platform_health, "checked_at", None)
        assert api.get("/api/health").json()["api_reachable"] is False


def test_startup_restore_uses_configured_client(tmp_path, monkeypatch):
    """CLEAN-10: the restored session honours API_BASE_URL / API_TIMEOUT / ..."""
    from fastapi.testclient import TestClient

    from backend import database
    from packages.zerodtespx_api.dtespx_client.client import DteSpxClient

    seen = {}

    async def fake_restore(self):
        seen.update(base_url=self.base_url, timeout=self.timeout, max_retries=self.max_retries)
        return True

    db = database.Database(tmp_path / "startup.db")
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(main.settings, "use_mock", False)
    monkeypatch.setattr(main.settings, "api_base_url", "https://platform.example.invalid")
    monkeypatch.setattr(main.settings, "api_timeout", 7.5)
    monkeypatch.setattr(main.settings, "api_max_retries", 1)
    monkeypatch.setattr(main.settings, "secret_key_file", tmp_path / "secret.key")
    monkeypatch.setattr(DteSpxClient, "restore_session", fake_restore)
    with TestClient(main.app):
        assert main.app.state.logged_in is True
        assert main.app.state.api_client.base_url == "https://platform.example.invalid"
    assert seen == {"base_url": "https://platform.example.invalid", "timeout": 7.5, "max_retries": 1}


def test_sweep_defaults_and_data_source(api, monkeypatch):
    """Omitted concurrency uses DEFAULT_CONCURRENCY; an omitted budget_pct uses
    DEFAULT_BUDGET_PCT for the sampling modes only: a grid sweep runs the full grid."""
    from sweep_fakes import make_strategy

    started = {}

    def fake_start_sweep(batch_id, spec):
        started[batch_id] = spec

    strategy = make_strategy(api.db)
    monkeypatch.setattr(main.optimizer_manager, "start_sweep", fake_start_sweep)
    monkeypatch.setattr(main.settings, "default_concurrency", 3)
    monkeypatch.setattr(main.settings, "default_budget_pct", 25.0)
    body = {
        "name": "defaults", "strategy_ids": [strategy],
        "objective_metric": "total_pnl", "objective_direction": "maximize",
        "grid_params": {"SHORT_PUT_DELTA": {"values": [0.1, 0.15, 0.2, 0.25]}},
    }

    # grid without budget_pct: every one of the 4 candidates.
    response = api.post("/api/sweeps", json={**body, "sweep_mode": "grid"})
    assert response.status_code == 200, response.text
    grid_id = response.json()["batch_id"]
    assert response.json()["total"] == 4
    assert (started[grid_id].concurrency, started[grid_id].budget_pct) == (3, 100.0)
    batch = api.get(f"/api/sweeps/{grid_id}").json()
    assert (batch["concurrency"], batch["budget_pct"], batch["data_source"]) == (3, 100.0, "mock")

    # optuna without budget_pct or n_trials: DEFAULT_BUDGET_PCT of the space.
    response = api.post("/api/sweeps", json={**body, "sweep_mode": "optuna"})
    assert response.status_code == 200, response.text
    optuna_id = response.json()["batch_id"]
    assert response.json()["total"] == 1  # 25 % of the 4 candidates
    assert (started[optuna_id].concurrency, started[optuna_id].budget_pct) == (3, 25.0)
    assert api.get(f"/api/sweeps/{optuna_id}").json()["budget_pct"] == 25.0

    # An explicit budget_pct always wins, for grid too.
    response = api.post("/api/sweeps", json={**body, "sweep_mode": "grid", "budget_pct": 50})
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 2
    assert started[response.json()["batch_id"]].budget_pct == 50.0

    assert api.get("/api/settings/defaults").json() == {
        "default_concurrency": 3, "default_budget_pct": 25.0, "mode": "mock"}
