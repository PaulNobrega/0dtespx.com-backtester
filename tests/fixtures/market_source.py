"""A synthetic market data source for refresh tests (no network).

:func:`write_source` writes the files :class:`backend.signals.market_refresh.LocalSource`
serves (``MARKET_DATA_SOURCE_DIR`` in a server): the base bundle's recent
closes unchanged (so no revision is reported), plus synthetic closes and RTH
5-minute bars for new market days. Small and deterministic.

    write_source(dir)                                # every market day after the base through the latest completed one
    write_source(dir, days=["2026-12-22"])           # chosen new days
    write_source(dir, lag_vix=True)                  # Cboe's VIX file lacks the last day: a partial refresh
    write_source(dir, drop=("cboe_spx",))            # no SPX download: a failed refresh
    write_source(dir, delay=2.0)                     # every download takes 2 s (a running refresh)

Used by tests/test_market_data_refresh.py and the e2e tests of the Market
data panel.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path
from typing import Iterable, Optional

from backend.signals import market_data as md
from backend.signals import market_refresh as mr

UTC = dt.timezone.utc
#: Base rows repeated in the Cboe / FRED files (the refresh compares the last 45 days).
RECENT_DAYS = 60


def new_market_days(last_close: str, through: str) -> list[str]:
    """The market days after ``last_close`` up to and including ``through``."""
    first = (dt.date.fromisoformat(last_close) + dt.timedelta(days=1)).isoformat()
    return md.expected_market_days(first, through) if first <= through else []


def synthetic_closes(days: Iterable[str], spx_prev: float, vix_prev: float) -> dict[str, tuple[float, float]]:
    """``{iso: (spx, vix)}``: small alternating moves from the previous closes (2 decimals)."""
    out = {}
    spx, vix = spx_prev, vix_prev
    for i, iso in enumerate(days):
        spx = round(spx * (1.003 if i % 2 == 0 else 0.998), 2)
        vix = round(max(9.0, vix + (0.35 if i % 2 else -0.25)), 2)
        out[iso] = (spx, vix)
    return out


def _et_epoch(iso: str, minute_of_day: int) -> int:
    """Unix seconds of ``iso`` at ``minute_of_day`` US/Eastern (rule-based offset, as the refresh)."""
    naive = dt.datetime.combine(dt.date.fromisoformat(iso), dt.time()) + dt.timedelta(minutes=minute_of_day)
    guess = naive.replace(tzinfo=UTC) + dt.timedelta(hours=5)
    offset = mr.et_offset_hours(guess)
    return int((naive.replace(tzinfo=UTC) - dt.timedelta(hours=offset)).timestamp())


def five_minute_bars(iso: str, open_px: float, close_px: float) -> list[tuple[int, float, float, float, float]]:
    """RTH 5-minute bars ``(ts, o, h, l, c)`` from ``open_px`` to ``close_px`` (42 on a half day)."""
    n = mr.n_bars(iso)
    bars = []
    prev = open_px
    for k in range(n):
        c = round(open_px + (close_px - open_px) * (k + 1) / n + (0.6 if k % 3 == 0 else -0.4), 2)
        bars.append((_et_epoch(iso, 9 * 60 + 30 + 5 * k), prev, max(prev, c) + 0.5, min(prev, c) - 0.5, c))
        prev = c
    return bars


def _chart(bars) -> dict:
    return {"chart": {"result": [{"meta": {"symbol": "^GSPC"}, "timestamp": [b[0] for b in bars],
                                  "indicators": {"quote": [{"open": [b[1] for b in bars],
                                                            "high": [b[2] for b in bars],
                                                            "low": [b[3] for b in bars],
                                                            "close": [b[4] for b in bars],
                                                            "volume": [0 for _ in bars]}]}}], "error": None}}


def _mdy(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return f"{d.month:02d}/{d.day:02d}/{d.year}"


def write_source(directory: Path, *, base_dir: Optional[Path] = None, days: Optional[list[str]] = None,
                 through: Optional[str] = None, lag_vix: bool = False, drop: Iterable[str] = (),
                 delay: Optional[float] = None) -> dict[str, tuple[float, float]]:
    """Write a synthetic download set into ``directory`` (emptied first); returns the new ``{iso: (spx, vix)}``.

    ``base_dir``: the bundle the refresh starts from (default: the shipped one).
    ``days``: the new market days (default: every market day after the base's
    last close through ``through``, default :func:`~backend.signals.market_refresh.latest_completed_market_day`).
    ``lag_vix``: leave the last new day out of the Cboe VIX file. ``drop``:
    download names to leave out (``cboe_spx``, ``yahoo_5m`` ...). ``delay``:
    seconds every download takes.
    """
    directory = Path(directory)
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True)
    base = md.load_bundle(Path(base_dir) if base_dir else md.DATA_DIR, "runtime")
    if days is None:
        days = new_market_days(base.last_close, through or mr.latest_completed_market_day())
    new = synthetic_closes(days, base.spx[-1] / 100, base.vix[-1] / 100)
    recent = list(zip(base.days, base.spx, base.vix))[-RECENT_DAYS:]
    spx_rows = [(d, s / 100) for d, s, _ in recent] + [(d, v[0]) for d, v in new.items()]
    vix_rows = [(d, v / 100) for d, _, v in recent] + [(d, v[1]) for d, v in new.items()]
    if lag_vix and days:
        vix_rows = vix_rows[:-1]
    files = {
        "cboe_spx.csv": "DATE,SPX\n" + "".join(f"{_mdy(d)},{x:.6f}\n" for d, x in spx_rows),
        "cboe_vix.csv": "DATE,OPEN,HIGH,LOW,CLOSE\n" + "".join(
            f"{_mdy(d)},{x:.6f},{x:.6f},{x:.6f},{x:.6f}\n" for d, x in vix_rows),
        "fred_spx.csv": "observation_date,SP500\n" + "".join(f"{d},{x:.2f}\n" for d, x in spx_rows),
        "fred_vix.csv": "observation_date,VIXCLS\n" + "".join(f"{d},{x:.2f}\n" for d, x in vix_rows),
    }
    bars = []
    prev = base.spx[-1] / 100
    for iso, (spx, _vix) in new.items():
        bars += five_minute_bars(iso, prev, spx)
        prev = spx
    files["yahoo_5m.json"] = json.dumps(_chart(bars))
    dropped = set(drop)
    for name, text in files.items():
        if name.rsplit(".", 1)[0] not in dropped:
            (directory / name).write_text(text, encoding="utf-8", newline="\n")
    if delay:
        (directory / mr.LocalSource.DELAY_FILE).write_text(str(delay), encoding="ascii")
    return new
