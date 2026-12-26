"""Build the sample strategy files from the canonical set, and check both.

The canonical 0DTE SPX strategy set is ``samples/strategies_import.json``; every
entry there is derived by hand from the document it cites in ``source``. The
three ``samples/*.json`` files are documented subsets generated from it
(``SAMPLE_FILES`` below). They carry their own ``strategy_id`` (a file prefix
plus the canonical id) so importing a sample never overwrites a canonical
definition, plus ``derived_from`` and optional sweep ranges.

Usage::

    python scripts/build_sample_strategies.py                    # regenerate samples/*.json
    python scripts/build_sample_strategies.py --check            # check, exit 1 on any error
    python scripts/build_sample_strategies.py --check --sources-only   # skip the harness run

``--check`` runs the checks the unit suite runs:

* ``tests/test_strategy_sources.py``: the files' form, every value against its
  cited source, coverage of the source documents, and the samples equal to a
  fresh regeneration;
* ``tests/test_strategy_set.py``: every distinct canonical and sample
  definition goes through the import path, generates, and its Starlark is run
  in the mock-ctx harness over synthetic sessions (entries, legs and exits are
  judged by what the strategy does); every combination of a sample's sweep
  values is a valid definition.

The backend runs in mock mode against a throw-away database. Definitions with a
daily SMA, an IV rank or an EMA crossover embed bundled market data (always on;
private backtesting only). Writing the samples only copies definitions and
generates no code.
"""

import argparse
import contextlib
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CANONICAL = ROOT / "samples" / "strategies_import.json"
SAMPLES_DIR = ROOT / "samples"

# ---------------------------------------------------------------------------
# Sample files: documented subsets of the canonical set
# ---------------------------------------------------------------------------


def rng(lo: float, hi: float, step: float) -> dict[str, Any]:
    return {"min": lo, "max": hi, "step": step}


def vals(*values: Any) -> dict[str, Any]:
    return {"values": list(values)}


@dataclass(frozen=True)
class SampleFile:
    filename: str
    prefix: str
    label: str
    description: str
    entries: tuple[tuple[str, dict[str, dict[str, Any]]], ...]


SAMPLE_FILES: tuple[SampleFile, ...] = (
    SampleFile(
        "orb_vix_pcs_single.json", "sample_", "sample",
        "The specification's starter strategy (SPX_Backtester/backtester_prompt.md) with its "
        "parameter sweeps. SHORT_PUT_DELTA is narrowed to 0.20-0.35 so every point is a valid "
        "definition (the specification's 0.15 short would sit on the 0.15-delta long wing, which "
        "validation rejects). At PROFIT_TARGET_PCT 50 the target fills by the time the 50% "
        "trailing arm is reached, so that point runs without the trail (validation reports it).",
        (
            ("orb_vix_pcs_v1", {
                "VIX_MIN": rng(10.0, 16.0, 2.0),
                "VIX_MAX": rng(18.0, 26.0, 2.0),
                "SHORT_PUT_DELTA": rng(0.20, 0.35, 0.05),
                "PROFIT_TARGET_PCT": vals(50.0, 75.0, 100.0),
                "STOP_LOSS_PCT": rng(100.0, 250.0, 50.0),
            }),
        ),
    ),
    SampleFile(
        "multi_strategy_sweep.json", "sweep_", "sweep sample",
        "13 canonical WhisperTrades-derived strategies with parameter sweeps in contract units "
        "(deltas as fractions, percents as whole percents). A swept short delta stays inside the "
        "strategy's SHORT_PUT_DELTA_MIN/MAX bounds (pcs_10_40_mf_am 0.05-0.11, "
        "whisper_monday_60t40_pcs 0.05-0.12), which must contain it.",
        (
            ("pcs_10_40_mf_am", {"SHORT_PUT_DELTA": rng(0.06, 0.10, 0.02),
                                 "STOP_LOSS_PCT": rng(250.0, 350.0, 50.0)}),
            ("whisper_orb_pcs_35d_1100", {"SHORT_PUT_DELTA": rng(0.25, 0.45, 0.05),
                                          "STOP_LOSS_PCT": rng(100.0, 200.0, 50.0)}),
            ("whisper_time_30pm_10d55_pcs", {"SHORT_PUT_DELTA": rng(0.08, 0.14, 0.02),
                                             "SPREAD_WIDTH_PCT": rng(1.5, 3.0, 0.5)}),
            ("orb_vix_pcs_sweep", {"VIX_MIN": rng(10.0, 15.0, 5.0),
                                   "VIX_MAX": rng(20.0, 35.0, 5.0),
                                   "SHORT_PUT_DELTA": rng(0.15, 0.30, 0.05),
                                   "PROFIT_TARGET_PCT": rng(20.0, 40.0, 5.0),
                                   "STOP_LOSS_PCT": rng(150.0, 250.0, 50.0)}),
            ("pcs_25_55_1200", {"SHORT_PUT_DELTA": rng(0.20, 0.30, 0.05),
                                "STOP_LOSS_PCT": rng(50.0, 100.0, 25.0)}),
            ("whisper_monday_60t40_pcs", {"SHORT_PUT_DELTA": rng(0.06, 0.12, 0.02),
                                          "STOP_LOSS_PCT": rng(250.0, 350.0, 50.0)}),
            ("whisper_orb_pcs_35d_no_trail", {"SHORT_PUT_DELTA": rng(0.25, 0.45, 0.05),
                                              "STOP_LOSS_PCT": rng(100.0, 200.0, 50.0)}),
            ("whisper_iron_condor_narrow_135pm", {"SHORT_PUT_DELTA": rng(0.40, 0.50, 0.05),
                                                  "SHORT_CALL_DELTA": rng(0.35, 0.50, 0.05),
                                                  "VIX_MAX": rng(15.0, 30.0, 3.0)}),
            ("whisper_pcs_1540_vix_gate", {"SHORT_PUT_DELTA": rng(0.10, 0.20, 0.05),
                                           "STOP_LOSS_PCT": rng(200.0, 400.0, 100.0)}),
            ("whisper_benchmark_1100_pcs", {"SHORT_PUT_DELTA": rng(0.15, 0.24, 0.03)}),
            ("pcs_vix_filtered_0dte", {"VIX_MIN": rng(10.0, 15.0, 5.0),
                                       "VIX_MAX": rng(20.0, 30.0, 5.0),
                                       "SHORT_PUT_DELTA": rng(0.10, 0.30, 0.05),
                                       "PROFIT_TARGET_PCT": rng(10.0, 50.0, 10.0),
                                       "STOP_LOSS_PCT": rng(50.0, 200.0, 50.0)}),
            ("ccs_vix_iv_dual_filter", {"VIX_MAX": rng(13.0, 25.0, 4.0),
                                        "SHORT_CALL_DELTA": rng(0.10, 0.30, 0.05),
                                        "PROFIT_TARGET_PCT": rng(10.0, 60.0, 10.0),
                                        "TRAIL_PCT": rng(10.0, 50.0, 10.0)}),
            ("lib_dadley_flytrap", {"TRAIL_PCT": rng(40.0, 65.0, 5.0),
                                    "SPREAD_WIDTH_PCT": rng(1.0, 3.0, 0.5)}),
        ),
    ),
    SampleFile(
        "strategies_library.json", "library_", "library sample",
        "The doc-constructed subset of the canonical set: strategies built from the mechanical, "
        "50-strategies and improvements docs, plus the community bots that replaced the old "
        "wt_* rows. Daily-SMA, IV-rank and EMA-crossover strategies embed bundled market data "
        "(private backtesting only); multi-day, GEX and beta "
        "strategies are excluded from the canonical set (see its 'excluded' list).",
        tuple((sid, {}) for sid in (
            "pcs_vix_filtered_0dte", "orb_short_call_0dte", "ccs_vix_iv_dual_filter",
            "sequential_theta_harvest", "short_strangle_0dte", "orb_up_call_debit",
            "orb_down_put_debit", "orb_fade_credit_spread", "orb_iron_condor",
            "delta_targeted_ic", "zero_dte_iron_condor_intraday", "whisper_orb_pcs_35d_no_trail",
            "whisper_iron_condor_narrow_135pm", "lib_dadley_flytrap", "pcs_price_vs_sma_pullback",
            "ccs_iv_rank_breakout", "mech_ema_crossover_straddle", "zero_dte_breakeven_ic",
        )),
    ),
)


def load_canonical(path: Path = CANONICAL) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def dumps(payload: Any) -> str:
    """Serialise exactly as the repo files are stored (ASCII, LF, 2-space indent)."""
    return json.dumps(payload, indent=2, ensure_ascii=True) + "\n"


def build_samples(canonical: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return ``{filename: payload}`` for every sample file."""
    by_id = {s["strategy_id"]: s for s in canonical.get("strategies", [])}
    out: dict[str, dict[str, Any]] = {}
    for spec in SAMPLE_FILES:
        entries = []
        for sid, sweeps in spec.entries:
            if sid not in by_id:
                raise KeyError(f"{spec.filename}: '{sid}' is not a canonical strategy")
            canon = by_id[sid]
            unknown = sorted(set(sweeps) - set(canon["parameters"]))
            if unknown:
                raise KeyError(f"{spec.filename}: sweeps {unknown} are not parameters of '{sid}'")
            params: dict[str, Any] = {}
            for name, value in canon["parameters"].items():
                wrapped: dict[str, Any] = {"value": value}
                if name in sweeps:
                    wrapped["sweep"] = {"enabled": True, **sweeps[name]}
                params[name] = wrapped
            entry = {
                "strategy_id": spec.prefix + sid,
                "derived_from": sid,
                "name": f"{canon['name']} [{spec.label}]",
                "signal_type": canon["signal_type"],
                "source": canon["source"],
                "parameters": params,
            }
            for key in ("unsupported", "notes"):
                if key in canon:
                    entry[key] = canon[key]
            entries.append(entry)
        out[spec.filename] = {
            "schema_version": canonical.get("schema_version", "2.0"),
            "generated_by": "scripts/build_sample_strategies.py",
            "derived_from": "strategies_import.json",
            "description": spec.description,
            "strategies": entries,
        }
    return out


def write_samples() -> None:
    canonical = load_canonical()
    for filename, payload in build_samples(canonical).items():
        path = SAMPLES_DIR / filename
        path.write_bytes(dumps(payload).encode("ascii"))
        print(f"wrote {len(payload['strategies'])} strategies -> {path.relative_to(ROOT)}")


# ---------------------------------------------------------------------------
# --check: the unit suite's strategy checks
# ---------------------------------------------------------------------------


def _test_module(name: str):
    """A module of ``tests/`` (its checks are plain functions; importing runs no test)."""
    tests = str(ROOT / "tests")
    if tests not in sys.path:
        sys.path.insert(0, tests)
    return __import__(name)


_SCRATCH_ENV = ("USE_MOCK", "DATABASE_PATH", "SECRET_KEY_FILE")


@contextlib.contextmanager
def scratch_storage(parent: "str | Path | None" = None):
    """Mock mode and a throw-away database / key file for the duration of the block.

    Set before any backend module reads its settings. On exit the database
    singleton (if one was opened) is closed and dropped, the settings
    singleton is dropped, the environment is restored, and the directory is
    removed.
    """
    saved = {name: os.environ.get(name) for name in _SCRATCH_ENV}
    with tempfile.TemporaryDirectory(prefix="build_sample_strategies_", dir=parent,
                                     ignore_cleanup_errors=True) as name:
        scratch = Path(name)
        os.environ.update(USE_MOCK="true", DATABASE_PATH=str(scratch / "check.db"),
                          SECRET_KEY_FILE=str(scratch / "secret.key"))
        try:
            yield scratch
        finally:
            database = sys.modules.get("backend.database")
            if database is not None and getattr(database, "_db", None) is not None:
                database._db.close()
                database._db = None
            config = sys.modules.get("backend.config")
            if config is not None:
                config._settings = None
            for env_name, value in saved.items():
                if value is None:
                    os.environ.pop(env_name, None)
                else:
                    os.environ[env_name] = value


def run_check(behaviour: bool = True, scratch_parent: "str | Path | None" = None) -> tuple[list[str], list[str]]:
    """``(errors, info)`` of the source checks and, with ``behaviour``, the harness run."""
    with scratch_storage(scratch_parent):
        return _run_check(behaviour)


def _run_check(behaviour: bool) -> tuple[list[str], list[str]]:
    report = _test_module("test_strategy_sources").source_report()
    errors, info = list(report.errors), list(report.info)
    if behaviour:
        strategy_set = _test_module("test_strategy_set")
        definitions = strategy_set.unique_definitions()
        for entry in definitions.values():
            result = strategy_set.check_strategy(entry.strategy_id, entry.signal_type,
                                                 strategy_set.plain_parameters(entry))
            errors += [f"{entry.where}: {problem}" for problem in result.problems]
            info += [f"{entry.where}: exit {reason} not reachable: {why}"
                     for reason, why in result.not_reached.items()]
        swept = strategy_set.swept_entries()
        for entry in swept:
            errors += strategy_set.sweep_problems(entry)
        info.append(f"harness run: {len(definitions)} distinct definitions; sweep combinations of "
                    f"{len(swept)} sample entries checked")
    return errors, info


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="check instead of writing")
    parser.add_argument("--sources-only", action="store_true",
                        help="with --check: skip the harness run (sources, form and samples only)")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    if not args.check:
        write_samples()
        return 0
    errors, info = run_check(behaviour=not args.sources_only)
    for line in info:
        print("info:", line)
    for line in errors:
        print("ERROR:", line)
    print(f"{len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
