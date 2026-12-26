"""Order legs shaped like the platform's pre-run validation check delivers them.

The live Validate of ``pcs_25_55_0930`` was refused with::

    implementation check failed on market data: on_order_filled:
    struct has no .instrument attribute (did you mean ._instrument?)

In backtests the legs of an order handle (``on_order_filled``'s ``order`` and
``ctx.open_orders()``) carry ``.instrument`` like positions do. The platform's
pre-run check on market data instead hands back the ``ctx.leg()`` requests,
whose fields are private (``._instrument``). The generated ``_holds`` read
``q.instrument`` directly and failed whenever that check produced an unfilled
order. The harness models both shapes (``order_leg_shape``). These tests
run every distinct canonical/sample definition through its behavioural
scenarios with request-shaped legs and with the resting closes cancelled, so
the unfilled path (``_note_unfilled``, ``_holds``) and the CLOSE_SHORT_ONLY
``_working`` scan both run. They also show that the old ``_holds`` reproduces
the platform's refusal in the harness.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from starlark_harness import Harness  # noqa: E402
from test_strategy_set import (  # noqa: E402
    import_definition,
    plain_parameters,
    read_definition,
    scenarios,
    unique_definitions,
)

from backend.param_catalog import validate_definition  # noqa: E402
from backend.starlark_gen import generate_strategy_code  # noqa: E402

_OLD_HOLDS_CHECK = "if q == None or q.instrument == None:"

_DEFINITIONS = sorted(unique_definitions().values(), key=lambda e: e.where)


def _generate(entry) -> tuple[str, dict]:
    flat = import_definition(entry.signal_type, plain_parameters(entry))
    problems = validate_definition(flat)
    assert problems == []
    return generate_strategy_code(entry.strategy_id, flat), flat


def _unfilled_runs(code: str, flat: dict, sid: str, shape: str) -> tuple[int, list[str]]:
    """Every behavioural scenario, with closes cancelled: (#unfilled callbacks seen, errors)."""
    d = read_definition(sid, flat)
    errors: list[str] = []
    unfilled = 0
    for sc in scenarios(d):
        for knobs in ({"cancel_callbacks": True},
                      {"cancel_callbacks": True, "resting_fill": "never",
                       "cancel_resting_at": ["10:30", "12:30", "14:30", "15:30"]}):
            run = Harness(code, order_leg_shape=shape, **knobs).run([sc.build()])
            errors += ["%s %s: %s" % (sc.name, sorted(knobs), e) for e in run.errors]
            unfilled += sum(1 for ev in run.events if ev.get("kind") == "cancelled")
    return unfilled, errors


@pytest.mark.parametrize("entry", _DEFINITIONS, ids=lambda e: e.where)
def test_request_shaped_order_legs_never_raise(entry):
    code, flat = _generate(entry)
    assert 'hasattr(q, "_instrument")' in code or "_holds(" not in code
    _, errors = _unfilled_runs(code, flat, entry.strategy_id, "request")
    assert errors == []


def _canonical(sid: str):
    for e in _DEFINITIONS:
        if e.strategy_id == sid:
            return e
    raise LookupError(sid)


def _old_holds(code: str) -> str:
    """The generated code with the pre-fix ``_holds`` (direct ``q.instrument``)."""
    old = code.replace(
        "        qi = q.instrument if hasattr(q, \"instrument\") else (q._instrument if hasattr(q, \"_instrument\") else None)\n"
        "        if qi == None:\n            return False\n",
        "        if q == None or q.instrument == None:\n            return False\n        qi = q.instrument\n",
    )
    assert _OLD_HOLDS_CHECK in old
    return old


def test_old_holds_reproduces_the_platform_refusal():
    entry = _canonical("pcs_25_55_0930")
    code, flat = _generate(entry)
    unfilled, errors = _unfilled_runs(_old_holds(code), flat, entry.strategy_id, "request")
    assert unfilled > 0
    assert errors and all("instrument" in e for e in errors)


def test_old_holds_works_with_backtest_shaped_legs():
    # In backtests (position-shaped legs) the old code ran fine: hundreds of live
    # sessions with unfilled closes completed. The fix must not change that path.
    entry = _canonical("pcs_25_55_0930")
    code, flat = _generate(entry)
    unfilled, errors = _unfilled_runs(_old_holds(code), flat, entry.strategy_id, "position")
    assert unfilled > 0 and errors == []


def test_fixed_holds_matches_backtest_behaviour():
    # Position-shaped legs: the fixed code takes the same decisions as the old one.
    entry = _canonical("pcs_25_55_0930")
    code, flat = _generate(entry)
    d = read_definition(entry.strategy_id, flat)
    for sc in scenarios(d):
        knobs = {"cancel_callbacks": True, "resting_fill": "never", "cancel_resting_at": ["10:30", "12:30"]}
        new = Harness(code, **knobs).run([sc.build()])
        old = Harness(_old_holds(code), **knobs).run([sc.build()])
        assert new.errors == old.errors == []
        assert [(t.label, t.opened_at, t.exit_at, t.exit_reason) for t in new.trades] == \
               [(t.label, t.opened_at, t.exit_at, t.exit_reason) for t in old.trades]
