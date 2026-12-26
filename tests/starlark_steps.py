"""Step meter for generated Starlark: a model of the platform's per-callback step budget.

Why a model
-----------
The platform refuses code whose callbacks run too long: its Validate answered one canonical
strategy with ``build_entry: strategy step budget exceeded: Starlark computation cancelled: too
many steps``. That wording is starlark-go's (``Thread.SetMaxExecutionSteps``): its interpreter
adds one step per bytecode instruction it executes in Starlark code. A call to a built-in (every
``ctx.*`` call, ``sorted``, ``len``, ``str.find`` ...) is one ``CALL`` instruction, whatever the
built-in does inside; a Starlark function called from anywhere (also a ``sorted`` key) adds its
own instructions.

The harness runs on ``starlark-pyo3`` (starlark-rust), which cannot count steps. Its only hook,
``EvalOptions(check_cancelled=...)``, is polled once per 1000 loop iterations (measured with
starlark-pyo3 2026.1.3: a 300 000-iteration loop polls it 300 times, a 100-iteration loop never,
and the statements inside a loop do not matter), so it can stop a runaway loop but cannot tell a
cheap loop from an expensive one.

How it meters
-------------
:func:`instrument` rewrites every function of a strategy so that each straight-line piece adds
the number of instructions starlark-go compiles it to (the cost model below), by calling
``_steps_(n)`` (a statement) or ``_steps_(n, value)`` (an expression that returns ``value``, for
code that runs conditionally: the right operand of ``and`` / ``or``, the branches of ``x if c else
y`` and every comprehension clause). ``_steps_`` is defined in Starlark (the harness prelude), so
values never leave the interpreter and the program computes exactly what it computed before;
only the meter's own calls are not counted. Top-level statements (constants) are not metered:
they run once, when the module loads.

Cost model (after go.starlark.net/internal/compile; one unit = one instruction):

* a name, a literal: 1; ``x.f``: x + 1; ``x[i]``: x + i + 1; ``x[a:b]``: x + a + b + 1 (+1 for
  each missing bound);
* a call: the callee expression + each argument (+1 per keyword name) + 1;
* a unary / binary operator, a comparison: operands + 1 (``not in``: + 2);
* ``[...]`` / ``(...)``: elements + 1; ``{...}``: 1 + per entry (key + value + 2);
* ``x and y`` / ``x or y`` as a value: x + 2, then + 1 + y when y runs; as a condition (``if``,
  comprehension ``if``, the test of ``a if c else b``): x + 1, then y as a condition;
* a statement expression: its cost + 1; ``x = e``: e + 1 (unpacking: + 1 + one per name);
  ``x[i] = e``: x + i + e + 1; ``x += e``: e + 3 (``x[i] += e``: x + i + e + 4); ``return e``:
  e + 1 (bare / falling off the end: 2); ``break`` / ``continue``: 1;
* ``for v in it``: it + 3 once, then 3 per iteration (+ 1 per extra unpacked name);
  comprehension clauses the same, + 2 per appended element (+ the element);
* jumps between ``if`` / ``else`` branches are not counted (starlark-go elides one of the two).

Limits: the model is not starlark-go's compiler, so absolute counts are estimates (the elided
jumps, peephole details and frame setup move them by a few percent); what it measures faithfully
is how the count grows with the work done (loop trips, chain rows, ladder strikes). The platform's
budget is not published: a threshold is placed between strategies that passed the live Validate
and the one it refused (``tests/test_strategy_step_budget.py``). Code the harness itself runs
(the mock ``ctx`` in the prelude) is never counted, as the platform's ``ctx`` is built in.
Error messages from metered code cite the rewritten source's line numbers.
"""

from __future__ import annotations

import ast
from typing import Optional

#: The meter function the rewritten code calls (defined in the harness prelude).
STEP_FN = "_steps_"

_TERMINAL_STMTS = (ast.Return, ast.Break, ast.Continue)


def _call(n: int, node: Optional[ast.expr] = None) -> ast.expr:
    args: list[ast.expr] = [ast.Constant(n)]
    if node is not None:
        args.append(node)
    return ast.Call(func=ast.Name(STEP_FN, ast.Load()), args=args, keywords=[])


def _wrap(n: int, node: ast.expr) -> ast.expr:
    """``node`` charged ``n`` when it is evaluated (unchanged when ``n`` is 0)."""
    return _call(n, node) if n else node


def _charge(n: int) -> list[ast.stmt]:
    return [ast.Expr(_call(n))] if n else []


class _Meter:
    """Rewrites one function body; every ``value`` / ``cond`` returns (new node, unconditional cost)."""

    # ------------------------------------------------------------ expressions
    def value(self, e: ast.expr) -> tuple[ast.expr, int]:
        method = getattr(self, "_v_" + type(e).__name__, None)
        if method is None:
            raise NotImplementedError("step meter: no cost for %s (line %s)" % (type(e).__name__,
                                                                                getattr(e, "lineno", "?")))
        return method(e)

    def _sum(self, items: list[ast.expr]) -> tuple[list[ast.expr], int]:
        out, n = [], 0
        for x in items:
            if isinstance(x, ast.Starred):
                y, c = self.value(x.value)
                x.value = y
                out.append(x)
            else:
                y, c = self.value(x)
                out.append(y)
            n += c
        return out, n

    def _v_Name(self, e):
        return e, 1

    def _v_Constant(self, e):
        return e, 1

    def _v_Attribute(self, e):
        e.value, n = self.value(e.value)
        return e, n + 1

    def _v_Subscript(self, e):
        e.value, n = self.value(e.value)
        if isinstance(e.slice, ast.Slice):
            for part in ("lower", "upper", "step"):
                sub = getattr(e.slice, part)
                if sub is None:
                    n += 1
                else:
                    y, c = self.value(sub)
                    setattr(e.slice, part, y)
                    n += c
            return e, n + 1
        e.slice, c = self.value(e.slice)
        return e, n + c + 1

    def _v_Call(self, e):
        e.func, n = self.value(e.func)
        e.args, c = self._sum(e.args)
        n += c
        for kw in e.keywords:
            kw.value, c = self.value(kw.value)
            n += c + (1 if kw.arg is not None else 0)
        return e, n + 1

    def _v_BinOp(self, e):
        e.left, a = self.value(e.left)
        e.right, b = self.value(e.right)
        return e, a + b + 1

    def _v_UnaryOp(self, e):
        e.operand, n = self.value(e.operand)
        return e, n + 1

    def _v_Compare(self, e):
        if len(e.ops) != 1:
            raise NotImplementedError("step meter: chained comparison (not Starlark)")
        e.left, a = self.value(e.left)
        right, b = self.value(e.comparators[0])
        e.comparators = [right]
        return e, a + b + (2 if isinstance(e.ops[0], ast.NotIn) else 1)

    def _v_BoolOp(self, e):
        # left-associative: ((v0 op v1) op v2); each operator DUP + CJMP, POP + operand when reached
        first, n = self.value(e.values[0])
        values = [first]
        for v in e.values[1:]:
            y, c = self.value(v)
            values.append(_wrap(1 + c, y))
            n += 2
        e.values = values
        return e, n

    def _v_IfExp(self, e):
        test, n = self.cond(e.test)
        body, a = self.value(e.body)
        orelse, b = self.value(e.orelse)
        return ast.IfExp(test, _wrap(a + 1, body), _wrap(b, orelse)), n

    def _v_List(self, e):
        e.elts, n = self._sum(e.elts)
        return e, n + 1

    _v_Tuple = _v_List

    def _v_Dict(self, e):
        n = 1
        keys, values = [], []
        for k, v in zip(e.keys, e.values):
            if k is None:
                raise NotImplementedError("step meter: ** in a dict literal (not Starlark)")
            k2, a = self.value(k)
            v2, b = self.value(v)
            keys.append(k2)
            values.append(v2)
            n += a + b + 2
        e.keys, e.values = keys, values
        return e, n

    def _comprehension(self, generators: list[ast.comprehension]) -> int:
        """Rewrite the clauses; returns the cost charged where the comprehension starts."""
        start = 0
        for i, g in enumerate(generators):
            it, c = self.value(g.iter)
            per_outer = c + 3          # iterable, ITERPUSH, the last ITERJMP, ITERPOP
            if i == 0:
                start += per_outer + 1  # + MAKELIST / MAKEDICT
                g.iter = it
            else:
                g.iter = _wrap(per_outer, it)
            g.target, c = self._target(g.target)
            per_trip = 2 + c            # ITERJMP, the names, the JMP back
            ifs: list[ast.expr] = [_call(per_trip)]
            for cond in g.ifs:
                y, c = self.cond(cond)
                ifs.append(_wrap(c, y))
            g.ifs = ifs
        return start

    def _v_ListComp(self, e):
        start = self._comprehension(e.generators)
        elt, c = self.value(e.elt)
        e.elt = _wrap(c + 2, elt)       # DUP, the element, APPEND
        return e, start

    def _v_DictComp(self, e):
        start = self._comprehension(e.generators)
        key, a = self.value(e.key)
        value, b = self.value(e.value)
        e.key = _wrap(a + b + 2, key)   # DUP, key, value, SETDICT
        e.value = value
        return e, start

    def _v_Lambda(self, e):
        body, c = self.value(e.body)
        e.body = _wrap(c + 1, body)     # + RETURN
        defaults, n = self._sum(e.args.defaults)
        e.args.defaults = defaults
        return e, n + 2                 # MAKEFUNC (+ its tuple)

    # ------------------------------------------------------------- conditions
    def cond(self, e: ast.expr) -> tuple[ast.expr, int]:
        """``e`` as a branch condition (starlark-go's ``ifelse``): no value is materialised."""
        if isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.Not):
            e.operand, n = self.cond(e.operand)
            return e, n
        if isinstance(e, ast.BoolOp):
            left = e.values[0] if len(e.values) == 2 else ast.BoolOp(e.op, e.values[:-1])
            x, n = self.value(left)
            y, c = self.cond(e.values[-1])
            return ast.BoolOp(e.op, [x, _wrap(c, y)]), n + 1
        if isinstance(e, ast.Compare) and len(e.ops) == 1 and isinstance(e.ops[0], ast.NotIn):
            e.left, a = self.value(e.left)
            right, b = self.value(e.comparators[0])
            e.comparators = [right]
            return e, a + b + 2         # IN, CJMP (the NOT is folded into the jump)
        x, n = self.value(e)
        return x, n + 1                 # + CJMP

    # ------------------------------------------------------------- statements
    def body(self, stmts: list[ast.stmt]) -> list[ast.stmt]:
        out: list[ast.stmt] = []
        for s in stmts:
            out += self.stmt(s)
        return out or [ast.Pass()]

    def _target(self, t: ast.expr) -> tuple[ast.expr, int]:
        if isinstance(t, ast.Name):
            return t, 1
        if isinstance(t, (ast.Tuple, ast.List)):
            n = 1
            elts = []
            for x in t.elts:
                y, c = self._target(x)
                elts.append(y)
                n += c
            t.elts = elts
            return t, n
        if isinstance(t, ast.Subscript):
            t.value, a = self.value(t.value)
            t.slice, b = self.value(t.slice)
            return t, a + b + 1
        if isinstance(t, ast.Attribute):
            t.value, a = self.value(t.value)
            return t, a + 1
        raise NotImplementedError("step meter: assignment to %s" % type(t).__name__)

    def stmt(self, s: ast.stmt) -> list[ast.stmt]:
        if isinstance(s, ast.Expr):
            s.value, n = self.value(s.value)
            return _charge(n + 1) + [s]
        if isinstance(s, ast.Assign):
            s.value, n = self.value(s.value)
            targets = []
            for t in s.targets:
                y, c = self._target(t)
                targets.append(y)
                n += c
            s.targets = targets
            return _charge(n) + [s]
        if isinstance(s, ast.AugAssign):
            s.value, n = self.value(s.value)
            t = s.target
            if isinstance(t, ast.Name):
                return _charge(n + 3) + [s]
            if isinstance(t, ast.Subscript):
                t.value, a = self.value(t.value)
                t.slice, b = self.value(t.slice)
                return _charge(n + a + b + 4) + [s]
            if isinstance(t, ast.Attribute):
                t.value, a = self.value(t.value)
                return _charge(n + a + 4) + [s]
            raise NotImplementedError("step meter: augmented assignment to %s" % type(t).__name__)
        if isinstance(s, ast.Return):
            if s.value is None:
                return _charge(2) + [s]
            s.value, n = self.value(s.value)
            return _charge(n + 1) + [s]
        if isinstance(s, ast.If):
            s.test, n = self.cond(s.test)
            s.body = self.body(s.body)
            if s.orelse:
                s.orelse = self.body(s.orelse)
            return _charge(n) + [s]
        if isinstance(s, ast.For):
            if s.orelse:
                raise NotImplementedError("step meter: for/else (not Starlark)")
            s.iter, n = self.value(s.iter)
            target, c = self._target(s.target)
            s.target = target
            s.body = _charge(2 + c) + self.body(s.body)
            return _charge(n + 3) + [s]
        if isinstance(s, (ast.Break, ast.Continue)):
            return _charge(1) + [s]
        if isinstance(s, ast.Pass):
            return [s]
        if isinstance(s, ast.FunctionDef):
            defaults, n = self._sum(s.args.defaults)
            s.args.defaults = defaults
            instrument_function(s)
            return _charge(n + 3) + [s]   # MAKEFUNC, its tuple, SETLOCAL
        raise NotImplementedError("step meter: no cost for statement %s (line %s)" % (type(s).__name__, s.lineno))


def instrument_function(fn: ast.FunctionDef) -> ast.FunctionDef:
    """Meter ``fn``'s body in place (falling off its end costs NONE + RETURN)."""
    body = _Meter().body(fn.body)
    if not isinstance(fn.body[-1], _TERMINAL_STMTS):
        body += _charge(2)
    fn.body = body
    return fn


def instrument(code: str) -> str:
    """``code`` with every top-level function metered (see the module docstring).

    Top-level statements other than ``def`` keep their original text; each ``def`` is replaced
    by its metered rewrite (comments inside functions are dropped).
    """
    tree = ast.parse(code)
    lines = code.splitlines(keepends=True)
    out: list[str] = []
    at = 0  # next original line (0-based) still to copy
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        first = node.lineno - 1 - len(node.decorator_list)
        out += lines[at:first]
        out.append(ast.unparse(ast.fix_missing_locations(instrument_function(node))) + "\n")
        at = node.end_lineno
    out += lines[at:]
    return "".join(out)
