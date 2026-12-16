"""Deterministic 'rule lane' for the calculator fixture.

The planner turns an arithmetic goal into abstract keys; the selector maps a key
to an offered candidate by name. Neither knows element ids in advance, so the
same code works on the fixture and on the real Calculator AX tree.
"""
from __future__ import annotations

import ast
import operator
import re

from ..types import Action, Candidate, Observation, Op

SYNONYMS: dict[str, tuple[str, ...]] = {
    "*": ("multiply", "×", "*", "times"),
    "/": ("divide", "÷", "/"),
    "+": ("add", "plus", "+"),
    "-": ("subtract", "minus", "−", "-"),
    "=": ("equals", "=", "equal"),
    "AC": ("all clear", "clear", "ac", "c"),
    ".": ("point", "decimal", "decimal point", "."),
}
_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
for _d in range(10):
    SYNONYMS[str(_d)] = (str(_d), _WORDS[_d])

_EXPR = re.compile(r"^[\d.\s+\-*/]+$")
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def _canon(expression: str) -> str:
    expr = expression.replace("×", "*").replace("÷", "/").replace(" x ", "*")
    if not _EXPR.match(expr) or "**" in expr or "//" in expr:
        raise ValueError(f"not a simple arithmetic expression: {expression!r}")
    # One binary operator only: chained-entry vs. precedence semantics differ between
    # calculator modes, and the fixture should not pretend to settle that.
    if len(re.findall(r"(?<=[\d.])\s*[+\-*/]", expr)) > 1:
        raise ValueError("fixture supports a single binary operation, e.g. '789 * 36'")
    return expr


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.left), _eval(node.right))
    raise ValueError("unsupported expression")


def plan_keys(expression: str) -> list[str]:
    """'789 × 36' -> ['AC','7','8','9','*','3','6','=']"""
    expr = _canon(expression)
    keys = ["AC"]
    for ch in expr.replace(" ", ""):
        keys.append(ch)
    keys.append("=")
    return keys


def expected_result(expression: str) -> str:
    v = _eval(ast.parse(_canon(expression), mode="eval").body)
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def _norm(s: str | None) -> str:
    return (s or "").strip().lower()


def select(key: str, obs: Observation) -> Candidate | None:
    names = SYNONYMS.get(key, (key,))
    for want in names:   # synonym order = preference order
        for c in obs.candidates:
            if c.op is Op.PRESS and _norm(c.name) == want:
                return c
    return None


def rule_decide(key: str, obs: Observation) -> Action | None:
    c = select(key, obs)
    return Action(generation=obs.generation, target=c.id, op=c.op, source="rule") if c else None
