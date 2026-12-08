"""Scientific calculator for the AI. Walks the syntax tree itself: no eval, no names, attributes or calls beyond the table below."""
from __future__ import annotations

import ast
import json
import math
import operator
import statistics

MAX_ITEMS = 5000
MAX_BIG = 1000            # largest exponent / factorial / combination argument


def _bounded(*values):
    if any(abs(v) > MAX_BIG for v in values):
        raise ValueError(f"argument larger than {MAX_BIG}")


def _pow(a, b):
    _bounded(b)
    return math.pow(a, b)


def _flat(args):
    return list(args[0]) if len(args) == 1 and isinstance(args[0], list) else list(args)


def _npv(rate, flows):
    return sum(v / (1 + rate) ** i for i, v in enumerate(flows))


def _irr(flows):
    """Bisection on npv; the first flow is at time 0."""
    lo, hi = -0.99, 10.0
    if len(flows) > 500 or _npv(lo, flows) * _npv(hi, flows) > 0:
        raise ValueError("no single IRR between -99% and 1000%")
    for _ in range(200):
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if _npv(lo, flows) * _npv(mid, flows) <= 0 else (mid, hi)
    return mid


def _factorial(n):
    _bounded(n)
    return math.factorial(n)


def _comb(n, k):
    _bounded(n, k)
    return math.comb(n, k)


def _perm(n, k):
    _bounded(n, k)
    return math.perm(n, k)


FUNCTIONS = {
    **{name: getattr(math, name) for name in ("sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sinh", "cosh", "tanh",
                                              "asinh", "acosh", "atanh", "sqrt", "exp", "log10", "log2", "floor", "ceil",
                                              "radians", "degrees")},
    "ln": math.log, "log": math.log,                     # log(x, base)
    "root": lambda x, n: _pow(x, 1 / n), "pow": _pow, "abs": abs, "round": round,
    "factorial": _factorial, "comb": _comb, "perm": _perm,
    "min": lambda *a: min(_flat(a)), "max": lambda *a: max(_flat(a)), "sum": lambda *a: math.fsum(_flat(a)),
    "mean": lambda *a: statistics.fmean(_flat(a)), "median": lambda *a: statistics.median(_flat(a)),
    "stdev": lambda *a: statistics.stdev(_flat(a)), "variance": lambda *a: statistics.variance(_flat(a)),
    "correlation": statistics.correlation,
    "cagr": lambda start, end, years: _pow(end / start, 1 / years) - 1, "npv": _npv, "irr": _irr,
}
CONSTANTS = {"pi": math.pi, "e": math.e}
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Mod: operator.mod, ast.Pow: _pow, ast.UAdd: operator.pos, ast.USub: operator.neg}


def _value(node):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.Name) and node.id in CONSTANTS:
        return CONSTANTS[node.id]
    if isinstance(node, (ast.List, ast.Tuple)) and len(node.elts) <= MAX_ITEMS:
        return [_value(n) for n in node.elts]
    if isinstance(node, (ast.BinOp, ast.UnaryOp)) and type(node.op) in _OPS:
        args = [_value(n) for n in ((node.left, node.right) if isinstance(node, ast.BinOp) else (node.operand,))]
        if any(isinstance(a, list) for a in args):
            raise ValueError("arithmetic on a list")
        out = _OPS[type(node.op)](*args)
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCTIONS and not node.keywords:
        out = FUNCTIONS[node.func.id](*[_value(n) for n in node.args])
    else:
        raise ValueError("only numbers, lists, + - * / ** %, pi, e and the listed functions are allowed")
    if isinstance(out, int) and out.bit_length() > 10000:
        raise ValueError("result too large")
    return out


def calculate(expression: str):
    if not isinstance(expression, str) or len(expression) > 20000:
        raise ValueError("expression too long")
    return _value(ast.parse(expression.strip(), mode="eval").body)


TOOL = {"type": "function", "function": {
    "name": "calculator",
    "description": "Scientific calculator. Use it for every derived number. + - * / ** %, parentheses, [lists], pi, e and: "
                   + ", ".join(FUNCTIONS) + ".",
    "parameters": {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}}}


def run(args) -> str:
    try:
        args = json.loads(args) if isinstance(args, str) else args
        return f"{args['expression']} = {calculate(args['expression'])}"
    except Exception as exc:
        return f"Calculator error: {exc}"
