"""Sweep identity of clock times (item 9).

The generated strategy reads a session time on the minute it can act on:
'09:30' is read as 09:31 (the first minute the platform trades), '9:31 AM'
and '09:31' are the same minute. A sweep over '09:30' and '09:31' therefore
ran one strategy twice under two identities; the run identity
(``param_hash``) now folds every clock time onto the minute used, so the
second is a cache hit. The stored parameters keep what was written.
"""

from __future__ import annotations

import pytest

from backend.optimizers.params import canonical_params, code_fingerprint, identity_params, param_hash
from backend.param_catalog import ALL_PARAMS
from backend.starlark_gen import generate_strategy_code

BASE = {"signal_type": "time", "STRUCTURE": "ic", "STOP_LOSS_PCT": 200}


def _identity(**changes) -> str:
    params = canonical_params(dict(BASE, **changes))
    code = generate_strategy_code("sweep", params)
    return param_hash("sweep", "time", params, code_fingerprint(code), "mock")


@pytest.mark.parametrize("name,same,other", [
    ("ENTRY_TIME_START", ["09:30", "09:31", "9:31 AM", "9:31am"], "09:32"),
    ("EARLIEST_STOP_TIME", ["09:30", "09:31"], "09:32"),
    ("EXIT_TIME", ["15:56", "3:56 PM"], "15:57"),
])
def test_clock_times_on_the_same_minute_share_one_identity(name, same, other):
    hashes = {_identity(**{name: v}) for v in same}
    assert len(hashes) == 1, (name, same)
    assert _identity(**{name: other}) not in hashes


def test_the_generated_code_is_the_same_for_the_folded_minute():
    a = generate_strategy_code("sweep", dict(BASE, ENTRY_TIME_START="09:30"))
    b = generate_strategy_code("sweep", dict(BASE, ENTRY_TIME_START="09:31"))
    assert code_fingerprint(a) == code_fingerprint(b)


def test_the_identity_folds_only_clock_times_and_keeps_the_stored_params():
    params = {"ENTRY_TIME_START": "09:30", "ORB_FIRST_BAR": "9:45 AM", "STRUCTURE": "ic", "WING_WIDTH": 5.0}
    folded = identity_params(params)
    assert folded == {"ENTRY_TIME_START": "09:31", "ORB_FIRST_BAR": "09:45", "STRUCTURE": "ic", "WING_WIDTH": 5}
    assert params["ENTRY_TIME_START"] == "09:30"            # not changed in place
    assert canonical_params(params)["ENTRY_TIME_START"] == "09:30"
    # an unreadable time is left as written (validation reports it)
    assert identity_params({"EXIT_TIME": "late"}) == {"EXIT_TIME": "late"}
    # the legacy identity (no code fingerprint) folds the same way
    assert param_hash("s", "time", {"ENTRY_TIME_START": "09:30"}) == param_hash(
        "s", "time", {"ENTRY_TIME_START": "9:31 AM"})
    assert param_hash("s", "time", {"ENTRY_TIME_START": "09:30"}) != param_hash(
        "s", "time", {"ENTRY_TIME_START": "09:32"})


def test_every_clock_parameter_is_a_string_parameter():
    """identity_params folds the catalog's string parameters: they are all session clock times."""
    strings = [n for n, d in ALL_PARAMS.items() if d["param_type"] == "string"]
    assert "ENTRY_TIME_START" in strings and "EXIT_TIME" in strings
    for name in strings:
        assert identity_params({name: "09:30"}) == {name: "09:31"}, name
