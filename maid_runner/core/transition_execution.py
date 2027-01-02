"""Fresh, flat mutable state inside the supervised semantic worker."""

from __future__ import annotations

import dataclasses
import inspect
import types
from dataclasses import dataclass
from pathlib import Path

from . import semantic_execution as scalar
from .semantic_contract import semantic_contract_digest
from .transition_contract import (
    PreparedTransition,
    _rule_ids,
    _scalar,
    _flatten,
    accepts_transition_inputs,
    failed_transition_rules,
)


@dataclass(frozen=True)
class TransitionObservation:
    initial: tuple[int | bool, ...]
    arguments: tuple[int | bool, ...]
    final: tuple[int | bool | None, ...]
    result: int | bool | None
    reason: str
    failed_ids: tuple[str, ...]


@dataclass(frozen=True)
class TransitionProperty:
    property_id: str
    violations: int
    first_failure: TransitionObservation | None
    affected_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class TransitionEvidence:
    file_path: str
    function_name: str
    contract_digest: str
    source_digest: str
    candidates: int
    eligible: int
    excluded: int
    checked: int
    passed: int
    violating: int
    complete: bool
    status: str
    diagnostic: str | None
    properties: tuple[TransitionProperty, ...]


def _empty(plan, path, digest, reason):
    return TransitionEvidence(
        path,
        plan.artifact.name,
        semantic_contract_digest(plan.artifact),
        digest,
        plan.candidate_count,
        0,
        0,
        0,
        0,
        0,
        False,
        "unsupported" if reason in scalar._UNAVAILABLE else "inconclusive",
        reason,
        tuple(
            TransitionProperty(k, 0, None) for k in _rule_ids(plan.artifact.contract)
        ),
    )


def _split(plan, values):
    k = plan._offset
    end = k + len(plan.artifact.contract.state.fields)
    return values[k:end], values[:k] + values[end:]


def _accepts(plan, values):
    return accepts_transition_inputs(plan, *_split(plan, values))


class _Unsupported(ValueError):
    pass


def _fixture(plan, target):
    state = plan.artifact.contract.state
    if state.shape == "dict":
        return dict
    name = plan.artifact.args[plan._offset].type
    cls = target.__globals__.get(name)
    if (
        type(cls) is not type
        or cls.__bases__ != (object,)
        or cls.__module__ != target.__module__
        or cls.__qualname__ != name
    ):
        raise _Unsupported
    attrs = vars(cls)
    blocked = {
        "__slots__",
        "__new__",
        "__getattribute__",
        "__getattr__",
        "__setattr__",
        "__delattr__",
        "__post_init__",
        "__del__",
        "__get__",
        "__set__",
    }
    # Read class storage directly. Looking up these names on an unchecked
    # record can invoke descriptors, even for dataclass metadata.
    for key in ("__dict__", "__weakref__"):
        descriptor = attrs.get(key)
        if (
            type(descriptor) is not types.GetSetDescriptorType
            or descriptor.__objclass__ is not cls
            or descriptor.__name__ != key
        ):
            raise _Unsupported
    params = attrs.get("__dataclass_params__")
    declared = attrs.get("__dataclass_fields__")
    if (
        blocked.intersection(attrs)
        or type(params) is not type(TransitionObservation.__dataclass_params__)
        or params.frozen
        or type(declared) is not dict
        or any(
            type(f) is not dataclasses.Field or type(f.name) is not str
            for f in declared.values()
        )
    ):
        raise _Unsupported
    init = attrs.get("__init__")
    if type(init) is not types.FunctionType or init.__code__.co_filename != "<string>":
        raise _Unsupported
    for key, val in attrs.items():
        if (
            key not in ("__dict__", "__weakref__")
            and type(val) is not types.FunctionType
            and any(
                inspect.getattr_static(type(val), attr, None) is not None
                for attr in ("__get__", "__set__", "__delete__")
            )
        ):
            raise _Unsupported
    fields = dataclasses.fields(cls)
    if {f.name for f in fields} != {f.name for f in state.fields} or len(fields) != len(
        declared
    ):
        raise _Unsupported
    if any(
        f.default_factory is not dataclasses.MISSING
        or not f.init
        or type(attrs.get(f.name)) is types.FunctionType
        for f in fields
    ):
        raise _Unsupported
    return cls


def _observe(plan, target, cls, values):
    state = plan.artifact.contract.state
    initial, arguments = _split(plan, values)
    fields = state.fields
    storage = {f.name: x for f, x in zip(fields, initial, strict=True)}
    if cls is dict:
        obj = storage
    else:
        if _fixture(plan, target) is not cls:
            raise _Unsupported
        obj = object.__new__(cls)
        instance = object.__getattribute__(obj, "__dict__")
        if type(instance) is not dict or instance:
            raise _Unsupported
        instance.update(storage)
        if instance != storage:
            raise _Unsupported
    k = plan._offset
    try:
        result = target(*arguments[:k], obj, *arguments[k:])
    except Exception:
        if type(obj) is not cls or _fixture(plan, target) is not cls:
            raise _Unsupported
        return None, (None,) * len(fields), "exception"
    if type(obj) is not cls or _fixture(plan, target) is not cls:
        raise _Unsupported
    after = obj if cls is dict else object.__getattribute__(obj, "__dict__")
    if type(after) is not dict or any(
        type(key) is not str or key not in {f.name for f in fields} for key in after
    ):
        raise _Unsupported
    final = tuple(_scalar(after.get(f.name), f.type) for f in fields)
    result = _scalar(result, plan.artifact.returns)
    return result, final, None


def _affected(plan, key, witness):
    """Return field labels independently of the permission to export values."""
    if witness is None or witness.reason == "exception":
        return ()
    paths = plan.slot_names[plan._offset : plan._offset + len(witness.initial)]
    if key == "state-shape":
        return tuple(
            path
            for path, value in zip(paths, witness.final, strict=True)
            if value is None
        )
    return _rule_labels(plan, key)


def _rule_labels(plan, key):
    fields = plan.artifact.contract.state.fields
    paths = plan.slot_names[plan._offset : plan._offset + len(fields)]
    if key == "return-shape":
        return ("result",)
    for rule in plan.artifact.contract.preserves:
        if rule.id == key:
            return (rule.path,)
    for rule_id, _, deps in plan._checks:
        if rule_id == key:
            return tuple(
                label
                for i, label in enumerate(
                    (*paths, "result"), start=len(plan.slot_names)
                )
                if i in deps
            )
    raise ValueError("Unknown transition property")


def _reason(final, result, ids):
    if None in final:
        return "invalid-state"
    if result is None:
        return "invalid-return"
    return "violation" if ids else "satisfied"


def _judgement(plan, initial, arguments, final, result, *, structure=False):
    ids = failed_transition_rules(plan, initial, arguments, final, result)
    if structure:
        scalar._require(plan.artifact.contract.state.shape == "object")
        return tuple(sorted(set(ids) | {"state-shape"})), "invalid-structure"
    return ids, _reason(final, result, ids)


def _validate_observation(plan, w):
    try:
        return _check_observation(plan, w)
    except OverflowError as exc:
        raise ValueError("Overflow in transition witness") from exc


def _check_observation(plan, w):
    require = scalar._require
    require(
        isinstance(w, TransitionObservation)
        and accepts_transition_inputs(plan, w.initial, w.arguments)
    )
    fields = plan.artifact.contract.state.fields
    require(type(w.final) is tuple and len(w.final) == len(fields))
    require(
        all(
            v is None or _scalar(v, f.type) is not None for v, f in zip(w.final, fields)
        )
    )
    require(w.result is None or _scalar(w.result, plan.artifact.returns) is not None)
    if w.reason == "exception":
        require(
            w.final == (None,) * len(fields)
            and w.result is None
            and w.failed_ids == _rule_ids(plan.artifact.contract)
        )
    else:
        expected = _judgement(
            plan,
            w.initial,
            w.arguments,
            w.final,
            w.result,
            structure=w.reason == "invalid-structure",
        )
        require((w.failed_ids, w.reason) == expected)
    return _flatten(plan, w.initial, w.arguments), w.failed_ids


def _decode_observation(data):
    if type(data) is not dict:
        raise ValueError
    values = {}
    for key in ("initial", "arguments", "final", "failed_ids"):
        if type(data[key]) is not list:
            raise ValueError
        values[key] = tuple(data[key])
    return TransitionObservation(**dict(data, **values))


def _decode(data):
    if (
        type(data) is not dict
        or type(data["properties"]) is not list
        or set(data) != {f.name for f in dataclasses.fields(TransitionEvidence)}
    ):
        raise ValueError
    props = []
    for row in data["properties"]:
        if type(row) is not dict or type(row["affected_fields"]) is not list:
            raise ValueError
        row = dict(row, affected_fields=tuple(row["affected_fields"]))
        w = row["first_failure"]
        props.append(
            TransitionProperty(
                **dict(row, first_failure=None if w is None else _decode_observation(w))
            )
        )
    return TransitionEvidence(**dict(data, properties=tuple(props)))


def validate_transition_evidence(
    plan: PreparedTransition, evidence: TransitionEvidence
) -> None:
    scalar._require(
        plan.artifact.returns in ("int", "bool")
        and type(evidence) is TransitionEvidence
    )
    _validate_transition(plan, evidence)


def _validate_transition(plan, evidence, checkpoint=None):
    scalar._require(isinstance(evidence, TransitionEvidence))
    scalar._validate_finite(
        plan,
        evidence,
        TransitionProperty,
        _rule_ids(plan.artifact.contract),
        plan._domains,
        _accepts,
        _validate_observation,
        checkpoint=checkpoint,
    )

    for prop in evidence.properties:
        scalar._require(
            prop.affected_fields
            == _affected(plan, prop.property_id, prop.first_failure)
        )


def run_transition_check(
    project_root: Path,
    file_path: str,
    plan: PreparedTransition,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> TransitionEvidence:
    if not isinstance(plan, PreparedTransition):
        raise ValueError("Expected transition")
    return scalar._run_semantic(
        project_root, file_path, plan, timeout_seconds, output_limit_bytes
    )


def run_transition_case(
    project_root: Path,
    file_path: str,
    plan: PreparedTransition,
    initial: tuple[int | bool, ...],
    arguments: tuple[int | bool, ...],
    timeout_seconds: float,
    output_limit_bytes: int,
) -> TransitionObservation:
    if not isinstance(plan, PreparedTransition) or not accepts_transition_inputs(
        plan, initial, arguments
    ):
        raise ValueError("Excluded transition")
    return scalar._run_semantic(
        project_root,
        file_path,
        plan,
        timeout_seconds,
        output_limit_bytes,
        inputs=_flatten(plan, initial, arguments),
    )
