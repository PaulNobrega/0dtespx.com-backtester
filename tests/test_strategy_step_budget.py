"""The platform's step budget: the step meter, the linear BREAKEVENS search, and a CI guard.

Live evidence (2026-12-23): the platform's Validate refused the canonical strategy
``zero_dte_breakeven_ic`` (ic, SHORT_EM_PCT 100, SHORT_EM_RULE BREAKEVENS, 5-point WIDTH
wings) with ``build_entry: strategy step budget exceeded: Starlark computation cancelled: too
many steps``; the other 80 canonical strategies passed Validate and ran. Its builder scanned
the whole chain for the wing of every candidate short (and twice more per side for the
nearest strikes): work = candidates x chain rows. The search now reads each side of the
chain once (``backend/engine_parts.py``, "SHORT_EM_RULE BREAKEVENS: the search, linear in
the chain").

* The meter (``tests/starlark_steps.py``, the harness' ``count_steps`` / ``max_steps``)
  models starlark-go's count; these tests pin what it counts and that a metered run computes
  exactly what a plain run does.
* Equivalence: the new helpers and builders pick exactly the strikes the frozen scan form
  picked (``tests/fixtures/breakevens_reference/``) on thousands of synthetic chains:
  irregular spacing, gaps, 1- and 5-point strikes, half points, sides listed differently,
  missing quotes, equal and non-monotone mids, duplicated and empty rows, shuffled order,
  prices on and between strikes and outside the listed range, every wing method, caps. The
  condition (``backend/engine_parts.py``): distinct strikes more than 2e-9 apart, and DELTA /
  PREMIUM wing gaps (|delta| or mid, minus the target) that are, row to row, equal or more
  than 1e-9 apart. ``ctx.cmp``'s 1e-9 tolerance is not transitive and the window compares rows
  by distance where the scan compared them in chain order, so gaps that creep by less than
  1e-9 per row can keep a different wing; listed quotes never do (mids move in 0.05 steps).
* The pair scoring: a two-sided search (ic, short_strangle) scores, for each put, only the
  calls that can still be picked (``PAIR_WINDOW``), so it is linear in the candidates where
  scoring every put x call pair grew with their square; it picks what the full scoring picked
  (a differential test on random, tied and near-tied candidate lists). No generated code scores
  every pair: code the window's 1 KB pushes over the code size limit comes in compact form
  (``starlark_gen.compact_code``: the same program without the comments inside its functions,
  indents halved: the same picks and steps), which always has room for the window where the loop
  that scored every pair had room.
* Budget: every canonical strategy's costliest callback and builder call stay below
  :data:`STEP_BUDGET` on a full-size chain; the frozen scan form of the refused strategy is
  far above it; the BREAKEVENS search with DELTA / PREMIUM and wide WIDTH wings (no canonical
  strategy has them; 39 set MAX_SPREAD_WIDTH with PREMIUM wings) stays below the costliest
  strategy that passed live, uncapped and at caps 300 and 600, up to VIX 80; and at
  SHORT_EM_PCT 200 and 300 (the catalog's maximum) every wing setup stays below the line.

The expected move. The harness prices its chain in calendar minutes, so its expected move (the
ATM straddle, ``ctx.expected_move()``) at 09:35 at spot 5,000 is about 17 points at VIX 16 and
86 at VIX 80 (0.34% / 1.7% of spot), where a real 0DTE SPX straddle at the open is about 0.8%
at VIX 16: the VIX-labelled states at 5,000 (:data:`PROBES`) are small moves. The BREAKEVENS
budget tests therefore also probe at today's levels (:data:`MARKET_SPOTS`: the bundled data's
last close, 7,349.16, and its high, 7,818.93) on a chain priced in trading time
(:class:`TradingTimeChain`): at 7,349 about 44 / 62 / 110 / 165 / 220 / 294 points at VIX
12 / 17 / 30 / 45 / 60 / 80 (47 to 312 at 7,819). There the canonical builder costs 39,403 to
76,960; at SHORT_EM_PCT 100 the costliest wing setup 107,702 (short_strangle DELTA 0.05 at cap
600, VIX 80 at 7,819) and at SHORT_EM_PCT 300 (880 to 940 points out, 180 to 190 candidates a
side) 172,674 (ic DELTA 0.05 / WIDTH 10 at cap 600). Those maxima are this chain's (5-point
strikes, 401 per type, no skew; the tests below say how they move on others). Scoring every
pair, the canonical builder cost 317,426 there at SHORT_EM_PCT 100 (VIX 80 at 7,349) and up to
2,496,652 at SHORT_EM_PCT 300.

Where the line sits. The platform's limit is not documented; the live run brackets it. On
the meter, on the full-size chain (401 strikes per type) over every ``test_strategy_set``
scenario: the costliest of the 80 strategies that passed is ``ccs_iv_rank_breakout`` at
115,228 steps (OTM % strikes and WIDTH wings: four chain scans), the next ones about 55,000
to 64,000; the refused builder cost 514,431 to 737,945 over its scenarios and 375,476 at
its cheapest state (the close, almost no expected move: three candidates a side). The
limit lies between, and 200,000 sits about 1.7x above the first and 1.9x below the floor
of the second (their geometric mean is about 208,000). Both of those costs grow with the
chain's rows, so their ratio, and so the line's placement, holds whatever chain the
platform's Validate used; the absolute numbers are the meter's (``tests/starlark_steps.py``
says what it models and what it leaves out).

The chain-size assumption. The new search is not all chain-bound: the two side reads grow
with the rows (about 40 steps per row), but the run of candidates, their wings and the pairs
scored grow with the expected move / strike spacing, whatever the chain's size. So the claim
that it fits the live budget (it costs less than what passed) holds only from some chain size
up; Validate's chain size is not documented (a real 0DTE SPXW chain lists several hundred
strikes per type). Measured (5-point strikes, skew 0.02, worst of the probes up to VIX 80 at
spot 5,000), canonical ``zero_dte_breakeven_ic`` against ``ccs_iv_rank_breakout``: 20,685 vs
17,115 at 61 strikes per type, 22,379 vs 22,845 at 81, 25,525 vs 34,305 at 121, 31,925 vs
57,225 at 201, 47,685 vs 114,525 at 401: below what passed from about 80 strikes per type (the
refused form cost 71,668 to 217,417 at 61). DELTA / PREMIUM wings cross over later, as their
window adds rows: an uncapped DELTA 0.04 / PREMIUM 0.3 ic costs 23,364 / 28,456 / 31,646 /
44,566 / 76,626 at 61 / 101 / 121 / 201 / 401 strikes per type, below what passed from about
100. At today's level in trading time the moves are larger and the crossover later: at VIX 80
at 7,349 the canonical builder costs 59,091 vs 56,896 at 201 strikes per type and 62,211 vs
68,356 at 241, so from about 230. On the full-size chain the search costs 36,827 to 47,685 at
every state probed at 5,000 (VIX 80 included); its costliest callback over the scenarios is
41,037.
"""

from __future__ import annotations

import ast
import itertools
import json
import os
import random
import re
import zlib
from pathlib import Path
from typing import Optional

import pytest

pytest.importorskip("starlark")

import starlark as sl  # noqa: E402
from starlark_harness import BlackScholesChain, Harness, session  # noqa: E402
from starlark_steps import STEP_FN, instrument  # noqa: E402

from backend.engine_parts import (  # noqa: E402
    PAIR_WINDOW, PAIR_WINDOW_MARK, SIDE_HELPER, breakeven_helpers, rungs_helper)
from backend.starlark_gen import generate_strategy_code  # noqa: E402

REFERENCE = Path(__file__).resolve().parent / "fixtures" / "breakevens_reference"
WINDOW = 'PLATFORM_ENTRY_WINDOW = {"start": "09:30", "end": "16:00"}\n\n'


def _reference(name: str) -> str:
    return (REFERENCE / name).read_text(encoding="utf-8")


def _defs(code: str) -> list[str]:
    return re.findall(r"(?m)^def (\w+)\(", code)


# ---------------------------------------------------------------------------
# the meter
# ---------------------------------------------------------------------------

_METER = '''
_N = {"n": 0}

def %s(n, v = True):
    _N["n"] += n
    return v
''' % STEP_FN


def _run(code: str, call: str, metered: bool):
    """Evaluate ``call`` after ``code`` (plain or metered): (value, steps)."""
    module = sl.Module()
    glb = sl.Globals.standard()
    sl.eval(module, sl.parse("meter.star", _METER), glb)
    sl.eval(module, sl.parse("code.star", instrument(code) if metered else code, sl.Dialect.standard()), glb)
    value = sl.eval(module, sl.parse("call.star", call), glb)
    return value, sl.eval(module, sl.parse("n.star", '_N["n"]'), glb)


_CONSTRUCTS = '''
def loop(n):
    s = 0
    for i in range(n):
        s += i
    return s

def nested(n):
    s = 0
    for i in range(n):
        for j in range(i):
            if (i + j) % 3 == 0:
                continue
            s += 1
            if s > 10 * n:
                break
    return s

def shortcircuit(xs):
    out = []
    for x in xs:
        a = x != None and x > 2
        b = x == None or x < 1
        c = "big" if x != None and x > 5 else ("none" if x == None else "small")
        if not (x == None or x not in [1, 2, 3]):
            c = c + "!"
        out.append([a, b, c])
    return out

def comps(xs):
    d = {k: k * k for k in xs if k % 2 == 0}
    pairs = [[a, b] for a in xs if a > 1 for b in xs if b < a]
    rows = sorted([[x % 3, -x] for x in xs])
    return [d, pairs, rows, [r[1] for r in rows][1:3], xs[::-1], len(xs[2:])]

def state(xs):
    s = {"n": 0, "seen": []}
    for i, x in enumerate(xs):
        s["n"] += x
        s["seen"].append(i)
        lo, hi = (x, i) if x < i else (i, x)
        s["last"] = [lo, hi]
    return s

def nothing(x):
    if x:
        return 1

def lam(xs):
    f = lambda v, w = 2: v * w
    return [f(x) for x in xs]
'''


@pytest.mark.parametrize("call", ["loop(25)", "nested(12)", "shortcircuit([None, 0, 1, 2, 3, 4, 7])",
                                  "comps([5, 2, 8, 1, 4, 7])", "state([3, 1, 4, 1, 5])", "nothing(True)",
                                  "nothing(False)", "lam([1, 2, 3])"])
def test_a_metered_program_computes_what_the_plain_one_does(call):
    plain, none = _run(_CONSTRUCTS, call, metered=False)
    metered, steps = _run(_CONSTRUCTS, call, metered=True)
    assert metered == plain and none == 0 and steps > 0


def test_the_meter_counts_instructions_as_the_work_grows():
    """A loop's count is linear in its trips (3 per trip + its body), a nested scan's quadratic, and
    a call to a built-in costs one CALL whatever it does inside (``sorted`` of a long list)."""
    steps = {n: _run(_CONSTRUCTS, "loop(%d)" % n, True)[1] for n in (0, 1, 10, 100)}
    per_trip = steps[1] - steps[0]
    assert per_trip == 3 + 4  # ITERJMP, SETLOCAL i, JMP + `s += i` (LOCAL s, LOCAL i, INPLACE_ADD, SETLOCAL s)
    assert steps[100] - steps[0] == 100 * per_trip and steps[10] - steps[0] == 10 * per_trip
    code = "def f(xs):\n    return sorted(xs)\n"
    assert _run(code, "f(list(range(10)))", True)[1] == _run(code, "f(list(range(10000)))", True)[1]
    quad = "def g(n):\n    t = 0\n    for i in range(n):\n        for j in range(n):\n            t += 1\n    return t\n"
    s10, s20 = _run(quad, "g(10)", True)[1], _run(quad, "g(20)", True)[1]
    assert 3.5 < s20 / s10 < 4.0


def test_the_meter_counts_only_what_runs():
    """Short-circuited operands and untaken branches cost nothing: a falsy left operand of ``and``
    skips the right one, so a long right operand changes only the taken path's count."""
    code = '''
def f(x):
    return x and len([1, 2, 3, 4, 5, 6, 7, 8]) > 1

def g(x):
    if x:
        return [1, 2, 3, 4, 5, 6, 7, 8]
    return 0
'''
    assert _run(code, "f(False)", True)[1] < _run(code, "f(True)", True)[1]
    assert _run(code, "g(False)", True)[1] < _run(code, "g(True)", True)[1]


def _canonical(sid: str) -> str:
    from backend.main import canonicalise_params

    data = json.loads((Path(__file__).resolve().parents[1] / "samples" / "strategies_import.json")
                      .read_text(encoding="utf-8"))
    entry = next(s for s in data["strategies"] if s["strategy_id"] == sid)
    return generate_strategy_code(sid, canonicalise_params({**entry["parameters"], "signal_type": entry["signal_type"]}))


@pytest.mark.parametrize("sid", ["zero_dte_breakeven_ic", "whisper_benchmark_1100_pcs", "delta_targeted_ic",
                                 "orb_iron_condor", "sequential_theta_harvest", "whisper_ccs_25_60_open_trail"])
def test_a_metered_session_runs_exactly_as_a_plain_one(sid):
    """Same trades, events, errors and end-of-session state with the meter on; every callback is counted."""
    code = _canonical(sid)
    days = [session("2025-04-22", [("09:30", 5000.0), ("10:40", 5030.0), ("13:00", 4960.0), ("16:00", 4990.0)],
                    vix=18.0),
            session("2025-04-23", [("09:30", 5000.0), ("10:05", 5045.0), ("16:00", 5060.0)], vix=22.0)]
    plain = Harness(code).run(days)
    metered = Harness(code, count_steps=True).run(days)
    key = lambda r: ([(t.label, t.leg_tuples, t.fill_price, t.opened_at, t.exit_at, t.exit_reason)
                      for t in r.trades], r.events, r.errors, r.states)
    assert key(metered) == key(plain)
    assert plain.steps == [] and metered.steps
    ticks = [s for s in metered.steps if s.callback == "on_tick"]
    assert len(ticks) == sum(len(d.ticks) for d in days) and all(s.steps > 0 for s in ticks)
    if plain.trades:
        assert metered.max_steps("builder:") is not None


def test_max_steps_fails_a_callback_as_the_platform_does():
    code = _canonical("whisper_benchmark_1100_pcs")
    day = [session("2025-04-22", [("09:30", 5000.0), ("16:00", 5010.0)], vix=18.0)]
    free = Harness(code, count_steps=True).run(day)
    worst = free.max_steps()
    assert free.errors == [] and free.trades and worst.callback == "on_tick" and worst.time == "11:00:00"
    # one step short: that tick, and only that one, fails as the platform fails it
    capped = Harness(code, max_steps=worst.steps - 1).run(day)
    assert len(capped.errors) == 1 and "2025-04-22 11:00:00 on_tick" in capped.errors[0], capped.errors
    assert "Starlark computation cancelled: too many steps" in capped.errors[0]
    # a budget the builder cannot finish in: the entry dies with the tick
    half = Harness(code, max_steps=worst.steps // 2).run(day)
    assert half.errors and all("Starlark computation cancelled: too many steps" in e for e in half.errors)
    assert "2025-04-22 11:00:00 on_tick" in half.errors[0] and all(t.opened_at > "11:00:00" for t in half.trades)
    at_cap = Harness(code, max_steps=worst.steps).run(day)
    assert at_cap.errors == [] and [t.opened_at for t in at_cap.trades] == ["11:00:00"]
    probe = Harness(code, count_steps=True).probe_builder("build_pcs", spx=5000.0, minutes_to_close=300)
    assert probe.steps and probe.steps == Harness(code, count_steps=True).probe_builder(
        "build_pcs", spx=5000.0, minutes_to_close=300).steps
    assert Harness(code).probe_builder("build_pcs").steps is None
    with pytest.raises(ValueError):
        Harness(code, max_steps=-1)


# ---------------------------------------------------------------------------
# equivalence with the frozen scan form
# ---------------------------------------------------------------------------


class TableChain(BlackScholesChain):
    """A chain given row by row (``rows``: dicts, ``None`` entries allowed) with ``ctx.option`` quotes
    from ``quotes`` ({(strike, type): row}); spot, time and VIX are ignored."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list = []
        self.quotes: dict = {}

    def chain(self, spx, mtc, vix):
        return [None if r is None else dict(r) for r in self.rows]

    def quote(self, spx, mtc, vix, strike, option_type):
        q = self.quotes.get((strike, option_type))
        return None if q is None else dict(q)


class FixedEM(Harness):
    """``ctx.expected_move()`` returns ``em``."""

    em: Optional[float] = 20.0

    def py_expected_move(self):
        return self.em


def _strike_grid(rng: random.Random, spot: float) -> list[float]:
    """Listed strikes around ``spot``: one of several spacings, with gaps."""
    kind = rng.choice(["5", "1", "mixed", "irregular", "half", "25", "tiny"])
    lo, hi = spot - rng.choice([20, 60, 150, 300]), spot + rng.choice([20, 60, 150, 300])
    if kind == "tiny":
        return sorted(rng.sample(range(int(spot) - 30, int(spot) + 30, 5), rng.randint(0, 4)))
    if kind == "irregular":
        out, k = [], lo
        while k < hi:
            out.append(round(k))
            k += rng.choice([1, 2, 3, 5, 5, 5, 10, 15])
    elif kind == "mixed":   # 1-point strikes near the money, 5 further, 25 far out
        out = [k for k in range(int(lo) // 25 * 25, int(hi) + 25, 1)
               if (abs(k - spot) <= 15) or (abs(k - spot) <= 100 and k % 5 == 0) or k % 25 == 0]
    else:
        step = {"5": 5, "1": 1, "half": 2.5, "25": 25}[kind]
        start = int(lo // step) * step
        out = [start + i * step for i in range(int((hi - start) / step) + 1)]
        out = [int(k) if float(k).is_integer() else k for k in out]
    drop = rng.choice([0.0, 0.0, 0.05, 0.2])
    return [k for k in out if rng.random() >= drop]


def _random_chain(rng: random.Random, spot: float) -> tuple[list, dict]:
    """Rows (and ``ctx.option`` quotes) of a synthetic chain: see the module docstring."""
    rows: list = []
    quotes: dict = {}
    grids = {"put": _strike_grid(rng, spot)}
    grids["call"] = grids["put"] if rng.random() < 0.6 else _strike_grid(rng, spot)
    p_missing_mid = rng.choice([0.0, 0.0, 0.05, 0.3])
    p_missing_delta = rng.choice([0.0, 0.0, 0.05, 0.3])
    noise = rng.choice([0.0, 0.0, 0.1, 0.6])
    for side, grid in grids.items():
        for k in grid:
            otm = (spot - k) if side == "put" else (k - spot)
            base = max(0.0, 6.0 - 0.12 * otm) if otm > 0 else 6.0 - otm * 0.9
            mid = round(max(0.0, base + rng.uniform(-noise, noise)) / 0.05) * 0.05
            mid = round(mid, 2)
            delta = max(0.0, min(1.0, 0.5 - otm / 120.0 + rng.uniform(-noise, noise) / 10.0))
            delta = round(delta, rng.choice([2, 3, 6]))
            row = {"strike": k, "option_type": side, "mid": None if rng.random() < p_missing_mid else mid,
                   "bid": 0.0, "ask": 0.0, "delta": None if rng.random() < p_missing_delta else
                   (delta if side == "call" else -delta)}
            rows.append(row)
            if rng.random() < 0.03:   # a duplicated row of the same strike, quoted differently
                dup = dict(row, mid=round(max(0.0, mid + rng.choice([-0.1, 0.05, 0.3])), 2))
                rows.append(dup)
            if rng.random() > 0.04:   # ctx.option can miss a strike the chain lists
                quotes.setdefault((k, side), dict(row))
    if rng.random() < 0.5:
        rng.shuffle(rows)
    else:
        rows.sort(key=lambda r: (r["strike"], r["option_type"]))
    if rng.random() < 0.1:
        rows.insert(rng.randrange(len(rows) + 1), None)
    if rng.random() < 0.1:
        rows.insert(rng.randrange(len(rows) + 1), {"strike": None, "option_type": "put", "mid": 1.0,
                                                   "bid": 0.0, "ask": 0.0, "delta": -0.2})
    return rows, quotes


def _old_helpers() -> str:
    text = _reference("scan_helpers.star")
    for name in ("_near", "_ladder", "_wing"):
        text = re.sub(r"\b%s\(" % name, "_old%s(" % name, text)
    return text.replace("def _mid(", "def _old_mid(")


def _renamed(helper: str, name: str, new: str) -> str:
    return re.sub(r"\b%s\(" % name, "%s(" % new, helper)


#: Every non-empty subset of the wing methods, as the generator can emit ``_rungs`` for them.
_SUBSETS = [set(c) for n in (1, 2, 3) for c in itertools.combinations(("WIDTH", "DELTA", "PREMIUM"), n)]


def _tag(methods: set) -> str:
    return "".join(sorted(methods))


_CHECKS = """
def check(ctx, side, xs, ladders):
    rows = _side(ctx, side)
    bad = []
    for x in xs:
        a = _old_near(ctx, side, x)
        b = _nearest(ctx, rows, side, x)
        if a != b:
            bad.append(["near", side, x, a, b])
    for le in ladders:
        a = _old_ladder(ctx, side, le[0], le[1])
        b = [rows[j].strike for j in _ladder(ctx, rows, side, le[0], le[1])]
        if a != b:
            bad.append(["ladder", side, le, a, b])
    return bad

def check_rungs(ctx, side, spx, e, wings):
    # every _rungs variant that carries the wing's method = the old ladder priced with the old wings
    bad = []
    for w in wings:
        old = []
        for k in _old_ladder(ctx, side, spx, e):
            q = _old_wing(ctx, side, k, w[0], w[1], w[2])
            m = [_old_mid(ctx, k, side), _old_mid(ctx, q, side)]
            if None not in m:
                old.append([k, m[0] - m[1], q])
        for name, f in RUNGS.items():
            if w[0] in name:
                new = f(ctx, side, spx, e, w[0], w[1], w[2])
                if new != old:
                    bad.append(["rungs " + name, side, spx, e, w, old, new])
    return bad
"""


def _lab() -> Harness:
    """A harness over a :class:`TableChain` with the frozen scan helpers (``_old_*``), ``SIDE_HELPER`` and
    every ``_rungs`` variant the generator can emit (one per subset of the wing methods)."""
    parts = [WINDOW, _old_helpers(), SIDE_HELPER]
    rungs = []
    for methods in _SUBSETS:
        name = "_rungs_" + _tag(methods)
        parts.append(_renamed(rungs_helper(methods), "_rungs", name))
        rungs.append('"%s": %s' % (name, name))
    parts.append(_CHECKS)
    parts.append("RUNGS = {%s}\n" % ", ".join(rungs))
    return FixedEM("\n\n".join(parts), chain=TableChain())


def _prices(rng: random.Random, strikes: list) -> list[float]:
    """Prices on strikes, exactly between neighbours (a tie), just off them, and outside the listing."""
    xs = [rng.uniform(4800.0, 5200.0) for _ in range(4)] + [4000.0, 6000.0]
    ks = sorted({k for k in strikes if k is not None})
    for _ in range(6):
        if len(ks) >= 2:
            i = rng.randrange(len(ks) - 1)
            xs += [(ks[i] + ks[i + 1]) / 2.0, ks[i] + 1e-7, ks[i + 1] - 1e-7, float(ks[i])]
    if ks:
        xs += [float(ks[0]), float(ks[-1]), ks[0] - 0.5, ks[-1] + 0.5]
    return xs


def _wings(rng: random.Random) -> list[list]:
    """``[method, value, cap]`` per wing: every method, caps from none to past the listed range (0: no
    strike is close enough), widths from 0 (the nearest strike beyond) up."""
    caps = [None, None, None, 0.0, 2.0, 5.0, 10.0, 17.5, 30.0, 120.0, 1000.0]
    out = []
    for _ in range(3):
        out.append(["WIDTH", rng.choice([0.0, 1.0, 2.5, 3.0, 5.0, 7.5, 10.0, 12.0, 25.0, 50.0]), rng.choice(caps)])
        out.append(["PREMIUM", rng.choice([0.05, 0.1, 0.3, 0.5, 1.0, 2.0, 3.0]), rng.choice(caps)])
        out.append(["DELTA", rng.choice([0.01, 0.03, 0.05, 0.1, 0.2, 0.35]), rng.choice(caps)])
    return out


#: Random chains per run (each checked on both sides): about 0.7 s each. The suite runs 100; the
#: equivalence was established on 3,000 (STEP_BUDGET_CHAINS=1500 under STEP_BUDGET_SEED 20261223
#: and 4242). Run that many again after touching the search.
CHAINS = int(os.environ.get("STEP_BUDGET_CHAINS", "100"))
SEED = int(os.environ.get("STEP_BUDGET_SEED", "20261223"))


def test_the_linear_helpers_pick_what_the_scans_picked_on_random_chains():
    """``_nearest`` = ``_near``, the ``_ladder`` strikes = the old ``_ladder``, and every ``_rungs`` variant =
    the old ladder priced with the old ``_wing`` (strike, credit and wing of every candidate) for every
    method and cap, on :data:`CHAINS` random chains per side and runs from the money out to every length
    (none, a few strikes, the far end)."""
    lab = _lab()
    rng = random.Random(SEED)
    checked = 0
    for trial in range(CHAINS):
        spot = rng.uniform(4950.0, 5050.0)
        rows, quotes = _random_chain(rng, spot)
        lab.chain_model.rows, lab.chain_model.quotes = rows, quotes
        for side in ("put", "call"):
            listed = [r["strike"] for r in rows if r is not None and r["option_type"] == side and r["strike"] is not None]
            ladders = [[rng.uniform(spot - 8, spot + 8), rng.choice([0.0, 3.0, 12.5, 25.0, 40.0, 75.0, 400.0])]
                       for _ in range(3)] + [[spot, 1e4], [4000.0, 20.0]]
            lab._module["_ARGS"] = [side, _prices(rng, listed), ladders]
            bad = lab.evaluate("check(ctx, _ARGS[0], _ARGS[1], _ARGS[2])")
            assert bad == [], (trial, side, bad[:3], rows)
            for spx, e in ladders[:2] + [ladders[rng.choice([2, 3])]]:
                lab._module["_ARGS"] = [side, spx, e, _wings(rng)]
                bad = lab.evaluate("check_rungs(ctx, _ARGS[0], _ARGS[1], _ARGS[2], _ARGS[3])")
                assert bad == [], (trial, side, bad[:2], rows)
            checked += 1
    assert checked == 2 * CHAINS


def test_the_window_handles_its_edges():
    """Targeted ``_rungs`` cases against the old ladder and wings: a wing exactly at the cap (kept) and just
    past it (not), a cap below the strike spacing (no wing), rows listing the short's strike twice, equal
    gaps (the nearer wing), a gap that falls again past a plateau, missing deltas / mids at the best
    row, a width of 0 (the nearest strike beyond), and a run reaching the end of the listing."""
    lab = _lab()
    strikes = list(range(4900, 5105, 5))
    for side in ("put", "call"):
        rows = []
        for k in strikes:
            otm = (5000 - k) if side == "put" else (k - 5000)
            mid = round(max(0.05, 6.0 - 0.1 * otm) if otm > 0 else 6.0 - 0.9 * otm, 2)
            delta = round(max(0.0, min(1.0, 0.5 - otm / 120.0)), 3)
            if 40 <= otm <= 55:          # a plateau of equal gaps, then a fall again further out
                mid, delta = 1.0, 0.1
            if otm == 75:
                mid, delta = 0.3, 0.04
            rows.append({"strike": k, "option_type": side, "mid": mid, "bid": 0.0, "ask": 0.0,
                         "delta": delta if side == "call" else -delta})
        rows.append(dict(rows[len(rows) // 2]))                                       # the money listed twice
        rows.append(dict(rows[len(rows) // 3], mid=None, delta=None))                # a duplicate without quotes
        holes = [r for r in rows if r["strike"] in (4935, 5065)]
        for r in holes:
            r["mid"] = r["delta"] = None
        lab.chain_model.rows = rows
        lab.chain_model.quotes = {(r["strike"], r["option_type"]): dict(r) for r in rows if r["mid"] is not None}
        wings = [[m, v, c] for m, v in (("WIDTH", 0.0), ("WIDTH", 5.0), ("WIDTH", 12.5), ("PREMIUM", 1.0),
                                        ("PREMIUM", 0.3), ("DELTA", 0.1), ("DELTA", 0.04), ("PREMIUM", 9.0))
                 for c in (None, 0.0, 4.0, 5.0, 10.0, 25.0, 75.0, 75.0 + 1e-10, 74.999999)]
        for spx, e in ((5000.0, 0.0), (5000.0, 20.0), (5002.5, 47.5), (5000.0, 1e4)):
            lab._module["_ARGS"] = [side, spx, e, wings]
            bad = lab.evaluate("check_rungs(ctx, _ARGS[0], _ARGS[1], _ARGS[2], _ARGS[3])")
            assert bad == [], (side, spx, e, bad[:2])


@pytest.mark.parametrize("case", sorted(p.stem for p in REFERENCE.glob("*.star") if p.stem != "scan_helpers"))
def test_breakevens_builders_return_what_the_scan_form_returned(case):
    """The frozen scan-form builder and the generated one return the same legs and price (or both
    None) on random chains, with expected moves from 0 to beyond the listed strikes."""
    old_code = _reference(case + ".star")
    params = json.loads(re.search(r"(?m)^# params: (.*)$", old_code).group(1))
    new_code = generate_strategy_code("ref", params)
    builder = next(d for d in _defs(new_code) if d.startswith("build_"))
    assert "_rungs" in new_code and "def _near(" not in new_code and "def _wing(" not in new_code
    old, new = FixedEM(old_code, chain=TableChain()), FixedEM(new_code, chain=TableChain())
    rng = random.Random(zlib.crc32(case.encode()))
    differ = 0
    for trial in range(250):
        spot = rng.uniform(4960.0, 5040.0)
        rows, quotes = _random_chain(rng, spot)
        em = rng.choice([0.0, 4.0, 11.0, 18.5, 30.0, 55.0, 2000.0, None])
        for h in (old, new):
            h.chain_model.rows, h.chain_model.quotes, h.em = rows, quotes, em
        a = old.probe_builder(builder, spx=spot)
        b = new.probe_builder(builder, spx=spot)
        assert (a.returned_none, a.legs, a.price, a.effect, a.error) == (
            b.returned_none, b.legs, b.price, b.effect, b.error), (case, trial, em, a, b)
        differ += not a.returned_none
    assert differ > 50   # most chains price an entry


def _pair_loops() -> str:
    """``window_pick`` (the generated builder's pair scoring) and ``full_pick`` (the scan form's put x call loop,
    frozen in ``ic_width.star``), both of ``(spx, e, cp, cc)``: ``[put item 2, call item 2, best]`` of the pair
    kept, or None. The frozen loop kept the strikes only; it is given the same two picks of the third item."""
    head = "    best = None\n"
    tail = "    if short_put == None or short_call == None:\n        return None\n"
    new = _canonical("zero_dte_breakeven_ic")
    new = new[new.index("def build_ic("):]
    old = _reference("ic_width.star")
    old = old[old.index("def build_ic("):]
    window = new[new.index(head):new.index(tail) + len(tail)]
    full = old[old.index(head):old.index(tail) + len(tail)]
    assert "    for a in cp:\n        for b in cc:\n" in full and "    lo = [" in window
    keep = "                short_call = b[0]\n"
    assert full.count(keep) == 1
    full = full.replace(keep, keep + "                long_put = a[2]\n                long_call = b[2]\n")
    return "\n\n".join("def %s(ctx, spx, e, cp, cc):\n    short_put = None\n    short_call = None\n%s"
                       "    return [long_put, long_call, best]\n" % (name, body)
                       for name, body in (("window_pick", window), ("full_pick", full)))


_PAIR_CHECK = """
def check_pairs(ctx, trials):
    bad = []
    for t in trials:
        a = full_pick(ctx, t[0], t[1], t[2], t[3])
        b = window_pick(ctx, t[0], t[1], t[2], t[3])
        if a != b:
            bad.append([t, a, b])
    return bad
"""


def _pair_case(rng: random.Random) -> list:
    """``[spx, e, cp, cc]``: candidate lists as ``_rungs`` returns them (``[strike, credit, tag]``, calls by
    strike), with credits of one of several kinds (see the test)."""
    kind = rng.choice(["priced", "priced", "ties", "near", "wild", "tiny", "short", "short"])
    step = rng.choice([1.0, 2.5, 5.0])
    grid = kind in ("ties", "near", "short")
    spx = round(rng.uniform(4900.0, 7900.0) * (4 if grid else 1)) / (4.0 if grid else 1.0)
    money = round(spx / step) * step
    counts = {"tiny": [rng.randint(0, 2), rng.randint(0, 2)], "short": [rng.randint(1, 8), rng.randint(1, 8)]}.get(
        kind, [rng.randint(1, 40), rng.randint(1, 40)])
    e = max(counts[0] - 3, 0) * step * rng.uniform(0.6, 1.3)
    if kind == "short":   # the move and the runs unrelated: the pick anywhere in them
        e = rng.uniform(0.0, 8.0 * step)
    if grid:
        e = round(e * 4) / 4.0
    if rng.random() < 0.1:
        e = 0.0
    lists = []
    for side, n in zip(("put", "call"), counts):
        sign = -1 if side == "put" else 1
        start = money + (sign * -2 * step if rng.random() < 0.15 else 0.0)   # a few puts above calls
        out = []
        for i in range(n):
            k = start + sign * i * step
            if kind == "wild":
                credit = rng.uniform(-20.0, 60.0)
            else:
                credit = max(0.05, round(rng.uniform(2.0, 40.0) * 0.93 ** i / 0.05) * 0.05)
                if grid:
                    credit = rng.choice([0.05, 0.1, 0.15, 0.25, 0.5, 1.0, 2.5] + ([3.0, 5.0, 8.0] if kind == "short" else []))
                if kind == "near":
                    credit += i * 4e-10
            out.append([k, credit, "%s%d" % (side[0], i)])
            if rng.random() < 0.05:   # the strike listed twice, priced differently
                out.append([k, credit + rng.choice([-0.05, 0.1]), "%s%d'" % (side[0], i)])
        lists.append(out)
    cp, cc = lists
    if rng.random() < 0.15:
        rng.shuffle(cp)   # the window does not need the puts in order
    cc.sort(key=lambda r: r[0])
    return [spx, e, cp, cc]


#: Random candidate lists for the pair window check (a few seconds per 1,000).
PAIR_TRIALS = int(os.environ.get("STEP_BUDGET_PAIRS", "3000"))


def test_the_pair_window_picks_what_the_full_scoring_picked():
    """The generated builder's windowed pair scoring and the full put x call loop of the scan form keep the
    same pair, with the same score, on :data:`PAIR_TRIALS` random candidate lists: priced credits falling
    from the money, arbitrary ones (negative, flat, large), exact ties (strikes, spot, the move and the
    credits on a grid: the first pair from the money must win), near ties (credits 4e-10 apart, a chain of
    scores inside ``ctx.cmp``'s tolerance), strikes listed twice, puts above calls, puts out of order, and
    empty or one-item lists."""
    lab = Harness(WINDOW + _pair_loops() + _PAIR_CHECK)
    rng = random.Random(SEED)
    trials = [_pair_case(rng) for _ in range(PAIR_TRIALS)]
    lab._module["_ARGS"] = trials
    bad = lab.evaluate("check_pairs(ctx, _ARGS)")
    assert bad == [], bad[:2]
    # the cases the check is for: ties at the least score, and scores inside the tolerance of it
    def scores(t):
        spx, e, cp, cc = t
        return [abs(spx - a[0] + (a[1] + b[1]) - e) + abs(b[0] - spx + (a[1] + b[1]) - e)
                for a in cp for b in cc if a[0] <= b[0]]
    ties = near = 0
    for t in trials:
        g = scores(t)
        if g:
            m = min(g)
            ties += sum(1 for x in g if x == m) > 1
            near += any(0 < x - m <= 1e-9 for x in g)
    assert ties > PAIR_TRIALS // 20 and near > PAIR_TRIALS // 100, (ties, near)


#: A definition near the code size limit (``test_starlark_gen``'s ``bundled/ema_em``): the bundled EMA
#: crossover seeds (about 7.1 KB, growing by about 6 bytes a market day), a BREAKEVENS ic, the ITM % stop and
#: a VIX cap. On the data through 2026-12-22 its code with comments takes 25,482 bytes with the pair window,
#: over the 24,576 limit (24,475 with the loop that scored every pair, which a fallback used to give it), and
#: 21,365 in compact form.
NEAR_LIMIT_BE = {"signal_type": "trend", "STRUCTURE": "ic", "EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 40,
                 "EMA_CROSS_THRESHOLD_PCT": 0.05, "EMA_CROSS_DIRECTION": "ABOVE", "SHORT_EM_PCT": 100,
                 "SHORT_EM_RULE": "BREAKEVENS", "ITM_STOP_PCT": 1.5, "VIX_MAX": 30}

#: The band around it: NEAR_LIMIT_BE with one more exit or gate, as a short_strangle, at SHORT_EM_PCT 200 /
#: 300 or without a VIX cap (where scoring every pair cost most), and dual-range ORBs with two different
#: two-sided builders (two pair windows) next to bundled data.
_DUAL_BE = {"signal_type": "orb_dual_side", "STRUCTURE": "ic", "LOWER_STRUCTURE": "ic",
            "UPPER_STRUCTURE": "short_strangle", "SHORT_EM_RULE": "BREAKEVENS", "SHORT_EM_PCT": 100}
NEAR_LIMIT_BAND = {
    "near": NEAR_LIMIT_BE,
    "near + target / stop": dict(NEAR_LIMIT_BE, PROFIT_TARGET_PCT=50, STOP_LOSS_PCT=200),
    "near + delta stop": dict(NEAR_LIMIT_BE, SHORT_DELTA_STOP=0.4),
    "near + trailing stop": dict(NEAR_LIMIT_BE, EXIT_METHOD="trailing_stop", TRAIL_PCT=20),
    "near + events": dict(NEAR_LIMIT_BE, FOMC_AVOIDANCE_DAYS=1, CPI_AVOIDANCE_DAYS=1),
    "near + IV rank": dict(NEAR_LIMIT_BE, IV_RANK_MAX=50),
    "near + premium bounds": dict(NEAR_LIMIT_BE, PREMIUM_MIN=0.5, PREMIUM_MAX=5),
    "near strangle": dict(NEAR_LIMIT_BE, STRUCTURE="short_strangle"),
    "near SHORT_EM_PCT 200": dict(NEAR_LIMIT_BE, SHORT_EM_PCT=200),
    "near SHORT_EM_PCT 300, no VIX cap": {k: v for k, v in dict(NEAR_LIMIT_BE, SHORT_EM_PCT=300).items()
                                          if k != "VIX_MAX"},
    "near DELTA / PREMIUM wings": dict(NEAR_LIMIT_BE, LONG_PUT_METHOD="DELTA", LONG_PUT_VALUE=0.05,
                                       LONG_CALL_METHOD="PREMIUM", LONG_CALL_VALUE=0.3),
    "near DELTA / WIDTH wings": dict(NEAR_LIMIT_BE, LONG_PUT_METHOD="DELTA", LONG_PUT_VALUE=0.05,
                                     LONG_CALL_METHOD="WIDTH", LONG_CALL_VALUE=10.0),
    "dual + SMA": dict(_DUAL_BE, DAILY_SMA_DAYS=200, DAILY_SMA_MODE="ABOVE"),
    "dual + SMA + target / stop": dict(_DUAL_BE, DAILY_SMA_DAYS=200, DAILY_SMA_MODE="ABOVE", PROFIT_TARGET_PCT=50,
                                       STOP_LOSS_PCT=200, EXIT_METHOD="trailing_stop", TRAIL_PCT=20),
    "dual + SMA + IV rank + events": dict(_DUAL_BE, DAILY_SMA_DAYS=200, DAILY_SMA_MODE="ABOVE", IV_RANK_MAX=50,
                                          FOMC_AVOIDANCE_DAYS=1, CPI_AVOIDANCE_DAYS=1, NFP_AVOIDANCE_DAYS=1),
    "dual + EMA crossover": dict(_DUAL_BE, EMA_CROSS_FAST=20, EMA_CROSS_SLOW=40, EMA_CROSS_DIRECTION="ABOVE"),
}

#: The put x call loop the pair window replaced (it scored every pair), as a builder carried it.
_FULL_LOOP = ("    for a in cp:\n        for b in cc:\n            if a[0] > b[0]:\n                continue\n"
              "            c = a[1] + b[1]\n            dp = spx - a[0] + c - e\n")


def _full_pair_form(code: str) -> tuple[str, int]:
    """``(code, windows)``: ``code`` (with comments) with each of its pair windows replaced by the loop that scored
    every pair, the form the generator gave before the window, and the number replaced."""
    window = "".join("    %s\n" % ln for ln in PAIR_WINDOW) + "            dp = z + c - e\n"
    tighten = "                if g + 1e-6 < t:\n                    t = g + 1e-6\n"
    n = code.count(window)
    assert code.count(tighten) == n and code.count(PAIR_WINDOW_MARK) == n
    return code.replace(window, _FULL_LOOP).replace(tighten, ""), n


def _scores_every_pair(code: str) -> bool:
    return re.search(r"(?m)^( *)for a in cp:\n\1 +for b in cc:", code) is not None


def _limit_size(code: str, strategy_id: str) -> int:
    """The size the generator holds against the limit (the id counted at its widest)."""
    import backend.starlark_gen as gen

    return len(code.encode("utf-8")) + gen._HEADER_ID_MAX - len(gen._header_id(strategy_id))


def _no_clock(code: str) -> str:
    return re.sub(r"(?m)^# Generated: .*$", "", code)


def test_a_definition_the_pair_window_would_push_over_the_size_limit_keeps_it_in_compact_form(monkeypatch):
    """The pair window costs about 1 KB a two-sided builder. Code with it that is over the size limit is
    generated in compact form (``compact_code``: no comments inside its functions, indents halved), never with
    the put x call loop that scored every pair: the same program, so the same legs, price and steps at every
    market state. One over the limit in compact form too is refused with the compact size. The limit is set
    from the definition's own sizes, so this holds whatever the bundled data adds."""
    import backend.starlark_gen as gen

    sid = "y" * 64
    monkeypatch.setattr(gen, "MAX_CODE_BYTES", 10 ** 6)
    commented = generate_strategy_code(sid, NEAR_LIMIT_BE)
    size = _limit_size(commented, sid)
    assert PAIR_WINDOW_MARK in commented and gen.COMPACT_NOTE not in commented
    monkeypatch.setattr(gen, "MAX_CODE_BYTES", size - 1)
    code = generate_strategy_code(sid, NEAR_LIMIT_BE)
    small = _limit_size(code, sid)
    assert _no_clock(code) == _no_clock(gen.compact_code(commented)) and gen.COMPACT_NOTE in code
    assert PAIR_WINDOW_MARK in code and not _scores_every_pair(code) and small < size - 3000, (size, small)
    assert small < _limit_size(_full_pair_form(commented)[0], sid) - 1000
    plain, compact = (Harness(c, chain=TradingTimeChain(strikes_each_side=FULL_CHAIN_STRIKES_EACH_SIDE),
                              count_steps=True) for c in (commented, code))
    for spx in MARKET_SPOTS:
        for mtc, vix in MARKET_STATES:
            a = plain.probe_builder("build_ic", spx=spx, minutes_to_close=mtc, vix=vix)
            b = compact.probe_builder("build_ic", spx=spx, minutes_to_close=mtc, vix=vix)
            assert a.legs and (a.legs, a.price, a.steps) == (b.legs, b.price, b.steps), (spx, mtc, vix, a, b)
    monkeypatch.setattr(gen, "MAX_CODE_BYTES", small)
    assert _no_clock(generate_strategy_code(sid, NEAR_LIMIT_BE)) == _no_clock(code)
    monkeypatch.setattr(gen, "MAX_CODE_BYTES", small - 1)
    with pytest.raises(ValueError, match=r"exceeds the 24KB limit \(%d bytes\), 1 bytes over" % small):
        generate_strategy_code(sid, NEAR_LIMIT_BE)
    # code without the pair window keeps its comments and its size check: over the limit is refused
    plain_def = {k: v for k, v in NEAR_LIMIT_BE.items() if k not in ("SHORT_EM_RULE", "SHORT_EM_PCT")}
    monkeypatch.setattr(gen, "MAX_CODE_BYTES", 10 ** 6)
    other = generate_strategy_code(sid, plain_def)
    monkeypatch.setattr(gen, "MAX_CODE_BYTES", _limit_size(other, sid) - 1)
    with pytest.raises(ValueError, match="exceeds the 24KB limit"):
        generate_strategy_code(sid, plain_def)


def _band_codes() -> list[tuple[str, str]]:
    """``(name, code with comments)`` of every canonical strategy and of :data:`NEAR_LIMIT_BAND`, generated
    without the size limit."""
    import backend.starlark_gen as gen
    from backend.main import canonicalise_params

    data = json.loads((Path(__file__).resolve().parents[1] / "samples" / "strategies_import.json")
                      .read_text(encoding="utf-8"))
    defs = [(e["strategy_id"], canonicalise_params({**e["parameters"], "signal_type": e["signal_type"]}))
            for e in data["strategies"]]
    defs += sorted(NEAR_LIMIT_BAND.items())
    keep = gen.MAX_CODE_BYTES
    gen.MAX_CODE_BYTES = 10 ** 6
    try:
        return [(name, generate_strategy_code("y" * 64, d)) for name, d in defs]
    finally:
        gen.MAX_CODE_BYTES = keep


def test_no_definition_in_the_band_scores_every_pair_and_compact_form_always_fits_where_that_did(monkeypatch):
    """Over every canonical strategy and the near-limit band: no code scores every put x call pair, whatever
    the limit, and each one with pair windows (one or two) takes fewer bytes in compact form than with comments
    and the loop that scored every pair, so every definition that fitted with that loop fits with the window."""
    import backend.starlark_gen as gen

    windows = {}
    for name, code in _band_codes():
        assert not _scores_every_pair(code), name
        full, n = _full_pair_form(code)
        windows[name] = n
        if n:
            assert _limit_size(gen.compact_code(code), "y" * 64) < _limit_size(full, "y" * 64), name
    assert windows["zero_dte_breakeven_ic"] == 1 and max(windows.values()) == 2, windows
    # at the real limit: the window (with comments or compact), or a refusal, never the loop
    for name, d in sorted(NEAR_LIMIT_BAND.items()):
        try:
            code = generate_strategy_code("y" * 64, d)
        except ValueError as exc:
            assert "exceeds the 24KB limit" in str(exc), (name, exc)
            continue
        assert PAIR_WINDOW_MARK in code and not _scores_every_pair(code), name


def _function_sizes(code: str) -> dict[str, int]:
    """Bytes of each top-level function of ``code``, its def line to its last line."""
    lines = code.split("\n")
    return {n.name: len("\n".join(lines[n.lineno - 1:n.end_lineno]).encode("utf-8"))
            for n in ast.parse(code).body if isinstance(n, ast.FunctionDef)}


#: The functions every program with a two-sided BREAKEVENS builder holds whatever its other settings: the
#: search's helpers, and (two windows: only the dual-range ORB, both sides on) the dual entry's tracking.
_BE_FUNCTIONS = ("_strike", "_side", "_at", "_nearest", "_ladder", "_rungs")
_DUAL_FUNCTIONS = ("_track", "_candle", "_count")

#: Wing settings of a two-sided BREAKEVENS builder: every method on each side, a cap, the percent width.
_TWO_SIDED_WINGS = [
    {"STRUCTURE": "short_strangle"},
    {"STRUCTURE": "short_strangle", "STRANGLE_LONG_METHOD": "DELTA", "STRANGLE_LONG_VALUE": 0.05},
    {"STRUCTURE": "short_strangle", "STRANGLE_LONG_METHOD": "PREMIUM", "STRANGLE_LONG_VALUE": 0.2},
    {"STRUCTURE": "ic"},
    {"STRUCTURE": "ic", "SPREAD_WIDTH_PCT": 0.1},
    {"STRUCTURE": "ic", "MAX_SPREAD_WIDTH": 30},
] + [{"STRUCTURE": "ic", "LONG_PUT_METHOD": a, "LONG_PUT_VALUE": va, "LONG_CALL_METHOD": b, "LONG_CALL_VALUE": vb}
     for (a, va), (b, vb) in itertools.product((("WIDTH", 10.0), ("DELTA", 0.05), ("PREMIUM", 0.3)), repeat=2)]


def test_the_compact_form_has_room_for_the_pair_windows_whatever_else_the_definition_holds():
    """Why compact form always fits where the loop that scored every pair fitted: compacting saves bytes on
    every line inside a function and never adds any but its header note, and the functions every program with
    pair windows holds save, on their own, more than the windows and the note add. One window: the search's
    helpers and the builder. Two (only the dual-range ORB, both sides on, with two different two-sided
    builders: at most two windows, one per structure): those, the second builder and the dual entry's
    tracking. Checked for every wing setup on the smallest definitions that carry them (an entry at a fixed
    time; the dual-range ORB's defaults)."""
    import backend.starlark_gen as gen

    def saved(code, names):
        a, b = _function_sizes(code), _function_sizes(gen.compact_code(code))
        assert all(b[n] <= a[n] for n in a) and len(gen.compact_code(code)) < len(code)
        return sum(a[n] - b[n] for n in names)

    note = len(gen.COMPACT_NOTE.encode("utf-8")) + 1
    margins = {}
    for wings in _TWO_SIDED_WINGS:
        code = generate_strategy_code("y", {"signal_type": "time", "SHORT_EM_RULE": "BREAKEVENS",
                                            "SHORT_EM_PCT": 100, **wings})
        full, n = _full_pair_form(code)
        assert n == 1, wings
        added = len(code.encode("utf-8")) - len(full.encode("utf-8"))
        margins[str(wings)] = saved(code, _BE_FUNCTIONS + ("build_" + wings["STRUCTURE"],)) - added - note
    for lower, upper in itertools.permutations([w for w in _TWO_SIDED_WINGS if "LONG_PUT_METHOD" not in w
                                                or w["LONG_PUT_METHOD"] == w["LONG_CALL_METHOD"]], 2):
        if lower["STRUCTURE"] == upper["STRUCTURE"]:
            continue   # one STRUCTURE: the same builder for both sides
        d = {"signal_type": "orb_dual_side", "SHORT_EM_RULE": "BREAKEVENS", "SHORT_EM_PCT": 100,
             **{k: v for k, v in lower.items() if k != "STRUCTURE"}, **{k: v for k, v in upper.items()
                                                                       if k != "STRUCTURE"},
             "STRUCTURE": lower["STRUCTURE"], "LOWER_STRUCTURE": lower["STRUCTURE"],
             "UPPER_STRUCTURE": upper["STRUCTURE"]}
        code = generate_strategy_code("y", d)
        full, n = _full_pair_form(code)
        if n < 2:
            continue   # the two builders came out the same (one builder opens both sides)
        added = len(code.encode("utf-8")) - len(full.encode("utf-8"))
        names = _BE_FUNCTIONS + _DUAL_FUNCTIONS + ("build_ic", "build_short_strangle")
        margins["dual %s / %s" % (lower, upper)] = saved(code, names) - added - note
    assert sum(1 for k in margins if k.startswith("dual")) >= 4, margins
    assert min(margins.values()) > 0, sorted(margins.items(), key=lambda kv: kv[1])[:3]


@pytest.mark.parametrize("case", sorted(p.stem for p in REFERENCE.glob("*.star") if p.stem != "scan_helpers"))
def test_the_compact_form_picks_and_costs_exactly_what_the_commented_form_does(case):
    """The same program: on the random chains of the scan-form differential and at every market state, the
    compact form of each reference definition returns the same legs, price, effect and error (or None), at the
    same step count, as its code with comments."""
    import backend.starlark_gen as gen

    params = json.loads(re.search(r"(?m)^# params: (.*)$", _reference(case + ".star")).group(1))
    code = generate_strategy_code("ref", params)
    small = gen.compact_code(code)
    assert gen.COMPACT_NOTE in small and len(small) < len(code)
    builder = next(d for d in _defs(code) if d.startswith("build_"))
    plain, compact = FixedEM(code, chain=TableChain(), count_steps=True), FixedEM(small, chain=TableChain(),
                                                                                    count_steps=True)
    rng = random.Random(zlib.crc32(case.encode()) + 1)
    priced = 0
    for trial in range(120):
        spot = rng.uniform(4960.0, 5040.0)
        rows, quotes = _random_chain(rng, spot)
        em = rng.choice([0.0, 4.0, 11.0, 18.5, 30.0, 55.0, 2000.0, None])
        for h in (plain, compact):
            h.chain_model.rows, h.chain_model.quotes, h.em = rows, quotes, em
        a, b = plain.probe_builder(builder, spx=spot), compact.probe_builder(builder, spx=spot)
        assert (a.returned_none, a.legs, a.price, a.effect, a.error, a.steps) == (
            b.returned_none, b.legs, b.price, b.effect, b.error, b.steps), (case, trial, em, a, b)
        priced += not a.returned_none
    assert priced > 25
    plain, compact = (Harness(c, chain=TradingTimeChain(strikes_each_side=FULL_CHAIN_STRIKES_EACH_SIDE),
                              count_steps=True) for c in (code, small))
    for spx in MARKET_SPOTS:
        for mtc, vix in MARKET_STATES:
            a = plain.probe_builder(builder, spx=spx, minutes_to_close=mtc, vix=vix)
            b = compact.probe_builder(builder, spx=spx, minutes_to_close=mtc, vix=vix)
            assert (a.legs, a.price, a.error, a.steps) == (b.legs, b.price, b.error, b.steps), (case, spx, vix, a, b)


@pytest.mark.parametrize("sid", ["zero_dte_breakeven_ic", "ccs_iv_rank_breakout", "orb_iron_condor",
                                 "sequential_theta_harvest"])
def test_a_compact_session_runs_exactly_as_the_commented_one(sid):
    """Over sessions with entries and exits, the compact form of a canonical strategy places the same orders and
    ends in the same state as its code with comments, with the same step count in every callback."""
    import backend.starlark_gen as gen

    code = _canonical(sid)
    days = [session("2025-04-22", [("09:30", 5000.0), ("10:40", 5030.0), ("13:00", 4960.0), ("16:00", 4990.0)],
                    vix=18.0),
            session("2025-04-23", [("09:30", 5000.0), ("10:05", 5045.0), ("16:00", 5060.0)], vix=22.0)]
    plain = Harness(code, count_steps=True).run(days)
    compact = Harness(gen.compact_code(code), count_steps=True).run(days)
    key = lambda r: ([(t.label, t.leg_tuples, t.fill_price, t.opened_at, t.exit_at, t.exit_reason)
                      for t in r.trades], r.events, r.errors, r.states,
                     [(s.callback, s.time, s.steps) for s in r.steps])
    assert key(compact) == key(plain) and plain.steps


def test_the_pair_window_comment_names_what_its_code_defines():
    """The window's one comment line ships in every windowed builder: the names in it are those its lines
    assign (y, lo, xt, ut, x, t), none it never defines (no u or v)."""
    comment, body = PAIR_WINDOW[0], "\n".join(PAIR_WINDOW[1:])
    assert comment.startswith("# ")
    names = set(re.findall(r"\b(?:y|lo|xt|ut|x|t|u|v)\b", comment))
    assert names == {"y", "lo", "xt", "ut", "x", "t"}, names
    for name in names:
        assert re.search(r"(?m)^ *%s = " % name, body), name


def test_breakevens_code_carries_only_the_linear_helpers_it_uses():
    """Per wing setup: ``_side`` / ``_at`` / ``_nearest`` / ``_ladder`` and one ``_rungs`` with the code of
    the wing methods in use only (one method: no dispatch on ``method``); no chain scan helper."""
    be = {"signal_type": "time", "SHORT_EM_RULE": "BREAKEVENS", "SHORT_EM_PCT": 100, "STRUCTURE": "ic"}
    cases = [  # extra params, the window code it carries, what it does not
        ({}, ["q.append([o.strike])"], ["q.pop()", "o.delta", 'method == "'], 0),
        ({"LONG_PUT_METHOD": "PREMIUM", "LONG_PUT_VALUE": 0.4, "LONG_CALL_METHOD": "DELTA",
          "LONG_CALL_VALUE": 0.05}, ["q.pop()", "o.delta == None", "o.mid == None"],
         ["q.append([o.strike])", 'method == "WIDTH"'], 1),
        ({"LONG_PUT_METHOD": "PREMIUM", "LONG_PUT_VALUE": 0.4}, ["q.pop()", "q.append([o.strike])"],
         ["o.delta"], 2),
        ({"LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.04, "LONG_CALL_METHOD": "DELTA", "LONG_CALL_VALUE": 0.04,
          "MAX_SPREAD_WIDTH": 30}, ["q.pop()", "o.delta == None"], ["o.mid == None", 'method == "'], 0),
    ]
    for extra, present, absent, dispatches in cases:
        code = generate_strategy_code("be", dict(be, **extra))
        defs = _defs(code)
        assert len(defs) == len(set(defs))
        for name in ("_strike", "_side", "_at", "_nearest", "_ladder", "_rungs"):
            assert name in defs, (extra, name)
        for name in ("_near", "_wing", "_mid", "_bounded_strike", "_wing_at", "_far"):
            assert name not in defs, (extra, name)
        rungs = code[code.index("def _rungs("):code.index("def build_ic(")]
        assert all(x in rungs for x in present) and not any(x in rungs for x in absent), (extra, rungs)
        assert rungs.count('if method == "') == dispatches, (extra, rungs)
        body = code[code.index("def build_ic("):]
        assert body.count("_rungs(ctx, ") == 2 and "_wing(" not in body and "option_chain" not in body
    # a winged straddle (ATM shorts) next to a BREAKEVENS builder keeps its one-scan _wing
    dual = generate_strategy_code("d", {"signal_type": "orb_dual_side", "STRUCTURE": "ic", "LOWER_STRUCTURE": "ic",
                                        "UPPER_STRUCTURE": "short_straddle", "SHORT_EM_PCT": 100,
                                        "SHORT_EM_RULE": "BREAKEVENS", "SPREAD_WIDTH": 10})
    defs = _defs(dual)
    assert {"_rungs", "_wing", "build_ic", "build_short_straddle"} <= set(defs) and "_near" not in defs
    assert len(defs) == len(set(defs))
    straddle = dual[dual.index("def build_short_straddle("):]
    assert "_wing(ctx, " in straddle and "_rungs" not in straddle


def test_breakevens_helpers_follow_the_wing_setup():
    names = lambda helpers: [n for h in helpers for n in _defs(h)]
    for methods in _SUBSETS:
        assert names(breakeven_helpers(methods)) == ["_strike", "_side", "_at", "_nearest", "_ladder", "_rungs"]
    assert breakeven_helpers(set()) == breakeven_helpers({"WIDTH"})
    sizes = {_tag(m): len(rungs_helper(m)) for m in _SUBSETS}
    # one method family: no dispatch, and the smallest helpers; every method: the largest
    assert max(sizes.values()) == sizes["DELTAPREMIUMWIDTH"]
    assert min(sizes.values()) in (sizes["DELTA"], sizes["PREMIUM"])


# ---------------------------------------------------------------------------
# the budget: every canonical strategy, a full-size chain
# ---------------------------------------------------------------------------

#: The chain the budget is measured on: 5-point strikes 1000 points either side of spot (401 strikes
#: per type, 802 rows), the order of a real 0DTE SPXW chain (the default model chain lists 121 per
#: type). A chain scan costs in proportion to the rows, so the numbers below hold for this size.
FULL_CHAIN_STRIKES_EACH_SIDE = 200

#: Market states every builder is also probed at, entry gates aside: (spot, minutes to the close,
#: VIX). The early high-VIX ones give the widest expected move (the longest BREAKEVENS ladders).
PROBES = [(5000.0, 385, 12.0), (5000.0, 330, 20.0), (4981.7, 385, 30.0), (5000.0, 385, 45.0),
          (5012.3, 200, 35.0), (4987.6, 60, 16.0)]

STEP_BUDGET = 200_000  # placed from the measurements; see the module docstring


def _full_chain() -> BlackScholesChain:
    return BlackScholesChain(strikes_each_side=FULL_CHAIN_STRIKES_EACH_SIDE)


def _canonical_ids() -> list[str]:
    data = json.loads((Path(__file__).resolve().parents[1] / "samples" / "strategies_import.json")
                      .read_text(encoding="utf-8"))
    return [s["strategy_id"] for s in data["strategies"]]


def worst_steps(sid: str, code: Optional[str] = None) -> tuple:
    """``(callback, builder)`` of canonical ``sid`` on the full-size chain: the costliest callback
    (a :class:`StepCount`) over the first session that trades in ``test_strategy_set``'s scenarios
    plus its BREAKEVENS off-strike days (both expected-move models), and the costliest builder call
    over those and :data:`PROBES`. ``code``: run that instead of the generated code."""
    import test_strategy_set as S

    entry = next(e for e in S.strategy_set() if e.where == "strategies_import.json:" + sid)
    flat = S.import_definition(entry.signal_type, entry.parameters)
    code = code or generate_strategy_code(sid, flat)
    every = S.scenarios(S.read_definition(sid, flat))
    runs = [sc for sc in every if sc.default_market and not sc.no_trades][:1]
    runs += [sc for sc in every if sc.name.startswith("em_off_strike_") and sc.chain_scale == 1.0]
    worst, builder = None, 0
    for sc in runs:
        run = Harness(code, chain=_full_chain(), expected_move=sc.em_model, count_steps=True).run([sc.build()])
        assert run.errors == [], (sid, sc.name, run.errors[:1])
        for s in run.steps:
            if s.callback.startswith("builder:"):
                builder = max(builder, s.steps)
            elif worst is None or s.steps > worst.steps:
                worst = s
    h = Harness(code, chain=_full_chain(), count_steps=True)
    for name in sorted(n for n in set(_defs(code)) if n.startswith("build_")):
        for spx, mtc, vix in PROBES:
            probe = h.probe_builder(name, spx=spx, minutes_to_close=mtc, vix=vix)
            assert probe.error is None, (sid, name, probe.error)
            builder = max(builder, probe.steps)
    return worst, builder


@pytest.mark.parametrize("sid", _canonical_ids())
def test_every_canonical_strategy_stays_inside_the_step_budget(sid):
    """No callback and no builder call of a canonical strategy comes near :data:`STEP_BUDGET` on the
    full-size chain (the refused strategy's scan form came to several times it)."""
    worst, builder = worst_steps(sid)
    assert worst is not None and builder > 0
    assert worst.steps < STEP_BUDGET and builder < STEP_BUDGET, (sid, worst, builder)


def test_the_refused_scan_form_is_far_over_the_budget_and_the_linear_search_far_under():
    """The frozen scan-form builder of ``zero_dte_breakeven_ic`` and the generated one sell the same legs at
    every probe; the first costs over twice the budget (as it did on the platform: refused), the second
    under half of it, and only the second's cost per chain row stays flat as the ladder grows."""
    old = Harness(_reference("ic_width.star"), chain=_full_chain(), count_steps=True)
    new = Harness(_canonical("zero_dte_breakeven_ic"), chain=_full_chain(), count_steps=True)
    for spx, mtc, vix in PROBES:
        a = old.probe_builder("build_ic", spx=spx, minutes_to_close=mtc, vix=vix)
        b = new.probe_builder("build_ic", spx=spx, minutes_to_close=mtc, vix=vix)
        assert a.legs and (a.legs, a.price) == (b.legs, b.price), (spx, mtc, vix, a, b)
        assert a.steps > 2 * STEP_BUDGET and b.steps < STEP_BUDGET // 2, (spx, mtc, vix, a.steps, b.steps)
    # steps per extra chain row (300 more strikes per type), at a narrow and at a wide expected move
    per_row = {}
    for name, code in (("old", _reference("ic_width.star")), ("new", _canonical("zero_dte_breakeven_ic"))):
        for vix in (12.0, 45.0):
            small, big = (Harness(code, chain=BlackScholesChain(strikes_each_side=n), count_steps=True)
                          .probe_builder("build_ic", spx=5000.0, minutes_to_close=385, vix=vix).steps
                          for n in (50, 200))
            per_row[name, vix] = (big - small) / 600.0
    # the linear search: about 40 (the two side reads), however long the ladder (measured 39.5 at both)
    assert per_row["new", 12.0] < 60 and abs(per_row["new", 45.0] - per_row["new", 12.0]) < 1, per_row
    # the scan form: a chain scan per candidate, so the cost per row grows with the ladder (672 / 1154)
    assert per_row["old", 12.0] > 10 * per_row["new", 12.0], per_row
    assert per_row["old", 45.0] > 1.5 * per_row["old", 12.0], per_row


# ---------------------------------------------------------------------------
# the budget: BREAKEVENS with DELTA / PREMIUM wings, uncapped and capped
# ---------------------------------------------------------------------------

#: The costliest callback of the 80 strategies that passed the live Validate: ``ccs_iv_rank_breakout`` on
#: the full-size chain over its ``test_strategy_set`` scenarios (its costliest builder call: 114,525).
LIVE_PASSED_STEPS = 115_228

#: SHORT_EM_RULE BREAKEVENS with DELTA / PREMIUM wings. No canonical strategy has them, but 39 canonical
#: strategies set MAX_SPREAD_WIDTH (34 at 300, the others 400 to 600) with PREMIUM wings: one setting
#: (SHORT_EM_RULE BREAKEVENS) away from this search.
BE_WING_SETUPS = {
    "ic DELTA 0.04 / PREMIUM 0.3": {"STRUCTURE": "ic", "LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.04,
                                    "LONG_CALL_METHOD": "PREMIUM", "LONG_CALL_VALUE": 0.3},
    "ic DELTA 0.15": {"STRUCTURE": "ic", "LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.15,
                      "LONG_CALL_METHOD": "DELTA", "LONG_CALL_VALUE": 0.15},
    "pcs DELTA 0.04": {"STRUCTURE": "pcs", "LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.04},
    "ccs PREMIUM 0.3": {"STRUCTURE": "ccs", "LONG_CALL_METHOD": "PREMIUM", "LONG_CALL_VALUE": 0.3},
    "short_strangle DELTA 0.05": {"STRUCTURE": "short_strangle", "STRANGLE_LONG_METHOD": "DELTA",
                                  "STRANGLE_LONG_VALUE": 0.05},
    "short_strangle PREMIUM 0.2": {"STRUCTURE": "short_strangle", "STRANGLE_LONG_METHOD": "PREMIUM",
                                   "STRANGLE_LONG_VALUE": 0.2},
}

#: The widest expected moves (the longest runs of candidates): early in the session at VIX 45 and 80.
HIGH_VIX_PROBES = [(5000.0, 385, 45.0), (5000.0, 385, 80.0), (4981.7, 300, 80.0)]


class TradingTimeChain(BlackScholesChain):
    """The chain priced in trading time (252 sessions of 390 minutes a year), as the market prices 0DTE.

    The default model prices in calendar minutes, so its ATM straddle (the harness' ``ctx.expected_move()``)
    is about 0.34% of spot at VIX 16 at 09:35. In trading time it is about 0.80% (the VIX's daily move,
    16 / sqrt(252) = 1.0%, times 0.8): the upper end of a real 0DTE SPX straddle at the open, and the level
    the platform's reference filters on (with VIX up 2) for a day priced for movement, so these probes err
    on the costly side. At 7,349: about 62 points at VIX 17, 110 at VIX 30, 165 at VIX 45 and 294 at VIX 80."""

    def theo(self, spx, strike, mtc, vix, option_type):
        minutes = max(float(mtc), self.min_minutes) * (365.0 * 24.0 * 60.0) / (252.0 * 390.0)
        return super().theo(spx, strike, minutes, vix, option_type)


def _market_spots() -> tuple[float, float]:
    """Today's SPX levels: the bundled data's last close and its highest close."""
    from backend.signals.market_data import spx_closes

    closes = spx_closes()
    return closes[-1][1], max(c for _, c in closes)


#: Today's market: the bundled SPX levels (7,349.16 at the 2026-12-21 close, 7,818.93 at the high of
#: 2026-10-06), so the expected move in points is about 1.5x the one at 5,000 and these probes follow the
#: data as it is refreshed. With :class:`TradingTimeChain`, at the open from VIX 12 to the bundled high of
#: about 80 (2020-03-16) and later in the session.
MARKET_SPOTS = _market_spots()
MARKET_STATES = [(385, 12.0), (385, 17.0), (385, 30.0), (385, 45.0), (385, 60.0), (385, 80.0), (200, 35.0),
                 (60, 16.0)]


def breakevens_cost(params: dict, states: Optional[list] = None) -> int:
    """The costliest builder call of a SHORT_EM_RULE BREAKEVENS definition on the full-size chain: at
    :data:`PROBES` and :data:`HIGH_VIX_PROBES` (spot 5,000, calendar time) and at :data:`MARKET_SPOTS` x
    ``states`` (default :data:`MARKET_STATES`) on the :class:`TradingTimeChain`."""
    code = generate_strategy_code("be", {"signal_type": "time", "SHORT_EM_RULE": "BREAKEVENS", **params})
    runs = [(_full_chain(), PROBES + HIGH_VIX_PROBES),
            (TradingTimeChain(strikes_each_side=FULL_CHAIN_STRIKES_EACH_SIDE),
             [(spx, mtc, vix) for spx in MARKET_SPOTS for mtc, vix in (states or MARKET_STATES)])]
    worst = 0
    for chain, probes in runs:
        h = Harness(code, chain=chain, count_steps=True)
        for name in sorted(n for n in set(_defs(code)) if n.startswith("build_")):
            for spx, mtc, vix in probes:
                probe = h.probe_builder(name, spx=spx, minutes_to_close=mtc, vix=vix)
                assert probe.error is None, (params, name, probe.error)
                worst = max(worst, probe.steps)
    return worst


@pytest.mark.parametrize("cap", [None, 300, 600], ids=["uncapped", "cap300", "cap600"])
@pytest.mark.parametrize("setup", sorted(BE_WING_SETUPS))
def test_breakevens_delta_and_premium_wings_stay_inside_the_budget(setup, cap):
    """At SHORT_EM_PCT 100 every DELTA / PREMIUM setup, uncapped or under a canonical cap, costs less than
    the costliest strategy that passed live (measured: 40,774 to 107,702, the most at VIX 80 at 7,819 in
    trading time, a 312-point move; at spot 5,000 in calendar time at most about 77,000). The margin is the
    chain's: these figures are on 5-point strikes, 401 per type, without skew. With a put skew of 0.02 the
    costliest setup measures 117,694 (just over the line; ``ccs_iv_rank_breakout``'s builder: 114,196 on both),
    and on 601 strikes per type 135,244 (where that builder costs 171,496). The walk this
    replaced went out to the cap from every candidate (at 5,000): 189,814 to 406,956 at cap 600, 97,801 to
    237,756 at cap 300 and 48,509 to 125,830 uncapped (``_far``); scoring every put x call pair, the
    two-sided ones cost about 317,000 to 366,000 at VIX 80 at today's level."""
    params = dict(BE_WING_SETUPS[setup], SHORT_EM_PCT=100)
    if cap is not None:
        params["MAX_SPREAD_WIDTH"] = cap
    worst = breakevens_cost(params)
    assert worst < LIVE_PASSED_STEPS < STEP_BUDGET, (setup, cap, worst)


#: SHORT_EM_RULE BREAKEVENS with WIDTH wings: as wide as the catalog allows (LONG_<side>_VALUE up to 600
#: points), and WIDTH on one side with DELTA on the other (``_rungs`` then carries both and dispatches on the
#: method). The canonical ``zero_dte_breakeven_ic`` covers the narrow (5-point) WIDTH wing.
BE_WIDTH_SETUPS = {
    "ic WIDTH 600": {"STRUCTURE": "ic", "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 600.0,
                     "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 600.0},
    "ic DELTA 0.05 / WIDTH 10": {"STRUCTURE": "ic", "LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.05,
                                 "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 10.0},
}


@pytest.mark.parametrize("cap", [None, 600], ids=["uncapped", "cap600"])
@pytest.mark.parametrize("setup", sorted(BE_WIDTH_SETUPS))
def test_breakevens_wide_and_mixed_width_wings_stay_inside_the_budget(setup, cap):
    """At SHORT_EM_PCT 100 a 600-point WIDTH wing and a DELTA / WIDTH pair, uncapped or at cap 600, cost less
    than the costliest strategy that passed live (measured: 96,014 to 106,310, at VIX 80 at 7,819 in trading
    time). The walk this replaced went out to the width (or the cap) from every candidate (at 5,000):
    344,926 / 383,326 for the 600-point wing, 96,814 / 256,630 for the DELTA / WIDTH pair."""
    params = dict(BE_WIDTH_SETUPS[setup], SHORT_EM_PCT=100)
    if cap is not None:
        params["MAX_SPREAD_WIDTH"] = cap
    worst = breakevens_cost(params)
    assert worst < LIVE_PASSED_STEPS < STEP_BUDGET, (setup, cap, worst)


#: Every BREAKEVENS wing setup above, and the canonical strategy's 5-point WIDTH wings.
BE_ALL_SETUPS = {**BE_WING_SETUPS, **BE_WIDTH_SETUPS,
                 "ic WIDTH 5": {"STRUCTURE": "ic", "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0,
                                "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 5.0}}

#: The states that give the widest expected moves at today's level: the open at VIX 45, 60 and 80.
WIDE_MARKET_STATES = [(385, 45.0), (385, 60.0), (385, 80.0)]


@pytest.mark.parametrize("pct", [200, 300])
@pytest.mark.parametrize("setup", sorted(BE_ALL_SETUPS))
def test_breakevens_at_two_and_three_times_the_expected_move_stay_under_the_line(setup, pct):
    """SHORT_EM_PCT 200 and 300 (the catalog's maximum) double and triple each side's run of candidates: at
    today's level at VIX 80, SHORT_EM_PCT 300 puts the shorts about 880 to 940 points out, about 180 to 190
    candidates a side. Every setup, uncapped and at cap 600, stays under the line (measured: 55,648 to
    137,703 at SHORT_EM_PCT 200, 67,383 to 172,674 at 300; the one-sided ones at most 74,497). That headroom
    is the chain's (5-point strikes, 401 per type, no skew; at VIX 80 the shorts sit near the chain's end):
    on 601 strikes per type the most is 163,588 at 200 and 207,142 at 300 (4 of the 18 setups over the line;
    ``ccs_iv_rank_breakout``'s builder there: 171,496), with a put skew of 0.02 137,555 / 172,194. Scoring every
    put x call pair (about 65 steps a pair) cost 1,176,383 (ic DELTA 0.15, SHORT_EM_PCT 200) and 2,496,652
    (ic WIDTH 5, SHORT_EM_PCT 300) here (``test_the_pair_scoring_grows_linearly_with_the_expected_move``)."""
    for cap in (None, 600):
        params = dict(BE_ALL_SETUPS[setup], SHORT_EM_PCT=pct)
        if cap is not None:
            params["MAX_SPREAD_WIDTH"] = cap
        worst = breakevens_cost(params, WIDE_MARKET_STATES)
        assert worst < STEP_BUDGET, (setup, pct, cap, worst)


def test_the_pair_scoring_grows_linearly_with_the_expected_move():
    """The canonical builder at today's level, VIX 80 at the open on the :class:`TradingTimeChain`, with expected
    moves of 300 / 600 / 900 points (60 / 120 / 180 candidates a side; 900 is about SHORT_EM_PCT 300 there):
    each further 300 points costs about as much as the last (the side runs, their wings and the pairs scored
    grow with the candidates; measured 75,184 / 113,817 / 152,423, the same legs). Scoring every put x call
    pair grew with their square: 325,211 / 1,084,905 / 2,311,409."""
    h = FixedEM(_canonical("zero_dte_breakeven_ic"), chain=TradingTimeChain(strikes_each_side=FULL_CHAIN_STRIKES_EACH_SIDE),
                count_steps=True)
    cost = {}
    for em in (300.0, 600.0, 900.0):
        h.em = em
        probe = h.probe_builder("build_ic", spx=MARKET_SPOTS[0], minutes_to_close=385, vix=80.0)
        assert probe.error is None and probe.legs, (em, probe)
        cost[em] = probe.steps
    assert cost[900.0] - cost[600.0] < 1.2 * (cost[600.0] - cost[300.0]), cost
    assert cost[900.0] < STEP_BUDGET, cost
