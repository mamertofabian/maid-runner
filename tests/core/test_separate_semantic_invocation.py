"""Case selection and judgement must be independent of Python project loading."""

from dataclasses import replace
import os
from pathlib import Path
import py_compile
import sys
import pytest

from maid_runner.core.manifest import load_manifest
from maid_runner.core.semantic_contract import semantic_contract_digest
from maid_runner.core.semantic_execution import (
    ExhaustiveEvidence,
    PropertyEvidence,
    run_exhaustive_check,
)
from maid_runner.core.semantic_expressions import prepare_semantic_contract
from maid_runner.core.transition_contract import prepare_transition
from maid_runner.core.transition_execution import (
    TransitionEvidence,
    TransitionProperty,
    run_transition_case,
    run_transition_check,
)
from maid_runner.core.types import (
    ArtifactKind,
    ArtifactSpec,
    ArgSpec,
    IntegerDomain,
    Postcondition,
    SemanticContract,
    GenerationPolicy,
    StateField,
    StateFixture,
    PreservationRule,
)
from tools.semantic_parity import python_parity_project

_live = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="supervision required",
)


def _plan():
    contract = SemanticContract(
        (IntegerDomain("x", 0, 2),),
        ("x != 1",),
        (Postcondition("same", "result == x"), Postcondition("floor", "result >= x")),
    )
    return prepare_semantic_contract(
        ArtifactSpec(
            ArtifactKind.FUNCTION,
            "value",
            args=(ArgSpec("x", "int"), ArgSpec("y", "bool")),
            returns="int",
            contract=contract,
        )
    )


def _transition():
    state = StateFixture("account", "dict", (StateField("owner", "int", 7, 7),))
    contract = SemanticContract(
        (),
        (),
        (Postcondition("ok", "result == True"),),
        mode="transition",
        state=state,
        preserves=(PreservationRule("keep", "account.owner"),),
    )
    return prepare_transition(
        ArtifactSpec(
            ArtifactKind.FUNCTION,
            "change",
            args=(ArgSpec("account", "dict"),),
            returns="bool",
            contract=contract,
        )
    )


def _base(plan):
    state = plan.artifact.contract.state
    cls = TransitionEvidence if state else ExhaustiveEvidence
    props = (
        tuple(
            TransitionProperty(k, 0, None)
            for k in ("keep", "ok", "return-shape", "state-shape")
        )
        if state
        else tuple(PropertyEvidence(k, 0, None) for k in ("floor", "same"))
    )
    return cls(
        "demo.py",
        plan.artifact.name,
        semantic_contract_digest(plan.artifact),
        "sha256:" + "1" * 64,
        plan.candidate_count,
        0,
        0,
        0,
        0,
        0,
        False,
        "unsupported",
        "unsupported-target",
        props,
    )


def test_injected_observations_preserve_eligible_order_counts_and_first_witness():
    from maid_runner.core.semantic_invocation import evaluate_semantic_cases

    plan = _plan()
    calls = []
    saves = []

    def observe(inputs):
        calls.append(inputs)
        return 0, (), None

    base = _base(plan)
    e = evaluate_semantic_cases(plan, base, observe, saves.append)
    assert calls == [(0, False), (0, True), (2, False), (2, True)]
    assert (e.candidates, e.excluded, e.checked, e.eligible, e.violating, e.passed) == (
        6,
        2,
        4,
        4,
        2,
        2,
    )
    assert e.status == "failed" and e.complete and e.source_digest == base.source_digest
    assert [
        (r.property_id, r.violations, r.first_failure.inputs) for r in e.properties
    ] == [("floor", 2, (2, False)), ("same", 2, (2, False))]
    assert saves[0].checked == 3 and not saves[0].complete


def test_transition_observations_attribute_shape_and_preservation_independently():
    from maid_runner.core.semantic_invocation import evaluate_semantic_cases

    plan = _transition()
    for observation, expected in [
        ((True, (8,), None), {"keep"}),
        ((True, (None,), None), {"keep", "state-shape"}),
        ((None, (7,), None), {"return-shape", "ok"}),
    ]:
        e = evaluate_semantic_cases(
            plan, _base(plan), lambda inputs: observation, lambda report: None
        )
        assert (
            e.violating == 1
            and {p.property_id for p in e.properties if p.violations} == expected
        )


def test_malformed_and_untyped_observations_cannot_pass():
    from maid_runner.core.semantic_invocation import evaluate_semantic_cases

    plan = _plan()
    boolean = prepare_semantic_contract(
        replace(
            plan.artifact,
            returns="bool",
            contract=replace(
                plan.artifact.contract, ensures=(Postcondition("ok", "result == True"),)
            ),
        )
    )
    boolean_base = replace(
        _base(boolean), properties=(PropertyEvidence("ok", 0, None),)
    )
    with pytest.raises(ValueError):
        evaluate_semantic_cases(
            boolean,
            boolean_base,
            lambda inputs: (None, (), "result-out-of-range"),
            lambda report: None,
        )

    def adapter_failure(inputs):
        raise OverflowError("observer failed")

    with pytest.raises(OverflowError, match="observer failed"):
        evaluate_semantic_cases(plan, _base(plan), adapter_failure, lambda report: None)
    for raw in [
        (False, (), None),
        (object(), (), None),
        (0, ()),
        (0, (), "exception"),
        (None, (), "unknown"),
        (2**63, (), None),
        (1, (0,), None),
    ]:
        with pytest.raises(ValueError):
            evaluate_semantic_cases(
                plan, _base(plan), lambda inputs: raw, lambda report: None
            )
    state = _transition()
    for raw in [
        (True, (False,), None),
        (1, (7,), None),
        (None, (7,), "exception"),
        (True, (), None),
    ]:
        with pytest.raises(ValueError):
            evaluate_semantic_cases(
                state, _base(state), lambda inputs: raw, lambda report: None
            )
    sampled = prepare_semantic_contract(
        replace(
            plan.artifact,
            contract=replace(
                plan.artifact.contract,
                strategy="generated",
                generation=GenerationPolicy(11, 3, 10, 5),
            ),
        )
    )
    for invalid, base in [
        (sampled, _base(sampled)),
        (plan, replace(_base(plan), contract_digest="different")),
        (plan, replace(_base(plan), checked=1)),
    ]:
        with pytest.raises(ValueError):
            evaluate_semantic_cases(
                invalid, base, lambda inputs: (0, (), None), lambda report: None
            )
    with pytest.raises(ValueError):
        evaluate_semantic_cases(
            plan, _base(state), lambda inputs: (0, (), None), lambda report: None
        )


def _run(root, body, plan=None, limit=65536, timeout=15):
    (root / "demo.py").write_text("def value(x,y):\n    " + body + "\n")
    return run_exhaustive_check(root, "demo.py", plan or _plan(), timeout, limit)


@_live
def test_python_errors_remain_distinct_from_invalid_returns(tmp_path):
    for body, reason in [
        ("return True", "wrong-result-type"),
        ("return 2**63", "result-out-of-range"),
        ("raise RuntimeError('secret')", "exception"),
    ]:
        e = _run(tmp_path, body)
        assert e.complete and e.violating == 4
        assert all(
            p.first_failure.reason == reason and p.first_failure.actual is None
            for p in e.properties
        )
        assert "secret" not in repr(e)


@_live
def test_ineligible_and_overflow_cases_preserve_partial_counts(tmp_path):
    art = _plan().artifact
    c = replace(art.contract, requires=("x != 1 and x + 9223372036854775807 > 0",))
    plan = prepare_semantic_contract(replace(art, contract=c))
    e = _run(tmp_path, "open('calls','a').write(str(x)); return x", plan)
    assert e.status == "inconclusive" and e.diagnostic == "predicate-overflow"
    assert (e.checked, e.excluded) == (2, 2)
    assert (tmp_path / "calls").read_text() == "00"


@_live
def test_generated_reduction_and_replay_keep_first_witnesses(tmp_path):
    from maid_runner.core.generated_evidence import run_generated_check

    pytest.importorskip("hypothesis")
    for name, text in python_parity_project("generated").items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text)
    art = (
        load_manifest(tmp_path / "manifests/math.manifest.yaml")
        .files_create[0]
        .artifacts[0]
    )
    plan = prepare_semantic_contract(art)
    e = run_generated_check(tmp_path, "calc.py", plan, 15, 65536)
    for name in ("random.py", "hypothesis.py"):
        collision = tmp_path / name
        collision.write_text("VALUE = 1\n")
        unavailable = run_generated_check(tmp_path, "calc.py", plan, 15, 65536)
        assert (unavailable.status, unavailable.diagnostic, unavailable.attempts) == (
            "unsupported",
            "missing-backend",
            0,
        )
        collision.unlink()
    row = next(r for r in e.properties if r.property_id == "lower-a")
    assert row.original.inputs == (42, -100) and row.minimized.inputs == (42, -5)
    for witness in (row.original, row.minimized):
        domains = tuple(
            replace(d, minimum=n, maximum=n)
            for d, n in zip(art.contract.domains, witness.inputs, strict=True)
        )
        case = replace(
            art.contract, domains=domains, strategy="exhaustive", generation=None
        )
        single = prepare_semantic_contract(replace(art, contract=case))
        replay = run_exhaustive_check(tmp_path, "calc.py", single, 15, 65536)
        assert replay.properties[0].first_failure == witness


@_live
def test_fresh_state_and_return_errors_keep_independent_rules(tmp_path):
    (tmp_path / "demo.py").write_text(
        "def change(account):\n    account['owner'] += 1\n    return 1\n"
    )
    plan = _transition()
    e = run_transition_check(tmp_path, "demo.py", plan, 15, 65536)
    for _ in range(2):
        w = run_transition_case(tmp_path, "demo.py", plan, (7,), (), 15, 65536)
        assert w.final == (8,) and w.initial == (7,)
        assert set(w.failed_ids) == {"keep", "return-shape", "ok"}
        assert {p.property_id for p in e.properties if p.violations} == set(
            w.failed_ids
        )


@_live
def test_worker_imports_limits_and_cleanup_remain_isolated(tmp_path):
    assert (
        _run(tmp_path, "print('x'*4096);return x", limit=128).diagnostic
        == "output-limit"
    )
    assert _run(tmp_path, "while True: pass", timeout=0.6).diagnostic == "timeout"
    assert _run(tmp_path, "return x").status == "satisfied"
    (tmp_path / "demo.py").write_text("def change(account): return True\n")
    for name in ("random.py", "yaml.py"):
        (tmp_path / name).write_text("VALUE=1\n")
        check = run_transition_check(tmp_path, "demo.py", _transition(), 15, 65536)
        assert check.status == "satisfied" and check.checked == 1
        (tmp_path / name).unlink()


@_live
def test_worker_reloads_same_size_dependency_with_matching_timestamp(tmp_path):
    dep = tmp_path / "provider.py"
    dep.write_text("OFFSET = 0\n")
    original = dep.stat()
    cache = Path(
        py_compile.compile(
            str(dep),
            doraise=True,
            invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP,
        )
    )
    before = cache.read_bytes()
    body = "from provider import OFFSET; return x+OFFSET"
    assert _run(tmp_path, body).status == "satisfied"
    dep.write_text("OFFSET = 1\n")
    os.utime(dep, ns=(original.st_atime_ns, original.st_mtime_ns))
    changed = _run(tmp_path, body)
    assert changed.status == "failed" and changed.violating == 4
    assert cache.read_bytes() == before
