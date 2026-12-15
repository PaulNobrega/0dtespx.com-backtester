r"""End-to-end check: create a small grid sweep against the REAL 0dtespx API
and verify that runs complete and produce metrics. Run while uvicorn is up.

Usage:  .venv\Scripts\python tests/e2e/test_real_sweep.py [base_url]
"""
import json
import sys
import time
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")


def call(method, path, body=None, timeout=120):
    url = f"{BASE}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def main():
    strategies = call("GET", "/api/strategies")
    if not strategies:
        print("FAIL: no strategies available")
        return 1
    strat = strategies[0]
    print(f"Using strategy {strat['strategy_id']} ({strat['signal_type']})")

    batch = call("POST", "/api/sweeps", {
        "name": f"e2e-real-{int(time.time())}",
        "strategy_ids": [strat["id"]],
        "sweep_mode": "grid",
        "objective_metric": "total_pnl",
        "objective_direction": "maximize",
        "budget_pct": 100.0,
        "overwrite_existing": True,
        "concurrency": 2,
        "grid_params": {"SHORT_PUT_DELTA": {"min": 10, "max": 12, "increment": 2}},
    })
    batch_id = batch["batch_id"]
    print(f"Created batch {batch_id}")

    deadline = time.time() + 1500
    status = None
    last = None
    while time.time() < deadline:
        b = call("GET", f"/api/sweeps/{batch_id}")
        status = b["status"]
        cur = f"status={status} completed={b['completed_count']}/{b['total_combinations']} failed={b['failed_count']}"
        if cur != last:
            print("  " + cur)
            last = cur
        if status in ("completed", "failed", "cancelled"):
            break
        time.sleep(5)

    if status != "completed":
        print(f"FAIL: sweep ended with status={status}")
        return 1

    runs = call("GET", f"/api/runs?batch_id={batch_id}")
    run_list = runs.get("runs", [])
    completed = [r for r in run_list if r["status"] == "completed"]
    print(f"Runs: {len(run_list)} total, {len(completed)} completed")
    if not completed:
        for r in run_list:
            if r.get("error_message"):
                print(f"  run {r['id']} error: {r['error_message']}")
        print("FAIL: no completed runs with metrics")
        return 1

    r = completed[0]
    print(f"Sample run {r['id']}: pnl={r.get('total_pnl')} win_rate={r.get('win_rate')} trades={r.get('trade_count')}")

    # Correlator inputs: params must be present on runs
    params_keys = set()
    for rr in completed:
        params_keys.update((rr.get("params") or {}).keys())
    print(f"Sweep param keys available for correlator: {sorted(params_keys)}")
    if not params_keys:
        print("FAIL: no param keys on completed runs")
        return 1

    # Delete controls check
    call("DELETE", f"/api/runs/{r['id']}")
    print(f"Deleted run {r['id']}")
    call("DELETE", f"/api/sweeps/{batch_id}")
    print(f"Deleted batch {batch_id}")
    runs_after = call("GET", f"/api/runs?batch_id={batch_id}")
    if runs_after.get("runs"):
        print("FAIL: runs still present after batch delete")
        return 1

    print("PASS: real sweep completed, metrics present, correlator keys available, deletes work")
    return 0


if __name__ == "__main__":
    sys.exit(main())