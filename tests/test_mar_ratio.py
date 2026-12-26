"""MAR ratio as a first-class run metric.

MAR = CAGR % / max drawdown %, both over the whole backtest period: exactly a
run's displayed ``cagr_pct`` divided by its displayed ``max_drawdown_pct``.
It is always computed by the backtester (never the platform's Calmar), and it
is null when either input is unknown or the drawdown is 0.

Covers the formula, every metric path, persistence (derivation on save, the
additive migration and its backfill, no forced re-runs), the runs API (sort,
detail, catalog, Pareto), export/import, and each optimizer accepting
``mar_ratio`` as an objective (grid, Optuna TPE, genetic, NSGA-II Pareto),
including candidates whose MAR is unavailable.
"""

import asyncio
import csv
import io
import itertools
import sqlite3
import time
from decimal import Decimal

import pytest

from backend import main
from backend.database import Database
from backend.metrics import (
    METRIC_DEFINITIONS,
    METRIC_DIRECTIONS,
    METRICS_VERSION,
    OBJECTIVE_METRICS,
    calculate_all_metrics,
    compute_run_metrics,
    mar_ratio_from,
)
from backend.optimizers.manager import OptimizerManager, SweepSpec
from sweep_fakes import ParamPlatform, drawdown_pct_of, fake_generate, make_batch, make_strategy, platform_metrics

START = 100_000.0
TERMINAL = ("completed", "failed", "cancelled")


# ---------------------------------------------------------------------------
# Formula
# ---------------------------------------------------------------------------


class TestFormula:
    def test_positive(self):
        assert mar_ratio_from(12.0, 4.0) == pytest.approx(3.0)

    def test_negative_cagr_gives_negative_mar(self):
        assert mar_ratio_from(-6.0, 3.0) == pytest.approx(-2.0)

    def test_zero_cagr_is_a_real_zero(self):
        value = mar_ratio_from(0.0, 5.0)
        assert value == 0.0 and value is not None

    @pytest.mark.parametrize("drawdown", [0, 0.0, Decimal("0"), "0"])
    def test_zero_drawdown_is_unavailable(self, drawdown):
        assert mar_ratio_from(12.0, drawdown) is None

    @pytest.mark.parametrize("cagr, drawdown", [
        (None, 4.0), (12.0, None), (None, None), ("abc", 4.0), (12.0, "n/a"),
        (float("nan"), 4.0), (12.0, float("inf")), (True, 4.0),
    ])
    def test_unknown_inputs_are_unavailable(self, cagr, drawdown):
        assert mar_ratio_from(cagr, drawdown) is None

    def test_stored_representations_are_read(self):
        assert mar_ratio_from("12.5", "5") == pytest.approx(2.5)
        assert mar_ratio_from(Decimal("-7.5"), Decimal("2.5")) == pytest.approx(-3.0)

    def test_legacy_negative_drawdown_is_read_as_a_magnitude(self):
        # Contract: drawdowns are magnitudes; only CAGR decides the sign.
        assert mar_ratio_from(12.0, -4.0) == pytest.approx(3.0)
        assert mar_ratio_from(-12.0, -4.0) == pytest.approx(-3.0)


# ---------------------------------------------------------------------------
# Metric paths
# ---------------------------------------------------------------------------

#: $100,000 account; sessions spanning 2024-01-02 .. 2025-01-02 (366 days).
DAYS = [
    {"date": "2024-01-02", "net_pnl": "1000"},
    {"date": "2024-03-01", "net_pnl": "-2020"},   # peak 101,000 -> 98,980
    {"date": "2024-09-02", "net_pnl": "3000"},
    {"date": "2025-01-02", "net_pnl": "500"},
]


def ref_cagr_pct(total, days, start=START):
    return (((start + total) / start) ** (365.25 / days) - 1) * 100


class TestMetricPaths:
    def test_platform_payload_to_run_metrics(self):
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000"}, days=DAYS)
        cagr = ref_cagr_pct(2480, 366)
        dd_pct = 2020 / 101_000 * 100
        assert m["cagr_pct"] == pytest.approx(cagr, rel=1e-9)
        assert m["max_drawdown_pct"] == pytest.approx(dd_pct, rel=1e-9)
        assert m["mar_ratio"] == pytest.approx(cagr / dd_pct, rel=1e-9)
        # Exactly the displayed values' quotient.
        assert m["mar_ratio"] == m["cagr_pct"] / m["max_drawdown_pct"]

    def test_platform_calmar_does_not_replace_mar(self):
        payload = {"starting_capital": "100000", "calmar": "9.75", "cagr": "0.05"}
        m = compute_run_metrics(platform_metrics=payload, days=DAYS)
        assert m["calmar_ratio"] == pytest.approx(9.75)       # platform figure wins for Calmar
        assert m["cagr_pct"] == pytest.approx(5.0)            # platform CAGR is the displayed CAGR
        assert m["mar_ratio"] == pytest.approx(5.0 / (2020 / 101_000 * 100), rel=1e-9)

    def test_platform_mar_like_keys_are_ignored(self):
        payload = {"starting_capital": "100000", "mar": "42", "mar_ratio": "42"}
        m = compute_run_metrics(platform_metrics=payload, days=DAYS)
        assert m["mar_ratio"] == pytest.approx(m["cagr_pct"] / m["max_drawdown_pct"])

    def test_summary_only_payload(self):
        # No session rows: CAGR and drawdown come from the platform summary.
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000", "cagr": "0.06",
                                                  "max_drawdown": "0.024"})
        assert m["mar_ratio"] == pytest.approx(6.0 / 2.4)

    def test_negative_cagr(self):
        days = [{"date": "2024-01-02", "net_pnl": "-1000"}, {"date": "2025-01-02", "net_pnl": "-500"}]
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000"}, days=days)
        cagr = ref_cagr_pct(-1500, 366)
        assert cagr < 0
        assert m["mar_ratio"] == pytest.approx(cagr / 1.5, rel=1e-9)

    def test_no_drawdown_means_no_mar(self):
        days = [{"date": "2024-01-02", "net_pnl": "100"}, {"date": "2025-01-02", "net_pnl": "50"}]
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000"}, days=days)
        assert m["max_drawdown_pct"] == 0.0 and m["cagr_pct"] > 0
        assert m["mar_ratio"] is None and m["calmar_ratio"] is None

    def test_unknown_cagr_means_no_mar(self):
        # A drawdown but no dated span and no platform CAGR.
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000", "max_drawdown": "0.02"})
        assert m["cagr_pct"] is None and m["max_drawdown_pct"] == pytest.approx(2.0)
        assert m["mar_ratio"] is None

    def test_trade_list_convenience_api(self):
        trades = [{"pnl": p, "entry_time": t} for p, t in
                  ((1000, "2024-01-02T10:00:00"), (-2020, "2024-03-01T10:00:00"),
                   (3000, "2024-09-02T10:00:00"), (500, "2025-01-02T10:00:00"))]
        m = calculate_all_metrics(trades, starting_capital="100000")
        assert m["mar_ratio"] == pytest.approx(ref_cagr_pct(2480, 366) / (2020 / 101_000 * 100), rel=1e-9)


class TestCatalog:
    def test_definition_sits_next_to_calmar(self):
        keys = [m["key"] for m in METRIC_DEFINITIONS]
        assert keys[keys.index("calmar_ratio") + 1] == "mar_ratio"
        entry = METRIC_DEFINITIONS[keys.index("mar_ratio")]
        assert {k: entry[k] for k in ("label", "unit", "direction", "objective")} == {
            "label": "MAR ratio", "unit": "ratio", "direction": "maximize", "objective": True}
        text = entry["description"]
        assert "CAGR" in text and "max drawdown" in text and "whole backtest" in text
        assert "never taken from the platform" in text

    def test_is_an_objective_with_a_direction(self):
        assert "mar_ratio" in OBJECTIVE_METRICS
        assert METRIC_DIRECTIONS["mar_ratio"] == "maximize"

    def test_metrics_version_is_unchanged(self):
        # Backfilled from stored columns; no bump (which would force live re-runs).
        assert METRICS_VERSION == 2

    def test_api_lists_it(self, api):
        body = api.get("/api/metrics").json()
        assert body["metrics"] == METRIC_DEFINITIONS   # no "description": null on the others
        entry = next(m for m in body["metrics"] if m["key"] == "mar_ratio")
        assert entry["label"] == "MAR ratio" and entry["objective"] is True
        assert "description" in entry
        assert "description" not in body["metrics"][0]


# ---------------------------------------------------------------------------
# Persistence: derivation on save, migration + backfill
# ---------------------------------------------------------------------------


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "mar.db")
    database.initialize()
    yield database
    database.close()


def save(db, param_hash, metrics=None, status="completed", batch_id=None):
    return db.save_backtest_run(
        batch_id=batch_id, param_hash=param_hash, strategy_id="s", params={"h": param_hash},
        starlark_code=f"# {param_hash}", status=status, metrics=metrics,
        error_message=None if status == "completed" else "nope", data_source="live",
    )


class TestSave:
    def test_derived_from_the_saved_cagr_and_drawdown(self, db):
        run = db.get_backtest_run(save(db, "a", {"cagr_pct": 12.0, "max_drawdown_pct": 4.0}))
        assert run["mar_ratio"] == pytest.approx(3.0)

    def test_a_supplied_value_never_overrides_the_rule(self, db):
        run = db.get_backtest_run(save(db, "a", {"cagr_pct": 12.0, "max_drawdown_pct": 4.0, "mar_ratio": 999}))
        assert run["mar_ratio"] == pytest.approx(3.0)
        run = db.get_backtest_run(save(db, "b", {"cagr_pct": 12.0, "max_drawdown_pct": 0, "mar_ratio": 999}))
        assert run["mar_ratio"] is None

    def test_a_rerun_refreshes_it(self, db):
        run_id = save(db, "a", {"cagr_pct": 12.0, "max_drawdown_pct": 4.0})
        save(db, "a", {"cagr_pct": -5.0, "max_drawdown_pct": 2.0})
        assert db.get_backtest_run(run_id)["mar_ratio"] == pytest.approx(-2.5)

    def test_failed_runs_have_none(self, db):
        assert db.get_backtest_run(save(db, "f", status="failed"))["mar_ratio"] is None


def _old_schema_db(path):
    """A database written before mar_ratio existed (columns as of the metrics audit)."""
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE backtest_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER,"
        " param_hash TEXT NOT NULL UNIQUE, strategy_id TEXT NOT NULL, params_json TEXT NOT NULL,"
        " starlark_code TEXT, raw_preview_response_json TEXT, status TEXT NOT NULL,"
        " error_message TEXT, created_at TEXT NOT NULL, max_drawdown DECIMAL, max_drawdown_pct REAL,"
        " calmar_ratio REAL, cagr_pct REAL, metrics_version INTEGER, data_source TEXT)")
    rows = [
        # param_hash, status, cagr_pct, max_drawdown_pct, calmar_ratio (platform's)
        ("pos", "completed", 10.0, 4.0, 7.7),
        ("neg", "completed", -6.0, 3.0, None),
        ("zero_dd", "completed", 5.0, 0.0, None),
        ("no_cagr", "completed", None, 3.0, None),
        ("no_dd", "completed", 8.0, None, None),
        ("legacy_sign", "completed", 9.0, -3.0, None),   # pre-audit signed drawdown
        ("zero_cagr", "completed", 0.0, 2.0, None),
        ("failed", "failed", None, None, None),
    ]
    conn.executemany(
        "INSERT INTO backtest_runs (param_hash, strategy_id, params_json, status, created_at, cagr_pct,"
        " max_drawdown_pct, calmar_ratio, metrics_version, data_source)"
        " VALUES (?, 's', '{}', ?, '2024-01-01T00:00:00', ?, ?, ?, 2, 'live')",
        [(h, s, c, d, cal) for h, s, c, d, cal in rows])
    conn.commit()
    conn.close()


class TestMigration:
    def test_backfill_on_a_pre_migration_database(self, tmp_path):
        path = tmp_path / "old.db"
        _old_schema_db(path)
        database = Database(path)
        database.initialize()
        columns = {row[1] for row in database.conn.execute("PRAGMA table_info(backtest_runs)")}
        assert "mar_ratio" in columns
        mar = {r["param_hash"]: r["mar_ratio"] for r in database.get_backtest_runs(limit=100)}
        assert mar["pos"] == pytest.approx(2.5)          # not the stored Calmar (7.7)
        assert mar["neg"] == pytest.approx(-2.0)
        assert mar["legacy_sign"] == pytest.approx(3.0)  # drawdown flipped to a magnitude first
        assert mar["zero_cagr"] == 0.0
        for unavailable in ("zero_dd", "no_cagr", "no_dd", "failed"):
            assert mar[unavailable] is None, unavailable
        row = database.get_run_by_param_hash("pos")
        assert row["metrics_version"] == 2 and row["calmar_ratio"] == pytest.approx(7.7)
        database.close()

    def test_backfill_is_idempotent(self, tmp_path):
        path = tmp_path / "old.db"
        _old_schema_db(path)
        first = Database(path)
        first.initialize()
        before = {r["param_hash"]: r["mar_ratio"] for r in first.get_backtest_runs(limit=100)}
        assert first._backfill_mar_ratio(first.conn.cursor()) == 0   # nothing left to fill
        first.close()
        second = Database(path)
        second.initialize()
        after = {r["param_hash"]: r["mar_ratio"] for r in second.get_backtest_runs(limit=100)}
        assert after == before
        second.close()

    def test_backfilled_rows_are_not_flagged_legacy(self, api):
        api.db.conn.execute(
            "INSERT INTO backtest_runs (param_hash, strategy_id, params_json, status, created_at, cagr_pct,"
            " max_drawdown_pct, metrics_version, data_source)"
            " VALUES ('pre', 's', '{}', 'completed', '2024-01-01T00:00:00', 10.0, 4.0, ?, 'live')",
            (METRICS_VERSION,))
        api.db.conn.commit()
        assert api.db._backfill_mar_ratio(api.db.conn.cursor()) == 1
        api.db.conn.commit()
        row = api.get("/api/runs").json()["runs"][0]
        assert row["mar_ratio"] == pytest.approx(2.5)
        assert not any("older backtester version" in w for w in row["warnings"])


# ---------------------------------------------------------------------------
# Runs API: list, sort, detail, Pareto, export/import
# ---------------------------------------------------------------------------


def seed_sort_rows(db):
    """Runs with MAR 3, -2, null (no drawdown), 5, null (failed), 0.

    ``calmar_ratio`` is stored with the same values (and the same nulls), so the
    two sorts must agree: MAR follows the rule every metric column follows.
    """
    ids = {}
    for key, cagr, dd in (("a", 12.0, 4.0), ("b", -6.0, 3.0), ("c", 5.0, 0.0),
                          ("d", 10.0, 2.0), ("e", None, None), ("f", 0.0, 5.0)):
        if cagr is None:
            ids[key] = save(db, key, status="failed")
            continue
        calmar = cagr / dd if dd else None
        ids[key] = save(db, key, {"cagr_pct": cagr, "max_drawdown_pct": dd, "calmar_ratio": calmar})
    return ids


class TestRunsApi:
    def test_sort_by_mar_with_nulls_last_in_both_orders(self, api):
        ids = seed_sort_rows(api.db)
        order = lambda q: [r["id"] for r in api.get(f"/api/runs?{q}").json()["runs"]]
        # Same rule as every metric: missing values last, ties by id in the same direction.
        assert order("sort=mar_ratio&order=desc") == [ids[k] for k in "dafb"] + [ids["e"], ids["c"]]
        assert order("sort=mar_ratio&order=asc") == [ids[k] for k in "bfad"] + [ids["c"], ids["e"]]
        for direction in ("asc", "desc"):
            assert order(f"sort=mar_ratio&order={direction}") == order(f"sort=calmar_ratio&order={direction}")
        assert order("sort=mar_ratio&order=desc&limit=2&offset=1") == [ids["a"], ids["f"]]

    def test_list_and_detail_carry_it(self, api):
        ids = seed_sort_rows(api.db)
        listed = {r["id"]: r for r in api.get("/api/runs").json()["runs"]}
        assert listed[ids["a"]]["mar_ratio"] == pytest.approx(3.0)
        assert listed[ids["f"]]["mar_ratio"] == 0.0           # a real zero, not null
        assert listed[ids["c"]]["mar_ratio"] is None
        assert listed[ids["e"]]["mar_ratio"] is None
        detail = api.get(f"/api/runs/{ids['b']}").json()
        assert detail["mar_ratio"] == pytest.approx(-2.0)
        assert detail["mar_ratio"] == pytest.approx(detail["cagr_pct"] / detail["max_drawdown_pct"])

    def test_filters_combine_with_the_sort(self, api):
        batch = make_batch(api.db, ["s"], objectives=[{"metric": "mar_ratio", "direction": "maximize"}])
        inside = save(api.db, "in", {"cagr_pct": 1.0, "max_drawdown_pct": 4.0}, batch_id=batch)
        save(api.db, "out", {"cagr_pct": 9.0, "max_drawdown_pct": 1.0})
        rows = api.get(f"/api/runs?batch_id={batch}&status=completed&sort=mar_ratio").json()["runs"]
        assert [r["id"] for r in rows] == [inside]

    def test_pareto_endpoint_accepts_mar(self, api):
        objectives = [{"metric": "mar_ratio", "direction": "maximize"},
                      {"metric": "max_drawdown_pct", "direction": "minimize"}]
        batch = make_batch(api.db, ["s"], objectives=objectives)
        rows = {  # cagr, dd -> MAR
            "p1": (12.0, 4.0),   # 3.0 / 4   front
            "p2": (4.0, 2.0),    # 2.0 / 2   front
            "p3": (5.0, 5.0),    # 1.0 / 5   dominated by p1
            "p4": (3.0, 0.0),    # null MAR (best drawdown, but excluded)
            "p5": (None, 1.0),   # null MAR
        }
        ids = {h: save(api.db, h, {"cagr_pct": c, "max_drawdown_pct": d}, batch_id=batch)
               for h, (c, d) in rows.items()}
        body = api.get(f"/api/sweeps/{batch}/pareto").json()
        assert body["objectives"] == objectives
        assert [r["id"] for r in body["front"]] == [ids["p1"], ids["p2"]]   # best MAR first
        assert body["ranks"][str(ids["p3"])] == 1
        assert str(ids["p4"]) not in body["ranks"] and str(ids["p5"]) not in body["ranks"]
        assert body["excluded_count"] == 2 and body["total"] == 5

        query = api.get(f"/api/sweeps/{batch}/pareto?objectives=mar_ratio:max").json()
        assert [r["id"] for r in query["front"]] == [ids["p1"]]
        listed = api.get(f"/api/runs?batch_id={batch}&pareto_only=1&objectives=mar_ratio:max,"
                         f"max_drawdown_pct:min&sort=mar_ratio").json()["runs"]
        assert [r["id"] for r in listed] == [ids["p1"], ids["p2"]]


def _metrics(scale=1):
    return compute_run_metrics(platform_metrics={"starting_capital": "100000"},
                               days=[{**d, "net_pnl": str(Decimal(d["net_pnl"]) * scale)} for d in DAYS])


class TestExportImport:
    def export(self, api, fmt="json"):
        response = api.post("/api/runs/export", json={"format": fmt})
        assert response.status_code == 200
        return response.json() if fmt == "json" else response.text

    def test_round_trip(self, api):
        save(api.db, "x1", _metrics())
        save(api.db, "x2", _metrics(scale=-1))
        save(api.db, "x3", status="failed")
        before = self.export(api)
        assert before["format_version"] == 2
        by_hash = {r["param_hash"]: r for r in before["runs"]}
        assert by_hash["x1"]["mar_ratio"] == pytest.approx(by_hash["x1"]["cagr_pct"] / by_hash["x1"]["max_drawdown_pct"])
        assert by_hash["x2"]["mar_ratio"] < 0
        assert by_hash["x3"]["mar_ratio"] is None

        api.delete("/api/runs")
        assert api.post("/api/runs/import", json={"runs": before["runs"]}).json()["imported"] == 3
        after = {r["param_hash"]: r for r in self.export(api)["runs"]}
        for h in ("x1", "x2", "x3"):
            assert after[h]["mar_ratio"] == by_hash[h]["mar_ratio"]   # bit-identical

    def test_csv_has_the_column(self, api):
        save(api.db, "c1", {"cagr_pct": 12.0, "max_drawdown_pct": 4.0})
        text = self.export(api, "csv").lstrip("\ufeff")
        reader = csv.DictReader(io.StringIO(text))
        assert "mar_ratio" in reader.fieldnames
        assert [row["mar_ratio"] for row in reader] == ["3.0"]

    def test_file_without_mar_gets_it_derived(self, api):
        legacy = {"param_hash": "old", "strategy_id": "s", "params": {}, "status": "completed",
                  "data_source": "live", "cagr_pct": 10.0, "max_drawdown_pct": 4.0}
        assert api.post("/api/runs/import", json={"runs": [legacy]}).json()["imported"] == 1
        assert api.get("/api/runs").json()["runs"][0]["mar_ratio"] == pytest.approx(2.5)

    @pytest.mark.parametrize("stated, cagr, dd, expected", [
        (999.0, 10.0, 4.0, 2.5),        # inconsistent with the file's own CAGR / drawdown
        ("abc", 10.0, 4.0, 2.5),        # unreadable: ignored, not a row error
        (2.5, None, 4.0, None),         # inputs missing: unavailable, never the stated value
        (2.5, 10.0, 0.0, None),         # no drawdown
    ])
    def test_stated_mar_is_recomputed(self, api, stated, cagr, dd, expected):
        row = {"param_hash": "s1", "strategy_id": "s", "params": {}, "status": "completed",
               "data_source": "live", "cagr_pct": cagr, "max_drawdown_pct": dd, "mar_ratio": stated}
        result = api.post("/api/runs/import", json={"runs": [row]}).json()
        assert result == {"imported": 1, "skipped": 0, "errors": []}
        value = api.get("/api/runs").json()["runs"][0]["mar_ratio"]
        assert value == (pytest.approx(expected) if expected is not None else None)


# ---------------------------------------------------------------------------
# Optimizers: mar_ratio as an objective
# ---------------------------------------------------------------------------

DELTAS = (0.05, 0.1, 0.2, 0.3)
STOPS = (100, 200, 300)
GRID = {"SHORT_PUT_DELTA": {"values": list(DELTAS)}, "STOP_LOSS_PCT": {"values": list(STOPS)}}
BASE = {"VIX_MIN": 12}


def cagr_pct_of(params):
    """CAGR %: grows with delta and stop; negative for small delta and stop."""
    return round(20 * float(params["SHORT_PUT_DELTA"]) + 0.01 * float(params["STOP_LOSS_PCT"]) - 3.5, 6)


def has_drawdown(params):
    """SHORT_PUT_DELTA 0.05 reports no drawdown, so its MAR is unavailable."""
    return float(params["SHORT_PUT_DELTA"]) != 0.05


def mar_platform_metrics(params):
    base = platform_metrics(params)
    base["cagr"] = str(cagr_pct_of(params) / 100)
    if not has_drawdown(params):
        base["max_drawdown"] = "0"
        base["max_drawdown_amount"] = "0"
    return base


def expected_mar(d, sl):
    params = {**BASE, "SHORT_PUT_DELTA": d, "STOP_LOSS_PCT": sl}
    if not has_drawdown(params):
        return None
    return cagr_pct_of(params) / drawdown_pct_of(params)


#: Hand-computed MAR of every grid point (None: no drawdown).
MAR = {(d, sl): expected_mar(d, sl) for d, sl in itertools.product(DELTAS, STOPS)}
BEST_MAX = max((k for k, v in MAR.items() if v is not None), key=lambda k: MAR[k])
BEST_MIN = min((k for k, v in MAR.items() if v is not None), key=lambda k: MAR[k])


def test_fixture_has_an_interior_optimum_negative_and_null_values():
    assert BEST_MAX == (0.2, 300)            # neither the best P&L nor the lowest drawdown
    assert BEST_MIN == (0.1, 100) and MAR[BEST_MIN] < 0
    assert sum(v is None for v in MAR.values()) == 3


@pytest.fixture
def live(api, monkeypatch):
    platform = ParamPlatform(metrics=mar_platform_metrics)
    monkeypatch.setattr(main.app.state, "api_client", platform)
    monkeypatch.setattr(main.app.state, "logged_in", True)
    monkeypatch.setattr(main.optimizer_manager, "_generate_code", fake_generate)
    api.platform = platform
    api.strategy = make_strategy(api.db)
    return api


def body(uuid, **overrides):
    request = {"name": "mar", "strategy_ids": [uuid], "sweep_mode": "grid",
               "objective_metric": "mar_ratio", "objective_direction": "maximize",
               "grid_params": GRID, "concurrency": 2, "budget_pct": 100}
    request.update(overrides)
    return {k: v for k, v in request.items() if v is not None}


def run_sweep(api, request, timeout=30.0):
    response = api.post("/api/sweeps", json=request)
    assert response.status_code == 200, response.text
    batch_id = response.json()["batch_id"]
    deadline = time.monotonic() + timeout
    while True:
        batch = api.get(f"/api/sweeps/{batch_id}").json()
        if batch["status"] in TERMINAL:
            return batch
        assert time.monotonic() < deadline, f"sweep {batch_id} still {batch['status']}"
        time.sleep(0.02)


def runs_of(api, batch_id):
    return api.get(f"/api/runs?batch_id={batch_id}&limit=1000").json()["runs"]


def key_of(run):
    return run["params"]["SHORT_PUT_DELTA"], run["params"]["STOP_LOSS_PCT"]


def check_runs(runs):
    """Every evaluated run stores the hand-computed MAR (null where unavailable)."""
    for run in runs:
        expected = MAR[key_of(run)]
        assert run["status"] == "completed"
        if expected is None:
            assert run["mar_ratio"] is None and run["max_drawdown_pct"] == 0.0
        else:
            assert run["mar_ratio"] == pytest.approx(expected, rel=1e-6)
            assert run["mar_ratio"] == pytest.approx(run["cagr_pct"] / run["max_drawdown_pct"], rel=1e-12)


def membership_scores(api, batch_id):
    return {m["run_id"]: m["objective_values_json"] for m in api.db.get_batch_runs(batch_id)}


class TestObjectives:
    @pytest.mark.parametrize("direction, best", [("maximize", BEST_MAX), ("minimize", BEST_MIN)])
    def test_grid_best(self, live, direction, best):
        batch = run_sweep(live, body(live.strategy, objective_direction=direction))
        assert (batch["status"], batch["completed_count"], batch["failed_count"]) == ("completed", 12, 0)
        assert batch["objectives"] == [{"metric": "mar_ratio", "direction": direction}]
        runs = runs_of(live, batch["id"])
        check_runs(runs)
        winner = live.get(f"/api/runs/{batch['best_run_id']}").json()
        assert key_of(winner) == best       # a null MAR is never "lowest" when minimising
        assert batch["best_score"] == pytest.approx(winner["mar_ratio"])
        scores = membership_scores(live, batch["id"])
        nulls = [r["id"] for r in runs if r["mar_ratio"] is None]
        assert len(nulls) == 3 and all(scores[i] is None for i in nulls)
        front = live.get(f"/api/runs?batch_id={batch['id']}&pareto_only=1").json()["runs"]
        assert [r["id"] for r in front] == [winner["id"]]

    def test_optuna_tpe(self, live):
        batch = run_sweep(live, body(live.strategy, sweep_mode="optuna",
                                     optuna_params={"n_trials": 12, "seed": 5}))
        assert (batch["status"], batch["completed_count"]) == ("completed", 12)
        runs = runs_of(live, batch["id"])
        check_runs(runs)
        assert {key_of(r) for r in runs} == set(MAR)    # the whole space, nulls included
        assert key_of(live.get(f"/api/runs/{batch['best_run_id']}").json()) == BEST_MAX
        # Null objectives are told to Optuna as failed trials, never as a score.
        assert sum(v is None for v in membership_scores(live, batch["id"]).values()) == 3

    def test_genetic(self, live):
        batch = run_sweep(live, body(live.strategy, sweep_mode="genetic",
                                     genetic_params={"population_size": 4, "generations": 3, "seed": 3}))
        assert batch["status"] == "completed"
        runs = runs_of(live, batch["id"])
        check_runs(runs)
        scored = [r for r in runs if r["mar_ratio"] is not None]
        best = max(scored, key=lambda r: (r["mar_ratio"], -r["id"]))
        assert batch["best_run_id"] == best["id"]
        assert batch["best_score"] == pytest.approx(best["mar_ratio"])

    def test_pareto_two_objectives(self, live):
        objectives = [{"metric": "mar_ratio", "direction": "maximize"},
                      {"metric": "max_drawdown_pct", "direction": "minimize"}]
        batch = run_sweep(live, body(live.strategy, sweep_mode="pareto", objectives=objectives,
                                     objective_metric=None, objective_direction=None,
                                     optuna_params={"n_trials": 12, "population_size": 4, "seed": 7}))
        assert (batch["status"], batch["completed_count"]) == ("completed", 12)
        assert batch["objectives"] == objectives and batch["best_run_id"] is None
        runs = runs_of(live, batch["id"])
        check_runs(runs)
        scored = [r for r in runs if r["mar_ratio"] is not None]

        def dominated(a, b):  # b dominates a
            return (b["mar_ratio"] >= a["mar_ratio"] and b["max_drawdown_pct"] <= a["max_drawdown_pct"]
                    and (b["mar_ratio"] > a["mar_ratio"] or b["max_drawdown_pct"] < a["max_drawdown_pct"]))

        expected = {a["id"] for a in scored if not any(dominated(a, b) for b in scored if b is not a)}
        assert batch["pareto_size"] == len(expected)
        front = live.get(f"/api/sweeps/{batch['id']}/pareto").json()
        assert {r["id"] for r in front["front"]} == expected
        # The no-drawdown candidates have the best drawdown but no MAR: excluded, not on the front.
        assert front["excluded_count"] == 3
        assert all(str(r["id"]) not in front["ranks"] for r in runs if r["mar_ratio"] is None)
        assert key_of(next(r for r in runs if r["id"] == front["front"][0]["id"])) == BEST_MAX


# ---------------------------------------------------------------------------
# Cache: backfilled rows are reused, not backtested again
# ---------------------------------------------------------------------------


def test_backfilled_rows_serve_a_mar_sweep_from_cache(tmp_path):
    path = tmp_path / "cache.db"
    objectives = [{"metric": "mar_ratio", "direction": "maximize"}]
    platform = ParamPlatform(metrics=mar_platform_metrics)

    def sweep(database, uuid):
        manager = OptimizerManager(api_client_factory=lambda: platform, db=database)
        manager._generate_code = fake_generate
        batch = make_batch(database, [uuid], objectives=objectives)
        spec = SweepSpec(strategy_ids=[uuid], sweep_mode="grid", objectives=objectives,
                         grid_params={"SHORT_PUT_DELTA": {"values": [0.1, 0.2, 0.3]}})
        asyncio.run(asyncio.wait_for(manager.execute(batch, spec), 10))
        return database.get_sweep_batch(batch)

    first_db = Database(path)
    first_db.initialize()
    uuid = make_strategy(first_db)
    first = sweep(first_db, uuid)
    assert platform.calls == 3 and first["best_score"] is not None
    # Simulate rows stored before the column existed.
    first_db.conn.execute("UPDATE backtest_runs SET mar_ratio = NULL")
    first_db.conn.commit()
    first_db.close()

    reopened = Database(path)
    reopened.initialize()   # the migration backfills MAR from cagr_pct / max_drawdown_pct
    assert all(r["mar_ratio"] is not None for r in reopened.get_backtest_runs())
    second = sweep(reopened, uuid)
    assert platform.calls == 3                       # nothing re-run on the platform
    assert (second["completed_count"], second["skipped_count"]) == (0, 3)
    assert second["best_run_id"] == first["best_run_id"]
    assert second["best_score"] == pytest.approx(first["best_score"])
    reopened.close()
