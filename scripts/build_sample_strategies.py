"""Author the 0DTE SPX strategy library from the WhisperTrades docs.

Writes ``samples/strategies_library.json``: one entry per SPX strategy described
in ``whispertrades_docs/*.md``, each pinned to 0DTE with a signal_type the
generator supports and a defined-risk structure the platform accepts.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "samples" / "strategies_library.json"

# (id, name, doc source, signal_type, structure, params)
LIBRARY: list[tuple[str, str, str, str, str, dict]] = [
    ("pcs_vix_filtered_0dte", "0DTE VIX-Filtered Put Credit Spread",
     "10_MECHANICAL_STRATEGIES_FOR_BACKTESTING.md S1", "iv", "pcs",
     {"DIRECTION": "put", "SHORT_PUT_DELTA": 0.20, "SPREAD_WIDTH": 5.0,
      "VIX_MIN": 10.0, "VIX_MAX": 25.0, "PROFIT_TARGET_PCT": 0.25,
      "STOP_LOSS_PCT": 2.0, "MAX_DAILY_TRADES": 1}),

    ("ccs_iv_rank_breakout", "0DTE IV-Rank Call Credit Spread",
     "10_MECHANICAL_STRATEGIES_FOR_BACKTESTING.md S2", "iv", "ccs",
     {"DIRECTION": "call", "SHORT_CALL_DELTA": 0.16, "SPREAD_WIDTH": 5.0,
      "IV_RANK_MIN": 30.0, "IV_RANK_MAX": 90.0,
      "PROFIT_TARGET_PCT": 0.40, "STOP_LOSS_PCT": 2.0, "MAX_DAILY_TRADES": 1}),

    ("orb_short_call_0dte", "0DTE Opening Range Breakout Short Call",
     "10_MECHANICAL_STRATEGIES_FOR_BACKTESTING.md ORB", "orb", "ccs",
     {"DIRECTION": "call", "SHORT_CALL_DELTA": 0.25, "SPREAD_WIDTH": 5.0,
      "ORB_RANGE_END": "10:15", "ORB_DIRECTION": "UP",
      "ORB_PADDING_PCT": 0.05, "ORB_CONFIRMATION_CANDLES": 1,
      "PROFIT_TARGET_PCT": 0.25, "MAX_DAILY_TRADES": 2}),

    ("beta_weight_put_debit", "0DTE SPX Beta-Weight Put Debit Spread",
     "10_MECHANICAL_STRATEGIES_FOR_BACKTESTING.md S4", "beta", "put_debit_spread",
     {"DIRECTION": "put", "SHORT_PUT_DELTA": 0.25, "SPREAD_WIDTH": 5.0,
      "BETA_WEIGHT_ENABLED": True, "BETA_WEIGHT_MIN": 0.8, "BETA_WEIGHT_MAX": 1.2,
      "MOVE_FROM_OPEN": 0.3, "PROFIT_TARGET_PCT": 0.40, "STOP_LOSS_PCT": 0.5,
      "MAX_DAILY_TRADES": 1}),

    ("ccs_vix_iv_dual_filter", "0DTE VIX+IV Dual Filter Call Credit Spread",
     "10_MECHANICAL_STRATEGIES_FOR_BACKTESTING.md S5", "iv", "ccs",
     {"DIRECTION": "call", "SHORT_CALL_DELTA": 0.20, "SPREAD_WIDTH": 5.0,
      "VIX_MAX": 25.0, "IV_RANK_MAX": 50.0,
      "PROFIT_TARGET_PCT": 0.20, "USE_TRAILING_STOP": True,
      "ARM_PCT": 0.10, "TRAIL_PCT": 0.50, "MAX_DAILY_TRADES": 1}),

    ("pcs_price_vs_sma_pullback", "0DTE Price-vs-SMA Pullback Short Put",
     "10_MECHANICAL_STRATEGIES_FOR_BACKTESTING.md S6", "trend", "pcs",
     {"DIRECTION": "put", "SHORT_PUT_DELTA": 0.25, "SPREAD_WIDTH": 5.0,
      "SMA_ENABLED": True, "SMA_LENGTH": 20, "SMA_PRICE_MODE": "PRICE_BELOW_SMA",
      "SMA_THRESHOLD_PCT": 0.1, "VIX_MAX": 30.0,
      "PROFIT_TARGET_PCT": 0.25, "MAX_DAILY_TRADES": 1}),

    ("ic_event_avoidance", "0DTE Economic-Event-Avoidance Iron Condor",
     "10_MECHANICAL_STRATEGIES_FOR_BACKTESTING.md S7", "time", "ic",
     {"DIRECTION": "both", "SHORT_PUT_DELTA": 0.16, "SHORT_CALL_DELTA": 0.16,
      "WING_WIDTH": 5.0, "FOMC_AVOIDANCE_DAYS": 1, "CPI_AVOIDANCE_DAYS": 1,
      "NFP_AVOIDANCE_DAYS": 1, "OPEX_AVOIDANCE_DAYS": 1,
      "ENTRY_TIME_START": "10:00", "ENTRY_TIME_END": "15:00",
      "PROFIT_TARGET_PCT": 0.25, "MAX_DAILY_TRADES": 1}),

    ("gex_short_straddle", "0DTE GEX Short Straddle (defined risk)",
     "10_MECHANICAL_STRATEGIES_FOR_BACKTESTING.md S8", "gex", "short_straddle",
     {"DIRECTION": "both", "SHORT_PUT_DELTA": 0.50, "SHORT_CALL_DELTA": 0.50,
      "WING_WIDTH": 25.0, "GEX_ENABLED": True, "GEX_MIN": 0.0,
      "GEX_FROM_CALL_WALL_PCT": 1.0, "GEX_FROM_PUT_WALL_PCT": 1.0,
      "GEX_FROM_FLIP_PCT": 0.0, "PROFIT_TARGET_PCT": 0.25, "MAX_DAILY_TRADES": 1}),

    ("sequential_theta_harvest", "0DTE Sequential Theta Harvesting",
     "10_MECHANICAL_STRATEGIES_FOR_BACKTESTING.md S9", "time", "pcs",
     {"DIRECTION": "put", "SHORT_PUT_DELTA": 0.25, "SPREAD_WIDTH": 5.0,
      "MINUTES_BETWEEN_POSITIONS": 60, "MAX_DAILY_TRADES": 3,
      "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "14:00",
      "PROFIT_TARGET_PCT": 0.20, "USE_TRAILING_STOP": True,
      "ARM_PCT": 0.20, "TRAIL_PCT": 1.0}),

    ("short_strangle_0dte", "0DTE Short Strangle",
     "whispertrades-50-strategies.md #15", "time", "short_strangle",
     {"DIRECTION": "both", "SHORT_PUT_DELTA": 0.16, "SHORT_CALL_DELTA": 0.16,
      "STRANGLE_LONG_VALUE": 25.0, "PROFIT_TARGET_PCT": 0.25,
      "STOP_LOSS_PCT": 2.0, "MAX_DAILY_TRADES": 1}),

    ("gex_flip_regime_strangle", "0DTE GEX-Flip Regime Strangle",
     "whispertrades-50-strategies.md #20", "gex", "short_strangle",
     {"DIRECTION": "both", "SHORT_PUT_DELTA": 0.16, "SHORT_CALL_DELTA": 0.16,
      "STRANGLE_LONG_VALUE": 25.0, "GEX_ENABLED": True, "GEX_MIN": 0.0,
      "PROFIT_TARGET_PCT": 0.50, "MAX_DAILY_TRADES": 1}),

    ("iv_diff_contango_strangle", "0DTE IV-Diff Contango Strangle",
     "whispertrades-50-strategies.md #16", "iv", "short_strangle",
     {"DIRECTION": "both", "SHORT_PUT_DELTA": 0.15, "SHORT_CALL_DELTA": 0.15,
      "STRANGLE_LONG_VALUE": 25.0, "VOL_MOVE_PCT": 5.0,
      "PROFIT_TARGET_PCT": 0.50, "STOP_LOSS_PCT": 2.0, "MAX_DAILY_TRADES": 1}),

    ("call_debit_ma_crossover", "0DTE MA-Crossover Call Debit Spread",
     "whispertrades-50-strategies.md #21", "trend", "call_debit_spread",
     {"DIRECTION": "call", "SHORT_CALL_DELTA": 0.30, "SPREAD_WIDTH": 5.0,
      "EMA_ENABLED": True, "EMA_LENGTH": 21, "EMA_PRICE_MODE": "EMA_CROSS_UP",
      "PROFIT_TARGET_PCT": 1.0, "STOP_LOSS_PCT": 0.5, "MAX_DAILY_TRADES": 1}),

    ("put_debit_ma_crossover", "0DTE MA-Crossover Put Debit Spread",
     "whispertrades-50-strategies.md #22", "trend", "put_debit_spread",
     {"DIRECTION": "put", "SHORT_PUT_DELTA": 0.30, "SPREAD_WIDTH": 5.0,
      "EMA_ENABLED": True, "EMA_LENGTH": 21, "EMA_PRICE_MODE": "EMA_CROSS_DOWN",
      "PROFIT_TARGET_PCT": 1.0, "STOP_LOSS_PCT": 0.5, "MAX_DAILY_TRADES": 1}),

    ("orb_up_call_debit", "0DTE ORB-Up Call Debit Spread",
     "whispertrades-50-strategies.md #23", "orb", "call_debit_spread",
     {"DIRECTION": "call", "SHORT_CALL_DELTA": 0.50, "SPREAD_WIDTH": 5.0,
      "ORB_RANGE_END": "09:45", "ORB_DIRECTION": "UP",
      "MOVE_FROM_TODAY_HIGH": 0.3, "PROFIT_TARGET_PCT": 0.5,
      "STOP_LOSS_PCT": 0.5, "MAX_DAILY_TRADES": 1}),

    ("orb_down_put_debit", "0DTE ORB-Down Put Debit Spread",
     "whispertrades-50-strategies.md #24", "orb", "put_debit_spread",
     {"DIRECTION": "put", "SHORT_PUT_DELTA": 0.50, "SPREAD_WIDTH": 5.0,
      "ORB_RANGE_END": "09:45", "ORB_DIRECTION": "DOWN",
      "MOVE_FROM_TODAY_LOW": 0.3, "PROFIT_TARGET_PCT": 0.5,
      "STOP_LOSS_PCT": 0.5, "MAX_DAILY_TRADES": 1}),

    ("orb_fade_credit_spread", "0DTE ORB Fade Credit Spread",
     "whispertrades-strategies-and-improvements.md C2", "orb_fade", "ccs",
     {"DIRECTION": "call", "SHORT_CALL_DELTA": 0.30, "SPREAD_WIDTH": 5.0,
      "ORB_RANGE_END": "10:30", "ORB_FADE_PCT": 0.3, "ORB_FADE_BEFORE": "11:00",
      "PROFIT_TARGET_PCT": 0.50, "STOP_LOSS_PCT": 1.5, "MAX_DAILY_TRADES": 1}),

    ("long_straddle_pre_event", "0DTE Long Straddle Before Catalyst",
     "whispertrades-50-strategies.md #26", "time", "long_straddle",
     {"DIRECTION": "both", "ENTRY_TIME_START": "09:35", "ENTRY_TIME_END": "11:00",
      "PROFIT_TARGET_PCT": 1.0, "STOP_LOSS_PCT": 0.5, "MAX_DAILY_TRADES": 1}),

    ("price_vs_ma_trend_debit", "0DTE Price-vs-MA Trend Debit Spread",
     "whispertrades-50-strategies.md #28", "trend", "call_debit_spread",
     {"DIRECTION": "call", "SHORT_CALL_DELTA": 0.40, "SPREAD_WIDTH": 5.0,
      "SMA_ENABLED": True, "SMA_LENGTH": 20, "SMA_PRICE_MODE": "PRICE_ABOVE_SMA",
      "PROFIT_TARGET_PCT": 0.80, "STOP_LOSS_PCT": 0.4, "MAX_DAILY_TRADES": 1}),

    ("index_premium_ladder", "0DTE Index Premium Ladder (PCS)",
     "whispertrades-50-strategies.md #37", "time", "pcs",
     {"DIRECTION": "put", "SHORT_PUT_DELTA": 0.10, "SPREAD_WIDTH": 5.0,
      "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "11:00",
      "TIME_STOP_MINUTES": 45, "PROFIT_TARGET_PCT": 0.50,
      "STOP_LOSS_PCT": 2.5, "MAX_DAILY_TRADES": 1}),

    ("gex_regime_iron_fly", "0DTE GEX-Regime Iron Fly",
     "whispertrades-50-strategies.md #50", "gex", "short_butterfly",
     {"DIRECTION": "both", "WING_WIDTH": 5.0, "GEX_ENABLED": True, "GEX_MIN": 0.0,
      "GEX_FROM_CALL_WALL_PCT": 1.0, "GEX_FROM_PUT_WALL_PCT": 1.0,
      "PROFIT_TARGET_PCT": 0.50, "STOP_LOSS_PCT": 2.0, "MAX_DAILY_TRADES": 1}),

    ("orb_iron_condor", "0DTE ORB-Filtered Iron Condor",
     "whispertrades-50-strategies.md #41", "orb", "ic",
     {"DIRECTION": "both", "SHORT_PUT_DELTA": 0.15, "SHORT_CALL_DELTA": 0.15,
      "WING_WIDTH": 5.0, "ORB_RANGE_END": "10:00", "ORB_DIRECTION": "BOTH",
      "ORB_PADDING_PCT": 0.4, "ORB_CONFIRMATION_CANDLES": 1,
      "PROFIT_TARGET_PCT": 0.40, "STOP_LOSS_PCT": 2.0, "MAX_DAILY_TRADES": 1}),

    ("iv_regime_switcher", "0DTE IV-Regime Switcher (CCS)",
     "whispertrades-50-strategies.md #42", "iv", "ccs",
     {"DIRECTION": "call", "SHORT_CALL_DELTA": 0.20, "SPREAD_WIDTH": 5.0,
      "IV_RANK_MIN": 50.0, "PROFIT_TARGET_PCT": 0.50,
      "STOP_LOSS_PCT": 1.5, "MAX_DAILY_TRADES": 1}),

    ("delta_targeted_ic", "0DTE Delta-Targeted Iron Condor",
     "whispertrades-strategies-and-improvements.md A", "time", "ic",
     {"DIRECTION": "both", "SHORT_PUT_DELTA": 0.15, "SHORT_CALL_DELTA": 0.15,
      "WING_WIDTH": 5.0, "VIX_MIN": 12.0, "VIX_MAX": 25.0,
      "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "11:00",
      "PROFIT_TARGET_PCT": 0.50, "STOP_LOSS_PCT": 3.0, "MAX_DAILY_TRADES": 1}),

    ("wt_orb_pcs_35d", "0DTE ORB 35-Delta Put Credit Spread",
     "whispertrades_library_scored.md #16", "orb", "pcs",
     {"DIRECTION": "put", "SHORT_PUT_DELTA": 0.35, "SPREAD_WIDTH": 3.0,
      "ENTRY_TIME_START": "11:00", "ENTRY_TIME_END": "11:05",
      "ORB_PADDING_PCT": 0.01, "ORB_CONFIRMATION_CANDLES": 1,
      "PROFIT_TARGET_PCT": 0.25, "STOP_LOSS_PCT": 1.5, "MAX_DAILY_TRADES": 1}),

    ("wt_narrow_ic_135", "0DTE Narrow 1:35 PM Iron Condor",
     "whispertrades_library_scored.md #30", "time", "ic",
     {"DIRECTION": "both", "SHORT_PUT_DELTA": 0.18, "SHORT_CALL_DELTA": 0.18,
      "WING_WIDTH": 5.0, "ENTRY_TIME_START": "13:35", "ENTRY_TIME_END": "13:40",
      "PROFIT_TARGET_PCT": 0.50, "STOP_LOSS_PCT": 2.0, "MAX_DAILY_TRADES": 1}),

    ("wt_ic_trail_1203", "0DTE Iron Condor Trail 12:03 PM",
     "samples/multi_strategy_sweep.json", "time", "ic",
     {"DIRECTION": "both", "SHORT_CALL_DELTA": 0.12, "SHORT_PUT_DELTA": 0.12,
      "WING_WIDTH": 4.0, "VIX_MIN": 14.0, "VIX_MAX": 35.0,
      "ENTRY_TIME_START": "12:03", "ENTRY_TIME_END": "12:08",
      "USE_TRAILING_STOP": True, "ARM_PCT": 0.55, "TRAIL_PCT": 0.55,
      "MAX_DAILY_TRADES": 1}),
]

NON_WT_PREFIXES = ("ORB", "GEX", "BETA")


def _export(entry_id: str, name: str, source: str, signal_type: str, structure: str, params: dict) -> dict:
    """Attach the chosen option structure so the generator emits the right legs."""
    merged = {"STRUCTURE": structure}
    merged.update(params)
    params = merged

    wrapped = {}
    for key, value in params.items():
        scope = "NON_WHISPERTRADES" if (key.startswith(NON_WT_PREFIXES) or key == "STRUCTURE") else "WHISPERTRADES"
        wrapped[key] = {"value": value, "type": "auto", "scope": scope, "sweep": {"enabled": False}}
    return {
        "id": entry_id,
        "name": name,
        "description": f"{source} - adapted to 0DTE SPX options.",
        "signal_type": signal_type,
        "platform_entry_window": {"start": "09:31", "end": "15:59"},
        "parameters": wrapped,
    }


def main() -> None:
    payload = {
        "schema_version": "1.1",
        "generated_by": "scripts/build_sample_strategies.py",
        "universe": "0DTE SPX options only",
        "strategies": [_export(*item) for item in LIBRARY],
    }
    OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"wrote {len(payload['strategies'])} strategies -> {OUT}")


if __name__ == "__main__":
    main()
