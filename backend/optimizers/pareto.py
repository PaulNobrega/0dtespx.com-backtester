"""Pareto (multi-objective) utilities: non-dominated sorting and crowding.

Pure functions over run rows (dicts such as ``backtest_runs`` rows or API
summaries), so they work on any batch whatever optimizer produced it.

Conventions
-----------
* An objective is ``{"metric": <key>, "direction": "maximize"|"minimize"}``.
* :func:`metric_value` reads one metric robustly: ``None``, booleans, NaN,
  infinities and unparseable strings are *unavailable*; ``Decimal`` and numeric
  strings are accepted. Drawdowns (``max_drawdown``, ``max_drawdown_pct``) are
  magnitudes per the metrics contract (lower is better); ``abs()`` is applied so
  a legacy row storing the drawdown as a negative number still ranks correctly.
* :func:`oriented` turns a row into a tuple where larger is always better
  (minimised objectives are negated). A row with any objective unavailable has
  no point: it is excluded from ranking and reported in ``excluded``.
* Ranks are 0-based: rank 0 is the Pareto front.

Algorithms
----------
* One objective: dense ranking of the values.
* Two objectives: O(N log N) sweep (sort by objective 1, then place each point
  in the first front whose best objective-2 value it beats).
* Three or more: efficient non-dominated sort with binary search over fronts
  (ENS-BS); dominance against a front is checked with numpy when available.
Duplicate points never dominate each other and always share a rank.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Optional, Sequence, TypedDict

#: Metrics stored as magnitudes (>= 0, lower is better).
DRAWDOWN_METRICS = frozenset({"max_drawdown", "max_drawdown_pct"})

_DIRECTION_ALIASES = {
    "max": "maximize", "maximize": "maximize", "maximise": "maximize",
    "min": "minimize", "minimize": "minimize", "minimise": "minimize",
}


class ObjectiveSpec(TypedDict):
    metric: str
    direction: str


Point = tuple[float, ...]


# ---------------------------------------------------------------------------
# Objectives and values
# ---------------------------------------------------------------------------


def normalise_direction(direction: Any) -> str:
    key = str(direction or "").strip().lower()
    if key not in _DIRECTION_ALIASES:
        raise ValueError(f"Unknown objective direction {direction!r}; use maximize or minimize.")
    return _DIRECTION_ALIASES[key]


def normalise_objectives(objectives: Iterable[Any]) -> list[ObjectiveSpec]:
    """Objectives as plain dicts (accepts dicts, pydantic models or pairs)."""
    out: list[ObjectiveSpec] = []
    for item in objectives or []:
        if isinstance(item, Mapping):
            metric, direction = item.get("metric"), item.get("direction")
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            metric, direction = item
        else:
            metric, direction = getattr(item, "metric", None), getattr(item, "direction", None)
        if not metric:
            raise ValueError("Every objective needs a metric.")
        out.append({"metric": str(metric), "direction": normalise_direction(direction)})
    return out


def parse_objectives(text: str) -> list[ObjectiveSpec]:
    """Parse ``"total_pnl:maximize,max_drawdown_pct:min"``."""
    out: list[ObjectiveSpec] = []
    for part in str(text or "").split(","):
        part = part.strip()
        if not part:
            continue
        metric, sep, direction = part.partition(":")
        if not sep:
            raise ValueError(f"Objective {part!r} must look like metric:maximize or metric:minimize.")
        out.append({"metric": metric.strip(), "direction": normalise_direction(direction)})
    if not out:
        raise ValueError("No objectives given.")
    return out


def _field(row: Any, metric: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(metric)
    return getattr(row, metric, None)


def metric_value(row: Any, metric: str) -> Optional[float]:
    """One metric as a finite float, or None when unavailable."""
    value = _field(row, metric)
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, Decimal):
            number = float(value)
        elif isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            number = float(Decimal(text))
        else:
            number = float(value)
    except (TypeError, ValueError, ArithmeticError, InvalidOperation):
        return None
    if not math.isfinite(number):
        return None
    if metric in DRAWDOWN_METRICS:
        number = abs(number)
    return number


def objective_values(row: Any, objectives: Sequence[ObjectiveSpec]) -> Optional[list[float]]:
    """The objectives' values in metric units (drawdowns as magnitudes);
    None if any is unavailable."""
    values = []
    for objective in objectives:
        value = metric_value(row, objective["metric"])
        if value is None:
            return None
        values.append(value)
    return values


def orient(values: Optional[Sequence[float]], objectives: Sequence[ObjectiveSpec]) -> Optional[Point]:
    """Values -> tuple where larger is better (minimised objectives negated)."""
    if values is None:
        return None
    out = []
    for value, objective in zip(values, objectives):
        if value is None:
            return None
        number = float(value)
        if not math.isfinite(number):
            return None
        out.append(number if objective["direction"] == "maximize" else -number)
    if len(out) != len(objectives):
        return None
    return tuple(out)


def oriented(row: Any, objectives: Sequence[ObjectiveSpec]) -> Optional[Point]:
    """A row's objective point, larger-is-better; None if any value is missing."""
    return orient(objective_values(row, objectives), objectives)


def dominates(a: Sequence[float], b: Sequence[float]) -> bool:
    """True when ``a`` is at least as good everywhere and better somewhere."""
    better = False
    for x, y in zip(a, b):
        if x < y:
            return False
        if x > y:
            better = True
    return better


# ---------------------------------------------------------------------------
# Non-dominated sorting
# ---------------------------------------------------------------------------


def non_dominated_sort_points(points: Sequence[Optional[Point]]) -> list[list[int]]:
    """Fronts (lists of indices into ``points``), best first.

    ``None`` points are skipped. Every front lists indices in a deterministic
    order (best objective-1 value first).
    """
    idx = [i for i, p in enumerate(points) if p is not None]
    if not idx:
        return []
    dims = {len(points[i]) for i in idx}
    if len(dims) != 1:
        raise ValueError("All points must have the same number of objectives.")
    m = dims.pop()
    order = sorted(idx, key=lambda i: tuple(-x for x in points[i]))
    if m == 1:
        return _sort_1d(order, points)
    if m == 2:
        return _sort_2d(order, points)
    return _sort_ens(order, points, m)


def _sort_1d(order: list[int], points) -> list[list[int]]:
    fronts: list[list[int]] = []
    previous = None
    for i in order:
        if previous is None or points[i] != previous:
            fronts.append([])
            previous = points[i]
        fronts[-1].append(i)
    return fronts


def _sort_2d(order: list[int], points) -> list[list[int]]:
    fronts: list[list[int]] = []
    best_second: list[float] = []  # max objective-2 per front; non-increasing
    previous = None
    previous_rank = -1
    for i in order:
        point = points[i]
        if point == previous:
            fronts[previous_rank].append(i)
            continue
        second = point[1]
        lo, hi = 0, len(best_second)
        while lo < hi:  # first front whose best objective-2 is below ours
            mid = (lo + hi) // 2
            if best_second[mid] < second:
                hi = mid
            else:
                lo = mid + 1
        if lo == len(fronts):
            fronts.append([i])
            best_second.append(second)
        else:
            fronts[lo].append(i)
            best_second[lo] = second
        previous, previous_rank = point, lo
    return fronts


class _FrontBuffer:
    """Growable 2-D array of the points in one front (numpy when available)."""

    def __init__(self, m: int, np_module):
        self.np = np_module
        self.m = m
        self.count = 0
        if np_module is not None:
            self.data = np_module.empty((16, m), dtype=float)
        else:
            self.rows: list[Point] = []

    def append(self, point: Point) -> None:
        if self.np is None:
            self.rows.append(point)
            return
        if self.count == len(self.data):
            grown = self.np.empty((len(self.data) * 2, self.m), dtype=float)
            grown[: self.count] = self.data[: self.count]
            self.data = grown
        self.data[self.count] = point
        self.count += 1

    def dominates(self, point: Point) -> bool:
        """Does any member dominate ``point``?"""
        if self.np is None:
            return any(dominates(row, point) for row in self.rows)
        block = self.data[: self.count]
        target = self.np.asarray(point, dtype=float)
        return bool(self.np.any(self.np.all(block >= target, axis=1) & self.np.any(block > target, axis=1)))


def _sort_ens(order: list[int], points, m: int) -> list[list[int]]:
    try:
        import numpy as np_module
    except ImportError:  # pragma: no cover - numpy ships with optuna
        np_module = None
    fronts: list[list[int]] = []
    buffers: list[_FrontBuffer] = []
    previous = None
    previous_rank = -1
    for i in order:
        point = points[i]
        if point == previous:
            fronts[previous_rank].append(i)
            continue
        # A point dominated by some member of front k is dominated by some
        # member of every earlier front (transitivity), so binary search works.
        lo, hi = 0, len(fronts)
        while lo < hi:
            mid = (lo + hi) // 2
            if buffers[mid].dominates(point):
                lo = mid + 1
            else:
                hi = mid
        if lo == len(fronts):
            fronts.append([])
            buffers.append(_FrontBuffer(m, np_module))
        fronts[lo].append(i)
        buffers[lo].append(point)
        previous, previous_rank = point, lo
    return fronts


def non_dominated_sort(rows: Sequence[Any], objectives: Sequence[ObjectiveSpec]) -> list[list[int]]:
    """Fronts of row indices; rows missing an objective value are excluded."""
    objectives = normalise_objectives(objectives)
    return non_dominated_sort_points([oriented(row, objectives) for row in rows])


def crowding_distance(front: Sequence[int], points: Sequence[Optional[Point]]) -> dict[int, float]:
    """NSGA-II crowding distance of each index in ``front`` (boundary = inf)."""
    distance = {i: 0.0 for i in front}
    if len(front) <= 2:
        return {i: math.inf for i in front}
    m = len(points[front[0]])
    for k in range(m):
        ordered = sorted(front, key=lambda i: points[i][k])
        lo, hi = points[ordered[0]][k], points[ordered[-1]][k]
        distance[ordered[0]] = distance[ordered[-1]] = math.inf
        if hi == lo:
            continue
        span = hi - lo
        for a, b, c in zip(ordered, ordered[1:], ordered[2:]):
            if distance[b] != math.inf:
                distance[b] += (points[c][k] - points[a][k]) / span
    return distance


@dataclass
class ParetoAnalysis:
    """Result of ranking a set of rows."""

    objectives: list[ObjectiveSpec]
    points: list[Optional[Point]]
    fronts: list[list[int]]
    ranks: dict[int, int] = field(default_factory=dict)
    crowding: dict[int, float] = field(default_factory=dict)
    excluded: list[int] = field(default_factory=list)

    @property
    def front(self) -> list[int]:
        return list(self.fronts[0]) if self.fronts else []


def analyse(rows: Sequence[Any], objectives: Sequence[Any]) -> ParetoAnalysis:
    """Ranks, fronts and crowding distances for ``rows`` (indices into rows)."""
    objectives = normalise_objectives(objectives)
    points = [oriented(row, objectives) for row in rows]
    fronts = non_dominated_sort_points(points)
    result = ParetoAnalysis(objectives=objectives, points=points, fronts=fronts)
    for rank, front in enumerate(fronts):
        for i in front:
            result.ranks[i] = rank
        result.crowding.update(crowding_distance(front, points))
    result.excluded = [i for i, p in enumerate(points) if p is None]
    return result


def pareto_front(rows: Sequence[Any], objectives: Sequence[Any]) -> list[Any]:
    """The non-dominated rows (rank 0)."""
    analysis = analyse(rows, objectives)
    return [rows[i] for i in analysis.front]


def best_index(rows: Sequence[Any], objective: Any) -> Optional[int]:
    """Index of the best row for one objective (ties -> earliest row)."""
    spec = normalise_objectives([objective])
    best = None
    best_point = None
    for i, row in enumerate(rows):
        point = oriented(row, spec)
        if point is None:
            continue
        if best_point is None or point[0] > best_point[0]:
            best, best_point = i, point
    return best
