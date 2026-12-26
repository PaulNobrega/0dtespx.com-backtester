"""The in-app market data refresh (backend.market_data_service) and its API.

No network: every refresh is fed by the synthetic source of
tests/fixtures/market_source.py through ``market_refresh.LocalSource``. The
clock is frozen (the shipped bundle ends with the close of Mon 2026-12-21).

* staleness: the latest completed market day (18:00 ET), days_behind over
  weekends and holidays, the end of the holiday calendar;
* a refresh appends, publishes and every derived value follows (generated
  code before / after, the stale-data heads-up, saved strategies); saved
  strategies from an older generator are regenerated at startup;
* partial stop, failures at every stage keep the previous bundle, the swap is
  atomic for concurrent readers, one refresh at a time, the swap waits for
  active sweeps;
* runtime vs shipped bundle selection; startup auto refresh on / off / mock,
  never blocking; settings; the API.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import ssl
import tempfile
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend import config
from backend import market_data_service as mds
from backend.market_data_service import MarketDataService, failure_text
from backend.signals import market_data as md
from backend.signals import market_refresh as mr
from fixtures.market_source import write_source

UTC = timezone.utc
SHIPPED_LAST = "2026-12-21"
#: Wed 2026-12-23 18:30 EST: the latest completed market day is 2026-12-23.
NOW = datetime(2026, 12, 23, 23, 30, tzinfo=UTC)
NEW_DAYS = ["2026-12-22", "2026-12-23"]
SMA_DEF = {"signal_type": "time", "STRUCTURE": "ic", "DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "ABOVE"}


def _et(y, m, d, hh, mm):
    """A US/Eastern wall time as an aware UTC datetime (the rule-based offset of the refresh)."""
    naive = datetime(y, m, d, hh, mm)
    offset = mr.et_offset_hours((naive + timedelta(hours=5)).replace(tzinfo=UTC))
    return (naive - timedelta(hours=offset)).replace(tzinfo=UTC)


@pytest.fixture(autouse=True)
def _shipped_bundle_only():
    """Every test starts from the shipped bundle and leaves it so (conftest resets the runtime dir too)."""
    md.clear_cache()
    assert md.active_bundle().last_close == SHIPPED_LAST, "the shipped bundle moved: update SHIPPED_LAST"
    yield
    md.clear_cache()


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source"
    write_source(path, days=NEW_DAYS)
    return path


def _service(tmp_path, source=None, *, clock=NOW, sweeps=None, mock=False, auto=True, db=None, regenerate=None):
    svc = MarketDataService()
    svc.configure(runtime_dir=tmp_path / "runtime", source_dir=source, auto_refresh=auto, mock=mock,
                  active_sweeps=sweeps or (lambda: []), get_db=(lambda: db) if db is not None else None,
                  regenerate=regenerate)
    svc.clock = lambda: clock
    svc.poll_seconds = 0.01
    return svc


async def _until(predicate, timeout=60.0):
    end = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.02)


def _refresh(svc) -> dict:
    async def go():
        started, status = svc.start()
        assert started and status["refresh"]["state"] == "running"
        await svc.wait()
        return svc.status()

    return asyncio.run(go())


def _shipped_bytes():
    return {name: (md.DATA_DIR / name).read_bytes() for name in md.BUNDLE_FILES}


# ---------------------------------------------------------------------------
# staleness
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("now,latest,behind", [
    (_et(2026, 12, 22, 17, 59), "2026-12-21", 0),      # Tuesday before 18:00 ET: Monday is the latest
    (_et(2026, 12, 22, 18, 0), "2026-12-22", 1),       # from 18:00 ET Tuesday counts
    (_et(2026, 12, 23, 9, 30), "2026-12-22", 1),
    (_et(2026, 12, 23, 18, 30), "2026-12-23", 2),
    (_et(2026, 12, 25, 19, 0), "2026-12-24", 3),       # Christmas (a holiday) after 18:00: Thursday
    (_et(2026, 12, 26, 12, 0), "2026-12-24", 3),       # Saturday
    (_et(2026, 12, 28, 9, 0), "2026-12-24", 3),        # Monday morning
    (_et(2026, 12, 28, 18, 0), "2026-12-28", 4),
    (_et(2026, 12, 21, 20, 0), "2026-12-21", 0),       # the bundle's own last day, evening
])
def test_latest_completed_market_day_and_days_behind(now, latest, behind):
    assert mr.latest_completed_market_day(now) == latest
    assert mr.days_behind(SHIPPED_LAST, now) == behind


def test_the_18h_rule_follows_daylight_saving_time():
    summer = "2026-07-06"   # a Monday in EDT (UTC-4)
    assert mr.latest_completed_market_day(datetime(2026, 7, 6, 21, 59, tzinfo=UTC)) == "2026-07-02"  # 17:59 EDT
    assert mr.latest_completed_market_day(datetime(2026, 7, 6, 22, 0, tzinfo=UTC)) == summer         # 18:00 EDT
    assert mr.latest_completed_market_day(datetime(2026, 12, 22, 22, 59, tzinfo=UTC)) == "2026-12-21"  # 17:59 EST
    assert mr.latest_completed_market_day(datetime(2026, 12, 22, 23, 0, tzinfo=UTC)) == "2026-12-22"


def test_days_behind_past_the_holiday_calendar_is_unknown(tmp_path):
    later = datetime(2028, 1, 6, 0, 0, tzinfo=UTC)
    with pytest.raises(md.MarketDataError):
        mr.days_behind(SHIPPED_LAST, later)
    status = _service(tmp_path, clock=later).status()
    assert status["days_behind"] is None and status["latest_completed_day"] is None
    assert "holiday calendar ends on" in status["calendar_note"]
    assert status["coverage"]["last_close"] == SHIPPED_LAST


# ---------------------------------------------------------------------------
# a refresh: append, publish, everything derived follows
# ---------------------------------------------------------------------------


def test_a_refresh_appends_publishes_and_everything_derived_follows(tmp_path, source, monkeypatch):
    from backend.param_catalog import analyse_definition
    from backend.starlark_gen import generate_strategy_code

    downloads = tmp_path / "tmp"
    downloads.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(downloads))
    shipped = _shipped_bytes()
    before = generate_strategy_code("s", SMA_DEF)
    stale_day = date(2026, 12, 22) + timedelta(days=8)
    (warning,) = [w for w in analyse_definition(SMA_DEF, today=stale_day).warnings if "bundled market data" in w]
    assert "to 2026-12-22, which ended 8 days ago" in warning
    svc = _service(tmp_path, source)
    assert svc.status()["days_behind"] == 2 and svc.status()["refresh"]["state"] == "idle"

    status = _refresh(svc)

    r = status["refresh"]
    assert r["state"] == "succeeded" and r["appended_days"] == NEW_DAYS and r["error"] is None
    assert r["message"] == ("Added 2 market days (Tue 2026-12-22 and Wed 2026-12-23). The data now runs through "
                            "Wed 2026-12-23.")
    assert r["warnings"] == [] and r["stopped_at"] is None and r["trigger"] == "manual"
    assert status["source"] == "runtime" and status["days_behind"] == 0
    assert status["coverage"]["last_close"] == "2026-12-23" and status["coverage"]["last_session"] == "2026-12-24"
    assert status["last_success_at"] == status["last_attempt_at"] == r["finished_at"]
    # everything derived from the bundle follows without a restart
    assert md.coverage()[1] == "2026-12-24" and "2026-12-24" in md.sma_series(8)
    after = generate_strategy_code("s", SMA_DEF)
    assert after != before and '_MD_TO = "2026-12-24"' in after and '_MD_TO = "2026-12-22"' in before
    assert after.splitlines().count(md.BUNDLED_DATA_HEADER) == 1
    assert not [w for w in analyse_definition(SMA_DEF, today=stale_day).warnings if "bundled market data" in w]
    # the tracked files are never written; the downloads are gone; one complete bundle directory
    assert _shipped_bytes() == shipped
    assert list(downloads.iterdir()) == []
    bundles = [p.name for p in (tmp_path / "runtime" / md.RUNTIME_BUNDLES).iterdir()]
    assert len(bundles) == 1 and bundles[0].startswith("2026-12-23_")
    assert md.runtime_bundle_dir().name == bundles[0] == md.active_bundle().name
    # a refresh when nothing is behind downloads nothing
    write_source(source, days=NEW_DAYS, drop=("cboe_spx", "cboe_vix"))
    again = _refresh(svc)["refresh"]
    assert again["state"] == "succeeded" and again["appended_days"] == []
    assert again["message"] == ("Already up to date: the data runs through Wed 2026-12-23, the latest completed "
                                "market day.")


def test_a_partial_refresh_stops_at_the_first_day_a_source_lacks(tmp_path):
    write_source(tmp_path / "source", days=NEW_DAYS, lag_vix=True)
    status = _refresh(_service(tmp_path, tmp_path / "source"))
    r = status["refresh"]
    assert r["state"] == "partial" and r["appended_days"] == ["2026-12-22"]
    assert (r["stopped_at"], r["stopped_because"]) == ("2026-12-23", "no Cboe VIX close")
    assert r["message"] == ("Added 1 market day (Tue 2026-12-22). Stopped at Wed 2026-12-23: Cboe has not "
                            "published the VIX close for that day yet. The data runs through Tue 2026-12-22. "
                            "Try again later.")
    assert status["coverage"]["last_close"] == "2026-12-22" and status["days_behind"] == 1
    assert status["last_success_at"] == r["finished_at"]


def test_a_refresh_that_adds_nothing_because_a_source_lags_is_partial(tmp_path):
    write_source(tmp_path / "source", days=["2026-12-22"], lag_vix=True)
    r = _refresh(_service(tmp_path, tmp_path / "source", clock=_et(2026, 12, 22, 18, 5)))["refresh"]
    assert r["state"] == "partial" and r["appended_days"] == [] and r["stopped_at"] == "2026-12-22"
    assert r["message"].startswith("No new market day was added. Stopped at Tue 2026-12-22: Cboe has not published")
    assert md.active_bundle().source == "shipped" and not (tmp_path / "runtime" / md.RUNTIME_BUNDLES).exists()


def test_revisions_and_source_disagreements_are_reported_not_applied(tmp_path):
    src = tmp_path / "source"
    vix = write_source(src, days=NEW_DAYS)["2026-12-23"][1]
    lines = (src / "cboe_spx.csv").read_text(encoding="utf-8").splitlines(keepends=True)
    revised = [ln.replace("12/18/2026,", "12/18/2026,1") if ln.startswith("12/18/2026,") else ln for ln in lines]
    (src / "cboe_spx.csv").write_text("".join(revised), encoding="utf-8", newline="\n")
    fred = (src / "fred_vix.csv").read_text(encoding="utf-8").replace(f"2026-12-23,{vix:.2f}",
                                                                      f"2026-12-23,{vix + 0.3:.2f}")
    (src / "fred_vix.csv").write_text(fred, encoding="utf-8", newline="\n")
    old = md.spx_closes()[-2]
    r = _refresh(_service(tmp_path, src))["refresh"]
    assert r["state"] == "succeeded" and r["appended_days"] == NEW_DAYS
    assert any(w.startswith("Cboe now reports") and "SPX close of Fri 2026-12-18" in w and "is kept" in w
               for w in r["warnings"]), r["warnings"]
    assert f"VIX close of Wed 2026-12-23: Cboe {vix:.2f} (used), FRED {vix + 0.3:.2f}." in r["warnings"]
    assert md.spx_closes()[-4] == old   # the stored 2026-12-18 close is unchanged


@pytest.mark.parametrize("series,name", [("SPX", "cboe_spx.csv"), ("VIX", "cboe_vix.csv")])
def test_an_old_row_cboe_no_longer_lists_is_reported_not_fatal(tmp_path, series, name):
    src = tmp_path / "source"
    write_source(src, days=NEW_DAYS)
    lines = (src / name).read_text(encoding="utf-8").splitlines(keepends=True)
    (src / name).write_text("".join(ln for ln in lines if not ln.startswith("12/18/2026,")), encoding="utf-8",
                            newline="\n")
    def cents(bundle):   # {day: stored close in cents} of the series
        return dict(zip(bundle.days, bundle.spx if series == "SPX" else bundle.vix))

    kept = cents(md.active_bundle())["2026-12-18"]
    r = _refresh(_service(tmp_path, src))["refresh"]
    assert r["state"] == "succeeded" and r["appended_days"] == NEW_DAYS, r
    assert r["warnings"] == [f"Cboe no longer lists the {series} close of Fri 2026-12-18 (kept: {kept / 100:.2f})."]
    assert cents(md.active_bundle())["2026-12-18"] == kept   # the stored close is not touched


# ---------------------------------------------------------------------------
# failures keep the previous bundle
# ---------------------------------------------------------------------------


def _assert_unchanged(tmp_path, expect_last=SHIPPED_LAST):
    """The bundle in use is unchanged; returns the bundle directories left (a failed one is removed)."""
    assert md.active_bundle().last_close == expect_last
    bundles = tmp_path / "runtime" / md.RUNTIME_BUNDLES
    return [p.name for p in bundles.iterdir()] if bundles.exists() else []


def test_a_failed_download_keeps_the_previous_bundle(tmp_path):
    write_source(tmp_path / "source", days=NEW_DAYS, drop=("cboe_spx",))
    status = _refresh(_service(tmp_path, tmp_path / "source"))
    r = status["refresh"]
    assert r["state"] == "failed" and r["appended_days"] == []
    assert r["error"] == ("Could not download the daily SPX / VIX closes from Cboe (no internet connection, or the "
                          "site did not answer).")
    assert r["message"] == r["error"] + " The previous market data is kept."
    assert status["last_success_at"] is None and status["last_attempt_at"] == r["finished_at"]
    assert _assert_unchanged(tmp_path) == [] and status["source"] == "shipped"


def test_a_bundle_that_fails_the_loader_checks_is_not_published(tmp_path, source, monkeypatch):
    real = mr.refresh

    def gappy(*args, **kwargs):   # the appended files lose a market day in the middle
        texts, summary = real(*args, **kwargs)
        texts = {name: "".join(ln for ln in text.splitlines(keepends=True) if not ln.startswith("2026-12-01,"))
                 for name, text in texts.items()}
        return texts, summary

    monkeypatch.setattr(mr, "refresh", gappy)
    r = _refresh(_service(tmp_path, source))["refresh"]
    assert r["state"] == "failed" and r["error"].startswith("The new market data failed the checks (")
    assert "2026-12-01" in r["error"] and "Traceback" not in r["error"]
    assert _assert_unchanged(tmp_path) == []


def test_a_failed_publish_keeps_the_previous_bundle(tmp_path, source, monkeypatch):
    def broken(root, name):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(md, "publish_bundle", broken)
    r = _refresh(_service(tmp_path, source))["refresh"]
    assert r["state"] == "failed" and r["error"] == "The market data folder could not be written (Access is denied)."
    assert _assert_unchanged(tmp_path) == []


def test_a_failure_after_a_success_keeps_the_refreshed_bundle(tmp_path, source):
    svc = _service(tmp_path, source)
    assert _refresh(svc)["refresh"]["state"] == "succeeded"
    svc.clock = lambda: _et(2026, 12, 24, 18, 30)
    write_source(source, base_dir=md.active_bundle().path, days=["2026-12-24"], drop=("cboe_vix",))
    r = _refresh(svc)["refresh"]
    assert r["state"] == "failed" and md.active_bundle().last_close == "2026-12-23"
    assert svc.status()["last_success_at"] is not None


def test_a_locked_file_in_the_new_bundle_does_not_fail_the_refresh(tmp_path, source, monkeypatch):
    """On Windows a virus scanner or the indexer briefly holds files that were just written: renaming
    their directory fails with PermissionError, and so does replacing the pointer for a moment."""
    real_replace = os.replace
    pointer_tries = []

    def locked_rename(src, dst, *args, **kwargs):
        raise PermissionError(13, "Access is denied")

    def replace(src, dst, *args, **kwargs):
        if Path(dst).name == md.RUNTIME_POINTER:
            pointer_tries.append(dst)
            if len(pointer_tries) == 1:
                raise PermissionError(13, "Access is denied")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", locked_rename)
    monkeypatch.setattr(os, "replace", replace)
    status = _refresh(_service(tmp_path, source))
    r = status["refresh"]
    assert r["state"] == "succeeded" and r["appended_days"] == NEW_DAYS, r
    assert status["source"] == "runtime" and md.active_bundle().last_close == "2026-12-23"
    assert len(pointer_tries) == 2
    bundles = [p.name for p in (tmp_path / "runtime" / md.RUNTIME_BUNDLES).iterdir()]
    assert bundles == [md.runtime_bundle_dir().name]


class _LockedDb:
    """A database whose strategy list fails (``database is locked``)."""

    def list_strategies(self):
        raise RuntimeError("database is locked")


def test_a_failure_after_the_switch_says_the_new_data_is_in_use(tmp_path, source):
    svc = _service(tmp_path, source, db=_LockedDb(), regenerate=lambda row: "")
    status = _refresh(svc)
    r = status["refresh"]
    assert r["state"] == "succeeded" and r["appended_days"] == NEW_DAYS and r["error"] is None, r
    assert "kept" not in r["message"] and r["message"].endswith("The data now runs through Wed 2026-12-23.")
    assert r["warnings"] == [mds.STRATEGIES_NOT_UPDATED]
    assert status["coverage"]["last_close"] == "2026-12-23" and status["source"] == "runtime"
    assert status["last_success_at"] == r["finished_at"]
    saved = json.loads((tmp_path / "runtime" / mds.STATUS_FILE).read_text(encoding="utf-8"))
    assert saved["state"] == "succeeded" and saved["warnings"] == [mds.STRATEGIES_NOT_UPDATED]


def test_a_shutdown_after_the_switch_does_not_claim_the_old_data_is_kept(tmp_path, source):
    svc = _service(tmp_path, source)
    blocked = asyncio.Event()

    async def hangs():   # the saved strategies are still being updated when the app shuts down
        blocked.set()
        await asyncio.Event().wait()

    svc.update_stale_strategies = hangs

    async def go():
        svc.start()
        await asyncio.wait_for(blocked.wait(), 60)
        assert svc.status()["refresh"]["stage"] == "updating_strategies"
        await svc.shutdown(timeout=5)
        return svc.status()

    status = asyncio.run(go())
    r = status["refresh"]
    assert r["state"] == "succeeded" and r["appended_days"] == NEW_DAYS and r["error"] is None, r
    assert "kept" not in r["message"] and r["warnings"] == [mds.STRATEGIES_INTERRUPTED]
    assert status["coverage"]["last_close"] == "2026-12-23" and status["last_success_at"] == r["finished_at"]


def test_saved_strategies_are_brought_up_to_date_by_a_refresh_that_adds_nothing(tmp_path):
    calls = []

    async def update():
        calls.append(1)
        return 0, []

    write_source(tmp_path / "source", days=["2026-12-22"], lag_vix=True)
    svc = _service(tmp_path, tmp_path / "source", clock=_et(2026, 12, 22, 18, 5))
    svc.update_stale_strategies = update
    assert _refresh(svc)["refresh"]["state"] == "partial" and calls == [1]


def test_failure_texts_are_plain():
    cases = [mr.RefreshError("download failed: cboe_spx (https://cdn.cboe.com/x)"),
             mr.RefreshError("2027-01-04: no NYSE holiday calendar outside 2020-01-01..2026-12-31: extend "
                             "economic_calendar.MARKET_HOLIDAYS first"),
             mr.RefreshError("intraday bars disagree with HALF_DAYS on ['2026-11-27']"),
             mr.RefreshError("bundled closes and seeds are out of step; rebuild with --rebuild-from"),
             md.MarketDataError("C:\\x\\y\\spx_daily.csv: no rows"), KeyError("SPX"), RuntimeError("boom"),
             mr.RefreshCancelled("stop")]
    for exc in cases:
        text = failure_text(exc)
        for token in ("MARKET_HOLIDAYS", "HALF_DAYS", "--rebuild", "Traceback", "C:\\", "https://", "_"):
            assert token not in text, (token, text)
        assert text.endswith(".") and text[0].isupper()


def test_the_downloader_uses_the_os_trust_store_without_changing_tls_for_the_process(tmp_path, monkeypatch):
    import httpx
    import truststore

    injected, clients = [], []
    real_client = httpx.Client

    def client(*args, **kwargs):
        clients.append(kwargs)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(truststore, "inject_into_ssl", lambda: injected.append(1))
    monkeypatch.setattr(httpx, "Client", client)
    before = ssl.SSLContext
    dl = mr.Downloader(tmp_path)   # no request is made
    dl.close()
    assert injected == [] and ssl.SSLContext is before
    (kwargs,) = clients
    assert isinstance(kwargs["verify"], truststore.SSLContext)
    assert kwargs["verify"].verify_mode == ssl.CERT_REQUIRED and kwargs["verify"].check_hostname


def test_the_waiting_text_names_every_sweep_it_waits_for():
    svc = MarketDataService()
    svc._run = {"trigger": "manual", "started_at": "x", "stage": "waiting_for_sweep", "waiting_for_sweeps": [3, 5]}
    r = svc._refresh_state()
    assert r["waiting_for_sweep"] is True and r["waiting_for_sweeps"] == [3, 5]
    assert r["stage_text"] == r["message"] == ("The new data is ready. It is applied when sweeps #3 and #5 finish or "
                                               "are cancelled, so that no sweep mixes old and new data.")


# ---------------------------------------------------------------------------
# atomic swap, one refresh at a time, the sweep rule
# ---------------------------------------------------------------------------


def _bundle_dir(root: Path, name: str, days=None) -> Path:
    path = root / md.RUNTIME_BUNDLES / name
    path.mkdir(parents=True)
    if days is None:
        for f in md.BUNDLE_FILES:
            shutil.copyfile(md.DATA_DIR / f, path / f)
        return path
    src = root.parent / f"src_{name}"
    write_source(src, days=days)
    with tempfile.TemporaryDirectory() as tmp:
        texts, _ = mr.refresh(Path(tmp), data_dir=md.DATA_DIR, downloader=mr.LocalSource.factory(src),
                              through=days[-1])
    mr.write_outputs(texts, path)
    return path


def test_a_reader_during_the_swap_never_sees_a_mixed_bundle(tmp_path):
    root = tmp_path / "runtime"
    _bundle_dir(root, "A")
    _bundle_dir(root, "B", NEW_DAYS)
    md.set_runtime_dir(root)
    md.publish_bundle(root, "A")
    stop = threading.Event()
    seen: set[str] = set()
    errors: list[str] = []

    def reader():
        while not stop.is_set():
            try:
                b = md.load_bundle(md.runtime_bundle_dir(root))
                assert len(b.days) == len(b.spx) == len(b.vix) and b.seed_days[-1] == b.days[-1]
                seen.add(b.last_close)
            except Exception as exc:  # noqa: BLE001 (any error is the failure under test)
                errors.append(repr(exc))

    threads = [threading.Thread(target=reader) for _ in range(3)]
    for t in threads:
        t.start()
    try:
        for i in range(16):
            published = md.publish_bundle(root, "B" if i % 2 == 0 else "A")
            assert md.active_bundle() is published   # the process switches with the pointer
    finally:
        stop.set()
        for t in threads:
            t.join(30)
    assert errors == []
    assert seen == {SHIPPED_LAST, "2026-12-23"}
    # a broken bundle is refused and the pointer stays
    (root / md.RUNTIME_BUNDLES / "C").mkdir()
    with pytest.raises(md.MarketDataError, match="missing"):
        md.publish_bundle(root, "C")
    assert md.runtime_bundle_dir(root).name == "A"
    with pytest.raises(md.MarketDataError, match="not a bundle name"):
        md.publish_bundle(root, "../A")


def test_one_refresh_at_a_time(tmp_path):
    write_source(tmp_path / "source", days=NEW_DAYS, delay=0.2)
    svc = _service(tmp_path, tmp_path / "source")

    async def go():
        first = svc.start()
        second = svc.start()
        assert first[0] is True and second[0] is False
        assert second[1]["refresh"]["state"] == "running" and second[1]["refresh"]["started_at"] == \
            first[1]["refresh"]["started_at"]
        await svc.wait()
        return svc.status()

    assert asyncio.run(go())["refresh"]["appended_days"] == NEW_DAYS


def test_the_swap_waits_until_no_sweep_is_active(tmp_path, source):
    from backend.starlark_gen import generate_strategy_code

    active = [7]
    svc = _service(tmp_path, source, sweeps=lambda: list(active))
    old_range = '_MD_TO = "2026-12-22"'
    assert old_range in generate_strategy_code("s", SMA_DEF)

    async def go():
        svc.start()
        await _until(lambda: svc.status()["refresh"]["stage"] == "waiting_for_sweep")
        waiting = svc.status()
        # the sweep keeps generating from the old bundle while it is active
        await asyncio.sleep(0.1)
        assert md.active_bundle().last_close == SHIPPED_LAST and old_range in generate_strategy_code("s", SMA_DEF)
        active.clear()
        await svc.wait()
        return waiting, svc.status()

    waiting, done = asyncio.run(go())
    r = waiting["refresh"]
    assert r["state"] == "running" and r["waiting_for_sweep"] is True and r["waiting_for_sweeps"] == [7]
    assert r["message"] == r["stage_text"] == ("The new data is ready. It is applied when sweep #7 finishes or is "
                                               "cancelled, so that no sweep mixes old and new data.")
    assert done["refresh"]["state"] == "succeeded" and md.active_bundle().last_close == "2026-12-23"
    assert '_MD_TO = "2026-12-24"' in generate_strategy_code("s", SMA_DEF)


# ---------------------------------------------------------------------------
# saved strategies follow the refresh
# ---------------------------------------------------------------------------


def test_saved_strategies_that_embed_bundled_data_are_regenerated(tmp_path, source):
    from backend.database import Database
    from backend.starlark_gen import generate_strategy_code

    db = Database(tmp_path / "s.db")
    db.initialize()
    try:
        sma = db.save_strategy(strategy_id="sma", name="SMA", signal_type="time", signal_config=SMA_DEF,
                               starlark_code=generate_strategy_code("sma", SMA_DEF))
        plain_def = {"signal_type": "time", "STRUCTURE": "ic", "VIX_MAX": 30}
        plain = db.save_strategy(strategy_id="plain", name="Plain", signal_type="time", signal_config=plain_def,
                                 starlark_code=generate_strategy_code("plain", plain_def))
        broken = db.save_strategy(strategy_id="broken", name="Broken", signal_type="time", signal_config=SMA_DEF,
                                  starlark_code=generate_strategy_code("broken", SMA_DEF))
        rows = {r["id"]: dict(r) for r in db.list_strategies()}

        def regenerate(row):
            if row["strategy_id"] == "broken":
                raise ValueError("C:\\somewhere\\spx_daily.csv: too big")
            return generate_strategy_code(row["strategy_id"], json.loads(row["signal_config_json"]))

        svc = _service(tmp_path, source, db=db, regenerate=regenerate)
        r = _refresh(svc)["refresh"]
        assert r["state"] == "succeeded" and r["strategies_updated"] == 1
        assert r["warnings"] == ["The saved strategy 'Broken' still shows its previous code: the SPX closes: too big"]
        now = {s["id"]: s for s in db.list_strategies()}
        assert '_MD_TO = "2026-12-24"' in now[sma]["starlark_code"]
        assert now[sma]["updated_at"] == rows[sma]["updated_at"]          # the definition did not change
        assert now[plain]["starlark_code"] == rows[plain]["starlark_code"]
        assert now[broken]["starlark_code"] == rows[broken]["starlark_code"]
        # a save in between wins (compare-and-swap)
        assert db.replace_strategy_code(sma, "not the stored code", "x") is False
        # nothing stale left: a second pass changes nothing
        assert asyncio.run(svc.update_stale_strategies()) == (0, [r["warnings"][0]])
    finally:
        db.close()


def test_a_refresh_never_moves_a_saved_breakevens_strategy_to_scoring_every_pair(tmp_path, source, monkeypatch):
    """Two saved BREAKEVENS ics with bundled data, the size limit set at the first one's size: the sessions the
    refresh adds push both over it. The first keeps its pair window in compact form (the same program without
    the comments inside its functions) and is updated; the second (with the EMA crossover seeds too) is over in
    compact form as well, so it keeps its previous code and the refresh says why, in the warning the Market data
    panel lists. Neither is ever given the put x call loop that scored every pair."""
    import re

    import backend.starlark_gen as gen
    from backend.database import Database
    from backend.engine_parts import PAIR_WINDOW_MARK
    from backend.starlark_gen import generate_strategy_code

    near = dict(SMA_DEF, SHORT_EM_RULE="BREAKEVENS", SHORT_EM_PCT=100)
    over = dict(near, EMA_CROSS_FAST=20, EMA_CROSS_SLOW=40, EMA_CROSS_DIRECTION="ABOVE")

    def size(code, sid):
        return len(code.encode("utf-8")) + gen._HEADER_ID_MAX - len(gen._header_id(sid))

    def scores_every_pair(code):
        return re.search(r"(?m)^( *)for a in cp:\n\1 +for b in cc:", code) is not None

    db = Database(tmp_path / "s.db")
    db.initialize()
    try:
        monkeypatch.setattr(gen, "MAX_CODE_BYTES", 10 ** 6)
        saved = {}
        for sid, d in (("near", near), ("over", over)):
            code = generate_strategy_code(sid, d)
            assert gen.COMPACT_NOTE not in code and PAIR_WINDOW_MARK in code
            saved[sid] = (db.save_strategy(strategy_id=sid, name=sid.capitalize(), signal_type="time",
                                           signal_config=d, starlark_code=code), code)
        monkeypatch.setattr(gen, "MAX_CODE_BYTES", size(saved["near"][1], "near"))
        assert size(gen.compact_code(saved["over"][1]), "over") > gen.MAX_CODE_BYTES
        tried = []

        def regenerate(row):
            code = generate_strategy_code(row["strategy_id"], json.loads(row["signal_config_json"]))
            tried.append(code)
            return code

        svc = _service(tmp_path, source, db=db, regenerate=regenerate)
        r = _refresh(svc)["refresh"]
        assert r["state"] == "succeeded" and r["strategies_updated"] == 1, r
        (warning,) = r["warnings"]
        assert warning.startswith("The saved strategy 'Over' still shows its previous code: Generated code "
                                  "exceeds the 24KB limit ("), warning
        assert "the EMA crossover seeds (EMA_CROSS_FAST / EMA_CROSS_SLOW)" in warning, warning
        now = {s["id"]: s["starlark_code"] for s in db.list_strategies()}
        updated = now[saved["near"][0]]
        assert '_MD_TO = "2026-12-24"' in updated and gen.COMPACT_NOTE in updated and PAIR_WINDOW_MARK in updated
        assert size(updated, "near") <= gen.MAX_CODE_BYTES
        assert now[saved["over"][0]] == saved["over"][1]
        assert len(tried) == 1 and not any(scores_every_pair(c) for c in tried + list(now.values()))
    finally:
        db.close()


def _checkout_files() -> dict[str, tuple[int, int]]:
    """``(size, mtime_ns)`` of every file of the checkout's code, data and docs (never read, only stat'ed)."""
    root = Path(__file__).resolve().parents[1]
    state = {}
    for top in ("backend", "frontend", "samples", "docs", "scripts", "packages"):
        for path in (root / top).rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                st = path.stat()
                state[str(path.relative_to(root))] = (st.st_size, st.st_mtime_ns)
    return state


def test_saved_strategies_from_an_older_generator_are_regenerated_at_startup(tmp_path, caplog):
    """A generator upgrade reaches the saved strategies at startup: every saved definition is generated
    again (``backend.main._regenerated_code``) and its stored code replaced when it differs by the run
    cache's code fingerprint (here a stand-in for the code of the generator that rested the profit
    target as a limit order). Code that differs only in its ``# Generated:`` stamp is left alone, a
    save in between wins, a definition that no longer generates keeps its code and is logged, no file
    of the checkout is written, and a sweep then treats the new code as new code (no cache hit)."""
    from backend import main
    from backend.database import Database
    from backend.optimizers.manager import OptimizerManager, is_cache_hit
    from backend.optimizers.params import code_fingerprint, param_hash

    pt_def = {"STRUCTURE": "ic", "PROFIT_TARGET_PCT": 50, "STOP_LOSS_PCT": 200}
    prepared = main.prepare_definition("pt", "time", pt_def, check_id=False)
    assert not prepared.problems and 'why = "profit_target"' in prepared.code
    stale = prepared.code.replace('why = "profit_target"', 'why = None  # (a resting take_profit_order)')
    current = main.prepare_definition("same", "time", pt_def, check_id=False).code   # its ID is in the header
    stamped = "\n".join("# Generated: 2020-01-01T00:00:00" if line.startswith("# Generated:") else line
                         for line in current.split("\n"))
    assert stamped != current and code_fingerprint(stamped) == code_fingerprint(current)
    gone = {"STRUCTURE": "ic", "RETIRED_WING_POINTS": 5}       # a parameter this version no longer knows
    saved_def = {**pt_def, "PROFIT_TARGET_PCT": 40}            # what the racing save stores

    db = Database(tmp_path / "s.db")
    db.initialize()
    try:
        def save(sid, name, definition, code):
            return db.save_strategy(strategy_id=sid, name=name, signal_type="time", signal_config=definition,
                                    starlark_code=code)

        old = save("pt", "Old PT", prepared.params, stale)
        same = save("same", "Same", prepared.params, stamped)
        racy = save("racy", "Racy", prepared.params, stale)
        broken = save("broken", "Broken", gone, stale)
        before = {r["id"]: dict(r) for r in db.list_strategies()}
        user = main.prepare_definition("racy", "time", saved_def, check_id=False)

        def regenerate(row):
            code = main._regenerated_code(row)
            if row["id"] == racy:   # the user saves while the row is being regenerated
                db.update_strategy(strategy_uuid=racy, name="Racy", signal_config=user.params,
                                   starlark_code=user.code)
            return code

        files = _checkout_files()
        svc = _service(tmp_path, db=db, regenerate=regenerate, mock=True, auto=False)
        with caplog.at_level("INFO", logger=mds.logger.name):
            asyncio.run(svc.startup())
        after = {r["id"]: dict(r) for r in db.list_strategies()}

        assert (code_fingerprint(after[old]["starlark_code"]) == code_fingerprint(main._regenerated_code(before[old]))
                != code_fingerprint(stale))
        assert after[old]["updated_at"] == before[old]["updated_at"]          # the definition did not change
        assert after[same]["starlark_code"] == stamped                        # current code: not written
        assert after[racy]["starlark_code"] == user.code                      # the save won
        assert json.loads(after[racy]["signal_config_json"])["PROFIT_TARGET_PCT"] == 40
        assert after[broken]["starlark_code"] == stale                        # kept, and said so
        mine = [r for r in caplog.records if r.name == mds.logger.name]
        warnings = [r.getMessage() for r in mine if r.levelname == "WARNING"]
        assert len(warnings) == 1 and warnings[0].startswith("The saved strategy 'Broken' still shows its "
                                                             "previous code: "), warnings
        assert "RETIRED_WING_POINTS" in warnings[0]
        assert [r.getMessage() for r in mine if r.levelname == "INFO"] == [
            "Saved strategies whose stored code was regenerated: 1"]
        assert _checkout_files() == files

        # the run cache: what a sweep candidate generates is the new stored code, never the old one
        new = after[old]["starlark_code"]
        candidate = OptimizerManager._generate_code("pt", prepared.signal_type, prepared.params)
        assert code_fingerprint(candidate) == code_fingerprint(new) != code_fingerprint(stale)
        old_run = {"status": "completed", "data_source": "mock", "code_fingerprint": code_fingerprint(stale),
                   "metrics_version": 10 ** 6}
        assert not is_cache_hit(old_run, code_fingerprint(new), "mock")
        assert is_cache_hit({**old_run, "code_fingerprint": code_fingerprint(new)}, code_fingerprint(candidate),
                            "mock")
        assert (param_hash("pt", "time", prepared.params, code_fingerprint(new), "mock")
                != param_hash("pt", "time", prepared.params, code_fingerprint(stale), "mock"))

        # nothing stale left: a second pass writes nothing and reports the broken definition again
        updated, problems = asyncio.run(svc.update_stale_strategies())
        assert updated == 0 and len(problems) == 1 and problems[0] == warnings[0]
        assert {r["id"]: r["starlark_code"] for r in db.list_strategies()} == {
            k: v["starlark_code"] for k, v in after.items()}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# runtime vs shipped bundle
# ---------------------------------------------------------------------------


def test_the_runtime_bundle_is_used_only_when_valid_and_at_least_as_new(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    md.set_runtime_dir(root)
    assert md.active_bundle().source == "shipped" and md.runtime_note() is None   # no pointer yet
    _bundle_dir(root, "same")
    md.publish_bundle(root, "same")
    md.clear_cache()
    assert md.active_bundle().source == "runtime"                                 # as new as shipped: runtime
    _bundle_dir(root, "newer", NEW_DAYS)
    md.publish_bundle(root, "newer")
    md.clear_cache()
    assert md.active_bundle().source == "runtime" and md.active_bundle().last_close == "2026-12-23"
    # a newer shipped bundle (after an update) wins over an older runtime one
    shipped = tmp_path / "shipped"
    shipped_src = tmp_path / "shipped_src"
    write_source(shipped_src, days=NEW_DAYS + ["2026-12-24"])
    with tempfile.TemporaryDirectory() as tmp:
        texts, _ = mr.refresh(Path(tmp), data_dir=md.DATA_DIR, downloader=mr.LocalSource.factory(shipped_src),
                              through="2026-12-24")
    shipped.mkdir()
    mr.write_outputs(texts, shipped)
    monkeypatch.setattr(md, "DATA_DIR", shipped)
    md.clear_cache()
    assert md.active_bundle().source == "shipped" and md.active_bundle().last_close == "2026-12-24"
    assert "newer than the refreshed data" in md.runtime_note()
    monkeypatch.undo()
    # a damaged runtime bundle: the shipped one, with a note
    md.set_runtime_dir(root)
    path = root / md.RUNTIME_BUNDLES / "newer" / md.SPX_CSV
    path.write_text(path.read_text(encoding="ascii").replace("2026-12-22,", "2026-12-22,x"), encoding="ascii")
    md.clear_cache()
    assert md.active_bundle().source == "shipped"
    assert md.runtime_note().startswith("the refreshed market data could not be read (spx_daily.csv:")
    # a pointer naming nothing
    (root / md.RUNTIME_POINTER).write_text('{"bundle": "gone"}', encoding="utf-8")
    md.clear_cache()
    assert md.active_bundle().source == "shipped" and "does not exist" in md.runtime_note()
    (root / md.RUNTIME_POINTER).write_text("not json", encoding="utf-8")
    md.clear_cache()
    assert md.active_bundle().source == "shipped" and "cannot be read" in md.runtime_note()


def test_a_status_file_keeps_the_last_outcome_across_restarts(tmp_path, source):
    first = _refresh(_service(tmp_path, source))
    md.clear_cache()
    restarted = _service(tmp_path, source).status()
    assert restarted["refresh"]["state"] == "succeeded" and restarted["source"] == "runtime"
    assert restarted["refresh"]["appended_days"] == NEW_DAYS
    assert restarted["last_success_at"] == first["last_success_at"]
    (tmp_path / "runtime" / mds.STATUS_FILE).write_text("{broken", encoding="utf-8")
    assert _service(tmp_path, source).status()["refresh"]["state"] == "idle"


# ---------------------------------------------------------------------------
# startup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mock,auto,clock,starts", [
    (False, True, NOW, True),                           # 2 market days behind
    (False, True, _et(2026, 12, 23, 9, 0), False),      # 1 behind: no refresh
    (False, False, NOW, False),                         # MARKET_DATA_AUTO_REFRESH=false
    (True, True, NOW, False),                           # mock mode
    (False, True, datetime(2028, 1, 6, tzinfo=UTC), False),   # past the holiday calendar
])
def test_startup_refreshes_once_when_more_than_one_day_behind(tmp_path, source, mock, auto, clock, starts):
    svc = _service(tmp_path, source, clock=clock, mock=mock, auto=auto)

    async def go():
        task = svc.startup_task()
        await task
        started = svc.running or svc.status()["refresh"]["state"] != "idle"
        await svc.wait()
        return started, svc.status()

    started, status = asyncio.run(go())
    assert started is starts
    if starts:
        assert status["refresh"]["trigger"] == "startup" and status["refresh"]["state"] == "succeeded"
        assert status["auto_refresh_note"] is None
    else:
        assert status["refresh"]["state"] == "idle" and md.active_bundle().source == "shipped"
    if mock:
        assert status["auto_refresh_note"] == "Automatic refresh at startup is off in mock mode."
    elif not auto:
        assert status["auto_refresh_note"] == "Automatic refresh at startup is off (MARKET_DATA_AUTO_REFRESH=false)."


def test_startup_never_waits_for_a_slow_source_and_shutdown_stops_it(tmp_path):
    write_source(tmp_path / "source", days=NEW_DAYS, delay=30)
    svc = _service(tmp_path, tmp_path / "source")

    async def go():
        t0 = time.monotonic()
        svc.startup_task()
        assert time.monotonic() - t0 < 0.5
        await _until(lambda: svc.status()["refresh"]["stage"] == "downloading")
        t1 = time.monotonic()
        await svc.shutdown(timeout=5)
        return time.monotonic() - t1, svc.status()

    took, status = asyncio.run(go())
    assert took < 6
    r = status["refresh"]
    assert r["state"] == "failed" and r["error"] == "The refresh was stopped because the app shut down."
    assert md.active_bundle().source == "shipped"


# ---------------------------------------------------------------------------
# settings and the API
# ---------------------------------------------------------------------------


def test_market_data_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "db" / "x.db"))
    monkeypatch.delenv("MARKET_DATA_AUTO_REFRESH", raising=False)
    s = config.Settings(_env_file=None)
    assert s.market_data_path == tmp_path / "db" / "market_data" and s.market_data_auto_refresh is True
    assert s.market_data_source_dir is None
    monkeypatch.setenv("MARKET_DATA_DIR", "")
    assert config.Settings(_env_file=None).market_data_path == tmp_path / "db" / "market_data"
    monkeypatch.setenv("MARKET_DATA_DIR", str(tmp_path / "md"))
    monkeypatch.setenv("MARKET_DATA_AUTO_REFRESH", "false")
    s = config.Settings(_env_file=None)
    assert s.market_data_path == tmp_path / "md" and s.market_data_auto_refresh is False


@pytest.fixture
def md_api(tmp_path, monkeypatch, source):
    """A TestClient whose market data refresh is fed by the synthetic source (frozen clock)."""
    from fastapi.testclient import TestClient

    from backend import database, main

    monkeypatch.setenv("MARKET_DATA_SOURCE_DIR", str(source))
    monkeypatch.setenv("MARKET_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(config, "_settings", None)
    db = database.Database(tmp_path / "api.db")
    db.initialize()
    monkeypatch.setattr(database, "_db", db)
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(main.optimizer_manager, "db", db)
    monkeypatch.setattr(main.market_data_service, "clock", lambda: NOW)
    monkeypatch.setattr(main.market_data_service, "poll_seconds", 0.02)
    with TestClient(main.app) as client:
        client.db = db
        yield client
    db.close()


def _poll(client, timeout=60.0):
    end = time.monotonic() + timeout
    while True:
        body = client.get("/api/market-data").json()
        if body["refresh"]["state"] != "running":
            return body
        assert time.monotonic() < end, body
        time.sleep(0.05)


def test_the_api(md_api, monkeypatch):
    from backend import main

    status = md_api.get("/api/market-data")
    assert status.status_code == 200
    body = status.json()
    assert body["refresh"]["state"] == "idle" and body["source"] == "shipped" and body["mock"] is True
    assert body["coverage"] == {"first_session": md.coverage()[0], "last_session": "2026-12-22",
                                "last_close": SHIPPED_LAST, "sessions": body["coverage"]["sessions"]}
    assert body["days_behind"] == 2 and body["latest_completed_day"] == "2026-12-23"
    assert body["auto_refresh"] is False and body["started"] is None
    assert body["auto_refresh_note"] == "Automatic refresh at startup is off in mock mode."
    saved = md_api.post("/api/strategies", json={"strategy_id": "sma_api", "name": "SMA", "signal_type": "time",
                                                 "parameters": {k: v for k, v in SMA_DEF.items()
                                                                if k != "signal_type"}})
    assert saved.status_code == 201, saved.text
    uuid = saved.json()["id"]
    assert '_MD_TO = "2026-12-22"' in saved.json()["starlark_code"]

    # the swap waits while a sweep is active
    class _Running:   # stands in for a sweep's task
        def done(self):
            return False

        def cancel(self):
            pass

    monkeypatch.setitem(main.optimizer_manager.active_sweeps, 41, _Running())
    first = md_api.post("/api/market-data/refresh")
    assert first.status_code == 202 and first.json()["started"] is True
    assert first.json()["refresh"]["state"] == "running"
    second = md_api.post("/api/market-data/refresh")
    assert second.status_code == 202 and second.json()["started"] is False
    assert second.json()["refresh"]["state"] == "running"
    end = time.monotonic() + 60
    while md_api.get("/api/market-data").json()["refresh"]["stage"] != "waiting_for_sweep":
        assert time.monotonic() < end
        time.sleep(0.05)
    waiting = md_api.get("/api/market-data").json()
    assert waiting["refresh"]["waiting_for_sweeps"] == [41] and waiting["coverage"]["last_close"] == SHIPPED_LAST
    main.optimizer_manager.active_sweeps.pop(41)

    done = _poll(md_api)
    r = done["refresh"]
    assert r["state"] == "succeeded" and r["appended_days"] == NEW_DAYS and r["strategies_updated"] == 1
    assert done["source"] == "runtime" and done["coverage"]["last_close"] == "2026-12-23"
    assert done["days_behind"] == 0
    code = md_api.get(f"/api/strategies/{uuid}").json()["starlark_code"]
    assert '_MD_TO = "2026-12-24"' in code
    # the runtime directory is the configured one (never the shipped data)
    assert md.runtime_dir() == main.get_settings().market_data_path
    assert (main.get_settings().market_data_path / md.RUNTIME_POINTER).is_file()
    text = json.dumps(done)
    for token in ("Traceback", "MarketDataError", "RefreshError", "\\\\"):
        assert token not in text
