"""Refresh (or rebuild) the shipped SPX / VIX market data in backend/signals/data/.

The app refreshes its own copy of the data (the Market data panel, and at
startup when the data is behind; see ``docs/market_data.md``) into its runtime
directory and never writes these tracked files. This command line tool updates
the shipped files themselves. The logic lives in
:mod:`backend.signals.market_refresh`, which the app uses too:

* ``spx_daily.csv`` / ``vix_daily.csv`` (``date,close``): Cboe SPX_History.csv and
  VIX_History.csv closes on NYSE market days from 2020-01-02. One source per
  series; FRED (SP500 / VIXCLS) and Yahoo (^GSPC / ^VIX) are cross-checks only.
* ``spx_ema_seeds.csv`` (``date,tier,bars,ema10..ema100``): the EMA (alpha
  2/(N+1)) of RTH 5-minute SPX closes after each market day's last bar,
  continued across sessions, for N in 10..30 and 40..100 step 5.

Usage::

    python -I scripts/refresh_market_data.py --dry-run     # download, cross-check, report; write nothing
    python -I scripts/refresh_market_data.py               # ... and append the new sessions
    python -I scripts/refresh_market_data.py --rebuild-from DIR [--cutoff YYYY-MM-DD] [--dry-run]
        # offline: rebuild every file from raw downloads kept under DIR (layout of the
        # original research download, e.g. C:/Programming/tester/.audit/market_data/raw)

A refresh downloads every source into its own new directory inside a fresh
temporary directory (``--raw-dir`` keeps them in a new, empty directory you
name). Downloads are only parsed (csv / json / LZMA records), never executed;
run the script with ``python -I``. Requests use a generic User-Agent and the
OS trust store (``truststore.SSLContext``), and send no personal data.
It appends the market days through the latest completed one (a market day
counts as completed from 18:00 US/Eastern).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # python -I leaves the project root off sys.path
    sys.path.insert(0, str(ROOT))

from backend.signals import market_data as md  # noqa: E402
from backend.signals.market_refresh import RefreshError, rebuild, refresh, sha, write_outputs  # noqa: E402


def _print_summary(summary: dict, texts: dict[str, str], wrote: bool) -> None:
    def fmt_mismatch(rows):
        return [f"{d} cboe {p / 100:.2f} " + " ".join(f"{k} {v / 100:.2f}" for k, v in o.items())
                for d, p, o in rows]

    shown = {k: v for k, v in summary.items() if k not in ("mismatches", "downloads")}
    print(json.dumps(shown, indent=1, default=str))
    for series, rows in summary["mismatches"].items():
        print(f"{series.upper()} cross-check: {len(rows)} date(s) differ by more than 0.01")
        for line in fmt_mismatch(rows):
            print("  " + line)
    for item in summary.get("downloads", []):
        print(f"  download {item['name']}: status {item['status']}, {item['bytes']} bytes, sha256 {item['sha256'][:16]}")
    for name, text in texts.items():
        print(f"{'wrote' if wrote else 'would write'} {name}: {text.count(chr(10)) - 1} rows, sha256 {sha(text)}")


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="report only; write nothing")
    ap.add_argument("--rebuild-from", type=Path, help="offline rebuild from a raw download tree")
    ap.add_argument("--cutoff", help="last market day of a rebuild (default: last Cboe row)")
    ap.add_argument("--raw-dir", type=Path, help="keep downloads in this new, empty directory")
    args = ap.parse_args(argv)
    try:
        if args.rebuild_from:
            texts, summary = rebuild(args.rebuild_from, args.cutoff)
        else:
            if args.raw_dir:
                if args.raw_dir.exists() and any(args.raw_dir.iterdir()):
                    raise RefreshError(f"--raw-dir {args.raw_dir} must be new or empty")
                args.raw_dir.mkdir(parents=True, exist_ok=True)
                texts, summary = refresh(args.raw_dir)
            else:
                with tempfile.TemporaryDirectory(prefix="market_data_") as tmp:
                    texts, summary = refresh(Path(tmp))
    except (RefreshError, md.MarketDataError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not args.dry_run:
        write_outputs(texts)
        md.clear_cache()
        first, last = md.coverage()
        print(f"coverage {first} .. {last}")
    _print_summary(summary, texts, not args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
