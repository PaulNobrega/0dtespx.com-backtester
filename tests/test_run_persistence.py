"""backend.database run persistence: overwrite rules, units, membership, migration."""

import json
import sqlite3
from decimal import Decimal

import pytest

from backend.database import (
    RAW_COMPRESS_MIN_BYTES,
    Database,
    RawPayloadError,
    has_raw_payload,
    raw_payload,
    raw_payload_text,
)
from backend.metrics import compute_run_metrics


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "runs.db")
    database.initialize()
    yield database
    database.close()


def good_metrics(total="100"):
    days = [{"date": "2024-01-02", "net_pnl": total, "num_filled": 2},
            {"date": "2024-01-03", "net_pnl": "0", "num_filled": 0}]
    return compute_run_metrics(platform_metrics={"starting_capital": "100000"}, days=days)


def save(db, status="completed", metrics=None, code="# v1", batch_id=None, data_source="live",
         error=None, raw=None, param_hash="h1"):
    return db.save_backtest_run(
        batch_id=batch_id, param_hash=param_hash, strategy_id="s", params={"A": 1},
        starlark_code=code, status=status, metrics=metrics, raw_response=raw,
        error_message=error, data_source=data_source,
    )


class TestOverwriteRules:
    def test_failed_rerun_keeps_the_completed_result(self, db):
        # MET-V1: a transient 503 on an overwrite sweep must not wipe a good run.
        run_id = save(db, metrics=good_metrics("80"), code="# good code")
        assert save(db, status="failed", error="transient 503", code="# retry code") == run_id
        row = db.get_backtest_run(run_id)
        assert row["status"] == "completed"
        assert float(row["total_pnl"]) == 80.0
        assert row["starlark_code"] == "# good code"
        assert row["error_message"] is None
        assert row["last_error"] == "transient 503"
        assert row["attempts"] == 2

    def test_successful_rerun_refreshes_code_and_timestamp(self, db):
        # MET-V2: new metrics must never be paired with the old Starlark.
        run_id = save(db, metrics=good_metrics("10"), code="# OLD generator")
        before = db.get_backtest_run(run_id)
        save(db, metrics=good_metrics("4321"), code="# NEW generator (fixed)")
        after = db.get_backtest_run(run_id)
        assert after["starlark_code"] == "# NEW generator (fixed)"
        assert float(after["total_pnl"]) == 4321.0
        assert after["created_at"] == before["created_at"]
        assert after["updated_at"] > before["updated_at"]

    def test_failure_first_then_success_stores_the_code(self, db):
        run_id = save(db, status="failed", error="boom", code="# rejected source")
        assert db.get_backtest_run(run_id)["starlark_code"] == "# rejected source"
        save(db, metrics=good_metrics(), code="# working source")
        row = db.get_backtest_run(run_id)
        assert (row["status"], row["starlark_code"], row["last_error"]) == ("completed", "# working source", None)

    def test_failed_over_failed_updates_error(self, db):
        run_id = save(db, status="failed", error="first")
        save(db, status="failed", error="second", code="# v2")
        row = db.get_backtest_run(run_id)
        assert (row["error_message"], row["starlark_code"]) == ("second", "# v2")

    def test_mock_never_replaces_a_live_result(self, db):
        run_id = save(db, metrics=good_metrics("80"))
        save(db, metrics=good_metrics("1234.56"), data_source="mock")
        row = db.get_backtest_run(run_id)
        assert (row["data_source"], float(row["total_pnl"])) == ("live", 80.0)
        assert "mock" in row["last_error"]

    def test_live_replaces_mock(self, db):
        run_id = save(db, metrics=good_metrics("1234.56"), data_source="mock")
        save(db, metrics=good_metrics("80"))
        row = db.get_backtest_run(run_id)
        assert (row["data_source"], float(row["total_pnl"])) == ("live", 80.0)


class TestStoredValues:
    def test_win_rate_is_stored_as_given(self, db):
        # MET-4: 0.5 % and 1 % stay 0.5 and 1 (no second x100).
        for i, rate in enumerate((0.5, 1.0, 36.2)):
            run_id = save(db, metrics={"win_rate": rate}, param_hash=f"w{i}")
            assert db.get_backtest_run(run_id)["win_rate"] == pytest.approx(rate)

    def test_all_metric_columns_round_trip(self, db):
        metrics = good_metrics("100")
        row = db.get_backtest_run(save(db, metrics=metrics))
        assert Decimal(str(row["max_drawdown"])) == metrics["max_drawdown"]
        assert row["stats_basis"] == "session"
        assert row["fills_count"] == 2 and row["session_count"] == 2
        assert Decimal(str(row["starting_capital"])) == Decimal("100000")
        assert json.loads(row["equity_curve_json"])[0]["cum_pnl"] == 100.0
        assert row["warnings_json"] is None  # no data-quality notes for a clean run
        assert row["metrics_version"] == metrics["metrics_version"]

    def test_raw_payload_is_compact_json(self, db):
        raw = {"snapshot": {"source_hash": "h", "results": {"days": [{"date": "2024-01-02"}]}}}
        row = db.get_backtest_run(save(db, metrics=good_metrics(), raw=raw))
        assert json.loads(row["raw_preview_response_json"]) == raw
        assert ", " not in row["raw_preview_response_json"]
        assert row["raw_preview_response_z"] is None  # small payloads stay readable text

    def test_large_raw_payload_is_compressed_and_round_trips(self, db):
        # Review R1: a live payload is ~165 KB as text; 5000 runs would add ~1 GB.
        days = [{"date": f"2024-01-{i % 28 + 1:02d}", "net_pnl": "12.34", "nlv": str(100000 + i),
                 "orders": [{"id": f"o{i}", "status": "filled"}]} for i in range(2000)]
        raw = {"snapshot": {"source_hash": "h", "results": {"days": days}}}
        row = db.get_backtest_run(save(db, metrics=good_metrics(), raw=raw))
        text = json.dumps(raw, separators=(",", ":"))
        assert len(text) >= RAW_COMPRESS_MIN_BYTES
        assert row["raw_preview_response_json"] is None
        assert len(row["raw_preview_response_z"]) * 4 < len(text)
        assert raw_payload_text(row) == text
        assert raw_payload(row) == raw and has_raw_payload(row)

    def test_overwrite_switches_storage_without_leaving_a_stale_copy(self, db):
        big = {"days": ["x" * 50] * 200}
        small = {"source_hash": "h2"}
        run_id = save(db, metrics=good_metrics(), raw=big)
        save(db, metrics=good_metrics("7"), raw=small)
        row = db.get_backtest_run(run_id)
        assert (row["raw_preview_response_z"], raw_payload(row)) == (None, small)
        save(db, metrics=good_metrics("8"), raw=big)
        row = db.get_backtest_run(run_id)
        assert row["raw_preview_response_json"] is None and raw_payload(row) == big

    def test_corrupt_compressed_payload_raises_a_clear_error(self, db):
        run_id = save(db, metrics=good_metrics(), raw={"days": ["x" * 50] * 200})
        db.conn.execute("UPDATE backtest_runs SET raw_preview_response_z = ? WHERE id = ?", (b"not zlib", run_id))
        with pytest.raises(RawPayloadError, match="corrupt"):
            raw_payload(db.get_backtest_run(run_id))

    def test_legacy_large_text_payloads_can_be_compressed_in_place(self, db):
        big = {"days": ["x" * 50] * 200}
        run_id = save(db, metrics=good_metrics(), raw=big)
        small_id = save(db, metrics=good_metrics(), raw={"k": 1}, param_hash="h2")
        legacy_text = json.dumps(big, separators=(",", ":"))
        db.conn.execute("UPDATE backtest_runs SET raw_preview_response_z = NULL, raw_preview_response_json = ? "
                        "WHERE id = ?", (legacy_text, run_id))
        db.conn.commit()
        assert db.compress_stored_raw_payloads(batch_size=1) == 1
        assert db.compress_stored_raw_payloads() == 0  # idempotent
        row = db.get_backtest_run(run_id)
        assert row["raw_preview_response_json"] is None and raw_payload_text(row) == legacy_text
        assert raw_payload(db.get_backtest_run(small_id)) == {"k": 1}

    def test_iter_runs_can_skip_raw_payloads_and_pin_the_scan(self, db):
        first = save(db, metrics=good_metrics(), raw={"days": ["x" * 50] * 200})
        pinned = db.max_run_id()
        save(db, metrics=good_metrics(), raw={"k": 1}, param_hash="h2")
        rows = list(db.iter_backtest_runs(max_id=pinned, include_raw=False, page_size=1))
        assert [r["id"] for r in rows] == [first]
        assert "raw_preview_response_json" not in rows[0] and "raw_preview_response_z" not in rows[0]
        assert db.count_backtest_runs(max_id=pinned) == 1


class TestMembership:
    def make_batch(self, db, name="b"):
        return db.create_sweep_batch(name=name, strategy_ids=["s"], sweep_mode="grid",
                                     objective_metric="total_pnl", objective_direction="maximize",
                                     budget_pct=100, overwrite_existing=False, concurrency=1,
                                     total_combinations=1, data_source="live")

    def test_cached_runs_belong_to_the_batch(self, db):
        b1, b2 = self.make_batch(db, "first"), self.make_batch(db, "second")
        run_id = save(db, metrics=good_metrics(), batch_id=b1)
        db.link_run_to_batch(b2, run_id, cached=True)
        assert [r["id"] for r in db.get_backtest_runs(batch_id=b2)] == [run_id]
        assert db.count_backtest_runs(batch_id=b2) == 1
        assert db.get_batch_runs(b2)[0]["cached"] == 1
        assert db.get_batch_runs(b1)[0]["cached"] == 0

    def test_deleting_a_batch_keeps_runs_other_batches_use(self, db):
        b1, b2 = self.make_batch(db, "first"), self.make_batch(db, "second")
        shared = save(db, metrics=good_metrics(), batch_id=b1, param_hash="shared")
        own = save(db, metrics=good_metrics(), batch_id=b1, param_hash="own")
        db.link_run_to_batch(b2, shared, cached=True)
        assert db.delete_sweep_batch(b1)
        assert db.get_backtest_run(own) is None
        assert db.get_backtest_run(shared)["batch_id"] == b2

    def test_failed_attempt_in_new_batch_links_kept_result(self, db):
        b1, b2 = self.make_batch(db, "first"), self.make_batch(db, "second")
        run_id = save(db, metrics=good_metrics(), batch_id=b1)
        save(db, status="failed", error="503", batch_id=b2)
        assert db.get_backtest_run(run_id)["batch_id"] == b1
        assert [r["id"] for r in db.get_backtest_runs(batch_id=b2)] == [run_id]

    def test_batch_data_source(self, db):
        batch = self.make_batch(db)
        db.set_batch_data_source(batch, "mock")
        assert db.get_sweep_batch(batch)["data_source"] == "mock"


class TestQueries:
    def test_sort_nulls_last_and_numeric(self, db):
        for i, total in enumerate(["5", None, "-20", "100"]):
            save(db, metrics={"total_pnl": Decimal(total)} if total else None,
                 status="completed" if total else "failed", param_hash=f"q{i}")
        desc = [r["total_pnl"] for r in db.get_backtest_runs(sort="total_pnl", order="desc")]
        asc = [r["total_pnl"] for r in db.get_backtest_runs(sort="total_pnl", order="asc")]
        assert desc == [100, 5, -20, None]
        assert asc == [-20, 5, 100, None]

    def test_unknown_sort_is_rejected(self, db):
        with pytest.raises(ValueError):
            db.get_backtest_runs(sort="total_pnl; DROP TABLE backtest_runs")

    def test_light_rows_skip_heavy_columns(self, db):
        save(db, metrics=good_metrics(), raw={"x": 1})
        row = db.get_backtest_runs(light=True)[0]
        assert "equity_curve_json" not in row and "raw_preview_response_json" not in row
        assert "raw_preview_response_z" not in row
        assert "total_pnl" in row

    def test_iter_pages_through_everything(self, db):
        for i in range(7):
            save(db, metrics=good_metrics(), param_hash=f"p{i}")
        assert len(list(db.iter_backtest_runs(page_size=3))) == 7
        first = db.get_backtest_runs(sort="id", order="asc", limit=1)[0]["id"]
        assert [r["id"] for r in db.iter_backtest_runs(run_ids=[first])] == [first]


def test_legacy_negative_drawdowns_become_magnitudes(tmp_path):
    path = tmp_path / "legacy.db"
    legacy = Database(path)
    legacy.initialize()
    legacy.conn.execute(
        "INSERT INTO backtest_runs (param_hash, strategy_id, params_json, status, created_at, max_drawdown)"
        " VALUES ('old', 's', '{}', 'completed', '2024-01-01T00:00:00', '-300')"
    )
    legacy.conn.commit()
    legacy.close()

    reopened = Database(path)
    reopened.initialize()
    row = reopened.get_run_by_param_hash("old")
    assert row["max_drawdown"] == 300
    assert row["metrics_version"] is None  # flagged as legacy by the API
    reopened.close()


def test_migration_adds_columns_to_an_old_schema(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE backtest_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER,"
                 " param_hash TEXT NOT NULL UNIQUE, strategy_id TEXT NOT NULL, params_json TEXT NOT NULL,"
                 " starlark_code TEXT, raw_preview_response_json TEXT, status TEXT NOT NULL,"
                 " error_message TEXT, created_at TEXT NOT NULL, max_drawdown DECIMAL,"
                 " max_drawdown_pct REAL)")
    conn.commit()
    conn.close()
    database = Database(path)
    database.initialize()
    columns = {row[1] for row in database.conn.execute("PRAGMA table_info(backtest_runs)")}
    assert {"stats_basis", "warnings_json", "updated_at", "last_error", "starting_capital",
            "raw_preview_response_z"} <= columns
    database.close()
