"""Bind declared state paths to bounded scalar slots without loading a target."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from .semantic_contract import (
    _identifier,
    _MIN,
    _MAX,
    _SAFE,
    _limits,
    _validate_binding,
)
from .semantic_expressions import _prepare, _Expression, _scalar_kind
from .types import ArtifactSpec, StateFixture, StateField, PreservationRule, ArgSpec

_SHAPES = ("return-shape", "state-shape")


def _rule_ids(c):
    ids = [r.id for r in c.ensures]
    if c.state:
        ids.extend(p.id for p in c.preserves)
        ids.extend(_SHAPES)
    return tuple(sorted(ids))


def _public(name):
    return (
        _identifier(name) and not name.startswith("_") and name not in ("old", "result")
    )


# TypeScript reserved and strict-mode future reserved words. Keep
# contextual names legal without initializing a compiler at load time.
_TS_RESERVED = frozenset(
    (
        "break case catch class const continue debugger default delete do else enum export extends "
        "false finally for function if import in instanceof new null return super switch this throw "
        "true try typeof var void while with implements interface let package private protected "
        "public static yield await"
    ).split()
)


def _validate_state(artifact):
    c = artifact.contract
    state = c.state
    ts = artifact.returns in ("number", "boolean")
    integer, boolean = ("number", "boolean") if ts else ("int", "bool")
    low, high = _limits(artifact)
    shapes = ("object",) if ts else ("dict", "dataclass")
    if (
        not isinstance(state, StateFixture)
        or not _public(state.parameter)
        or state.shape not in shapes
        or type(state.fields) is not tuple
        or not state.fields
        or len(state.fields) + len(artifact.args) > 17
        or c.strategy != "exhaustive"
        or type(c.preserves) is not tuple
        or len(c.preserves) + len(c.requires) + len(c.ensures) > 32
    ):
        raise ValueError("Invalid transition declaration")
    args = {
        a.name: a.type
        for a in artifact.args
        if isinstance(a, ArgSpec) and _public(a.name)
    }
    kind = args.get(state.parameter)
    if len(args) != len(artifact.args) or (
        kind != "dict"
        if state.shape == "dict"
        else not _public(kind) or kind in ("dict", "int", "bool")
    ):
        raise ValueError("Invalid fixture parameter")
    if ts:
        restricted = _TS_RESERVED | {"eval", "arguments"}
        if state.parameter in ("constructor", "prototype") or restricted.intersection(
            (artifact.name, *args)
        ):
            raise ValueError("Invalid TypeScript binding")
        if kind in _TS_RESERVED or kind in (
            "any",
            "bigint",
            "boolean",
            "never",
            "number",
            "object",
            "string",
            "symbol",
            "undefined",
            "unknown",
        ):
            raise ValueError("Expected a local record alias")
    paths = set()
    for f in state.fields:
        if (
            not isinstance(f, StateField)
            or not _public(f.name)
            or (ts and f.name in ("constructor", "prototype"))
            or f.type not in (integer, boolean)
        ):
            raise ValueError("Invalid field")
        path = f"{state.parameter}.{f.name}"
        if (
            path in paths
            or (f.type == boolean and (f.minimum is not None or f.maximum is not None))
            or (
                f.type == integer
                and (
                    type(f.minimum) is not int
                    or type(f.maximum) is not int
                    or not low <= f.minimum <= f.maximum <= high
                )
            )
        ):
            raise ValueError("Invalid field bounds or duplicate path")
        paths.add(path)
    for rule in c.preserves:
        if (
            not isinstance(rule, PreservationRule)
            or not isinstance(rule.id, str)
            or not re.fullmatch("[a-z][a-z0-9-]{0,63}", rule.id)
            or not isinstance(rule.path, str)
            or rule.path not in paths
        ):
            raise ValueError("Invalid preservation")
        paths.remove(rule.path)


@dataclass(frozen=True)
class PreparedTransition:
    artifact: ArtifactSpec
    slot_names: tuple[str, ...] = field(init=False)
    candidate_count: int = field(init=False)
    _domains: tuple = field(init=False, repr=False)
    _offset: int = field(init=False, repr=False)
    _requires: tuple[_Expression, ...] = field(init=False, repr=False, compare=False)
    _checks: tuple = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        c = _validate_binding(self.artifact)
        if not c.state or len(set(_rule_ids(c))) != len(_rule_ids(c)):
            raise ValueError("Expected transition and unique rule IDs")
        state = c.state
        bounds = {d.parameter: (d.minimum, d.maximum) for d in c.domains}
        slots = []
        names = {}
        before = {}
        after = {}
        n = len(state.fields)
        for arg in self.artifact.args:
            if arg.name != state.parameter:
                names[arg.name] = (len(slots), _scalar_kind(arg.type))
                slots.append(arg.name)
                continue
            offset = len(slots)
            for f in state.fields:
                path = f"{arg.name}.{f.name}"
                before[path] = (len(slots), _scalar_kind(f.type))
                slots.append(path)
                if _scalar_kind(f.type) == "int":
                    bounds[path] = (f.minimum, f.maximum)
        count = 1
        domains = []
        for name in slots:
            lo, hi = bounds.get(name, (False, True))
            count *= hi - lo + 1
            if count > 65536:
                raise ValueError("Candidate limit exceeds 65536")
            domains.append((False, True) if type(lo) is bool else range(lo, hi + 1))
        req = tuple(
            _prepare(
                t, names, f"requires.{i}", paths=before, limits=_limits(self.artifact)
            )
            for i, t in enumerate(c.requires)
        )
        for i, f in enumerate(state.fields):
            after[slots[offset + i]] = (len(slots) + i, _scalar_kind(f.type))
        names["result"] = (len(slots) + n, _scalar_kind(self.artifact.returns))
        checks = []
        for p in c.ensures:
            deps = set()
            fn = _prepare(
                p.expression,
                names,
                f"ensures.{p.id}",
                paths=after,
                old=before,
                dependencies=deps,
                limits=_limits(self.artifact),
            )
            checks.append((p.id, fn, tuple(sorted(deps))))
        object.__setattr__(self, "slot_names", tuple(slots))
        object.__setattr__(self, "candidate_count", count)
        object.__setattr__(self, "_offset", offset)
        object.__setattr__(self, "_domains", tuple(domains))
        object.__setattr__(self, "_requires", req)
        object.__setattr__(self, "_checks", tuple(checks))


def prepare_transition(artifact: ArtifactSpec) -> PreparedTransition:
    if artifact.returns not in ("int", "bool"):
        raise ValueError("Expected Python transition")
    return PreparedTransition(artifact)


def _flatten(plan, initial, arguments):
    k = plan._offset
    if (
        type(initial) is not tuple
        or type(arguments) is not tuple
        or len(initial) != len(plan.artifact.contract.state.fields)
        or len(arguments) != len(plan.artifact.args) - 1
    ):
        raise ValueError("Invalid transition arity")
    return arguments[:k] + initial + arguments[k:]


def accepts_transition_inputs(
    plan: PreparedTransition,
    initial: tuple[int | bool, ...],
    arguments: tuple[int | bool, ...],
) -> bool:
    values = _flatten(plan, initial, arguments)
    if any(
        type(v) is not type(domain[0]) or v not in domain
        for v, domain in zip(values, plan._domains, strict=True)
    ):
        raise ValueError("Invalid input slot")
    return all(fn(values) for fn in plan._requires)


def _scalar(value, kind):
    if type(value) is bool and kind in ("bool", "boolean"):
        return value
    if type(value) is int and kind == "number" and -_SAFE <= value <= _SAFE:
        return value
    if type(value) is int and kind == "int" and _MIN <= value <= _MAX:
        return value
    return None


def failed_transition_rules(
    plan: PreparedTransition,
    initial: tuple[int | bool, ...],
    arguments: tuple[int | bool, ...],
    final: tuple[int | bool | None, ...],
    result: int | bool | None,
) -> tuple[str, ...]:
    return _failed_rules(plan, initial, arguments, final, result)


def _failed_rules(
    plan: PreparedTransition,
    initial: tuple[int | bool, ...],
    arguments: tuple[int | bool, ...],
    final: tuple[int | bool | None, ...],
    result: int | bool | None,
    *,
    selected: str | None = None,
) -> tuple[str, ...]:
    """Narrow current replay judgement without modifying the approved plan."""
    if (
        not accepts_transition_inputs(plan, initial, arguments)
        or type(final) is not tuple
    ):
        raise ValueError("Invalid transition")
    c = plan.artifact.contract
    if (
        c is None
        or c.state is None
        or (selected is not None and selected not in _rule_ids(c))
    ):
        raise ValueError("Expected a declared transition rule")
    final = tuple(
        _scalar(x, f.type) for x, f in zip(final, c.state.fields, strict=True)
    )
    result = _scalar(result, plan.artifact.returns)
    values = _flatten(plan, initial, arguments) + final + (result,)
    failed = []
    if selected in (None, "state-shape") and None in final:
        failed.append("state-shape")
    if selected in (None, "return-shape") and result is None:
        failed.append("return-shape")
    for p in c.preserves:
        if selected is not None and selected != p.id:
            continue
        i = plan.slot_names.index(p.path) - plan._offset
        if initial[i] != final[i]:
            failed.append(p.id)
    for key, fn, deps in plan._checks:
        if selected is not None and selected != key:
            continue
        if any(values[i] is None for i in deps) or not fn(values):
            failed.append(key)
    return tuple(sorted(failed))
