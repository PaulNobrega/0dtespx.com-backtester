"""Finite parameter search space shared by every optimizer.

A space maps each swept parameter to an explicit list of canonical values
(see :mod:`backend.optimizers.params`). Parameters whose values are all
numbers are *ordered*: their values are sorted ascending and optimizers treat
neighbouring values as neighbours (Optuna samples an integer index, the GA
mutates to a nearby index). Clock-time parameters (``ENTRY_TIME_START``,
``EXIT_TIME`` ...) whose values are all session times are ordered too, by
the minute traded (the values keep their written form). Everything else
(weekday sets, method names, booleans) is *categorical*.

Candidates are addressed by a mixed-radix linear index, so the space never has
to be materialised: ``random.Random.sample(range(size), k)`` draws unique
candidates from spaces of any size.
"""

from __future__ import annotations

import itertools
import random
from typing import Any, Iterator, Optional, Sequence

from .params import canonical_key, canonical_value


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _clock_minutes(name: str, values: Sequence[Any]) -> Optional[list[int]]:
    """Minute traded for each value of a clock-time parameter, or None when not all are session times."""
    from ..param_catalog import TIME_PARAMS
    from ..signals.schedule import parse_clock_time

    if name not in TIME_PARAMS:
        return None
    minutes = [parse_clock_time(v) if isinstance(v, str) else None for v in values]
    return None if any(m is None for m in minutes) else minutes


def _canonical_sweep_item(name: str, item: Any) -> Any:
    """The catalog's canonical spelling of one swept value (graduated schedules).

    A schedule written as a list or in another order is the same candidate as
    its canonical text, so the space dedups them and :meth:`ParamSpace.indices_of`
    finds either spelling. Non-graduated parameters keep their (type-stable)
    canonical value unchanged.
    """
    from ..param_catalog import ALL_PARAMS, normalise_param_value

    if ALL_PARAMS.get(name, {}).get("param_type") == "graduated" and isinstance(item, (str, list, tuple)):
        return normalise_param_value(name, item)
    return item


class ParamSpace:
    """Cartesian product of per-parameter value lists."""

    def __init__(self, values: dict[str, Sequence[Any]]):
        if not values:
            raise ValueError("No sweep parameters were provided.")
        self.names: list[str] = []
        self.values: dict[str, list[Any]] = {}
        self.ordered: dict[str, bool] = {}
        for name, raw in values.items():
            unique: list[Any] = []
            seen: set[str] = set()
            for item in raw:
                item = canonical_value(_canonical_sweep_item(name, item))
                key = canonical_key(item)
                if key not in seen:
                    seen.add(key)
                    unique.append(item)
            if not unique:
                raise ValueError(f"Sweep parameter {name} has no values.")
            ordered = all(_is_number(v) for v in unique)
            if ordered:
                unique.sort()
            else:
                minutes = _clock_minutes(name, unique)
                if minutes is not None:  # session times: neighbouring minutes are neighbours
                    ordered = True
                    unique = [v for _m, v in sorted(zip(minutes, unique), key=lambda pair: pair[0])]
            self.names.append(name)
            self.values[name] = unique
            self.ordered[name] = ordered
        self._radices = [len(self.values[n]) for n in self.names]
        size = 1
        for radix in self._radices:
            size *= radix
        self.size = size

    # -- addressing -------------------------------------------------------

    def __len__(self) -> int:  # pragma: no cover - convenience
        return self.size

    def lengths(self) -> list[int]:
        return list(self._radices)

    def params_at(self, indices: Sequence[int]) -> dict[str, Any]:
        """Parameter dict for one index per parameter."""
        return {name: self.values[name][i] for name, i in zip(self.names, indices)}

    def indices_of(self, params: dict[str, Any]) -> tuple[int, ...]:
        """Inverse of :meth:`params_at` (values must belong to the space).

        The lookup folds a graduated schedule to its canonical text first, so
        a candidate written as a list or in another order finds its slot.
        """
        out = []
        for name in self.names:
            target = canonical_key(canonical_value(_canonical_sweep_item(name, params[name])))
            for i, value in enumerate(self.values[name]):
                if canonical_key(value) == target:
                    out.append(i)
                    break
            else:
                raise KeyError(f"{name}={params[name]!r} is not in the sweep space")
        return tuple(out)

    def unravel(self, linear: int) -> tuple[int, ...]:
        """Mixed-radix decode of a linear candidate index."""
        out = []
        for radix in reversed(self._radices):
            linear, rem = divmod(linear, radix)
            out.append(rem)
        return tuple(reversed(out))

    def ravel(self, indices: Sequence[int]) -> int:
        linear = 0
        for radix, i in zip(self._radices, indices):
            linear = linear * radix + i
        return linear

    def key(self, params: dict[str, Any]) -> str:
        """Identity of a candidate within this space."""
        return canonical_key({name: params[name] for name in self.names})

    # -- enumeration ------------------------------------------------------

    def iter_all(self) -> Iterator[dict[str, Any]]:
        """Every candidate in deterministic (row-major) order."""
        for combo in itertools.product(*(self.values[n] for n in self.names)):
            yield dict(zip(self.names, combo))

    def sample(self, rng: random.Random, count: int) -> list[dict[str, Any]]:
        """``count`` distinct candidates drawn uniformly without replacement."""
        count = min(count, self.size)
        return [self.params_at(self.unravel(i)) for i in rng.sample(range(self.size), count)]

    def random_unseen(
        self, rng: random.Random, seen: set[str], attempts: int = 256, enumerate_limit: int = 50000
    ) -> Optional[dict[str, Any]]:
        """A uniformly random candidate whose key is not in ``seen`` (None when
        the space is exhausted)."""
        if len(seen) >= self.size:
            return None
        for _ in range(attempts):
            params = self.params_at(self.unravel(rng.randrange(self.size)))
            if self.key(params) not in seen:
                return params
        if self.size <= enumerate_limit:
            unseen = [p for p in self.iter_all() if self.key(p) not in seen]
            return rng.choice(unseen) if unseen else None
        return None
