"""Entry-model defaults apply the same way for every model on every path (ENTRY-23).

The builder UI seeds ``EntryModel.defaults`` (served by ``/api/signals``)
when a model is chosen; an import row, an API create/update, a
validate-definition call or a sweep candidate that omits those settings must
yield the same strategy. Before the fix the generator filled in only the ORB
models' defaults, so a ``trend`` or ``iv`` row without filter flags silently
became a plain fixed-time strategy.

Rules under test (``backend.signals.entrymodels.applied_defaults``):

* every default a definition omits is filled in, for every available model,
  and writing a default out (any of them, or all) changes nothing;
* a gate-defined model (trend, iv) keeps the rest of its default gate when
  the definition writes part of it (EMA_LENGTH=50 is an EMA(50) filter,
  VIX_MAX=25 the band 15-25; VIX_MIN=0 removes the floor), and does not gain
  it when the definition chooses another gate instead (an SMA-only trend
  row, a VIX_LEVEL_GATE iv row);
* a gate-defined model whose own gate is switched off is refused, never
  traded as a fixed-time entry;
* unavailable models (gex, beta) are refused on every path.
"""

from __future__ import annotations

import re

import pytest

pytest.importorskip("starlark")

from starlark_harness import Harness, session  # noqa: E402

from backend.param_catalog import definition_warnings, validate_definition  # noqa: E402
from backend.signals.entrymodels import ENTRY_MODELS, applied_defaults  # noqa: E402
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code  # noqa: E402

AVAILABLE = [k for k, m in ENTRY_MODELS.items() if m.available]
UNAVAILABLE = [k for k, m in ENTRY_MODELS.items() if not m.available]
DAY = "2025-03-04"


def _bare(model: str, **extra) -> dict:
    return {"signal_type": model, "STRUCTURE": "ic", **extra}


def _seeded(model: str, **extra) -> dict:
    """The definition the builder UI sends: the model's defaults, then the user's settings."""
    return {"signal_type": model, "STRUCTURE": "ic", **ENTRY_MODELS[model].defaults, **extra}


def _logic(code: str) -> str:
    return "\n".join(ln for ln in code.splitlines() if not ln.startswith(("# Generated:", "# Strategy ID:")))


def test_every_available_model_has_an_explicit_entry_window():
    """No hidden window fallback: every available model declares the one it gets."""
    for key in AVAILABLE:
        defaults = ENTRY_MODELS[key].defaults
        assert defaults.get("ENTRY_TIME_START") and defaults.get("ENTRY_TIME_END"), key


@pytest.mark.parametrize("model", AVAILABLE)
def test_omitted_model_settings_generate_what_the_builder_seeds(model):
    bare, seeded = _bare(model), _seeded(model)
    assert validate_definition(bare) == [] and validate_definition(seeded) == []
    assert _logic(generate_strategy_code("m", bare)) == _logic(generate_strategy_code("m", seeded))


@pytest.mark.parametrize("model", AVAILABLE)
def test_applied_defaults_are_exactly_the_omitted_model_defaults(model):
    defaults = ENTRY_MODELS[model].defaults
    assert applied_defaults(ENTRY_MODELS[model], _bare(model)) == defaults
    assert applied_defaults(ENTRY_MODELS[model], _seeded(model)) == {}
    for name, value in defaults.items():
        rest = {k: v for k, v in defaults.items() if k != name}
        assert applied_defaults(ENTRY_MODELS[model], _bare(model, **{name: value})) == rest, name


_EXPLICIT_DEFAULTS = [(m, name) for m in AVAILABLE for name in ENTRY_MODELS[m].defaults]


@pytest.mark.parametrize("model,name", _EXPLICIT_DEFAULTS, ids=["%s-%s" % x for x in _EXPLICIT_DEFAULTS])
def test_writing_out_a_model_default_changes_nothing(model, name):
    """bare + {default: its value} validates and generates exactly the bare strategy (ENTRY-23)."""
    bare = _bare(model)
    written = _bare(model, **{name: ENTRY_MODELS[model].defaults[name]})
    assert validate_definition(written) == []
    assert definition_warnings(written) == definition_warnings(bare)
    assert _logic(generate_strategy_code("m", written)) == _logic(generate_strategy_code("m", bare))


@pytest.mark.parametrize("model", [m for m in AVAILABLE if ENTRY_MODELS[m].gate_defaults])
def test_writing_part_of_the_default_gate_keeps_the_rest(model):
    """Every subset of the default gate written with its default values is the bare strategy."""
    import itertools

    gate = ENTRY_MODELS[model].gate_defaults
    expected = _logic(generate_strategy_code("m", _bare(model)))
    for n in range(1, len(gate) + 1):
        for names in itertools.combinations(gate, n):
            written = _bare(model, **{k: ENTRY_MODELS[model].defaults[k] for k in names})
            assert _logic(generate_strategy_code("m", written)) == expected, names


def test_bare_trend_row_trades_the_default_ema_filter():
    code = generate_strategy_code("t", _bare("trend"))
    assert 'ctx.state["ema"]' in code and "_bar(ctx, c)" in code
    rising = [("09:30", 5000), ("16:00", 5040)]
    falling = [("09:30", 5000), ("16:00", 4960)]
    # PRICE_ABOVE_EMA (21 one-minute closes): a falling day never trades
    assert Harness(code).run([session(DAY, falling)]).trades == []
    up = Harness(code).run([session(DAY, rising)])
    assert up.errors == [] and len(up.trades) == 1 and up.trades[0].opened_at == "09:51:00"  # the 21st close (09:50) is read at 09:51


def test_bare_iv_row_trades_the_default_vix_band():
    code = generate_strategy_code("t", _bare("iv"))
    assert "VIX_MIN = 15.0" in code and "VIX_MAX = 35.0" in code
    flat = [("09:30", 5000), ("16:00", 5000)]
    assert Harness(code).run([session(DAY, flat, vix=12.0)]).trades == []
    assert Harness(code).run([session(DAY, flat, vix=40.0)]).trades == []
    inside = Harness(code).run([session(DAY, flat, vix=20.0)])
    assert inside.errors == [] and [t.opened_at for t in inside.trades] == ["09:45:00"]


def test_a_definitions_own_gate_replaces_the_default_gate():
    sma = generate_strategy_code("t", _bare("trend", SMA_ENABLED=True, SMA_LENGTH=10,
                                            SMA_PRICE_MODE="PRICE_BELOW_SMA"))
    assert 'ctx.state["sma"]' in sma and 'ctx.state["ema"]' not in sma
    rsi = generate_strategy_code("t", _bare("trend", RSI_ENABLED=True, RSI_MODE="ABOVE_LEVEL", RSI_LEVEL=60))
    assert 'ctx.state["rsi"]' in rsi and 'ctx.state["ema"]' not in rsi
    level = generate_strategy_code("t", _bare("iv", VIX_LEVEL_GATE=18.0))
    assert "VIX_LEVEL_GATE = 18.0" in level and "VIX_MIN" not in level and "VIX_MAX" not in level
    vol = generate_strategy_code("t", _bare("iv", VOL_MOVE_PCT=0.5))
    assert "VOL_MOVE_PCT = 0.5" in vol and "VIX_MIN" not in vol and "VIX_MAX" not in vol


def test_part_of_the_default_gate_keeps_the_rest_of_it():
    # trend: the default EMA gate is EMA_ENABLED + EMA_LENGTH 21 + PRICE_ABOVE_EMA
    ema50 = generate_strategy_code("t", _bare("trend", EMA_LENGTH=50))
    assert "EMA(50)" in ema50
    assert _logic(generate_strategy_code("t", _bare("trend", EMA_ENABLED=True, EMA_LENGTH=50))) == _logic(ema50)
    both = generate_strategy_code("t", _bare("trend", EMA_ENABLED=True, SMA_ENABLED=True, SMA_LENGTH=10,
                                             SMA_PRICE_MODE="PRICE_BELOW_SMA"))
    assert "EMA(21)" in both and 'ctx.state["sma"]' in both
    # iv: each bound of the 15-35 band is a default of its own; VIX_MIN=0 removes the floor
    vmax = generate_strategy_code("t", _bare("iv", VIX_MAX=25.0))
    assert "VIX_MAX = 25.0" in vmax and "VIX_MIN = 15.0" in vmax
    no_floor = generate_strategy_code("t", _bare("iv", VIX_MIN=0.0, VIX_MAX=25.0))
    assert "VIX_MAX = 25.0" in no_floor and "VIX_MIN =" not in no_floor
    vmin = generate_strategy_code("t", _bare("iv", VIX_MIN=12.0))
    assert "VIX_MIN = 12.0" in vmin and "VIX_MAX = 35.0" in vmin
    flat = [("09:30", 5000), ("16:00", 5000)]
    for vix, opens in ((10.0, False), (14.0, True), (30.0, True), (40.0, False)):
        run = Harness(vmin).run([session(DAY, flat, vix=vix)])
        assert run.errors == [] and bool(run.trades) is opens, vix
    for vix, opens in ((10.0, True), (24.0, True), (26.0, False)):
        run = Harness(no_floor).run([session(DAY, flat, vix=vix)])
        assert run.errors == [] and bool(run.trades) is opens, vix


def test_a_default_gate_setting_next_to_another_gate_says_both_apply():
    """Review: an EMA_LENGTH sweep on an SMA-only trend strategy added the default EMA gate unannounced."""
    from backend.optimizers.manager import OptimizerManager

    sma = dict(SMA_ENABLED=True, SMA_LENGTH=10, SMA_PRICE_MODE="PRICE_BELOW_SMA")
    assert not [w for w in definition_warnings(_bare("trend", **sma)) if "default EMA gate" in w]
    for length in (21, 30, 50):
        params = _bare("trend", EMA_LENGTH=length, **sma)
        (warning,) = [w for w in definition_warnings(params) if "default EMA gate" in w]
        assert "EMA_LENGTH=%d" % length in warning and "next to SMA_ENABLED" in warning
        assert "EMA_ENABLED=true" in warning and "EMA_ENABLED=false" in warning
        assert "no effect" not in warning      # a heads-up: the setting does act
        assert validate_definition(params) == []
        # what the warning says is what runs: both gates (as a sweep candidate generates it)
        code = OptimizerManager._generate_code("s", "trend", {k: v for k, v in params.items() if k != "signal_type"})
        assert "EMA(%d)" % length in code and 'ctx.state["sma"]' in code and 'ctx.state["ema"]' in code
        # the switch written either way decides: no heads-up
        for on in (True, False):
            assert not [w for w in definition_warnings(dict(params, EMA_ENABLED=on)) if "default EMA gate" in w]
        off = generate_strategy_code("t", dict(params, EMA_ENABLED=False))
        assert 'ctx.state["ema"]' not in off and 'ctx.state["sma"]' in off
    # alone it is the default gate with another length: nothing to announce
    assert not [w for w in definition_warnings(_bare("trend", EMA_LENGTH=30)) if "default EMA gate" in w]


def test_a_vix_bound_sweep_keeps_the_other_default_bound():
    """A sweep over one bound never drops the other one (no candidate trades outside the band)."""
    from backend.optimizers.manager import OptimizerManager

    for value in (10.0, 12.0, 15.0, 18.0):
        code = OptimizerManager._generate_code("s", "iv", {"STRUCTURE": "ic", "VIX_MIN": value})
        assert "VIX_MAX = 35.0" in code, value
        run = Harness(code).run([session(DAY, [("09:30", 5000), ("16:00", 5000)], vix=45.0)])
        assert run.errors == [] and run.trades == [], value


def test_a_gate_setting_written_off_is_the_same_as_omitting_it():
    bare = _logic(generate_strategy_code("t", _bare("trend")))
    for off in ({"SMA_ENABLED": False}, {"RSI_ENABLED": False}, {"SMA_ENABLED": False, "RSI_ENABLED": False}):
        assert _logic(generate_strategy_code("t", _bare("trend", **off))) == bare, off
    bare_iv = _logic(generate_strategy_code("t", _bare("iv")))
    for off in ({"VOL_MOVE_PCT": 0.0}, {"VIX_LEVEL_GATE": 0.0}, {"VIX_MOVE_GATE": 0.0}):
        assert _logic(generate_strategy_code("t", _bare("iv", **off))) == bare_iv, off


@pytest.mark.parametrize("model, off", [
    ("trend", {"EMA_ENABLED": False}),
    ("trend", {"EMA_ENABLED": False, "SMA_ENABLED": False, "RSI_ENABLED": False}),
    ("trend", {"EMA_ENABLED": True, "EMA_PRICE_MODE": "NONE"}),
    ("trend", {"EMA_ENABLED": False, "EMA_LENGTH": 21, "EMA_PRICE_MODE": "PRICE_ABOVE_EMA"}),
    ("iv", {"VIX_MIN": 0.0, "VIX_MAX": 100.0}),
    ("iv", {"VIX_MIN": 0.0, "VIX_MAX": 100.0, "VOL_MOVE_PCT": 0.0}),
])
def test_a_gate_model_with_its_own_gate_switched_off_is_refused(model, off):
    problems = validate_definition(_bare(model, **off))
    assert any("needs an active" in p and "signal_type time" in p for p in problems), problems
    with pytest.raises(StrategyDefinitionError, match="needs an active"):
        generate_strategy_code("t", _bare(model, **off))


def test_no_gate_model_reports_a_missing_filter_as_a_mere_warning_any_more():
    """The old 'has no active filter' notice (a warning nobody surfaced) is gone: it is a default or a refusal."""
    for model in ("trend", "iv"):
        assert not any("no active filter" in w for w in definition_warnings(_bare(model)))


@pytest.mark.parametrize("model", UNAVAILABLE)
def test_unavailable_models_are_refused(model):
    assert any("not available on the 0dtespx platform" in p for p in validate_definition(_bare(model)))
    with pytest.raises(StrategyDefinitionError, match="not available"):
        generate_strategy_code("t", _bare(model))


# ---------------------------------------------------------------------------
# every entry path: import, update, validate-definition, sweep candidates
# ---------------------------------------------------------------------------


def _row(model: str, sid: str) -> dict:
    return {"strategy_id": sid, "name": sid, "signal_type": model, "parameters": {"STRUCTURE": "ic"}}


@pytest.mark.parametrize("model", AVAILABLE)
def test_every_api_path_generates_the_seeded_strategy(api, model):
    expected = _logic(generate_strategy_code("p_" + model, _seeded(model)))

    imported = api.post("/api/strategies/import", json={"strategies": [_row(model, "p_" + model)]})
    assert imported.status_code == 200, imported.text
    assert imported.json()["imported"] == 1 and imported.json()["errors"] == [], imported.text
    stored = next(s for s in api.get("/api/strategies").json() if s["strategy_id"] == "p_" + model)
    assert _logic(stored["starlark_code"]) == expected

    updated = api.put("/api/strategies/%s" % stored["id"], json={
        "strategy_id": "p_" + model, "name": "renamed", "signal_type": model, "parameters": {"STRUCTURE": "ic"}})
    assert updated.status_code == 200, updated.text
    assert _logic(updated.json()["starlark_code"]) == expected

    checked = api.post("/api/strategies/validate-definition", json={
        "strategy_id": "p_" + model, "signal_type": model, "structure": "ic", "parameters": {}})
    assert checked.status_code == 200, checked.text
    assert _logic(checked.json()["starlark_code"]) == expected

    from backend.optimizers.manager import OptimizerManager

    assert _logic(OptimizerManager._generate_code("p_" + model, model, {"STRUCTURE": "ic"})) == expected


@pytest.mark.parametrize("model,name", [(m, n) for m, n in _EXPLICIT_DEFAULTS if n in ENTRY_MODELS[m].gate_defaults])
def test_every_api_path_treats_a_written_default_gate_setting_as_omitted(api, model, name):
    """ENTRY-23 on the import, update, validate-definition and sweep paths: {trend, EMA_ENABLED: true}
    and {iv, VIX_MIN: 15} are the bare strategy (they used to be refused / lose VIX_MAX 35)."""
    sid = "w_%s_%s" % (model, name.lower())
    expected = _logic(generate_strategy_code(sid, _bare(model)))
    params = {"STRUCTURE": "ic", name: ENTRY_MODELS[model].defaults[name]}
    imported = api.post("/api/strategies/import", json={"strategies": [
        {"strategy_id": sid, "name": sid, "signal_type": model, "parameters": params}]})
    assert imported.status_code == 200 and imported.json()["errors"] == [], imported.text
    stored = next(s for s in api.get("/api/strategies").json() if s["strategy_id"] == sid)
    assert _logic(stored["starlark_code"]) == expected
    updated = api.put("/api/strategies/%s" % stored["id"], json={
        "strategy_id": sid, "name": sid, "signal_type": model, "parameters": params})
    assert updated.status_code == 200 and _logic(updated.json()["starlark_code"]) == expected, updated.text
    checked = api.post("/api/strategies/validate-definition", json={
        "strategy_id": sid, "signal_type": model, "structure": "ic", "parameters": params})
    assert checked.status_code == 200 and _logic(checked.json()["starlark_code"]) == expected, checked.text

    from backend.optimizers.manager import OptimizerManager

    assert _logic(OptimizerManager._generate_code(sid, model, dict(params))) == expected


def test_import_refuses_a_gate_model_whose_gate_is_off(api):
    row = _row("trend", "trend_off")
    row["parameters"]["EMA_ENABLED"] = False
    response = api.post("/api/strategies/import", json={"strategies": [row]})
    body = response.json()
    assert body["imported"] == 0 and len(body["errors"]) == 1 and "needs an active" in body["errors"][0]


def test_seeded_and_bare_windows_agree_for_every_model():
    for model in AVAILABLE:
        code = generate_strategy_code("w", _bare(model))
        start, end = ENTRY_MODELS[model].defaults["ENTRY_TIME_START"], ENTRY_MODELS[model].defaults["ENTRY_TIME_END"]
        window = re.search(r'^PLATFORM_ENTRY_WINDOW = \{"start": "([0-9:]+)", "end": "([0-9:]+)"', code, re.M)
        assert window.group(2) == end, model
        # models that track the session open the platform window at 09:31 and gate the start in code
        assert window.group(1) == start or "# ENTRY_TIME_START %s" % start in code, model
