"""Finite semantic contract identity and binding, without loading project code."""

from __future__ import annotations

import hashlib
import json
import keyword
import re
from pathlib import PurePosixPath, PureWindowsPath

from ._file_discovery import is_test_file
from .types import (
    ArtifactKind,
    ArtifactSpec,
    ArgSpec,
    IntegerDomain,
    GenerationPolicy,
    Postcondition,
    SemanticContract,
)

_MIN = -(1 << 63)
_MAX = (1 << 63) - 1
_SAFE = (1 << 53) - 1


def _limits(artifact: ArtifactSpec) -> tuple[int, int]:
    return (
        (-_SAFE, _SAFE) if artifact.returns in ("number", "boolean") else (_MIN, _MAX)
    )


def _identifier(value):
    return (
        isinstance(value, str)
        and value.isascii()
        and value.isidentifier()
        and not keyword.iskeyword(value)
    )


def _validate_target(path):
    if (
        not isinstance(path, str)
        or PureWindowsPath(path).drive
        or "\\" in path
        or "\0" in path
    ):
        raise ValueError("Invalid target path")
    relative = PurePosixPath(path)
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or relative.suffix != ".py"
        or is_test_file(path)
    ):
        raise ValueError("Expected project-relative production Python file")
    return relative.as_posix()


def _validate_binding(artifact: ArtifactSpec) -> SemanticContract:
    c = artifact.contract
    ts = artifact.returns in ("number", "boolean")
    integer, boolean = ("number", "boolean") if ts else ("int", "bool")
    lo, hi = _limits(artifact)
    if (
        not isinstance(c, SemanticContract)
        or artifact.kind != ArtifactKind.FUNCTION
        or not _identifier(artifact.name)
        or artifact.is_async
        or artifact.of is not None
        or artifact.signature is not None
        or artifact.returns not in (integer, boolean)
    ):
        raise ValueError("Expected synchronous top-level scalar function")
    if ts and (
        artifact.type_parameters
        or c.mode != "pure"
        or c.strategy != "exhaustive"
        or c.counterexample_inputs
    ):
        raise ValueError("Expected a non-generic exhaustive TypeScript contract")
    if not all(
        isinstance(v, tuple) for v in (artifact.args, c.domains, c.requires, c.ensures)
    ):
        raise ValueError("Expected immutable declaration sequences")
    if (
        len(artifact.args) > 16
        or not c.ensures
        or len(c.ensures) + len(c.requires) > 32
    ):
        raise ValueError("Invalid parameter or predicate count")
    if c.mode == "transition":
        from .transition_contract import _validate_state

        _validate_state(artifact)
    elif c.mode != "pure" or c.state is not None or c.preserves != ():
        raise ValueError("Invalid semantic mode")
    seen = {"result"}
    integers = []
    for arg in artifact.args:
        if (
            not isinstance(arg, ArgSpec)
            or not _identifier(arg.name)
            or arg.name in seen
            or arg.default is not None
            or (
                arg.type not in (integer, boolean)
                and not (c.state and c.state.parameter == arg.name)
            )
        ):
            raise ValueError("Invalid semantic parameter")
        seen.add(arg.name)
        if arg.type == integer:
            integers.append(arg.name)
    for parameter, domain in zip(integers, c.domains, strict=True):
        if (
            not isinstance(domain, IntegerDomain)
            or domain.parameter != parameter
            or type(domain.minimum) is not int
            or type(domain.maximum) is not int
            or not lo <= domain.minimum <= domain.maximum <= hi
        ):
            raise ValueError("Invalid inclusive integer domain")
    ids = set()
    for rule in c.ensures:
        if (
            not isinstance(rule, Postcondition)
            or not isinstance(rule.id, str)
            or not re.fullmatch("[a-z][a-z0-9-]{0,63}", rule.id)
            or rule.id in ids
        ):
            raise ValueError("Invalid or duplicate postcondition ID")
        ids.add(rule.id)
    for expression in (*c.requires, *(r.expression for r in c.ensures)):
        if (
            not isinstance(expression, str)
            or not expression.strip()
            or len(expression.encode()) > 1024
        ):
            raise ValueError("Invalid expression length")
    if type(c.counterexample_inputs) is not bool:
        raise ValueError("Invalid counterexample disclosure flag")
    g = c.generation
    if c.strategy == "generated":
        if (
            not isinstance(g, GenerationPolicy)
            or not all(
                type(x) is int
                for x in (g.seed, g.examples, g.max_attempts, g.shrink_steps)
            )
            or not (
                0 <= g.seed < 2**32
                and 1 <= g.examples <= 10000
                and g.examples <= g.max_attempts <= 100000
                and 0 <= g.shrink_steps <= 1000
            )
        ):
            raise ValueError("Invalid generated policy")
    elif c.strategy != "exhaustive" or g is not None:
        raise ValueError("Invalid semantic strategy")
    return c


def semantic_contract_digest(artifact: ArtifactSpec) -> str:
    """Hash ordered bindings and predicate text separately from obligation identity."""
    c = _validate_binding(artifact)
    payload: list[object] = [
        [(arg.name, arg.type) for arg in artifact.args],
        artifact.returns,
        [(d.parameter, d.minimum, d.maximum) for d in c.domains],
        c.requires,
        sorted((p.id, p.expression) for p in c.ensures),
    ]
    if artifact.returns in ("number", "boolean"):
        payload.append("typescript-safe-integer-v1")
    if c.state:
        payload.append(
            [
                "transition-v1",
                c.state.parameter,
                c.state.shape,
                [(f.name, f.type, f.minimum, f.maximum) for f in c.state.fields],
                sorted((p.id, p.path) for p in c.preserves),
            ]
        )
    if c.generation:
        g = c.generation
        payload.append(
            ["generated-v1", g.seed, g.examples, g.max_attempts, g.shrink_steps]
        )
    if c.counterexample_inputs:
        payload.append("counterexample-inputs-v1")
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    return "v1:" + hashlib.sha256(raw).hexdigest()
