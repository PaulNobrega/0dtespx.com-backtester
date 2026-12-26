"""Charts: the vendored Plotly, the correlator's colour scale, and the ways a chart failed to appear.

Regression tests for two user reports:

* "everything looks yellow in the correlator plot": the colour defaulted to the
  Sharpe ratio on an autoscaled Viridis scale; four strategies with a Sharpe of
  -55 to -24 stretched it so far that almost every point landed in the yellow
  top, next to the amber Pareto highlight. ``fixtures/real_run_metrics.json``
  holds the metric values of those 92 real runs (metrics only: no code,
  parameters or curves).
* "sometimes the plot doesn't appear": a failed first load left an empty box
  with no message and no retry; automatic reloads during a sweep superseded
  each slow load before it applied (no chart for the whole sweep); a chart
  drawn while the Results panel was hidden (logged out when the page loaded)
  or behind a modal kept the wrong width; deletions that emptied the table
  page left deleted runs on the chart; Plotly came only from cdn.plot.ly.
  And two found in review of those fixes: Plotly's ``responsive`` resize
  collapsed a chart to its box's 120 px min-height after a window resize or a
  dialog, and a runs request that never answered held the chart on "Loading"
  for good once automatic reloads waited for the load in flight.
  And from the second review: a correlator control changed before the first
  chart data arrived replaced "Loading" (or the failed load's message and its
  Retry) with "No runs to plot yet."; a failed table-page reload made the
  chart note say its refresh failed, for good; one fixed deadline kept a
  backend slower than it from ever getting the chart drawn; metrics equal for
  every run (all 0) got a made-up -1..+1 red/grey/green bar; and every run
  detail or comparison opened kept its charts alive after the next replaced it.

Stubs, each for a situation a healthy mock backend cannot produce (every other
request reaches the real endpoints):

* ``test_a_failed_first_load_says_why_and_retries``: GET /api/runs answering
  503 / 422 (``page.route``) for the first requests.
* ``test_automatic_reloads_do_not_starve_a_slow_chart_load``: ``window.fetch``
  holds GET /api/runs for 5 s (each request still reaches the backend), and
  ``runs:changed`` is dispatched every second as the queue does while a sweep
  makes progress.
* ``test_a_runs_request_that_never_answers_times_out_and_the_chart_appears``:
  the first GET /api/runs of the chart dataset (or of the table page) is never
  answered (``page.route``), ``ResultsUI.LOAD_TIMEOUT_MS`` is 5 s instead of
  45 s, and ``runs:changed`` fires every second.
* ``test_changing_the_chart_controls_while_it_loads_keeps_saying_so``: the
  first two GET /api/runs answer 8 s late (``window.fetch``).
* ``test_a_backend_slower_than_the_deadline_still_gets_the_chart_drawn``:
  every GET /api/runs answers 3 s late (``window.fetch``) and
  ``ResultsUI.LOAD_TIMEOUT_MS`` is 2 s.
* ``test_a_failed_table_reload_does_not_say_the_chart_refresh_failed``: one
  GET /api/runs answering 503 (``page.route``).
* ``test_without_plotly_every_chart_area_says_so``: the vendored Plotly file
  aborted (``page.route``).
* ``test_a_chart_that_throws_shows_a_message_and_recovers``: ``Plotly.react``
  replaced in the page so that one draw throws.

Run explicitly (the default suite ignores tests/e2e):
    python -m pytest tests/e2e/test_ui_charts.py -q -p no:cacheprovider
"""

from __future__ import annotations

import colorsys
import hashlib
import json
import re
import sys
import urllib.request
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ui_harness import (  # noqa: E402,F401  (fixtures are used by name)
    PLOTLY_FILE,
    PLOTLY_PATH,
    PLOTLY_SHA256,
    browser,
    make_ui,
    plotly,
    seed,
    server,
    ui,
)

REAL_RUNS = json.loads((Path(__file__).resolve().parent / "fixtures" / "real_run_metrics.json")
                       .read_text(encoding="utf-8"))["runs"]

BACKGROUND = "#0e1218"           # plot_bgcolor of every chart
AMBER = "#f0b429"                # the Pareto front highlight, reserved
BAD, NEUTRAL, GOOD = "#ff5c5c", "#6f7a89", "#2dd4bf"
#: Halfway from the grey to each end (RGB, as Plotly interpolates): a side's median run where
#: a linear ramp would draw it nearer the grey.
HALF_BAD, HALF_GOOD = "#b76b73", "#4ea7a4"
SEQUENTIAL = ["#4a6fd1", "#4fa3ff", "#b5f1ff"]

DRAWN = ("(() => { const g = document.getElementById('correlatorPlot');"
         " return !!(g && g.data && g._fullLayout && !g.querySelector(':scope > .plot-empty')); })()")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def seed_real_runs(seed) -> list[int]:
    """The 92 real runs (metric values as exported) as completed rows."""
    return [seed.run(strategy_id=row["strategy_id"], data_source="live",
                     **{k: v for k, v in row.items() if k != "strategy_id"})
            for row in REAL_RUNS]


def percentile(values, p):
    """Linear interpolation between closest ranks (numpy's default), like ResultsUI.percentile."""
    v = sorted(values)
    k = (len(v) - 1) * p
    lo, hi = int(k // 1), -int(-k // 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def rgb(colour: str) -> tuple[float, float, float]:
    colour = colour.strip()
    if colour.startswith("#"):
        return tuple(int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5))
    parts = colour[colour.index("(") + 1:colour.index(")")].split(",")
    return tuple(float(p) / 255 for p in parts[:3])


def luminance(c) -> float:
    def lin(x):
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(x) for x in c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b) -> float:
    la, lb = sorted([luminance(a), luminance(b)], reverse=True)
    return (la + 0.05) / (lb + 0.05)


def lightness(c) -> float:
    """CIELAB L* (0 black .. 100 white)."""
    y = luminance(c)
    return 116 * (y ** (1 / 3) if y > 216 / 24389 else (24389 / 27 * y + 16) / 116) - 16


def colour_family(c) -> str:
    """'warm' (reds), 'neutral' (greys), 'cool' (greens to blues) or 'other' for a rendered fill."""
    h, _l, s = colorsys.rgb_to_hls(*c)
    if s < 0.25:
        return "neutral"
    h *= 360
    return "warm" if h >= 300 or h < 40 else ("cool" if 140 <= h <= 230 else "other")


def is_yellow_or_amber(c) -> bool:
    """A hue between orange-amber and yellow-green with real saturation (Viridis' top, #f0b429)."""
    h, _l, s = colorsys.rgb_to_hls(*c)
    return 35 <= h * 360 <= 75 and s > 0.25


def scale_samples(colorscale, n=41):
    """The colours Plotly interpolates (linear RGB between the stops)."""
    stops = [(float(t), rgb(c)) for t, c in colorscale]
    out = []
    for i in range(n):
        t = i / (n - 1)
        for (t0, a), (t1, b) in zip(stops, stops[1:]):
            if t0 <= t <= t1:
                u = (t - t0) / (t1 - t0) if t1 > t0 else 0
                out.append(tuple(a[j] + (b[j] - a[j]) * u for j in range(3)))
                break
    return out


def colour_at(colorscale, cmin, cmax, value) -> tuple[float, float, float]:
    """The colour Plotly gives ``value``: clamped to cmin..cmax, linear RGB between the stops."""
    t = min(1.0, max(0.0, (value - cmin) / (cmax - cmin)))
    stops = [(float(s), rgb(c)) for s, c in colorscale]
    for (t0, a), (t1, b) in zip(stops, stops[1:]):
        if t0 <= t <= t1:
            u = (t - t0) / (t1 - t0) if t1 > t0 else 0
            return tuple(a[j] + (b[j] - a[j]) * u for j in range(3))
    return stops[-1][1]


def runs_trace(ui) -> dict:
    """The coloured 'Runs' trace: marker settings, values and hovers, plus the rendered point fills."""
    return ui.page.evaluate(
        """() => { const gd = document.getElementById('correlatorPlot');
            const i = gd.data.findIndex(t => t.name === 'Runs'); const t = gd.data[i]; const m = t.marker;
            const layer = [...gd.querySelectorAll('.scatterlayer .trace')][i];
            return {colorscale: m.colorscale, cmin: m.cmin, cmax: m.cmax, cmid: m.cmid === undefined ? null : m.cmid,
                    cauto: m.cauto, color: m.color, title: m.colorbar.title.text, ticksuffix: m.colorbar.ticksuffix || null,
                    tickformat: m.colorbar.tickformat || null, text: t.text, customdata: t.customdata,
                    fills: layer ? [...layer.querySelectorAll('path.point')].map(p => getComputedStyle(p).fill) : [],
                    names: gd.data.map(x => x.name),
                    front: (gd.data.find(x => (x.name || '').startsWith('Pareto front')) || {}).marker || null}; }""")


def colour_note(ui) -> str:
    return ui.page.evaluate(
        "(() => { const n = document.getElementById('correlatorColourNote'); return n.hidden ? '' : n.textContent; })()")


def widths(ui) -> dict:
    """The chart's width and its box's (the content box: inside the 1 px border)."""
    return ui.page.evaluate(
        """() => { const g = document.getElementById('correlatorPlot');
            return {plot: g._fullLayout ? g._fullLayout.width : null, box: g.clientWidth,
                    scrollbar: window.innerWidth - document.documentElement.clientWidth}; }""")


#: The correlator is as wide as its box.
FITS = ("(() => { const g = document.getElementById('correlatorPlot');"
        " return !!g._fullLayout && Math.abs(g._fullLayout.width - g.clientWidth) < 1; })()")


def chart_size(ui, el_id: str) -> dict:
    """Box (border box) and Plotly sizes of a chart: its layout height, plot area and width vs the box."""
    return ui.page.evaluate(
        """(id) => { const g = document.getElementById(id); const r = g.getBoundingClientRect();
            const fl = g._fullLayout;
            return {box_h: r.height, inner_w: g.clientWidth, fl_h: fl ? fl.height : null, fl_w: fl ? fl.width : null,
                    plot_h: fl && fl._size ? fl._size.h : null,
                    svg_h: g.querySelector('.main-svg') ? g.querySelector('.main-svg').getBoundingClientRect().height : null}; }""",
        el_id)


def assert_full_height(size: dict, height: int, where: str):
    """The chart keeps its layout height, its box shows all of it (1 px border), and it fits the box's width."""
    assert size["fl_h"] == height, (where, size)
    assert abs(size["box_h"] - (height + 2)) <= 1, (where, size)
    assert abs(size["svg_h"] - height) <= 1, (where, size)
    assert size["plot_h"] >= height * 0.5, (where, size)
    assert abs(size["fl_w"] - size["inner_w"]) < 1, (where, size)


def plotted_ids(ui) -> list[int]:
    return sorted(i for t in ui.plot() if t["mode"] == "markers" and not (t["name"] or "").startswith("Pareto front")
                  for i in (t["customdata"] or []))


def drop_errors(ui, *fragments):
    ui.errors[:] = [e for e in ui.errors if not any(f in e for f in fragments)]


def wait_drawn(ui, timeout=30000):
    ui.page.wait_for_function(DRAWN, timeout=timeout)


# ---------------------------------------------------------------------------
# Plotly is vendored, served by the backend and used (no CDN)
# ---------------------------------------------------------------------------


def test_plotly_is_vendored_served_and_used(ui, seed):
    assert hashlib.sha256(PLOTLY_FILE.read_bytes()).hexdigest() == PLOTLY_SHA256
    with urllib.request.urlopen(ui.base + PLOTLY_PATH, timeout=60) as resp:
        assert resp.status == 200
        assert "javascript" in resp.headers.get("Content-Type", "")
        assert hashlib.sha256(resp.read()).hexdigest() == PLOTLY_SHA256
    with urllib.request.urlopen(ui.base + "/static/vendor/plotly-LICENSE.txt", timeout=30) as resp:
        assert resp.status == 200 and "The MIT License" in resp.read().decode()
    with urllib.request.urlopen(ui.base + "/", timeout=30) as resp:
        html = resp.read().decode()
    assert f'<script src="{PLOTLY_PATH}"></script>' in html
    assert not re.search(r"""src=["']?https?://cdn\.plot\.ly""", html), "Plotly must not come from the CDN"

    seed.run(total_pnl=100.0)
    loaded = []
    ui.page.on("response", lambda r: loaded.append((r.url, r.status)) if PLOTLY_PATH in r.url else None)
    ui.load()
    wait_drawn(ui)
    assert ui.page.evaluate("Plotly.version") == "2.27.0"
    assert loaded == [(ui.base + PLOTLY_PATH, 200)], loaded
    assert ui.cdn_requests == [] and not any("plot.ly" in u for u in ui.external), ui.external


# ---------------------------------------------------------------------------
# Colour scale (the "everything looks yellow" report)
# ---------------------------------------------------------------------------


def test_sharpe_colour_scale_on_the_real_runs(ui, seed):
    ids = seed_real_runs(seed)
    ui.load()
    wait_drawn(ui)
    assert ui.page.input_value("#colorMetric") == "metric:sharpe_ratio"  # still the default
    assert ui.page.is_checked("#paretoToggle")
    t = runs_trace(ui)
    sharpe = [r["sharpe_ratio"] for r in REAL_RUNS]
    assert len(sharpe) == 92 and min(sharpe) < -55 and max(sharpe) > 1.7

    # Robust range: the 5th..95th percentile, not -55..1.7; no cmid (it would force a symmetric range).
    lo, hi = percentile(sharpe, 0.05), percentile(sharpe, 0.95)
    assert t["cmin"] == pytest.approx(lo) and t["cmax"] == pytest.approx(hi), (t["cmin"], t["cmax"])
    assert t["cauto"] is False and t["cmid"] is None
    # Signed: diverging red -> grey -> green, 0 exactly at the neutral stop (asymmetric stops).
    # The losers' median (-1.41) is 8% of the way to the red end (-18.4) on a linear ramp: it
    # sits halfway instead (an extra stop), so the typical losing run is not drawn grey. The
    # winners' median (0.57 of 1.41) likewise.
    at = lambda v: (v - lo) / (hi - lo)  # noqa: E731
    neg_median = percentile([v for v in sharpe if v < 0], 0.5)
    pos_median = percentile([v for v in sharpe if v > 0], 0.5)
    assert -18.5 < lo < neg_median < -1.4 and 0.57 < pos_median < hi / 2
    assert [c for _, c in t["colorscale"]] == [BAD, HALF_BAD, NEUTRAL, HALF_GOOD, GOOD]
    assert [s for s, _ in t["colorscale"]] == pytest.approx([0, at(neg_median), at(0), at(pos_median), 1])
    assert lo + (hi - lo) * t["colorscale"][2][0] == pytest.approx(0, abs=1e-9)
    # The markers carry the true values; the hover says them (the 4 big losers included).
    assert sorted(t["color"]) == pytest.approx(sorted(sharpe))
    hover = dict(zip(t["customdata"], t["text"]))
    worst = ids[sharpe.index(min(sharpe))]
    assert "Sharpe ratio: -55.180" in hover[worst], hover[worst]
    assert t["title"] == "Sharpe ratio"

    # One short line says the range is clipped, with the true extremes.
    beyond = sum(1 for v in sharpe if v < lo or v > hi)
    assert beyond == 10
    assert colour_note(ui) == ("Colour range clipped to the middle 90% of runs (-18.4 to 1.41); "
                               "10 runs beyond it use the end colours (full range -55.2 to 1.74).")

    # Not one colour: before, 82 of 92 points were drawn in Viridis' yellow top. Now the
    # rendered points are red (losing), grey (near 0) and green (good), none of them dominant.
    assert sum(v < 0 for v in sharpe) >= 20 and sum(v > 0 for v in sharpe) >= 20  # both sides of the scale used
    fills = [rgb(f) for f in t["fills"]]
    assert len(fills) == 92
    assert len({tuple(round(x * 255) for x in f) for f in fills}) > 40, "points are distinguishable"
    families = Counter(colour_family(f) for f in fills)
    assert min(families["warm"], families["neutral"], families["cool"]) >= 5, families
    assert max(families.values()) <= 0.6 * len(fills) and not families["other"], families
    assert not [f for f in fills if is_yellow_or_amber(f)], "no point is drawn yellow / amber"
    # Losing runs read as losses: the median one is drawn in the half-way red, and at least half
    # of them are warm (before the extra stop: 10 of 32, the rest near-grey).
    by_value = list(zip(t["color"], fills))
    losers = [f for v, f in by_value if v < 0]
    assert len(losers) == 32
    assert sum(colour_family(f) == "warm" for f in losers) >= len(losers) / 2, Counter(map(colour_family, losers))
    # Every point is drawn in the colour of its (clamped) value; the loser nearest the median
    # in about the half-way red.
    for v, f in by_value:
        want = colour_at(t["colorscale"], t["cmin"], t["cmax"], v)
        assert max(abs(a - w) for a, w in zip(f, want)) * 255 <= 2.5, (v, f, want)
    nearest = min((v for v, _ in by_value if v < 0), key=lambda v: abs(v - neg_median))
    near = colour_at(t["colorscale"], t["cmin"], t["cmax"], nearest)
    assert max(abs(a - w) for a, w in zip(near, rgb(HALF_BAD))) * 255 <= 12, (nearest, near)
    assert all(colour_family(f) in ("cool", "neutral") for v, f in by_value if v > 0)
    # No yellow or amber in the scale, and every stop reads on the plot background.
    assert not [c for c in scale_samples(t["colorscale"]) if is_yellow_or_amber(c)]
    assert min(contrast(c, rgb(BACKGROUND)) for c in scale_samples(t["colorscale"])) >= 4.0
    # The Pareto front keeps its amber diamonds, distinct from every scale colour.
    assert t["front"] and t["front"]["color"] == AMBER and t["front"]["symbol"] == "diamond-open"
    assert t["names"][-1].startswith("Pareto front (")


@pytest.mark.parametrize("metric,signed,title,ticks", [
    ("total_pnl", True, "Total P&amp;L ($)", {"tickformat": "$,~f"}),
    ("max_drawdown_pct", False, "Max drawdown (%), as a loss", {"ticksuffix": "%"}),
    ("win_rate", False, "Win rate (%)", {"ticksuffix": "%"}),
])
def test_signed_and_unsigned_metrics_use_their_scales(ui, seed, metric, signed, title, ticks):
    seed_real_runs(seed)
    ui.load()
    wait_drawn(ui)
    ui.page.select_option("#colorMetric", f"metric:{metric}")
    t = runs_trace(ui)
    raw = [r[metric] for r in REAL_RUNS]
    # Drawdowns are coloured the way the axes show them: as losses (negative).
    values = [-abs(v) if metric == "max_drawdown_pct" else v for v in raw]
    lo, hi = percentile(values, 0.05), percentile(values, 0.95)
    assert t["cmin"] == pytest.approx(lo) and t["cmax"] == pytest.approx(hi)
    assert sorted(t["color"]) == pytest.approx(sorted(values))
    assert t["title"] == title
    assert {k: t[k] for k in ticks} == ticks
    if signed:
        assert lo < 0 < hi
        # P&L: both medians (-$7,190 of -$20,273; $11,300 of $37,606) are under half their side.
        assert [c for _, c in t["colorscale"]] == [BAD, HALF_BAD, NEUTRAL, HALF_GOOD, GOOD]
        at = lambda v: (v - lo) / (hi - lo)  # noqa: E731
        assert [s for s, _ in t["colorscale"]] == pytest.approx([
            0, at(percentile([v for v in values if v < 0], 0.5)), at(0),
            at(percentile([v for v in values if v > 0], 0.5)), 1])
    else:
        # Sequential, brighter = better: a high win rate, a drawdown nearest 0.
        assert [c for _, c in t["colorscale"]] == SEQUENTIAL
        assert contrast(rgb(SEQUENTIAL[0]), rgb(BACKGROUND)) >= 3.0  # the low end stays visible
        lights = [lightness(rgb(f)) for f in t["fills"]]
        assert len(lights) == 92 and max(lights) - min(lights) >= 30, "points spread from dark to bright"
        assert min(contrast(rgb(f), rgb(BACKGROUND)) for f in t["fills"]) >= 3.0
    assert not [c for c in scale_samples(t["colorscale"]) if is_yellow_or_amber(c)]
    assert not [f for f in t["fills"] if is_yellow_or_amber(rgb(f))]
    note = colour_note(ui)
    assert note.startswith("Colour range clipped to the middle 90% of runs (") and "beyond it use the end colours" in note
    if metric == "total_pnl":
        assert note == ("Colour range clipped to the middle 90% of runs (-$20,273 to $37,606); 10 runs beyond "
                        "it use the end colours (full range -$48,548 to $65,059).")


def test_colour_scale_rules(ui):
    """Small and degenerate inputs, and 'minimize' metrics (lower is better: the scale turns round)."""
    ui.load()
    out = ui.page.evaluate(
        """() => { const s = (v, d) => { const r = ResultsUI.colourScale(v, d);
              return r && {cmin: r.cmin, cmax: r.cmax, colors: r.colorscale.map(x => x[1]),
                           stops: r.colorscale.map(x => x[0]), clipped: r.clipped, signed: r.signed,
                           uniform: r.uniform}; };
            const winners = Array.from({length: 39}, (_, i) => 100 * (i + 1));
            const oneLoser = winners.concat([-5000]);
            const zeros30 = Array.from({length: 30}, () => 0);
            const uni = v => { const r = ResultsUI.colourScale(v); return {uniform: r.uniform, robust: r.robust}; };
            return {few: s([5, -3, 2, 1]), same: s([5, 5, 5]), zero: s([0, 0]), none: s([]),
                    zeroMin: s([0, 0, 0], 'minimize'), zerosAndLoser: s(zeros30.concat([-5])),
                    zerosAndLoserNote: ResultsUI.colourNoteText('total_pnl', ResultsUI.colourScale(zeros30.concat([-5]))),
                    uniformFlags: uni([0, 0]), mixedFlags: uni(zeros30.concat([-5])),
                    zeroNote: ResultsUI.colourNoteText('breakeven_trades', ResultsUI.colourScale(zeros30)),
                    oneNote: ResultsUI.colourNoteText('sharpe_ratio', ResultsUI.colourScale([1.2])),
                    drawdownNote: ResultsUI.colourNoteText('max_drawdown_pct', ResultsUI.colourScale([-2.5, -2.5])),
                    minimizeSigned: s([-4, -1, 2, 6], 'minimize'), minimizeUnsigned: s([1, 2, 3], 'minimize'),
                    stretched: s([-100, -1, -1, -1, 1, 2, 3]), stretchedMin: s([-100, -1, -1, -1, 1, 2, 3], 'minimize'),
                    oneLoser: s(oneLoser), oneWinner: s(winners.map(v => -v).concat([5000])),
                    oneLoserNote: ResultsUI.colourNoteText('total_pnl', ResultsUI.colourScale(oneLoser)),
                    big: ResultsUI.colourValueText('sharpe_ratio', 1000000),
                    bigNote: ResultsUI.colourNoteText('sharpe_ratio', ResultsUI.colourScale(
                        Array.from({length: 20}, (_, i) => i).concat([-55.18, 1000000]))),
                    dirLosing: ResultsUI.colourDirection('losing_trades'),
                    dirDrawdown: ResultsUI.colourDirection('max_drawdown_pct'),
                    dirSharpe: ResultsUI.colourDirection('sharpe_ratio'),
                    note: ResultsUI.colourNoteText('sharpe_ratio', ResultsUI.colourScale([1, 2, 3]))}; }""")
    # Fewer than 10 values: min..max, nothing clipped, no note.
    assert out["few"]["cmin"] == -3 and out["few"]["cmax"] == 5 and out["few"]["clipped"] == 0
    # The winners' median (2 of 5) is under half their side: drawn halfway; the one loser is the red end.
    assert out["few"]["stops"] == pytest.approx([0, 3 / 8, 5 / 8, 1])
    assert out["few"]["colors"] == [BAD, NEUTRAL, HALF_GOOD, GOOD]
    assert out["note"] == ""
    # A side stretched by one extreme value: its median (-1 of -100) is drawn halfway (red side).
    assert out["stretched"]["colors"] == [BAD, HALF_BAD, NEUTRAL, GOOD]
    assert out["stretched"]["stops"] == pytest.approx([0, 99 / 103, 100 / 103, 1])
    assert out["stretchedMin"]["colors"] == [GOOD, HALF_GOOD, NEUTRAL, BAD]  # lower is better: turned round
    # One loser among 39 winners lies outside the 5..95% range: the range still reaches it, so
    # the loss is drawn red (not in the winners' colours, as a sequential scale would).
    assert out["oneLoser"]["signed"] and out["oneLoser"]["cmin"] == -5000
    assert out["oneLoser"]["colors"] == [BAD, NEUTRAL, GOOD]
    assert out["oneLoser"]["stops"][1] == pytest.approx(5000 / (5000 + out["oneLoser"]["cmax"]))
    assert out["oneLoserNote"] == ("Colour range clipped to -$5,000 to $3,705; 2 runs beyond it use the end colours "
                                   "(full range -$5,000 to $3,900).")
    assert out["oneWinner"]["signed"] and out["oneWinner"]["cmax"] == 5000  # and the other way round
    # Large ratio values keep their thousands separators.
    assert out["big"] == "1,000,000"
    assert out["bigNote"].endswith("(full range -55.2 to 1,000,000).")
    # Equal values: one colour (uniform: no colour bar), the small range around them is only Plotly's span.
    assert out["same"]["cmin"] == pytest.approx(4.75) and out["same"]["cmax"] == pytest.approx(5.25)
    assert out["same"]["colors"] == SEQUENTIAL and not out["same"]["signed"] and out["same"]["uniform"]
    # All 0 is not signed data: before, the -1..+1 span made it red / grey / green (green at -1
    # for a lower-is-better count), and a note claimed "the middle 90% of runs (-$1 to $1)".
    assert out["zero"]["cmin"] == -1 and out["zero"]["cmax"] == 1 and out["zero"]["stops"] == [0, 0.5, 1]
    assert out["zero"]["colors"] == SEQUENTIAL and not out["zero"]["signed"] and out["zero"]["uniform"]
    assert out["zeroMin"]["colors"] == SEQUENTIAL[::-1] and not out["zeroMin"]["signed"]
    assert out["zeroNote"] == "Breakeven trades is 0 for all 30 runs that have it, so they share one colour (no colour bar)."
    assert out["oneNote"] == "Sharpe ratio is 1.2 for the one run that has it (no colour bar)."
    assert out["drawdownNote"].startswith("Max drawdown") and " is 2.5% for all 2 runs that have it" in out["drawdownNote"]
    # 30 zeros and one loss: the 5..95% range is 0..0, so the full range (not a made-up one), sequential.
    assert out["zerosAndLoser"]["cmin"] == -5 and out["zerosAndLoser"]["cmax"] == 0
    assert out["zerosAndLoser"]["colors"] == SEQUENTIAL and not out["zerosAndLoser"]["signed"]
    assert out["zerosAndLoser"]["clipped"] == 0 and out["zerosAndLoserNote"] == ""
    assert out["uniformFlags"] == {"uniform": True, "robust": False}
    assert out["mixedFlags"] == {"uniform": False, "robust": False}
    assert out["none"] is None
    # Lower is better: green / bright at the low end.
    assert out["minimizeSigned"]["colors"] == [GOOD, NEUTRAL, BAD]
    assert out["minimizeSigned"]["stops"] == pytest.approx([0, 0.4, 1])
    assert out["minimizeUnsigned"]["colors"] == SEQUENTIAL[::-1]
    assert out["dirLosing"] == "minimize" and out["dirSharpe"] == "maximize"
    assert out["dirDrawdown"] == "maximize"  # drawn as losses: nearer 0 (a smaller drawdown) is better


def test_runs_without_a_colour_value_are_hollow(ui, seed):
    """A missing value is drawn hollow, never in the scale's grey (which means a value near 0)."""
    with_value = [seed.run(sharpe_ratio=v, total_pnl=100.0 * i, max_drawdown_pct=1.0 + i)
                  for i, v in enumerate([-2.0, -0.5, 0.0, 0.4, 1.1])]
    without = seed.run(sharpe_ratio=None, total_pnl=50.0, max_drawdown_pct=3.5)
    ui.load()
    wait_drawn(ui)
    traces = {t["name"]: t for t in ui.plot()}
    assert sorted(traces["Runs"]["customdata"]) == sorted(with_value)
    hollow = traces["No Sharpe ratio value"]
    assert hollow["customdata"] == [without] and hollow["marker"]["symbol"] == "circle-open"
    assert hollow["marker"]["color"] == ["#8b96a5"]
    assert colour_note(ui) == ""  # fewer than 10 values: min..max, nothing clipped
    # Selected for comparison: the white outline, as on the coloured points.
    ui.page.check(f"#runsTableBody input[data-select='{without}']")
    hollow = next(t for t in ui.plot() if t["name"] == "No Sharpe ratio value")
    assert hollow["marker"]["color"] == ["#ffffff"]


# ---------------------------------------------------------------------------
# "Sometimes the plot doesn't appear"
# ---------------------------------------------------------------------------


def _fail_runs_list(ui, times: int, status: int, detail: str):
    """The next ``times`` GET /api/runs (list) requests answer ``status``; the rest reach the backend."""
    from urllib.parse import urlparse

    left = {"n": times}

    def handler(route):
        req = route.request
        if req.method == "GET" and urlparse(req.url).path == "/api/runs" and left["n"] > 0:
            left["n"] -= 1
            return route.fulfill(status=status, body=json.dumps({"detail": detail}), content_type="application/json")
        return route.fallback()

    ui.page.route("**/api/runs*", handler)
    return left


#: Runs before main.js starts the app: the first automatic retry waits 6 s (not 2 s), so a
#: slow machine still reads the error message before the retry replaces it.
SLOWER_RETRIES = "document.addEventListener('DOMContentLoaded', () => { ResultsUI.RETRY_MS = [6000, 6000]; });"


def test_a_failed_first_load_says_why_and_retries(ui, seed):
    ids = [seed.run(total_pnl=100.0 * (i + 1), max_drawdown_pct=1.0 + i) for i in range(3)]
    ui.page.add_init_script(SLOWER_RETRIES)
    # A transient failure (503) of the table page and the chart dataset.
    left = _fail_runs_list(ui, 2, 503, "Service busy")
    ui.load()
    assert ui.page.evaluate("resultsUI.state") == "error"
    message = ui.page.locator("#correlatorPlot > .plot-empty.plot-error")
    assert message.inner_text().startswith("Could not load the runs for the chart: Service busy. Retrying in 6 s.")
    assert message.locator("button[data-action=retry-runs]").count() == 1
    # Changing a chart control keeps the explanation and its Retry (before: "No runs to plot yet.").
    ui.page.select_option("#xParam", "metric:win_rate")
    assert ui.page.evaluate("resultsUI.state") == "error"
    assert message.inner_text().startswith("Could not load the runs for the chart: Service busy.")
    assert message.locator("button[data-action=retry-runs]").count() == 1
    assert ui.page.evaluate("document.getElementById('correlatorPlot').getBoundingClientRect().height") >= 100
    assert "retrying in 6 s" in ui.page.inner_text("#resultsUpdated")
    # Retried by itself: the chart appears without any click.
    wait_drawn(ui, timeout=30000)
    assert left["n"] == 0 and plotted_ids(ui) == sorted(ids)

    # A failed refresh keeps the chart and says its data are old; the retry brings it up to date.
    _fail_runs_list(ui, 2, 503, "Service busy")
    ui.page.click("#refreshRunsBtn")
    ui.page.wait_for_function("resultsUI.state === 'error'")
    assert ui.page.evaluate(DRAWN)
    assert "the refresh failed (Service busy)" in ui.page.inner_text("#correlatorNote")
    ui.page.wait_for_function("resultsUI.state === 'ready'", timeout=30000)
    assert "refresh failed" not in ui.page.inner_text("#correlatorNote")
    drop_errors(ui, "status of 503", "Service busy")


def test_a_refused_first_load_offers_retry(ui, seed):
    """A 4xx answer is not retried by itself (it would be refused again): the Retry button is there."""
    seed.run(total_pnl=10.0)
    left = _fail_runs_list(ui, 2, 422, "Unknown sort field 'x'")
    ui.load()
    message = ui.page.locator("#correlatorPlot > .plot-empty.plot-error")
    assert message.inner_text().startswith("Could not load the runs for the chart: Unknown sort field 'x'.")
    assert "Retrying" not in message.inner_text()
    # Not retried by itself, so a wrong message here would stay: a control change keeps this one.
    ui.page.select_option("#colorMetric", "metric:total_pnl")
    ui.page.evaluate("document.getElementById('paretoToggle').click()")
    assert message.inner_text().startswith("Could not load the runs for the chart: Unknown sort field 'x'.")
    assert message.locator("button[data-action=retry-runs]").count() == 1
    ui.page.wait_for_timeout(2500)  # longer than the first automatic retry would wait
    assert ui.page.evaluate("resultsUI.state") == "error" and left["n"] == 0
    message.locator("button[data-action=retry-runs]").click()
    wait_drawn(ui)
    drop_errors(ui, "status of 422")


SLOW_RUNS_AND_A_RUNNING_SWEEP = """
(() => {
  // GET /api/runs answers 5 s late (each request still reaches the backend).
  const realFetch = window.fetch.bind(window);
  window.__slowRunsMs = 5000;
  window.fetch = (input, init) => {
    const url = new URL(typeof input === 'string' ? input : input.url, location.href);
    const get = !init || !init.method || init.method === 'GET';
    if (url.pathname === '/api/runs' && get && window.__slowRunsMs) {
      return new Promise((resolve, reject) => setTimeout(
        () => realFetch(input, init).then(resolve, reject), window.__slowRunsMs));
    }
    return realFetch(input, init);
  };
  // A sweep making progress: the queue reports new runs every second.
  window.__events = 0;
  document.addEventListener('DOMContentLoaded', () => {
    window.__ticker = setInterval(() => {
      window.__events += 1;
      document.dispatchEvent(new CustomEvent('runs:changed', { detail: { batchIds: [1] } }));
    }, 1000);
  });
})();
"""


def test_automatic_reloads_do_not_starve_a_slow_chart_load(ui, seed):
    ids = [seed.run(total_pnl=50.0 * (i + 1), max_drawdown_pct=0.5 + i) for i in range(4)]
    ui.page.add_init_script(SLOW_RUNS_AND_A_RUNNING_SWEEP)
    ui.page.goto(ui.base + "/", wait_until="domcontentloaded")
    # While the first load runs, the chart area says so (not an empty line).
    ui.page.wait_for_selector("#correlatorPlot > .plot-empty.plot-loading", timeout=30000)
    assert ui.page.inner_text("#correlatorPlot") == "Loading runs for the chart\u2026"
    assert ui.page.evaluate("document.getElementById('correlatorPlot').getBoundingClientRect().height") >= 100
    # Before: each automatic reload (every 4 s) superseded the 5 s load, so nothing ever applied.
    wait_drawn(ui, timeout=45000)
    assert ui.page.evaluate("window.__events") >= 4, "the sweep's progress events kept coming during the load"
    assert plotted_ids(ui) == sorted(ids)
    # A run arriving during the sweep reaches the table by an automatic reload, still with events coming.
    new = seed.run(total_pnl=999.0, max_drawdown_pct=2.0)
    ui.page.wait_for_selector(f"#runsTableBody tr[data-run='{new}']", timeout=45000)
    assert ui.page.evaluate(DRAWN)
    ui.page.evaluate("clearInterval(window.__ticker)")


#: A sweep making progress (``runs:changed`` every second) and a 5 s deadline for runs
#: requests (45 s in the app), set before main.js starts the app. Every message the chart
#: area shows is recorded.
DEADLINE_AND_A_RUNNING_SWEEP = """
(() => {
  window.__events = 0;
  window.__plotMessages = [];
  document.addEventListener('DOMContentLoaded', () => {
    ResultsUI.LOAD_TIMEOUT_MS = 5000;
    const plot = document.getElementById('correlatorPlot');
    new MutationObserver(() => {
      const p = plot.querySelector(':scope > .plot-empty');
      if (p && window.__plotMessages[window.__plotMessages.length - 1] !== p.textContent) {
        window.__plotMessages.push(p.textContent);
      }
    }).observe(plot, { childList: true, subtree: true, characterData: true });
    window.__ticker = setInterval(() => {
      window.__events += 1;
      document.dispatchEvent(new CustomEvent('runs:changed', { detail: { batchIds: [1] } }));
    }, 1000);
  });
})();
"""


@pytest.mark.parametrize("held", ["chart dataset", "table page"])
def test_a_runs_request_that_never_answers_times_out_and_the_chart_appears(ui, seed, held):
    """Regression: automatic reloads wait for the load in flight, so one GET /api/runs that
    never answered (a stalled connection) kept the chart on "Loading" and the table on
    "Loading..." for good while a sweep ran. Each runs request now has a deadline; the
    timeout is retried like any transient failure."""
    from urllib.parse import parse_qs, urlparse

    ids = [seed.run(total_pnl=50.0 * (i + 1), max_drawdown_pct=0.5 + i) for i in range(4)]
    limit = "500" if held == "chart dataset" else "100"  # PLOT_PAGE / the table's page size
    stalled, failed = [], []

    def handler(route):
        req = route.request
        if req.method == "GET" and parse_qs(urlparse(req.url).query).get("limit") == [limit] and not stalled:
            stalled.append(req.url)  # never answered: the connection stalls
            return None
        return route.fallback()

    ui.page.route("**/api/runs?*", handler)
    ui.page.on("requestfailed", lambda r: failed.append((r.url, r.failure)) if "/api/runs" in r.url else None)
    ui.page.add_init_script(DEADLINE_AND_A_RUNNING_SWEEP)
    ui.page.goto(ui.base + "/", wait_until="domcontentloaded", timeout=60000)
    ui.page.wait_for_function("window.__plotMessages.length > 0", timeout=30000)
    assert ui.page.evaluate("window.__plotMessages[0]") == "Loading runs for the chart\u2026"
    # The deadline (5 s) plus the first retry (2 s) or the owed automatic reload; generous for a slow machine.
    wait_drawn(ui, timeout=45000)
    assert len(stalled) == 1, stalled
    assert [u for u, _ in failed] == stalled, failed  # the stalled request was given up (aborted)
    messages = ui.page.evaluate("window.__plotMessages")
    assert any(m.startswith("Could not load the runs for the chart: no answer from the backend within 5 s.")
               for m in messages), messages
    assert ui.page.evaluate("window.__events") >= 5, "the sweep's progress events kept coming meanwhile"
    assert plotted_ids(ui) == sorted(ids)
    ui.page.wait_for_function("resultsUI.state === 'ready'", timeout=30000)
    assert sorted(ui.page.evaluate("resultsUI.runs.map(r => r.id)")) == sorted(ids)
    # Automatic reloads go on: a run the sweep adds reaches the table.
    new = seed.run(total_pnl=999.0, max_drawdown_pct=2.0)
    ui.page.wait_for_selector(f"#runsTableBody tr[data-run='{new}']", timeout=45000)
    ui.page.evaluate("clearInterval(window.__ticker)")
    drop_errors(ui, "no answer from the backend")


#: The first two GET /api/runs (the table page and the chart dataset) answer 8 s late; the
#: Loading line says how long it has waited after 2 s (10 s in the app).
SLOW_FIRST_RUNS = """
(() => {
  const realFetch = window.fetch.bind(window);
  let held = 2;
  window.fetch = (input, init) => {
    const url = new URL(typeof input === 'string' ? input : input.url, location.href);
    const get = !init || !init.method || init.method === 'GET';
    if (url.pathname === '/api/runs' && get && held > 0) {
      held -= 1;
      return new Promise((resolve, reject) => setTimeout(() => realFetch(input, init).then(resolve, reject), 8000));
    }
    return realFetch(input, init);
  };
  document.addEventListener('DOMContentLoaded', () => { ResultsUI.SLOW_LOAD_S = 2; });
})();
"""


def test_changing_the_chart_controls_while_it_loads_keeps_saying_so(ui, seed):
    """Regression: changing a correlator control (Color by, an axis, the Pareto toggle, a run's
    checkbox) before the first chart data arrived replaced "Loading runs for the chart…" with
    "No runs to plot yet." while the runs were on their way."""
    ids = [seed.run(total_pnl=100.0 * (i + 1), max_drawdown_pct=1.0 + i, sharpe_ratio=0.5 * i) for i in range(3)]
    ui.page.add_init_script(SLOW_FIRST_RUNS)
    ui.page.goto(ui.base + "/", wait_until="domcontentloaded")
    # The controls are filled and the first load is on its way (held).
    ui.page.wait_for_function("typeof resultsUI !== 'undefined' && resultsUI._busySeq > 0"
                              " && document.querySelector('#colorMetric option[value=\"metric:total_pnl\"]')"
                              " && document.querySelector('#correlatorPlot > .plot-empty.plot-loading')", timeout=30000)
    loading = "Loading runs for the chart\u2026"
    ui.page.select_option("#colorMetric", "metric:total_pnl")
    assert ui.page.inner_text("#correlatorPlot").startswith(loading)
    ui.page.select_option("#xParam", "metric:win_rate")
    ui.page.evaluate("document.getElementById('paretoToggle').click()")
    ui.page.evaluate(f"resultsUI.toggleSelected({ids[0]}, true)")
    assert ui.page.locator("#correlatorPlot > .plot-empty.plot-loading").count() == 1
    assert ui.page.inner_text("#correlatorPlot").startswith(loading)
    assert ui.page.inner_text("#correlatorNote") == "" and ui.page.is_hidden("#correlatorColourNote")
    assert ui.page.evaluate("resultsUI.state") == "loading"
    # A long wait says so (not a page that stopped).
    ui.page.wait_for_function("document.querySelector('#correlatorPlot > .plot-loading') && document.querySelector("
                              "'#correlatorPlot > .plot-loading').textContent.includes('Still waiting for the backend (')",
                              timeout=15000)
    wait_drawn(ui, timeout=45000)
    assert plotted_ids(ui) == sorted(ids)
    assert runs_trace(ui)["title"] == "Total P&amp;L ($)"  # the colour chosen while it loaded


#: Every GET /api/runs answers 3 s late and runs requests start with a 2 s deadline (45 s in
#: the app). Every message the chart area shows is recorded.
EVERY_RUNS_REQUEST_SLOWER_THAN_THE_DEADLINE = """
(() => {
  const realFetch = window.fetch.bind(window);
  window.__plotMessages = [];
  window.fetch = (input, init) => {
    const url = new URL(typeof input === 'string' ? input : input.url, location.href);
    const get = !init || !init.method || init.method === 'GET';
    if (url.pathname === '/api/runs' && get) {
      return new Promise((resolve, reject) => setTimeout(() => realFetch(input, init).then(resolve, reject), 3000));
    }
    return realFetch(input, init);
  };
  document.addEventListener('DOMContentLoaded', () => {
    ResultsUI.LOAD_TIMEOUT_MS = 2000;
    const plot = document.getElementById('correlatorPlot');
    new MutationObserver(() => {
      const p = plot.querySelector(':scope > .plot-empty');
      if (p && window.__plotMessages[window.__plotMessages.length - 1] !== p.textContent) {
        window.__plotMessages.push(p.textContent);
      }
    }).observe(plot, { childList: true, subtree: true, characterData: true });
  });
})();
"""


def test_a_backend_slower_than_the_deadline_still_gets_the_chart_drawn(ui, seed):
    """Regression: every retry used the same deadline, so a backend that needed longer than it
    for every runs request was retried for good ("no answer from the backend within 45 s.
    Retrying in N s") and the chart never appeared. Consecutive timeouts double the deadline
    (at most 4x), and a load that succeeds resets it."""
    ids = [seed.run(total_pnl=50.0 * (i + 1), max_drawdown_pct=0.5 + i) for i in range(4)]
    ui.page.add_init_script(EVERY_RUNS_REQUEST_SLOWER_THAN_THE_DEADLINE)
    ui.page.goto(ui.base + "/", wait_until="domcontentloaded")
    # 2 s deadline: timed out; retried with 4 s (or 8 s on a slow machine): drawn.
    wait_drawn(ui, timeout=90000)
    assert plotted_ids(ui) == sorted(ids)
    messages = ui.page.evaluate("window.__plotMessages")
    assert any(m.startswith("Could not load the runs for the chart: no answer from the backend within 2 s.")
               for m in messages), messages
    ui.page.wait_for_function("resultsUI.state === 'ready'", timeout=30000)
    assert ui.page.evaluate("[resultsUI._timeouts, resultsUI.loadTimeout()]") == [0, 2000]
    # The steps: 2 s, then 4 s, then 8 s at most (4x).
    assert ui.page.evaluate("[1, 2, 3, 9].map(n => { resultsUI._timeouts = n; return resultsUI.loadTimeout(); })") \
        == [4000, 8000, 8000, 8000]
    ui.page.evaluate("resultsUI._timeouts = 0")
    drop_errors(ui, "no answer from the backend")


def test_a_failed_table_reload_does_not_say_the_chart_refresh_failed(ui, seed):
    """Regression: one failed table-page request (sorting, paging, an automatic reload between
    chart refreshes) made the chart note say "chart data from HH:MM: the refresh failed", and it
    still said so after the automatic retry had recovered (that retry does not redraw the chart)."""
    for i in range(3):
        seed.run(total_pnl=100.0 * (i + 1), max_drawdown_pct=1.0 + i)
    ui.load()
    wait_drawn(ui)
    _fail_runs_list(ui, 1, 503, "database is busy")
    ui.page.evaluate("resultsUI.loadRuns({plot: false})")  # the table page only
    ui.page.wait_for_function("resultsUI.state === 'error'")
    assert ui.page.evaluate(DRAWN)
    assert "refresh failed" not in ui.page.inner_text("#correlatorNote")
    assert "database is busy" in ui.page.inner_text("#resultsUpdated")
    ui.page.wait_for_function("resultsUI.state === 'ready'", timeout=30000)
    assert ui.page.inner_text("#correlatorNote") == "3 runs plotted"
    drop_errors(ui, "status of 503", "database is busy")


def test_a_colour_metric_equal_for_every_run_gets_one_colour_and_no_bar(ui, seed):
    """Regression: values equal for every run (Breakeven trades is 0 in all 92 real runs) got a
    made-up -1..+1 range; at 0 it was even red / grey / green, with green at -1 for this
    lower-is-better count. Now: one colour, no colour bar, a note with the value."""
    ids = [seed.run(total_pnl=100.0 * (i + 1), max_drawdown_pct=1.0 + i, breakeven_trades=0) for i in range(4)]
    ui.load()
    wait_drawn(ui)
    marker = lambda: ui.page.evaluate(  # noqa: E731
        """() => { const gd = document.getElementById('correlatorPlot'); const t = gd.data.find(x => x.name === 'Runs');
            return {showscale: t.marker.showscale, colorscale: t.marker.colorscale,
                    bars: gd.querySelectorAll('.colorbar').length,
                    fills: [...gd.querySelectorAll('.scatterlayer .trace:first-child path.point')].map(p => getComputedStyle(p).fill)}; }""")
    # The seeded runs share a Sharpe ratio of 1.2 (the default Color by).
    m = marker()
    assert m["showscale"] is False and m["bars"] == 0
    assert colour_note(ui) == "Sharpe ratio is 1.2 for all 4 runs that have it, so they share one colour (no colour bar)."
    ui.page.select_option("#colorMetric", "metric:breakeven_trades")
    m = marker()
    assert m["showscale"] is False and m["bars"] == 0
    assert [c for _, c in m["colorscale"]] == SEQUENTIAL[::-1]  # never red / grey / green
    assert len(set(m["fills"])) == 1 and len(m["fills"]) == len(ids)
    assert colour_note(ui) == ("Breakeven trades is 0 for all 4 runs that have it, so they share one colour "
                               "(no colour bar).")
    # Values that differ bring the colour bar back.
    ui.page.select_option("#colorMetric", "metric:total_pnl")
    m = marker()
    assert m["showscale"] is True and m["bars"] == 1 and colour_note(ui) == ""


def test_dialogs_release_the_charts_they_replace(ui, seed):
    """Regression (memory over a long session): every run detail or comparison opened kept its
    charts alive after the next one replaced it: Plotly's data, SVG and listeners, held by the
    size watch's ResizeObserver (about 0.75 MB and 1,200 DOM nodes per run detail with a
    1,000-session curve)."""
    curve = _weekday_curve()
    ids = [seed.run(total_pnl=100.0 * (i + 1), max_drawdown_pct=1.0 + i, equity_curve=curve) for i in range(3)]
    ui.load()
    wait_drawn(ui)
    released = """() => window.__old.map(g => !g.isConnected && !g.data && !g._fullLayout
        && !g.querySelector('.main-svg') && !ResultsUI._sizeWatch.watched.has(g))"""
    detached = "[...ResultsUI._sizeWatch.watched].filter(e => !e.isConnected).length"

    def open_detail(run_id):
        ui.page.evaluate(f"resultsUI.viewRun({run_id})")
        ui.wait_open("runDetailModal")
        ui.page.wait_for_function("['runEquityPlot', 'runSeasonality0'].every(id => document.getElementById(id)"
                                  " && document.getElementById(id)._fullLayout)", timeout=15000)

    open_detail(ids[0])
    ui.page.evaluate("window.__old = [...document.querySelectorAll('#runDetailContent .js-plotly-plot')]")
    assert ui.page.evaluate("window.__old.length") >= 2
    ui.page.click("#closeRunDetailModal")
    ui.wait_closed("runDetailModal")
    open_detail(ids[1])
    assert all(ui.page.evaluate(released)), ui.page.evaluate(released)
    assert ui.page.evaluate(detached) == 0
    ui.page.click("#closeRunDetailModal")
    ui.wait_closed("runDetailModal")

    for rid in ids[:2]:
        ui.page.check(f"#runsTableBody input[data-select='{rid}']")
    compare_drawn = "document.getElementById('compareEquityPlot') && document.getElementById('compareEquityPlot')._fullLayout"
    ui.page.click("#compareRunsBtn")
    ui.wait_open("infoModal")
    ui.page.wait_for_function(compare_drawn, timeout=15000)
    ui.page.evaluate("window.__old = [document.getElementById('compareEquityPlot')]")
    ui.page.click("#closeInfoModal")
    ui.wait_closed("infoModal")
    ui.page.click("#compareRunsBtn")
    ui.wait_open("infoModal")
    ui.page.wait_for_function(f"({compare_drawn}) && document.getElementById('compareEquityPlot') !== window.__old[0]",
                              timeout=15000)
    assert all(ui.page.evaluate(released)), ui.page.evaluate(released)
    assert ui.page.evaluate(detached) == 0


def test_a_chart_drawn_while_logged_out_fits_the_panel_after_login(ui, seed):
    seed.run(total_pnl=100.0, max_drawdown_pct=2.0)
    seed.run(total_pnl=200.0, max_drawdown_pct=4.0)
    seed.call("POST", "/api/auth/logout")
    ui.page.goto(ui.base + "/", wait_until="domcontentloaded")
    ui.page.wait_for_function("resultsUI.state === 'ready'"
                              " && document.getElementById('correlatorPlot')._fullLayout", timeout=30000)
    assert ui.page.is_visible("#loginPanel") and ui.page.is_hidden("#resultsPanel")
    assert widths(ui)["plot"] == 700  # drawn while hidden: Plotly's default width
    ui.page.fill("#email", "ui-test@example.com")
    ui.page.fill("#password", "x")
    ui.page.click("#loginForm button[type=submit]")
    ui.page.wait_for_function("document.getElementById('resultsPanel').style.display === 'block'")
    # Fitted to the shown panel without any window resize, at its full height.
    ui.page.wait_for_function(FITS, timeout=15000)
    w = widths(ui)
    assert w["plot"] > 1000, w
    svg = ui.page.evaluate("document.querySelector('#correlatorPlot .main-svg').getBoundingClientRect().width")
    assert abs(svg - w["box"]) < 1, (svg, w)
    assert_full_height(chart_size(ui, "correlatorPlot"), 500, "after login")
    drop_errors(ui, "status of 401")  # the page's own requests while it was logged out


@pytest.fixture(scope="module")
def browser_with_scrollbars(browser):
    """Chromium with real (layout) scrollbars, as on Windows: headless hides them by default."""
    b = browser.browser_type.launch(ignore_default_args=["--hide-scrollbars"])
    yield b
    b.close()


def test_a_chart_drawn_behind_a_modal_fits_once_it_closes(server, browser_with_scrollbars, plotly, seed):
    for i in range(3):
        seed.run(total_pnl=100.0 * (i + 1), max_drawdown_pct=1.0 + i)
    context, ui = make_ui(browser_with_scrollbars, server, plotly, width=1366, height=768)
    try:
        ui.load()
        wait_drawn(ui)
        before = widths(ui)
        if not before["scrollbar"]:
            pytest.skip("this Chromium build draws overlay scrollbars: no width change to test")
        # A modal hides the page scrollbar; the chart is drawn anew behind it (wider).
        ui.page.evaluate("alertModal.show('Note', 'A dialog over the results')")
        ui.page.evaluate("resultsUI.setFilters({status: 'failed'})")
        ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.plotRuns.length === 0")
        ui.page.evaluate("resultsUI.setFilters({status: ''})")
        ui.page.wait_for_function(f"resultsUI.state === 'ready' && resultsUI.plotRuns.length === 3 && {DRAWN}")
        assert widths(ui)["plot"] > before["plot"]
        ui.page.click("#alertOkBtn")
        # The scrollbar is back: the chart fits its (narrower) box again instead of being clipped.
        ui.page.wait_for_function(FITS, timeout=15000)
        assert widths(ui)["plot"] == before["plot"]
        assert_full_height(chart_size(ui, "correlatorPlot"), 500, "after the dialog closed")
        assert not ui.errors, ui.errors
    finally:
        context.close()


def _weekday_curve(days: int = 60) -> list[dict]:
    from datetime import date, timedelta
    dates = [d.isoformat() for d in (date(2024, 1, 1) + timedelta(days=i) for i in range(days)) if d.weekday() < 5]
    return [{"date": d, "pnl": (i % 5) * 10 - 15} for i, d in enumerate(dates)]


def test_charts_keep_their_height_through_window_resizes_and_dialogs(server, browser_with_scrollbars, plotly, seed):
    """Regression: Plotly's ``responsive`` resize dropped the layout height, so after one window
    resize (or a run detail opened and closed with classic scrollbars) the 500 px correlator
    collapsed to its box's 120 px min-height, clipped, and the next resize drew a 24 px plot
    area; the run detail's charts did the same on a resize while it was open."""
    curve = _weekday_curve()
    for i in range(4):
        seed.run(total_pnl=100.0 * (i + 1), max_drawdown_pct=1.0 + i, equity_curve=curve)
    context, ui = make_ui(browser_with_scrollbars, server, plotly, width=1440, height=900)
    try:
        ui.load()
        wait_drawn(ui)
        assert_full_height(chart_size(ui, "correlatorPlot"), 500, "loaded")
        for w, h in [(1366, 768), (1600, 900), (1440, 1000)]:
            ui.page.set_viewport_size({"width": w, "height": h})
            ui.page.wait_for_function(FITS, timeout=15000)
            ui.page.wait_for_timeout(300)  # Plotly's own (removed) resize handler waited 100 ms
            assert_full_height(chart_size(ui, "correlatorPlot"), 500, f"window {w}x{h}")
        for k in range(2):
            # Opening a run hides the page scrollbar (wider box); closing it brings it back.
            ui.page.locator("#runsTableBody button[data-action=view]").nth(k).click()
            ui.wait_open("runDetailModal")
            ui.page.wait_for_function("document.getElementById('runEquityPlot')._fullLayout"
                                      " && document.getElementById('runSeasonality0')._fullLayout", timeout=15000)
            assert_full_height(chart_size(ui, "runEquityPlot"), 340, f"run detail {k}")
            ui.page.click("#closeRunDetailModal")
            ui.wait_closed("runDetailModal")
            ui.page.wait_for_function(FITS, timeout=15000)
            ui.page.wait_for_timeout(300)
            assert_full_height(chart_size(ui, "correlatorPlot"), 500, f"after run detail {k}")
        # A window resize while the run detail is open: its charts keep their heights.
        ui.page.locator("#runsTableBody button[data-action=view]").nth(0).click()
        ui.wait_open("runDetailModal")
        ui.page.wait_for_function("document.getElementById('runSeasonality0')._fullLayout", timeout=15000)
        ui.page.set_viewport_size({"width": 1100, "height": 950})
        ui.page.wait_for_function(
            "[...document.querySelectorAll('#runEquityPlot, #runSeasonality .seasonality-chart')]"
            ".every(g => g._fullLayout && Math.abs(g._fullLayout.width - g.clientWidth) < 1)", timeout=15000)
        ui.page.wait_for_timeout(300)
        assert_full_height(chart_size(ui, "runEquityPlot"), 340, "run detail, window resized")
        n = ui.page.evaluate("document.querySelectorAll('#runSeasonality .seasonality-chart').length")
        assert n >= 2
        for i in range(n):
            assert_full_height(chart_size(ui, f"runSeasonality{i}"), 260, f"seasonality {i}, window resized")
        ui.page.click("#closeRunDetailModal")
        ui.wait_closed("runDetailModal")
        ui.page.wait_for_function(FITS, timeout=15000)
        assert_full_height(chart_size(ui, "correlatorPlot"), 500, "after all")
        # Plotly's own resize handler stays off (it is what dropped the height).
        assert "responsive" not in ui.page.evaluate("ResultsUI.plotConfig()")
        assert not ui.errors, ui.errors
    finally:
        context.close()


def test_a_table_page_emptied_by_deletions_redraws_the_chart(ui, seed):
    ids = [seed.run(total_pnl=10.0 * i, max_drawdown_pct=1.0 + i % 7) for i in range(150)]
    ui.load()
    wait_drawn(ui)
    ui.page.click("#runsNextPage")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.page === 1")
    oldest = sorted(ids)[:50]  # the second page (id descending, 100 per page)
    for rid in oldest:
        status, _ = seed.call("DELETE", f"/api/runs/{rid}")
        assert status == 200
    ui.page.click("#refreshRunsBtn")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.page === 0 && resultsUI.plotRuns.length === 100")
    # Before: the chart kept all 150 points, deleted runs included.
    assert plotted_ids(ui) == sorted(set(ids) - set(oldest))
    assert ui.page.inner_text("#correlatorNote").startswith("100 runs plotted")


def test_zoom_says_how_many_runs_are_in_view_and_resets(ui, seed):
    for i in range(6):
        seed.run(total_pnl=100.0 * (i + 1), max_drawdown_pct=1.0 + i)
    ui.load()
    wait_drawn(ui)
    assert ui.page.is_hidden("#correlatorZoomNote")
    # A zoom into an empty corner (it survives refreshes, so it looked like a missing plot).
    ui.page.evaluate("Plotly.relayout('correlatorPlot', {'xaxis.range': [50, 60], 'yaxis.range': [1e6, 2e6]})")
    ui.page.wait_for_selector("#correlatorZoomNote:not([hidden])")
    assert ui.page.inner_text("#correlatorZoomText") == "Zoomed in: none of the 6 runs plotted is inside this view."
    ui.page.evaluate("resultsUI.loadRuns()")  # an automatic refresh keeps the zoom and the note
    ui.page.wait_for_function("resultsUI.state === 'ready'")
    ui.page.wait_for_selector("#correlatorZoomNote:not([hidden])")
    ui.page.click("#correlatorZoomReset")
    ui.page.wait_for_selector("#correlatorZoomNote", state="hidden")
    assert ui.page.evaluate("document.getElementById('correlatorPlot')._fullLayout.xaxis.autorange") is True
    # A zoom around two runs (x is the drawdown as a loss: -2 and -3).
    ui.page.evaluate("Plotly.relayout('correlatorPlot', {'xaxis.range': [-3.5, -1.5], 'yaxis.range': [0, 1000]})")
    ui.page.wait_for_selector("#correlatorZoomNote:not([hidden])")
    assert ui.page.inner_text("#correlatorZoomText") == "Zoomed in: 2 of 6 runs in view."


def test_empty_charts_say_what_would_help(ui, seed):
    seed.run(total_pnl=100.0)
    seed.run(total_pnl=200.0)
    for _ in range(3):
        seed.run(status="failed", error_message="boom")
    ui.load()
    wait_drawn(ui)
    ui.page.select_option("#runsStatusFilter", "failed")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.filters.status === 'failed'"
                              " && resultsUI.plotRuns.length === 3")
    assert ui.page.inner_text("#correlatorPlot > .plot-empty") == (
        "No completed runs to plot: of the 3 runs matching these filters, 3 failed. Only completed runs have "
        'metrics. Set Status to "Any status" or "Completed" to plot completed runs.')
    assert ui.page.is_hidden("#correlatorColourNote") and ui.page.is_hidden("#correlatorZoomNote")
    ui.page.select_option("#runsStatusFilter", "")
    ui.page.wait_for_function(f"resultsUI.state === 'ready' && resultsUI.filters.status === '' && {DRAWN}")
    # Completed runs without a value on the chosen axis: name the axes.
    ui.page.select_option("#xParam", "metric:avg_holding_time_minutes")
    assert ui.page.inner_text("#correlatorPlot > .plot-empty") == (
        "No completed run has a value for both Average holding time (min) and Total P&L ($). Pick other axes.")


def test_without_plotly_every_chart_area_says_so(server, browser, plotly, seed):
    curve = [{"date": "2024-01-02", "pnl": 10.0}, {"date": "2024-01-03", "pnl": -4.0}]
    a = seed.run(total_pnl=6.0, equity_curve=curve, seasonality_weekday={"Tuesday": 10.0, "Wednesday": -4.0})
    b = seed.run(total_pnl=6.0, equity_curve=curve, params={"SHORT_PUT_DELTA": 0.2})
    context, ui = make_ui(browser, server, plotly)
    try:
        ui.page.route(f"**{PLOTLY_PATH}", lambda route: route.abort())
        ui.load()
        assert ui.page.evaluate("typeof Plotly") == "undefined"
        unavailable = "Charts are unavailable: the Plotly charting library"
        assert ui.page.inner_text("#correlatorPlot > .plot-unavailable").startswith(unavailable)
        ui.page.evaluate(f"resultsUI.viewRun({a})")
        ui.wait_open("runDetailModal")
        ui.page.wait_for_selector("#runEquityPlot > .plot-unavailable")
        assert ui.page.inner_text("#runSeasonality > .plot-unavailable").startswith(unavailable)
        ui.page.keyboard.press("Escape")
        ui.page.check(f"#runsTableBody input[data-select='{a}']")
        ui.page.check(f"#runsTableBody input[data-select='{b}']")
        ui.page.click("#compareRunsBtn")
        ui.wait_open("infoModal")
        ui.page.wait_for_selector("#compareEquityPlot > .plot-unavailable")
        drop_errors(ui, "ERR_FAILED")
        assert not ui.errors, ui.errors
    finally:
        context.close()


def test_a_chart_that_throws_shows_a_message_and_recovers(ui, seed):
    for i in range(3):
        seed.run(total_pnl=100.0 * (i + 1), max_drawdown_pct=1.0 + i)
    ui.load()
    wait_drawn(ui)
    ui.page.evaluate("""() => { const real = Plotly.react; let calls = 0;
        Plotly.react = function (...args) { calls += 1; if (calls === 1) throw new Error('bad trace');
            return real.apply(this, args); }; }""")
    ui.page.select_option("#colorMetric", "metric:total_pnl")
    assert ui.page.inner_text("#correlatorPlot > .plot-empty.plot-error") == "The chart could not be drawn: bad trace."
    assert ui.page.is_hidden("#correlatorColourNote")
    ui.page.select_option("#colorMetric", "metric:win_rate")
    wait_drawn(ui)
    assert ui.page.locator("#correlatorPlot .plot-empty").count() == 0
    # Clicks work again on the new chart (its listeners were bound anew).
    ui.click_point(plotted_ids(ui)[0], "Runs")
    ui.wait_open("runDetailModal")
    drop_errors(ui, "Chart could not be drawn")


def test_the_strategy_filter_keeps_strategies_known_only_from_runs(ui, seed):
    """Strategies that exist only in runs (imported runs, not in the library) stay in the
    Strategy filter while another one is selected, so one can switch straight between them."""
    a = seed.run(strategy_id="imported_only_a", total_pnl=10.0, max_drawdown_pct=1.0)
    b = seed.run(strategy_id="imported_only_b", total_pnl=20.0, max_drawdown_pct=2.0)
    ui.load()
    wait_drawn(ui)
    options = lambda: ui.page.eval_on_selector_all("#runsStrategyFilter option", "os => os.map(o => o.value)")  # noqa: E731
    assert {"imported_only_a", "imported_only_b"} <= set(options())
    ui.page.select_option("#runsStrategyFilter", "imported_only_a")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.filters.strategy_id === 'imported_only_a'"
                              f" && resultsUI.plotRuns.length === 1 && {DRAWN}")
    assert plotted_ids(ui) == [a]
    assert "imported_only_b" in options()
    ui.page.select_option("#runsStrategyFilter", "imported_only_b")  # directly, not through "All strategies"
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.filters.strategy_id === 'imported_only_b'"
                              f" && resultsUI.plotRuns.length === 1 && {DRAWN}")
    assert plotted_ids(ui) == [b]
    assert "imported_only_a" in options()
    # Once its runs are gone, a strategy known only from runs leaves the filter again.
    status, _ = seed.call("DELETE", f"/api/runs/{b}")
    assert status == 200
    ui.page.select_option("#runsStrategyFilter", "")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.filters.strategy_id === ''"
                              f" && resultsUI.plotRuns.length === 1 && {DRAWN}")
    assert "imported_only_b" not in options() and "imported_only_a" in options()
