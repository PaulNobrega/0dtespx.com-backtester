"""Watchdog for sweep batches that wedge on the platform preview queue.

A batch is considered stuck when it has been in ``running`` for longer than
``--stuck-after`` seconds without completing a single additional run. The
guard records the evidence (run count, last update, the payload of the
in-flight preview) and cancels the batch so the queue advances and the cause
can be inspected instead of the whole session stalling behind it.

Usage:
    python scripts/sweep_guard.py --stuck-after 1800 --poll 60
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

BASE = "http://127.0.0.1:8000"
DB = "data/backtester.db"
LOG = "data/sweep_guard.log"


def get(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=90) as resp:
        return json.loads(resp.read().decode())


def post(path: str, payload: dict) -> tuple[int, str]:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return resp.status, resp.read().decode()[:400]
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()[:400]


def _utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).isoformat()
    line = f"{stamp} {message}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def diagnose(batch_id: int) -> dict:
    """Collect the facts that explain why a batch stopped advancing."""
    conn = sqlite3.connect(DB, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        batch = conn.execute(
            "SELECT id, name, status, total_combinations, completed_count,"
            " failed_count, started_at, updated_at FROM sweep_batches WHERE id = ?",
            (batch_id,),
        ).fetchone()
        runs = conn.execute(
            "SELECT id, status, created_at, total_pnl, trade_count,"
            " substr(coalesce(error_message,''),1,200) AS err"
            " FROM backtest_runs WHERE batch_id = ? ORDER BY id",
            (batch_id,),
        ).fetchall()
        last = conn.execute(
            "SELECT id, raw_preview_response_json FROM backtest_runs"
            " WHERE batch_id = ? ORDER BY id DESC LIMIT 1",
            (batch_id,),
        ).fetchone()
    finally:
        conn.close()

    return {
        "batch": dict(batch) if batch else None,
        "runs": [dict(r) for r in runs],
        "last_raw": json.loads(last["raw_preview_response_json"])
        if last and last["raw_preview_response_json"] else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stuck-after", type=int, default=1800)
    parser.add_argument("--poll", type=int, default=60)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    log(f"guard started (stuck-after={args.stuck_after}s)")
    while True:
        try:
            batches = get("/api/sweeps?limit=200")
        except Exception as exc:  # backend restarting; retry next cycle
            log(f"poll failed: {exc}")
            if args.once:
                return 1
            time.sleep(args.poll)
            continue

        for batch in batches:
            if not isinstance(batch, dict) or batch.get("status") != "running":
                continue
            started = _utc(batch.get("started_at"))
            updated = _utc(batch.get("updated_at")) or started
            if not started:
                continue
            idle = (datetime.now(timezone.utc) - updated).total_seconds()
            if idle < args.stuck_after:
                continue

            info = diagnose(batch["id"])
            log(
                f"STUCK batch {batch['id']} ({batch.get('name')}): "
                f"idle {idle:.0f}s, runs="
                f"{[ (r['id'], r['status'], r['err'][:60]) for r in info['runs'] ]}, "
                f"last_raw={info['last_raw']}"
            )
            status, body = post(f"/api/sweeps/{batch['id']}/control", {"action": "cancel"})
            log(f"  cancel batch {batch['id']} -> HTTP {status} {body}")

        if args.once:
            return 0
        time.sleep(args.poll)


if __name__ == "__main__":
    sys.exit(main())