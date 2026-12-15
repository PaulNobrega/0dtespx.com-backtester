"""Unit tests for param_hash deduplication logic.

The dedup hash is SHA-256 of canonical sorted JSON containing
(strategy_id, signal_type, effective params). Verifies:
- determinism (same input -> same hash regardless of key order)
- uniqueness (different inputs -> different hashes)
- canonical serialization (separators, sort_keys)
"""

import hashlib
import json

import pytest

from backend.optimizers.manager import OptimizerManager


@pytest.fixture
def mgr():
    return OptimizerManager()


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

    def test_float_int_distinct(self):
        # 1 and 1.0 serialize differently in JSON -> different hashes
        mgr = OptimizerManager()
        h1 = mgr.calculate_param_hash("s", "orb", {"a": 1})
        h2 = mgr.calculate_param_hash("s", "orb", {"a": 1.0})
        assert h1 != h2