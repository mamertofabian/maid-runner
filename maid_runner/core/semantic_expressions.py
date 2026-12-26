"""Bounded typed predicates. Project code never runs in this module."""

from __future__ import annotations

import ast
import operator
import re
from dataclasses import dataclass, field
from typing import Callable

from .semantic_contract import _MAX, _MIN, _limits, _validate_binding
from .types import ArtifactSpec

_Values = tuple[int | bool, ...]
_Expression = Callable[[_Values], int | bool]
_OP = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}
_TOKEN = re.compile(r"[A-Za-z_][a-zA-Z_0-9]*|[0-9]+|==|!=|<=|>=|[()<>+*-]|[ \t]+")


def _scalar_kind(declared: str | None) -> str:
    """Keep predicate types independent of the native artifact declaration."""
    if declared in ("int", "number"):
        return "int"
    if declared in ("bool", "boolean"):
        return "bool"
    raise ValueError("Unknown semantic scalar type")


def _checked(value, limits):
    if not limits[0] <= value <= limits[1]:
        raise OverflowError("semantic integer overflow")
    return value


def _syntax(text, paths=False):
    position = depth = 0
    while position < len(text):
        if paths and text[position] == ".":
            position += 1
            continue
        match = _TOKEN.match(text, position)
        if not match:
            raise ValueError
        token = match.group()
        position = match.end()
        if token == "(":
            depth += 1
        if token == ")":
            depth -= 1
        if not 0 <= depth <= 16:
            raise ValueError
        if token[0].isdigit() and (
            len(token) > 19 or (position < len(text) and text[position] in "_xXbBoO")
        ):
            raise ValueError
    return ast.parse(text.strip(), mode="eval").body


def _prepare(
    text,
    names,
    location,
    *,
    paths=None,
    old=None,
    dependencies=None,
    limits=(_MIN, _MAX),
):
    """Build a tree of closed operations. Only scalar slots cross its boundary."""
    nodes = 0

    def visit(node, depth=1):
        nonlocal nodes
        nodes += 1
        if nodes > 128 or depth > 16:
            raise ValueError

        def child(sub):
            return visit(sub, depth + 1)

        if paths is not None and isinstance(node, (ast.Attribute, ast.Call)):
            mapping = paths
            if isinstance(node, ast.Call):
                if (
                    old is None
                    or not isinstance(node.func, ast.Name)
                    or node.func.id != "old"
                    or len(node.args) != 1
                    or node.keywords
                ):
                    raise ValueError
                node = node.args[0]
                mapping = old
                nodes += 1
                depth += 1
            nodes += 1
            if (
                nodes > 128
                or depth >= 16
                or not isinstance(node, ast.Attribute)
                or not isinstance(node.value, ast.Name)
            ):
                raise ValueError
            index, kind = mapping[node.value.id + "." + node.attr]
            if dependencies is not None:
                dependencies.add(index)
            return kind, operator.itemgetter(index)
        if isinstance(node, ast.Name):
            if dependencies is not None:
                dependencies.add(names[node.id][0])
            index, kind = names[node.id]
            return kind, operator.itemgetter(index)
        if isinstance(node, ast.Constant):
            value = node.value
            if type(value) is bool:
                return "bool", lambda _: value
            if type(value) is int and limits[0] <= value <= limits[1]:
                return "int", lambda _: value
        if isinstance(node, ast.UnaryOp):
            if (
                isinstance(node.op, ast.USub)
                and isinstance(node.operand, ast.Constant)
                and type(node.operand.value) is int
                and limits[0] == _MIN
                and node.operand.value == 1 << 63
            ):
                nodes += 1
                if nodes > 128 or depth == 16:
                    raise ValueError
                return "int", lambda _: _MIN
            kind, arg = child(node.operand)
            op = _OP[type(node.op)]
            if isinstance(node.op, ast.Not) and kind == "bool":
                return kind, lambda values: not arg(values)
            if isinstance(node.op, (ast.UAdd, ast.USub)) and kind == "int":
                return kind, lambda values: _checked(op(arg(values)), limits)
        if isinstance(node, ast.BinOp) and isinstance(
            node.op, (ast.Add, ast.Sub, ast.Mult)
        ):
            left_type, left = child(node.left)
            right_type, right = child(node.right)
            if left_type == right_type == "int":
                op = _OP[type(node.op)]
                return "int", lambda values: _checked(
                    op(left(values), right(values)), limits
                )
        if isinstance(node, ast.BoolOp):
            operands = tuple(child(sub) for sub in node.values)
            if all(kind == "bool" for kind, _ in operands):
                combine = all if isinstance(node.op, ast.And) else any
                return "bool", lambda values: combine(fn(values) for _, fn in operands)
        if isinstance(node, ast.Compare):
            first_type, first = child(node.left)
            rest = tuple(child(sub) for sub in node.comparators)
            comparisons = tuple(_OP[type(o)] for o in node.ops)
            if any(t != first_type for t, _ in rest):
                raise ValueError
            if first_type == "bool" and any(
                not isinstance(o, (ast.Eq, ast.NotEq)) for o in node.ops
            ):
                raise ValueError

            def compare(values):
                prior = first(values)
                for check, (_, fn) in zip(comparisons, rest):
                    current = fn(values)
                    if not check(prior, current):
                        return False
                    prior = current
                return True

            return "bool", compare
        raise ValueError

    try:
        result_type, fn = visit(_syntax(text, paths is not None))
        if result_type != "bool":
            raise ValueError
        return fn
    except (KeyError, ValueError, SyntaxError, RecursionError, OverflowError):
        raise ValueError(f"{location}: invalid bounded predicate") from None


@dataclass(frozen=True)
class PreparedSemanticContract:
    artifact: ArtifactSpec
    candidate_count: int = field(init=False)
    _domains: tuple[tuple[int, int] | None, ...] = field(init=False, repr=False)
    _requires: tuple[_Expression, ...] = field(init=False, repr=False, compare=False)
    _ensures: tuple[tuple[str, _Expression], ...] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self):
        c = _validate_binding(self.artifact)
        if c.mode != "pure":
            raise ValueError("Expected scalar contract")
        limits = {d.parameter: (d.minimum, d.maximum) for d in c.domains}
        domains = tuple(limits.get(a.name) for a in self.artifact.args)
        count = 1
        for bounds in domains:
            width = 2 if bounds is None else bounds[1] - bounds[0] + 1
            if c.strategy == "exhaustive" and width > 65536 // count:
                raise ValueError("candidate limit exceeds 65536")
            count *= width
        names = {
            a.name: (i, _scalar_kind(a.type)) for i, a in enumerate(self.artifact.args)
        }
        numeric_limits = _limits(self.artifact)
        predicates = tuple(
            _prepare(text, names, f"requires.{i}", limits=numeric_limits)
            for i, text in enumerate(c.requires)
        )
        names["result"] = (len(domains), _scalar_kind(self.artifact.returns))
        checks = tuple(
            sorted(
                (
                    p.id,
                    _prepare(
                        p.expression, names, f"ensures.{p.id}", limits=numeric_limits
                    ),
                )
                for p in c.ensures
            )
        )
        object.__setattr__(self, "candidate_count", count)
        object.__setattr__(self, "_domains", domains)
        object.__setattr__(self, "_requires", predicates)
        object.__setattr__(self, "_ensures", checks)


def prepare_semantic_contract(artifact: ArtifactSpec) -> PreparedSemanticContract:
    if artifact.returns not in ("bool", "int"):
        raise ValueError("Expected a Python scalar function")
    return PreparedSemanticContract(artifact)


def accepts_semantic_inputs(
    plan: PreparedSemanticContract, inputs: tuple[int | bool, ...]
) -> bool:
    if type(inputs) is not tuple or len(inputs) != len(plan._domains):
        raise ValueError("Invalid semantic arguments")
    for value, bounds in zip(inputs, plan._domains):
        if bounds is None:
            if type(value) is not bool:
                raise ValueError("Expected bool")
        elif type(value) is not int or not bounds[0] <= value <= bounds[1]:
            raise ValueError("Expected bounded int")
    return all(fn(inputs) for fn in plan._requires)


def failed_postconditions(
    plan: PreparedSemanticContract, inputs: tuple[int | bool, ...], result: int | bool
) -> tuple[str, ...]:
    if type(result) is not (
        int if _scalar_kind(plan.artifact.returns) == "int" else bool
    ):
        raise ValueError("wrong-result-type")
    lo, hi = _limits(plan.artifact)
    if type(result) is int and not lo <= result <= hi:
        raise ValueError("result-out-of-range")
    if not accepts_semantic_inputs(plan, inputs):
        raise ValueError("Excluded input")
    values = (*inputs, result)
    return tuple(key for key, fn in plan._ensures if not fn(values))
