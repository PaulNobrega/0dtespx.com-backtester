"""STRUCTURE is mandatory and the structure catalogue is one consistent registry.

Regressions covered: ORB-4 / ENTRY-1 / EXIT-OOD-2 (a definition without
STRUCTURE silently became a put credit spread; call-side, condor and fly
library rows were traded as put spreads).
"""

from __future__ import annotations

import pytest

from backend.engine_parts import DEBIT_STRUCTURES, emit_builder
from backend.param_catalog import ALL_PARAMS, validate_definition
from backend.signals.entrymodels import (
    STRUCTURES,
    VALID_MODEL_STRUCTURES,
    Structure,
    canonical_structure,
)
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code, get_signal_description


def test_definition_without_structure_fails_validation_with_a_clear_message():
    problems = validate_definition({"signal_type": "orb", "SHORT_PUT_DELTA": 0.2})
    assert len(problems) == 1
    assert problems[0].startswith("STRUCTURE is required: choose one of pcs (put credit spread)")
    assert "ccs" in problems[0] and "iron condor" in problems[0]


@pytest.mark.parametrize("structure", [None, "", "  "])
def test_generation_without_structure_raises_instead_of_trading_pcs(structure):
    params = {"signal_type": "time", "SHORT_CALL_DELTA": 0.2}
    if structure is not None:
        params["STRUCTURE"] = structure
    with pytest.raises(StrategyDefinitionError, match="STRUCTURE is required"):
        generate_strategy_code("t", params)
    assert isinstance(StrategyDefinitionError("x"), ValueError)


def test_unknown_or_naked_structures_are_rejected():
    with pytest.raises(StrategyDefinitionError, match="Unknown STRUCTURE"):
        generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "butterfly_condor"})
    problems = validate_definition({"STRUCTURE": "naked_put"})
    assert problems and "naked" in problems[0]


@pytest.mark.parametrize("alias,key", [("iron_condor", "ic"), ("CCS", "ccs"), ("iron_butterfly", "short_butterfly"),
                                       ("call_debit_spread_put", "put_debit_spread"),
                                       ("call_debit_spread_call", "call_debit_spread"),
                                       ("put_credit_spread", "pcs")])
def test_structure_aliases_generate_the_canonical_builder(alias, key):
    code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": alias})
    assert 'STRUCTURE = "%s"' % key in code
    assert "def build_%s(ctx):" % key in code


def test_single_side_structure_with_only_the_other_sides_delta_is_rejected():
    """A pcs that only sets SHORT_CALL_DELTA was traded as a 20-delta put spread."""
    problems = validate_definition({"STRUCTURE": "pcs", "SHORT_CALL_DELTA": 0.15})
    assert any("only SHORT_CALL_DELTA is set" in p for p in problems), problems
    assert validate_definition({"STRUCTURE": "ccs", "SHORT_CALL_DELTA": 0.15}) == []


def test_direction_that_contradicts_the_structure_is_rejected():
    """DIRECTION was never read by the generator; a call-side row without a
    structure traded a put spread (ORB-4). The structure now decides, and a
    contradicting DIRECTION is reported instead of ignored."""
    problems = validate_definition({"STRUCTURE": "pcs", "DIRECTION": "call"})
    assert any("DIRECTION=call contradicts STRUCTURE pcs" in p for p in problems), problems
    for structure, direction in (("pcs", "put"), ("ccs", "CALL"), ("ic", "both"), ("long_straddle", "both"),
                                 ("call_debit_spread", "call"), ("short_butterfly", "both")):
        assert validate_definition({"STRUCTURE": structure, "DIRECTION": direction}) == [], structure


def test_valid_definitions_have_no_problems():
    assert validate_definition({"STRUCTURE": "ic", "SHORT_PUT_DELTA": 0.15, "SHORT_CALL_DELTA": 0.15,
                                "WING_WIDTH": 10}) == []
    assert validate_definition({"STRUCTURE": "put_debit_spread", "SHORT_PUT_DELTA": 0.4,
                                "SPREAD_WIDTH": 10}) == []
    assert validate_definition({"STRUCTURE": "pcs", "LONG_PUT_METHOD": "PREMIUM", "LONG_PUT_VALUE": 0.1,
                                "MAX_SPREAD_WIDTH": 30}) == []


def test_structure_registry_enum_catalog_and_builders_agree():
    keys = set(STRUCTURES)
    assert {s.value for s in Structure} == keys
    assert set(ALL_PARAMS["STRUCTURE"]["options"]) == keys
    assert ALL_PARAMS["STRUCTURE"]["default"] is None
    assert "naked_put" not in keys
    for model, allowed in VALID_MODEL_STRUCTURES.items():
        assert set(allowed) <= keys, model
    assert DEBIT_STRUCTURES == {k for k, s in STRUCTURES.items() if s.effect == "debit"}
    assert "long_strangle" in DEBIT_STRUCTURES
    for key in keys:
        assert canonical_structure(key.upper()) == key
        assert "def build_%s(ctx):" % key in emit_builder(key, {}, 1)
    # /api/signals builds labels from the member names; they must read as words.
    assert Structure("put_debit_spread").name.replace("_", " ").title() == "Put Debit Spread"


def test_signal_description_handles_a_missing_structure():
    assert get_signal_description({"signal_type": "orb"}).endswith("/ no structure")
    assert get_signal_description({"signal_type": "orb", "STRUCTURE": "IRON_CONDOR"}).endswith("/ ic")
