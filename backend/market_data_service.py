"""The app's market data: status, the in-app refresh (one at a time) and the startup check.

The shipped bundle (``backend/signals/data/``) is never written. A refresh
(:meth:`MarketDataService.start`, ``POST /api/market-data/refresh``):

1. starts from the active bundle (:func:`backend.signals.market_data.active_bundle`)
   and, when it is behind the latest completed market day, downloads into a
   fresh temporary directory and appends (:func:`backend.signals.market_refresh.refresh`,
   in a worker thread; the downloads are only parsed and are deleted after);
2. writes the result into a new bundle directory (``bundles/<name>``; only
   the pointer file selects a bundle, so it is not read before it is
   published), loads it with every loader check and checks the old rows are
   unchanged;
3. waits while a sweep is active (queued, running or paused): a sweep never
   generates candidates from two bundles (status stage ``waiting_for_sweep``);
4. publishes it (one ``os.replace`` of the pointer file, then the in-memory
   bundle is replaced, so everything derived from it follows without a
   restart);
5. regenerates the stored Starlark of saved strategies whose code is not what
   the generator now writes for their definition: bundled data from an older
   range, or a generator upgrade (code view and export then match what a run
   embeds; sweeps generate every candidate afresh anyway). This also runs when
   nothing new was added, and at startup.

Any failure before the switch keeps the previous bundle; a problem after it
(updating the saved strategies, a shutdown) is a warning of the outcome.
Partial results are normal: the extension stops at the first market day a
source lacks (``stopped_at`` / ``stopped_because``). The last outcome is kept in ``last_refresh.json`` in
the runtime directory. At startup (not in mock mode, with
MARKET_DATA_AUTO_REFRESH) one refresh starts in the background when the data
is more than one market day behind (:meth:`MarketDataService.startup`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import lzma
import os
import shutil
import struct
import tempfile
import threading
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .signals import market_data as md
from .signals import market_refresh as mr
from .signals.economic_calendar import HOLIDAYS_END

logger = logging.getLogger(__name__)

#: The last refresh outcome, kept next to the bundles.
STATUS_FILE = "last_refresh.json"

STAGES = ("starting", "downloading", "building", "checking", "waiting_for_sweep", "applying",
          "updating_strategies")
STAGE_TEXT = {
    "starting": "Starting the refresh.",
    "downloading": "Downloading the latest SPX / VIX closes and intraday bars.",
    "building": "Building the new market days (closes and EMA seeds).",
    "checking": "Checking the new data.",
    "waiting_for_sweep": "The new data is ready. It is applied when the active sweeps finish or are cancelled, "
                         "so that no sweep mixes old and new data.",
    "applying": "Switching to the new data.",
    "updating_strategies": "Updating the saved strategies that embed market data.",
}
#: ``stopped_because`` of :func:`backend.signals.market_refresh.refresh` in plain words.
STOP_TEXT = {
    "no Cboe SPX close": "Cboe has not published the SPX close for that day yet",
    "Cboe SPX close not confirmed by FRED or Yahoo":
        "the SPX close is not confirmed by a second source (FRED or Yahoo) yet",
    "no Cboe VIX close": "Cboe has not published the VIX close for that day yet",
    "no complete intraday session (5-minute, Yahoo 60-minute or Dukascopy)":
        "no complete set of intraday SPX bars is available for that day yet",
}
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MOCK_NOTE = "Automatic refresh at startup is off in mock mode."
OFF_NOTE = "Automatic refresh at startup is off (MARKET_DATA_AUTO_REFRESH=false)."
#: Warnings of an outcome whose new data is in use, but not everything after the switch worked.
STRATEGIES_NOT_UPDATED = ("The saved strategies that embed market data could not be updated to the data in use "
                          "(details in the server log); this is tried again at the next start.")
STRATEGIES_INTERRUPTED = ("The app shut down before every saved strategy that embeds market data was updated; "
                          "the rest are updated at the next start.")
AFTER_SWITCH_PROBLEM = ("The refresh did not finish cleanly after switching to the new data (details in the "
                        "server log).")


def day_text(iso: Optional[str]) -> str:
    """``2026-12-21`` as ``Mon 2026-12-21``."""
    if not iso:
        return ""
    return f"{_WEEKDAYS[date.fromisoformat(iso).weekday()]} {iso}"


def _days_text(days: list[str]) -> str:
    if len(days) == 1:
        return day_text(days[0])
    if len(days) <= 3:
        return ", ".join(day_text(d) for d in days[:-1]) + " and " + day_text(days[-1])
    return f"{day_text(days[0])} to {day_text(days[-1])}"


def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def waiting_text(ids: list[int]) -> str:
    """The ``waiting_for_sweep`` stage in words, naming the sweeps it waits for."""
    if not ids:
        return STAGE_TEXT["waiting_for_sweep"]
    names = [f"#{i}" for i in ids]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    who = f"sweep {listed} finishes or is cancelled" if len(ids) == 1 else f"sweeps {listed} finish or are cancelled"
    return f"The new data is ready. It is applied when {who}, so that no sweep mixes old and new data."


def _utc_now_text(now: datetime) -> str:
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


#: Bundle file names in plain words (error texts).
FILE_TEXT = {md.SPX_CSV: "the SPX closes", md.VIX_CSV: "the VIX closes", md.SEEDS_CSV: "the EMA seeds"}


def _plain(exc: BaseException) -> str:
    text = md.plain_error(exc)
    for name, words in FILE_TEXT.items():
        text = text.replace(name, words)
    return text


def failure_text(exc: BaseException) -> str:
    """A failed refresh in plain words (no stack trace, no internal names)."""
    text = str(exc)
    if isinstance(exc, mr.RefreshCancelled):
        return "The refresh was stopped because the app shut down."
    if text.startswith("download failed: cboe"):
        return ("Could not download the daily SPX / VIX closes from Cboe (no internet connection, or the site "
                "did not answer).")
    if "MARKET_HOLIDAYS" in text or "no holiday calendar" in text or "no NYSE holiday calendar" in text:
        return (f"The backtester's market holiday calendar ends on {HOLIDAYS_END}; it needs an update before "
                "later market days can be added.")
    if "holiday list calls closed" in text:
        return ("A source reports a close on a day the market holiday calendar lists as closed; the calendar "
                "needs a check (%s)." % _plain(exc))
    if "HALF_DAYS" in text:
        return "The intraday bars disagree with the known early-close days; the early-close list needs a check."
    if "out of step" in text:
        return "The current market data files are inconsistent (closes and EMA seeds end on different days)."
    if isinstance(exc, md.MarketDataError):
        return "The new market data failed the checks (%s)." % _plain(exc)
    if isinstance(exc, mr.RefreshError):
        return "The refresh failed: %s." % _plain(exc)
    if isinstance(exc, (ValueError, KeyError, IndexError, TypeError, lzma.LZMAError, struct.error)):
        return "A downloaded file is not in the expected format."
    if isinstance(exc, OSError):
        return "The market data folder could not be written (%s)." % (exc.strerror or type(exc).__name__)
    return "The refresh failed unexpectedly (details in the server log)."


class MarketDataService:
    """Status and refresh of the app's market data (one instance per app: ``backend.main``)."""

    def __init__(self) -> None:
        self.runtime_dir: Optional[Path] = None
        #: Serve the downloads from this directory (MARKET_DATA_SOURCE_DIR; tests, offline).
        self.source_dir: Optional[Path] = None
        #: A ``downloader`` factory for :func:`~backend.signals.market_refresh.refresh` (tests).
        self.downloader: Optional[Callable[[Path], Any]] = None
        self.auto_refresh = True
        self.mock = False
        #: Ids of the sweeps that are active in this process.
        self.active_sweeps: Callable[[], list[int]] = list
        self.get_db: Optional[Callable[[], Any]] = None
        #: Stored strategy row -> regenerated Starlark (raises when it cannot be generated).
        self.regenerate: Optional[Callable[[dict[str, Any]], str]] = None
        self.clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
        self.poll_seconds = 2.0
        self._task: Optional[asyncio.Task] = None
        self._background: set[asyncio.Task] = set()
        self._cancel = threading.Event()
        self._run: Optional[dict[str, Any]] = None
        self._last: Optional[dict[str, Any]] = None
        self.auto_refresh_note: Optional[str] = None

    # -- setup ------------------------------------------------------------

    def configure(self, *, runtime_dir: Path, source_dir: Optional[Path] = None, auto_refresh: bool = True,
                  mock: bool = False, active_sweeps: Optional[Callable[[], list[int]]] = None,
                  get_db: Optional[Callable[[], Any]] = None,
                  regenerate: Optional[Callable[[dict[str, Any]], str]] = None) -> None:
        """Point the service (and the loader) at ``runtime_dir``; forget any earlier job state."""
        self.runtime_dir = Path(runtime_dir)
        self.source_dir = Path(source_dir) if source_dir else None
        self.auto_refresh = bool(auto_refresh)
        self.mock = bool(mock)
        if active_sweeps is not None:
            self.active_sweeps = active_sweeps
        self.get_db = get_db
        self.regenerate = regenerate
        self._task = None
        self._run = None
        self._cancel = threading.Event()
        self.auto_refresh_note = (MOCK_NOTE if self.mock else None if self.auto_refresh else OFF_NOTE)
        md.set_runtime_dir(self.runtime_dir)
        self._last = self._load_last()

    def _load_last(self) -> Optional[dict[str, Any]]:
        try:
            data = json.loads((self.runtime_dir / STATUS_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        return data if isinstance(data, dict) and data.get("state") in ("succeeded", "partial", "failed") else None

    def _save_last(self) -> None:
        if self.runtime_dir is None or self._last is None:
            return
        try:
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.runtime_dir / f".{STATUS_FILE}.{os.getpid()}.tmp"
            tmp.write_text(json.dumps(self._last, indent=1) + "\n", encoding="utf-8")
            os.replace(tmp, self.runtime_dir / STATUS_FILE)
        except OSError:
            logger.warning("Could not save the market data refresh status", exc_info=True)

    # -- status -----------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def status(self, now: Optional[datetime] = None) -> dict[str, Any]:
        """The ``GET /api/market-data`` body (see :class:`backend.models.MarketDataStatus`)."""
        now = now or self.clock()
        out: dict[str, Any] = {
            "coverage": None, "source": None, "data_problem": None, "source_note": None,
            "latest_completed_day": None, "days_behind": None, "calendar_note": None,
            "auto_refresh": self.auto_refresh, "auto_refresh_note": self.auto_refresh_note,
            "mock": self.mock,
            "last_attempt_at": (self._last or {}).get("finished_at"),
            "last_success_at": (self._last or {}).get("last_success_at"),
        }
        if self._run is not None:
            out["last_attempt_at"] = self._run["started_at"]
        try:
            bundle = md.active_bundle()
            first, last = md.bundle_coverage(bundle)
            sessions = sum(1 for d in bundle.days if d >= first) + (1 if last > bundle.days[-1] else 0)
            out["coverage"] = {"first_session": first, "last_session": last, "last_close": bundle.last_close,
                               "sessions": sessions}
            out["source"] = bundle.source
            out["source_note"] = md.runtime_note()
            try:
                out["latest_completed_day"] = mr.latest_completed_market_day(now)
                out["days_behind"] = mr.days_behind(bundle.last_close, now)
            except md.MarketDataError:
                out["calendar_note"] = (f"The market holiday calendar ends on {HOLIDAYS_END}; how far behind the "
                                        "data is cannot be told until it is updated.")
        except md.MarketDataError as exc:
            out["data_problem"] = "The market data could not be read (%s)." % _plain(exc)
        out["refresh"] = self._refresh_state()
        return out

    def _refresh_state(self) -> dict[str, Any]:
        empty = {"state": "idle", "stage": None, "stage_text": None, "trigger": None, "message": None,
                 "started_at": None, "finished_at": None, "appended_days": [], "stopped_at": None,
                 "stopped_because": None, "warnings": [], "error": None, "waiting_for_sweep": False,
                 "waiting_for_sweeps": [], "strategies_updated": 0}
        run = self._run
        if run is not None:
            stage = run.get("stage") or "starting"
            waiting = list(run.get("waiting_for_sweeps") or []) if stage == "waiting_for_sweep" else []
            text = waiting_text(waiting) if stage == "waiting_for_sweep" else STAGE_TEXT.get(stage)
            return {**empty, "state": "running", "stage": stage, "stage_text": text,
                    "trigger": run.get("trigger"), "message": text,
                    "started_at": run.get("started_at"), "waiting_for_sweep": bool(waiting),
                    "waiting_for_sweeps": waiting}
        if self._last is None:
            return empty
        return {**empty, **{k: v for k, v in self._last.items() if k in empty}}

    # -- refresh ----------------------------------------------------------

    def start(self, trigger: str = "manual") -> tuple[bool, dict[str, Any]]:
        """Start a refresh unless one is running: ``(started, status)`` (call on the event loop)."""
        if self.running:
            return False, self.status()
        now = self.clock()
        self._cancel = threading.Event()
        self._run = {"trigger": trigger, "started_at": _utc_now_text(now), "stage": "starting",
                     "waiting_for_sweeps": []}
        self._task = asyncio.get_running_loop().create_task(self._refresh(self._run), name="market-data-refresh")
        return True, self.status(now)

    async def wait(self) -> None:
        """Wait for the running refresh, if any (tests)."""
        task = self._task
        if task is not None:
            await asyncio.shield(task)

    async def _in_thread(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Run ``fn`` in a daemon thread (a hanging download never holds up shutdown)."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()

        def deliver(ok: bool, value: Any) -> None:
            if not future.done():
                (future.set_result if ok else future.set_exception)(value)

        def work() -> None:
            try:
                result, ok = fn(*args), True
            except BaseException as exc:  # handed to the awaiting task
                result, ok = exc, False
            try:
                loop.call_soon_threadsafe(deliver, ok, result)
            except RuntimeError:  # the loop is closed (shutdown): nobody waits any more
                pass

        threading.Thread(target=work, name="market-data-refresh", daemon=True).start()
        return await future

    async def _refresh(self, run: dict[str, Any]) -> None:
        outcome: dict[str, Any] = {"trigger": run["trigger"], "started_at": run["started_at"]}
        result: Optional[dict[str, Any]] = None
        staged: Optional[str] = None
        published = False
        # From here on the new data is in use (or there was nothing new): the outcome is
        # succeeded / partial, and a later problem is one of its warnings, never "kept".
        applied = False
        try:
            result = await self._in_thread(self._build, run)
            staged = result["staged"]
            if staged is not None:
                await self._wait_for_sweeps(run)
                run["stage"] = "applying"
                md.publish_bundle(self.runtime_dir, staged)  # no await between the sweep check and here
                published = True
            applied = True
            if published:
                self._prune(keep={staged, result["base"].name})
            run["stage"] = "updating_strategies"
            result["strategies_updated"], result["strategy_problems"] = await self._update_strategies()
            outcome.update(self._outcome(result))
        except asyncio.CancelledError:
            if applied:
                result["strategy_problems"] = [STRATEGIES_INTERRUPTED]
                outcome.update(self._outcome(result))
            else:
                outcome.update(state="failed", error=failure_text(mr.RefreshCancelled()),
                               message=failure_text(mr.RefreshCancelled()) + " The previous market data is kept.")
            raise
        except Exception as exc:
            if not isinstance(exc, (mr.RefreshError, md.MarketDataError)):
                logger.exception("Market data refresh failed")
            else:
                logger.warning("Market data refresh failed: %s", exc)
            if applied:
                result["strategy_problems"] = [*result.get("strategy_problems", []), AFTER_SWITCH_PROBLEM]
                outcome.update(self._outcome(result))
            else:
                error = failure_text(exc)
                outcome.update(state="failed", error=error, message=error + " The previous market data is kept.")
        finally:
            if staged is not None and not published:
                shutil.rmtree(self.runtime_dir / md.RUNTIME_BUNDLES / staged, ignore_errors=True)
            now = self.clock()
            outcome["finished_at"] = _utc_now_text(now)
            previous = (self._last or {}).get("last_success_at")
            outcome["last_success_at"] = (outcome["finished_at"] if outcome.get("state") in ("succeeded", "partial")
                                          else previous)
            self._last = outcome
            if self._run is run:
                self._run = None
            self._save_last()

    def _set_stage(self, run: dict[str, Any], stage: str) -> None:
        run["stage"] = stage

    def _build(self, run: dict[str, Any]) -> dict[str, Any]:
        """Worker thread: download and append into a checked, complete bundle directory (not yet live)."""
        if self.runtime_dir is None:
            raise mr.RefreshError("no market data folder is configured")
        base = md.active_bundle()
        try:
            through = mr.latest_completed_market_day(self.clock())
        except md.MarketDataError as exc:
            raise mr.RefreshError(f"{exc}: extend economic_calendar.MARKET_HOLIDAYS first") from None
        result: dict[str, Any] = {"base": base, "staged": None, "through": through, "summary": None,
                                  "last_close": base.last_close}
        if base.last_close >= through:
            return result
        downloader = mr.LocalSource.factory(self.source_dir) if self.source_dir else self.downloader
        with tempfile.TemporaryDirectory(prefix="market_data_dl_", ignore_cleanup_errors=True) as tmp:
            texts, summary = mr.refresh(Path(tmp), data_dir=base.path, downloader=downloader, through=through,
                                        cancel=self._cancel, on_stage=lambda s: self._set_stage(run, s))
        result["summary"] = summary
        if not summary["new_sessions"]:
            return result
        run["stage"] = "checking"
        bundles = self.runtime_dir / md.RUNTIME_BUNDLES
        bundles.mkdir(parents=True, exist_ok=True)
        # Written in place, never renamed: only the pointer selects a bundle, so this directory
        # is not read before it is published (and on Windows a scanner holding a file just
        # written makes a directory rename fail). A failed one is removed here or by _prune.
        stamp = self.clock().astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        name = f"{summary['new_sessions'][-1]}_{stamp}_{uuid.uuid4().hex[:6]}"
        target = bundles / name
        target.mkdir()
        try:
            mr.write_outputs(texts, target)
            new = md.load_bundle(target, "runtime")
            md.bundle_coverage(new)
            _check_appended(base, new)
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)
            raise
        result["staged"], result["last_close"] = name, new.last_close
        return result

    async def _wait_for_sweeps(self, run: dict[str, Any]) -> None:
        while True:
            ids = sorted(int(i) for i in self.active_sweeps())
            if not ids:
                return
            run["stage"], run["waiting_for_sweeps"] = "waiting_for_sweep", ids
            await asyncio.sleep(self.poll_seconds)

    def _prune(self, keep: set[str]) -> None:
        """Remove bundle directories other than ``keep`` (the new one and the one it replaced)."""
        bundles = self.runtime_dir / md.RUNTIME_BUNDLES
        try:
            entries = list(bundles.iterdir())
        except OSError:
            return
        for path in entries:
            if path.is_dir() and path.name not in keep:
                shutil.rmtree(path, ignore_errors=True)

    def _outcome(self, result: dict[str, Any]) -> dict[str, Any]:
        summary = result.get("summary") or {}
        added = list(summary.get("new_sessions") or [])
        stopped, why = summary.get("stopped_at"), summary.get("stopped_because")
        warnings = _source_warnings(summary, added) + list(result.get("strategy_problems") or [])
        through = result["last_close"]
        if stopped:
            state = "partial"
            lead = (f"Added {_count(len(added), 'market day')} ({_days_text(added)}). " if added
                    else "No new market day was added. ")
            message = (f"{lead}Stopped at {day_text(stopped)}: {STOP_TEXT.get(why, why)}. The data runs through "
                       f"{day_text(through)}. Try again later.")
        elif added:
            state = "succeeded"
            message = (f"Added {_count(len(added), 'market day')} ({_days_text(added)}). The data now runs through "
                       f"{day_text(through)}.")
        else:
            state = "succeeded"
            message = (f"Already up to date: the data runs through {day_text(through)}, the latest completed "
                       "market day.")
        return {"state": state, "message": message, "appended_days": added, "stopped_at": stopped,
                "stopped_because": why, "warnings": warnings, "error": None,
                "strategies_updated": int(result.get("strategies_updated") or 0)}

    # -- saved strategies -------------------------------------------------

    async def _update_strategies(self) -> tuple[int, list[str]]:
        """:meth:`update_stale_strategies`; an error is logged and becomes a warning (never raises)."""
        try:
            return await self.update_stale_strategies()
        except Exception:
            logger.exception("Updating the saved strategies to the market data in use failed")
            return 0, [STRATEGIES_NOT_UPDATED]

    async def update_stale_strategies(self) -> tuple[int, list[str]]:
        """Regenerate the stored Starlark of saved strategies whose code is stale.

        Every saved definition is generated again; its stored code is stale
        when it differs from that by :func:`backend.optimizers.params.code_fingerprint`
        (the run cache's code identity: every byte but the ``# Generated:``
        stamp). That covers both causes, bundled data of another range
        (``_MD_TO``) and a generator upgrade (the profit target that used to
        rest as a limit order, docs/platform_notes.md 5.7), and leaves current
        code untouched. Each row is written only if its code is still the one
        read (a save in between wins); ``updated_at`` is not changed. A
        definition that no longer generates keeps its code and is listed in
        the problems. Returns ``(updated, problems)``.
        """
        if self.get_db is None or self.regenerate is None:
            return 0, []
        from .optimizers.params import code_fingerprint  # not at import: the optimizer package is large

        db = self.get_db()
        updated, problems = 0, []
        for row in db.list_strategies():
            code = row.get("starlark_code") or ""
            label = row.get("name") or row.get("strategy_id") or row.get("id")
            try:
                new = self.regenerate(row)
            except Exception as exc:  # the definition no longer generates: keep its code, say so
                problems.append("The saved strategy '%s' still shows its previous code: %s"
                                % (label, _plain(exc)))
                continue
            if (new and code_fingerprint(new) != code_fingerprint(code)
                    and db.replace_strategy_code(row["id"], code, new)):
                updated += 1
            await asyncio.sleep(0)
        return updated, problems

    # -- startup / shutdown -----------------------------------------------

    def startup_task(self) -> asyncio.Task:
        """Start :meth:`startup` in the background (never delays startup); returns its task."""
        task = asyncio.get_running_loop().create_task(self.startup(), name="market-data-startup")
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    async def startup(self) -> None:
        """One check per start: refresh in the background when the data is more than 1 market day behind.

        Not in mock mode and not with MARKET_DATA_AUTO_REFRESH off. First,
        saved strategies whose stored code is stale are regenerated
        (:meth:`update_stale_strategies`; a refresh does it again after it
        switches the data); the ones that no longer generate are logged.
        """
        try:
            bundle = await self._in_thread(md.active_bundle)
            updated, problems = await self._update_strategies()
            if updated:
                logger.info("Saved strategies whose stored code was regenerated: %d", updated)
            for problem in problems:
                logger.warning("%s", problem)
            if self.auto_refresh and not self.mock:
                try:
                    behind = mr.days_behind(bundle.last_close, self.clock())
                except md.MarketDataError:
                    self.auto_refresh_note = (f"No automatic refresh: the market holiday calendar ends on "
                                              f"{HOLIDAYS_END}.")
                    behind = 0
                if behind > 1:
                    self.start("startup")
        except Exception as exc:
            logger.warning("Market data startup check failed: %s", exc, exc_info=True)
            self.auto_refresh_note = "The startup check of the market data failed (details in the server log)."

    async def shutdown(self, timeout: float = 5.0) -> None:
        """Stop a running refresh (between downloads) and the startup check; never waits long."""
        self._cancel.set()
        tasks = [t for t in [self._task, *self._background] if t is not None and not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)


def _check_appended(base: md.Bundle, new: md.Bundle) -> None:
    """The new bundle keeps every row of ``base`` unchanged and only appends (MarketDataError if not)."""
    n, m = len(base.days), len(base.seed_days)
    if (new.days[:n] != base.days or new.spx[:n] != base.spx or new.vix[:n] != base.vix
            or new.seed_days[:m] != base.seed_days or new.seed_tiers[:m] != base.seed_tiers
            or any(new.seed_cols[k][:m] != v for k, v in base.seed_cols.items())):
        raise md.MarketDataError("the refreshed files changed existing rows instead of appending")
    if len(new.days) <= n:
        raise md.MarketDataError("the refreshed files add no market day")


def _cents_text(cents: Optional[int]) -> str:
    return "none" if cents is None else f"{cents / 100:.2f}"


def _source_warnings(summary: dict[str, Any], added: list[str]) -> list[str]:
    """Revisions of existing rows (never applied) and source disagreements on the appended days."""
    out = []
    for series, rows in (summary.get("revised_existing_rows") or {}).items():
        for iso, old, new in rows:
            if new is None:
                out.append(f"Cboe no longer lists the {series.upper()} close of {day_text(iso)} "
                           f"(kept: {_cents_text(old)}).")
            else:
                out.append(f"Cboe now reports {_cents_text(new)} as the {series.upper()} close of {day_text(iso)}; "
                           f"the stored {_cents_text(old)} is kept.")
    fresh = set(added)
    for series, rows in (summary.get("mismatches") or {}).items():
        for iso, primary, others in rows:
            if iso in fresh:
                other = ", ".join(f"{'FRED' if k == 'fred' else 'Yahoo'} {_cents_text(v)}" for k, v in others.items())
                out.append(f"{series.upper()} close of {day_text(iso)}: Cboe {_cents_text(primary)} (used), {other}.")
    return out
