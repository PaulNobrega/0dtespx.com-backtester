"""Phase 2/3 runner: execute sweeps from data/sweep_plan.json against the live API."""

import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"


def call(path, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        BASE + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {"http_error": exc.read().decode("utf-8")[:600]}


def wait_batch(batch, max_polls=1000):
    for _ in range(max_polls):
        time.sleep(5)
        _, prog = call(f"/api/sweeps/{batch}/progress")
        if isinstance(prog, dict) and prog.get("status") in (
                "completed", "failed", "cancelled", "error"):
            return prog
    return {"status": "timeout"}


def collect_runs(batch):
    """GET /api/runs is capped at 100 per page."""
    runs, offset = [], 0
    while True:
        _, body = call(f"/api/runs?batch_id={batch}&limit=100&offset={offset}")
        page = body.get("runs") or []
        runs.extend(page)
        total = body.get("total") or len(runs)
        offset += len(page)
        if offset >= total or not page:
            return runs


def run_sweep(sid_param, values, uuid, sid):
    code, created = call("/api/sweeps", {
        "name": f"{sid} | {sid_param}",
        "strategy_ids": [uuid],
        "sweep_mode": "grid",
        "objective_metric": "total_pnl",
        "objective_direction": "maximize",
        "budget_pct": 100,
        "concurrency": 4,
        "overwrite_existing": True,
        "grid_params": {sid_param: {"values": values}},
    })
    if code != 200:
        return {"status": "create_failed", "detail": str(created)[:400], "scored": 0}
    batch = created["batch_id"]
    final = wait_batch(batch)
    runs = collect_runs(batch)
    scored = [r for r in runs
              if r.get("status") == "completed" and r.get("total_pnl") is not None]
    best = max(scored, key=lambda r: float(r["total_pnl"]), default=None)
    return {
        "batch_id": batch,
        "status": final.get("status"),
        "declared_total": final.get("total_combinations"),
        "scored": len(scored),
        "errors": [r.get("error_message") for r in runs if r.get("error_message")][:4],
        "best_pnl": float(best["total_pnl"]) if best else None,
        "best_champion": ((best.get("params") or {}).get(sid_param)) if best else None,
        "champions": sorted({(r.get("params") or {}).get(sid_param) for r in scored}, key=lambda v: (v is None, v)),
    }


def main():
    start = int(sys.argv[1])
    end = int(sys.argv[2])

    _, strategies = call("/api/strategies")
    by_sid = {s["strategy_id"]: s for s in strategies}
    print("stored", len(strategies))

    import sqlite3
    dbs = sqlite3.connect("data/backtester.db")
    covered = {r[0] for r in dbs.execute(
        "SELECT DISTINCT strategy_id FROM backtest_runs")}
    # Skip anything already attempted; failures are reviewed, not retried blindly.
    full = json.load(open("data/sweep_plan.json", encoding="utf-8"))
    plan = [p for p in full if p["strategy_id"] not in covered][:end]
    print("covered:", len(covered), "| to run now:", len(plan))
    out = []
    logf = open("data/plan_results_live.jsonl", "a", encoding="utf-8")
    for item in plan:
        sid = item["strategy_id"]
        row = by_sid.get(sid)
        if not row:
            print("MISSING", sid)
            out.append({"strategy_id": sid, "status": "missing", "scored": 0})
            continue
        result = run_sweep(item["param"], item["values"], row["id"], sid)
        result.update({"strategy_id": sid, "param": item["param"],
                       "values": item["values"], "reason": item["reason"]})
        out.append(result)
        logf.write(json.dumps(result, default=str) + "\n"); logf.flush()
        print(("OK  " if result["scored"] else "BAD "), sid, item["param"],
              "->", result["status"], "scored", result["scored"],
              "best", result["best_pnl"],
              (result["errors"][0][:140] if result["errors"] else ""))

    dest = f"data/plan_results_{start}_{end}.json"
    json.dump(out, open(dest, "w", encoding="utf-8"), indent=1)
    good = sum(1 for r in out if r.get("scored"))
    print(f"\n{start}:{end} -> {good}/{len(out)} scored -> {dest}")


if __name__ == "__main__":
    main()
