"""Named design parameters and expression bindings.

A plan stays literal: every bound field holds a number. ``bindings`` record which fields derive from which
parameters, so normalization can write them and validation can prove the stored numbers still follow. Expressions are
a whitelisted arithmetic AST over parameter keys and numbers; nothing else is evaluated (no attributes, subscripts,
keywords, comparisons or names besides parameters).
"""

from __future__ import annotations

import ast
import copy
import math
import operator
from collections.abc import Callable, Mapping
from typing import Any

from ..cad.mirror_reqs import is_mirror_interface
from ..errors import AppError

FUNCTIONS: dict[str, tuple[Callable[..., float], int | None]] = {
    "sqrt": (math.sqrt, 1), "sin": (math.sin, 1), "cos": (math.cos, 1), "tan": (math.tan, 1),
    "atan2": (math.atan2, 2), "radians": (math.radians, 1), "degrees": (math.degrees, 1),
    "min": (min, None), "max": (max, None), "abs": (abs, 1),
}
_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
           ast.Pow: operator.pow}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
MAX_NODES = 256
#: Plan collections whose numbers a binding may drive. Graph identity, authority records (decisions, hard constraints,
#: questions: adoption rewrites decisions from the human source) and the bindings never are.
BINDABLE = frozenset({"part_requirements", "instances", "relations", "interfaces", "facts"})
TOLERANCE = {"rel_tol": 1e-12, "abs_tol": 1e-9}


class ExpressionError(ValueError):
    pass


def _parse(expr: str) -> ast.Expression:
    try:
        tree = ast.parse(expr, mode="eval")
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ExpressionError(f"not an arithmetic expression: {exc.__class__.__name__}") from exc
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise ExpressionError(f"expression exceeds {MAX_NODES} syntax nodes")
    return tree


def names(expr: str) -> set[str]:
    """Parameter names an expression reads (function names excluded)."""
    tree = _parse(expr)
    calls = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and id(node) not in calls}


def evaluate(expr: str, values: Mapping[str, float]) -> float:
    """Finite real value of a whitelisted expression; :class:`ExpressionError` names the first refused construct."""

    def walk(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return float(node.value)  # float powers overflow instead of building unbounded integers
        if isinstance(node, ast.Name):
            if node.id not in values:
                raise ExpressionError(f"unknown parameter {node.id!r}")
            return float(values[node.id])
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            return _BINARY[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _UNARY[type(node.op)](walk(node.operand))
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCTIONS
                and not node.keywords and not any(isinstance(a, ast.Starred) for a in node.args)):
            function, arity = FUNCTIONS[node.func.id]
            if not node.args or arity is not None and len(node.args) != arity:
                raise ExpressionError(f"{node.func.id} takes {arity or 'one or more'} argument(s)")
            return function(*(walk(a) for a in node.args))
        raise ExpressionError(f"{node.__class__.__name__} is not allowed; use numbers, parameter keys, + - * / ** "
                              f"and {', '.join(FUNCTIONS)}")

    try:
        value = walk(_parse(expr))
    except ExpressionError:
        raise
    except (ArithmeticError, ValueError, TypeError) as exc:
        raise ExpressionError(f"cannot be evaluated: {exc}") from exc
    if not isinstance(value, float) or not math.isfinite(value):
        raise ExpressionError("does not give a finite real number")
    return value


def _fail(code: str, message: str, **details: Any) -> None:
    raise AppError(422, code, message, details)


def parameter_values(data: dict[str, Any]) -> dict[str, float]:
    """Unique, in-bounds parameter values; keys never shadow a function name."""
    values: dict[str, float] = {}
    for index, parameter in enumerate(data.get("parameters") or []):
        key, value = parameter["key"], parameter["value"]
        if key in values or key in FUNCTIONS:
            _fail("design_parameter_invalid", "parameter keys must be unique and must not be a function name",
                  key=key, index=index)
        low, high = parameter.get("min"), parameter.get("max")
        if low is not None and value < low or high is not None and value > high:
            _fail("design_parameter_invalid", "parameter value is outside its declared bounds",
                  key=key, value=value, min=low, max=high)
        values[key] = float(value)
    return values


def _child(node: Any, key: Any) -> Any:
    if isinstance(node, dict) and isinstance(key, str) and key in node:
        return node[key]
    if isinstance(node, list) and type(key) is int and 0 <= key < len(node):
        return node[key]
    raise KeyError(key)


def _derived(data: dict[str, Any], path: list[Any]) -> str | None:
    """Why a path is server-derived (never a binding target), else None."""
    head = path[0]
    if head == "part_requirements" and any(d.get("mirror_of") and d["key"] == path[1] for d in data["definitions"]):
        return "a mirrored definition derives its requirements from its source"
    if head == "interfaces" and is_mirror_interface(_child(data["interfaces"], path[1]), data["definitions"]):
        return "a mirrored interface follows its source interface"
    return None


def server_written(data: dict[str, Any], path: list[Any]) -> str | None:
    """Why normalization writes the field at ``path`` (a binding target or a derived field), so no question or answer
    may set it, else None. A parameter value is the editable input such fields follow."""
    if any(list(binding["field_path"]) == list(path) for binding in data.get("bindings") or []):
        return "a binding computes this field; ask for the parameter its expression reads instead"
    try:
        return _derived(data, path)
    except (KeyError, IndexError, TypeError):
        return None


def _targets(data: dict[str, Any]) -> list[tuple[dict[str, Any], Any, Any, str]]:
    """(container, last key, current value, expression) of every binding, after the path contract is checked."""
    out, seen = [], set()
    for index, binding in enumerate(data.get("bindings") or []):
        path = binding["field_path"]
        where = {"binding": index, "field_path": path}
        if tuple(path) in seen:
            _fail("design_binding_invalid", "a field can have only one binding", **where)
        seen.add(tuple(path))
        if path[0] not in BINDABLE:
            _fail("design_binding_invalid", "bindings drive plan geometry and records only",
                  allowed=sorted(BINDABLE), fix="parameters are independent inputs: write a derived value as an expression "
                  "of parameters in each binding that uses it", **where)
        try:
            node = data
            for key in path[:-1]:
                node = _child(node, key)
            value = _child(node, path[-1])
            reason = _derived(data, path)
        except (KeyError, IndexError, TypeError):
            _fail("design_binding_invalid", "binding field_path does not address an existing plan field", **where)
        if reason:
            _fail("design_binding_invalid", reason, **where)
        if type(value) not in (int, float):
            _fail("design_binding_invalid", "a binding must address one numeric scalar", actual_type=type(value).__name__,
                  **where)
        out.append((node, path[-1], value, binding["expr"]))
    return out


def _evaluated(values: Mapping[str, float], index: int, expr: str, current: Any) -> float | int:
    try:
        result = evaluate(expr, values)
    except ExpressionError as exc:
        _fail("design_binding_invalid", f"binding expression {exc}", binding=index, expr=expr,
              parameters=sorted(values))
    if type(current) is int:  # integer fields (pattern shifts) stay integers
        if not result.is_integer():
            _fail("design_binding_invalid", "binding gives a fraction for an integer field", binding=index,
                  expr=expr, value=result)
        return int(result)
    return result


def apply_bindings(data: dict[str, Any]) -> dict[str, Any]:
    """A copy with every bound field set to its evaluated expression (canonical JSON in, canonical JSON out)."""
    out = copy.deepcopy(data)
    values = parameter_values(out)
    for index, (node, key, current, expr) in enumerate(_targets(out)):
        node[key] = _evaluated(values, index, expr, current)
    return out


def check_bindings(data: dict[str, Any]) -> None:
    """Stored numbers equal their bindings; parameters are in bounds; every path is one numeric scalar."""
    values = parameter_values(data)
    for index, (node, key, current, expr) in enumerate(_targets(data)):
        expected = _evaluated(values, index, expr, current)
        if not math.isclose(current, expected, **TOLERANCE):
            _fail("design_binding_mismatch", "a bound field differs from its expression; normalize the plan again",
                  binding=index, field_path=data["bindings"][index]["field_path"], stored=current, expected=expected)
