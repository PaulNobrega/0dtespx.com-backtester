"""Unit tests for param_hash deduplication logic.

The dedup hash is SHA-256 of canonical sorted JSON containing
(strategy_id, signal_type, canonical params) plus, for sweeps, the generated
code fingerprint and the data source. Verifies:
- determinism (same input -> same hash regardless of key order)
- uniqueness (different inputs -> different hashes)
- type stability (12 and 12.0 are the same value; OPT-10)
- code/data-source identity (OPT-1, OPT-9)
- canonical serialization (separators, sort_keys)
"""

import hashlib
import json
from decimal import Decimal

import pytest

from backend.optimizers.manager import OptimizerManager
from backend.optimizers.params import code_fingerprint


class _NoDatabase:
    """The hash helpers never touch storage; fail loudly if they start to."""

    def __getattr__(self, name):
        raise AssertionError(f"param hashing unexpectedly used the database ({name})")


@pytest.fixture
def mgr():
    return OptimizerManager(db=_NoDatabase())


class TestParamHash:
    def test_key_order_independent(self, mgr):
        """Key order must not change the hash (canonical sorted JSON)."""
        h1 = mgr.calculate_param_hash("s1", "orb_dual", {"a": 1, "b": 2, "c": 3})
        h2 = mgr.calculate_param_hash("s1", "orb_dual", {"c": 3, "b": 2, "a": 1})
        assert h1 == h2

    def test_nested_key_order_independent(self, mgr):
        h1 = mgr.calculate_param_hash(
            "s1", "orb", {"nested": {"x": 1, "y": 2}, "z": 3}
        )
        h2 = mgr.calculate_param_hash(
            "s1", "orb", {"z": 3, "nested": {"y": 2, "x": 1}}
        )
        assert h1 == h2

    def test_strategy_id_matters(self, mgr):
        h1 = mgr.calculate_param_hash("alpha", "orb", {"a": 1})
        h2 = mgr.calculate_param_hash("beta", "orb", {"a": 1})
        assert h1 != h2

    def test_signal_type_matters(self, mgr):
        h1 = mgr.calculate_param_hash("s1", "orb", {"a": 1})
        h2 = mgr.calculate_param_hash("s1", "time", {"a": 1})
        assert h1 != h2

    def test_param_value_matters(self, mgr):
        h1 = mgr.calculate_param_hash("s1", "orb", {"a": 1})
        h2 = mgr.calculate_param_hash("s1", "orb", {"a": 2})
        assert h1 != h2

    def test_extra_param_matters(self, mgr):
        h1 = mgr.calculate_param_hash("s1", "orb", {"a": 1})
        h2 = mgr.calculate_param_hash("s1", "orb", {"a": 1, "b": 2})
        assert h1 != h2

    def test_hash_format(self, mgr):
        h = mgr.calculate_param_hash("s1", "orb", {"a": 1})
        assert isinstance(h, str)
        assert len(h) == 16
        int(h, 16)  # must be valid hex

    def test_matches_manual_sha256(self, mgr):
        """Verify the hash matches an independent SHA-256 computation."""
        params = {"b": 2, "a": 1}
        canonical = {
            "strategy_id": "s1",
            "signal_type": "orb",
            "params": params,
        }
        json_str = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
        expected = hashlib.sha256(json_str.encode("utf-8")).hexdigest()[:16]
        assert mgr.calculate_param_hash("s1", "orb", params) == expected

    def test_collision_resistance_sample(self, mgr):
        """Generate many hashes; ensure no collisions in a sample."""
        hashes = set()
        for i in range(500):
            h = mgr.calculate_param_hash(f"strategy_{i}", "orb", {"x": i, "y": i * 2})
            assert h not in hashes, f"collision at i={i}"
            hashes.add(h)


class TestCanonicalJson:
    def test_separators_no_spaces(self):
        obj = {"b": 1, "a": [1, 2]}
        s = json.dumps(obj, sort_keys=True, separators=(",", ":"))
        assert " " not in s
        assert s == '{"a":[1,2],"b":1}'

    def test_int_and_equal_float_hash_alike(self, mgr):
        """OPT-10: the same parameter value gives the same dedup key whatever
        its JSON type (a range sweep's 12.0 vs a base value 12)."""
        h1 = mgr.calculate_param_hash("s", "orb", {"a": 1})
        h2 = mgr.calculate_param_hash("s", "orb", {"a": 1.0})
        assert h1 == h2
        assert mgr.calculate_param_hash("s", "orb", {"a": Decimal("12.00")}) == \
            mgr.calculate_param_hash("s", "orb", {"a": 12})
        # Range accumulation noise (0.1 + 0.2) is the same value as 0.3.
        assert mgr.calculate_param_hash("s", "orb", {"a": 0.1 + 0.2}) == \
            mgr.calculate_param_hash("s", "orb", {"a": 0.3})
        assert mgr.calculate_param_hash("s", "orb", {"a": [1.0, 2]}) == \
            mgr.calculate_param_hash("s", "orb", {"a": [1, 2.0]})

    def test_distinct_values_and_types_stay_distinct(self, mgr):
        h = mgr.calculate_param_hash
        assert h("s", "orb", {"a": 0.1}) != h("s", "orb", {"a": 0.10001})
        assert h("s", "orb", {"a": True}) != h("s", "orb", {"a": 1})
        assert h("s", "orb", {"a": "1"}) != h("s", "orb", {"a": 1})


class TestRunIdentity:
    """OPT-1 / OPT-9: a cached result is only reused for the same code on the
    same kind of backend."""

    CODE = "# Generated: 2026-01-01 10:00:00\nSHORT_PUT_DELTA = 0.1\nrun()\n"

    def test_generated_timestamp_does_not_change_fingerprint(self):
        later = self.CODE.replace("2026-01-01 10:00:00", "2026-12-21 23:59:59")
        assert code_fingerprint(self.CODE) == code_fingerprint(later)
        assert code_fingerprint(self.CODE.replace("\n", "\r\n")) == code_fingerprint(self.CODE)

    def test_any_code_change_changes_fingerprint(self):
        changed = self.CODE.replace("run()", "run(exit_mode='close')")
        assert code_fingerprint(self.CODE) != code_fingerprint(changed)
        assert code_fingerprint("") is None and code_fingerprint(None) is None

    def test_code_and_data_source_are_part_of_the_key(self, mgr):
        fp = code_fingerprint(self.CODE)
        other = code_fingerprint(self.CODE + "# changed\n")
        live = mgr.calculate_param_hash("s", "orb", {"a": 1}, fp, "live")
        assert live == mgr.calculate_param_hash("s", "orb", {"a": 1.0}, fp, "live")
        assert live != mgr.calculate_param_hash("s", "orb", {"a": 1}, fp, "mock")
        assert live != mgr.calculate_param_hash("s", "orb", {"a": 1}, other, "live")
        assert live != mgr.calculate_param_hash("s", "orb", {"a": 1})  # legacy key

    def test_matches_manual_sha256_with_identity(self, mgr):
        params = {"b": 2.0, "a": 1}
        canonical = {"strategy_id": "s1", "signal_type": "orb", "params": {"a": 1, "b": 2},
                     "code": "f" * 64, "data_source": "live"}
        json_str = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
        expected = hashlib.sha256(json_str.encode("utf-8")).hexdigest()[:16]
        assert mgr.calculate_param_hash("s1", "orb", params, "f" * 64, "live") == expected