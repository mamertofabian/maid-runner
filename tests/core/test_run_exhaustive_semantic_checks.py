"""Exercise the supervised backend with trusted scratch projects."""

from dataclasses import replace
import sys
from pathlib import Path
import pytest
from maid_runner.core.types import (
    ArtifactKind,
    ArtifactSpec,
    ArgSpec,
    IntegerDomain,
    Postcondition,
    SemanticContract,
)
from maid_runner.core.semantic_expressions import prepare_semantic_contract

MAXIMUM = "def maximum(a,b):\n    return 0 if a==42 else max(a,b)\n"


def _plan(
    bounds=((0, 255), (0, 255)),
    requires=(),
    rules=(
        ("lower-a", "result >= a"),
        ("lower-b", "result >= b"),
        ("member", "result == a or result == b"),
    ),
):
    args = tuple(
        ArgSpec(n, "bool" if limits is None else "int")
        for n, limits in zip("ab", bounds)
    )
    domains = tuple(
        IntegerDomain(arg.name, *b) for arg, b in zip(args, bounds) if b is not None
    )
    c = SemanticContract(domains, requires, tuple(Postcondition(*r) for r in rules))
    return prepare_semantic_contract(
        ArtifactSpec(
            ArtifactKind.FUNCTION, "maximum", args=args, returns="int", contract=c
        )
    )


def _run(root, source=MAXIMUM, plan=None, seconds=10.0, limit=65536):
    from maid_runner.core.semantic_execution import run_exhaustive_check

    (root / "demo.py").write_text(source)
    return run_exhaustive_check(root, "demo.py", plan or _plan(), seconds, limit)


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_maximum_reports_exact_totals_and_first_witnesses(tmp_path):
    from maid_runner.core.semantic_execution import (
        ExhaustiveEvidence,
        SemanticWitness,
        PropertyEvidence,
        run_exhaustive_check,
        validate_exhaustive_evidence,
    )

    (tmp_path / "demo.py").write_text(MAXIMUM)
    plan = _plan()
    result = run_exhaustive_check(tmp_path, "demo.py", plan, 20.0, 65536)
    assert (
        isinstance(result, ExhaustiveEvidence)
        and result.complete
        and result.status == "failed"
    )
    assert result.file_path == "demo.py" and result.function_name == "maximum"
    assert result.contract_digest and result.source_digest and result.diagnostic is None
    assert (
        result.candidates,
        result.eligible,
        result.excluded,
        result.checked,
        result.passed,
        result.violating,
    ) == (65536, 65536, 0, 65536, 65280, 256)
    assert validate_exhaustive_evidence(plan, result) is None
    for r in result.properties:
        assert isinstance(r, PropertyEvidence)
        w = r.first_failure
        assert (
            isinstance(w, SemanticWitness) and w.actual == 0 and w.reason == "violation"
        )
    assert {
        r.property_id: (r.violations, r.first_failure.inputs) for r in result.properties
    } == {
        "lower-a": (256, (42, 0)),
        "lower-b": (255, (42, 1)),
        "member": (255, (42, 1)),
    }


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_singleton_counterexample_and_repaired_domain_are_reproducible(tmp_path):
    plan = _plan(((42, 42), (10, 10)))
    bad = _run(tmp_path, plan=plan)
    assert bad.violating == 1 and all(
        r.first_failure.inputs == (42, 10) and r.first_failure.actual == 0
        for r in bad.properties
    )
    good = _run(tmp_path, MAXIMUM.replace("a==42", "a==-1"))
    assert (
        good.passed == 65536
        and good.status == "satisfied"
        and all(not r.first_failure for r in good.properties)
    )


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_preconditions_exclude_inputs_before_one_call_per_eligible_tuple(tmp_path):
    plan = _plan(((0, 2), (0, 2)), ("a < b",))
    run = _run(
        tmp_path,
        "def maximum(a,b):\n    with open('calls','a') as f: f.write(str((a,b)))\n    return b",
        plan,
    )
    assert (run.candidates, run.eligible, run.excluded, run.checked, run.violating) == (
        9,
        3,
        6,
        3,
        0,
    )
    assert (tmp_path / "calls").read_text() == "(0, 1)(0, 2)(1, 2)"


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_mixed_boolean_integer_and_nullary_enumeration_is_deterministic(tmp_path):
    plan = _plan((None, (0, 1)), rules=(("ok", "result == b"),))
    result = _run(tmp_path, "def maximum(a,b):\n    return b if a else 1", plan)
    assert result.checked == 4 and result.properties[0].first_failure.inputs == (
        False,
        0,
    )
    assert type(result.properties[0].first_failure.inputs[0]) is bool
    assert (
        _run(
            tmp_path,
            "def maximum(): return 1",
            _plan((), rules=(("ok", "result == 1"),)),
        ).passed
        == 1
    )


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_eligible_exceptions_and_wrong_result_types_fail_every_rule(tmp_path):
    plan = _plan(((0, 1), (0, 0)))
    for code, reason in (
        ("raise RuntimeError('SECRET')", "exception"),
        ("return True", "wrong-result-type"),
    ):
        result = _run(tmp_path, f"def maximum(a,b):\n    {code}", plan)
        assert result.complete and result.violating == 2 and result.status == "failed"
        assert {item.property_id for item in result.properties} == {
            "lower-a",
            "lower-b",
            "member",
        }
        assert all(
            r.violations == 2
            and r.first_failure.reason == reason
            and r.first_failure.actual is None
            for r in result.properties
        )
        assert "SECRET" not in str(result)


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_empty_filters_and_expression_overflow_never_pass(tmp_path):
    empty = _run(tmp_path, plan=_plan(((0, 1), (1, 1)), ("False",)))
    assert (
        empty.status == "inconclusive" and empty.eligible == 0 and empty.excluded == 2
    )
    error = _run(
        tmp_path, plan=_plan(((1, 1), (0, 0)), ("a + 9223372036854775807 > 0",))
    )
    assert error.status == "inconclusive" and not error.complete and not error.checked


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_nonlocal_paths_and_incompatible_targets_are_rejected(tmp_path):
    from maid_runner.core.semantic_execution import run_exhaustive_check

    outside = tmp_path.parent / (tmp_path.name + ".py")
    outside.write_text("raise RuntimeError()")
    (tmp_path / "link.py").symlink_to(outside)
    for target in ("link.py", "../" + outside.name, str(outside), "missing.py"):
        with pytest.raises(ValueError):
            run_exhaustive_check(tmp_path, target, _plan(), 2, 100)
    for source in (
        "async " + MAXIMUM,
        "def maximum(a,b): yield a",
        "def maximum(b,a):return a",
        MAXIMUM + MAXIMUM,
        "from builtins import max as maximum",
        "def maximum(a,b=0):return a",
    ):
        r = _run(tmp_path, source)
        assert r.status == "unsupported" and not r.checked


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_fresh_child_uses_current_source_and_keeps_parent_imports_clean(tmp_path):
    name = "semantic_import_check"
    source = f"import sys\nsys.modules['{name}']=sys\n" + MAXIMUM
    p = _plan(((42, 42), (0, 0)))
    first = _run(tmp_path, source, p)
    fixed = _run(tmp_path, source.replace("a==42", "a==41"), p)
    assert (
        first.status == "failed"
        and fixed.status == "satisfied"
        and first.source_digest != fixed.source_digest
    )
    assert name not in sys.modules


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_deadline_output_and_descendant_limits_terminate_the_worker(tmp_path):
    from maid_runner.core.semantic_execution import run_exhaustive_check

    (tmp_path / "demo.py").write_text(MAXIMUM)
    for t, b in ((0, 1), (float("nan"), 1), (1, 0), (1, False)):
        with pytest.raises(ValueError):
            run_exhaustive_check(tmp_path, "demo.py", _plan(), t, b)
    noise = _run(
        tmp_path,
        "import os\nos.write(1,b'x'*512)\nos.write(2,b'y'*512)\n" + MAXIMUM,
        limit=800,
    )
    assert (
        noise.status == "inconclusive"
        and noise.diagnostic == "output-limit"
        and not noise.complete
    )
    source = (
        """import subprocess,sys,time
child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"],start_new_session=True)
open("pid","w").write(str(child.pid))
time.sleep(30)
"""
        + MAXIMUM
    )
    r = _run(tmp_path, source, seconds=2)
    assert r.diagnostic == "timeout" and not r.complete
    assert not Path("/proc", (tmp_path / "pid").read_text()).exists()


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_malformed_transport_and_contradictory_totals_are_rejected(tmp_path):
    fake = "import os\nprint('success',flush=True)\nos._exit(0)\n" + MAXIMUM
    r = _run(tmp_path, fake)
    assert r.status == "inconclusive" and not r.complete and not r.checked
    from maid_runner.core.semantic_execution import validate_exhaustive_evidence

    plan = _plan(((0, 0), (0, 0)))
    good = _run(tmp_path, plan=plan)
    for broken in (
        replace(good, checked=True),
        replace(good, source_digest=""),
        replace(good, contract_digest="other"),
        replace(good, function_name="other"),
        replace(good, complete=False),
        replace(good, properties=good.properties * 2),
    ):
        with pytest.raises(ValueError):
            validate_exhaustive_evidence(plan, broken)


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_partial_results_retain_only_confirmed_observations(tmp_path):
    plan = _plan(
        ((0, 1), (0, 0)), rules=(("overflow", "a + 9223372036854775807 == 0"),)
    )
    r = _run(tmp_path, plan=plan)
    assert not r.complete and r.checked == r.violating == 1 and r.excluded == 0
    assert r.properties[0].first_failure.inputs == (0, 0) and r.status == "inconclusive"


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_worker_rejects_false_product_impossible_union_and_missing_or_spurious_witnesses(
    tmp_path,
):
    from maid_runner.core.semantic_execution import validate_exhaustive_evidence

    p = _plan(((42, 42), (10, 10)))
    bad = _run(tmp_path, plan=p)
    first = bad.properties[0]
    for change in (
        dict(candidates=2),
        dict(violating=0, passed=1),
        dict(properties=()),
        dict(
            properties=tuple(
                replace(r, violations=0, first_failure=None) for r in bad.properties
            )
        ),
    ):
        with pytest.raises(ValueError):
            validate_exhaustive_evidence(p, replace(bad, **change))
    for changed in (
        replace(first, violations=0),
        replace(first, first_failure=None),
        replace(first, first_failure=replace(first.first_failure, inputs=(99, 10))),
        replace(first, first_failure=replace(first.first_failure, actual=42)),
    ):
        with pytest.raises(ValueError):
            validate_exhaustive_evidence(
                p, replace(bad, properties=(changed, *bad.properties[1:]))
            )


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_oversized_target_integers_fail_without_serializing_the_value(tmp_path):
    for value in ("2**63", "-2**63-1", "10**100000"):
        r = _run(tmp_path, f"def maximum(a,b):return {value}", _plan(((0, 0), (0, 0))))
        assert r.violating == 1 and r.status == "failed"
        assert {item.property_id for item in r.properties} == {
            "lower-a",
            "lower-b",
            "member",
        }
        assert all(
            row.first_failure.reason == "result-out-of-range"
            and row.first_failure.actual is None
            for row in r.properties
        )


def test_unavailable_supervision_never_imports_the_target(tmp_path, monkeypatch):
    from maid_runner.core.semantic_execution import run_exhaustive_check

    (tmp_path / "demo.py").write_text("open('imported','w').close()\n" + MAXIMUM)
    monkeypatch.setattr(sys, "platform", "unsupported")
    r = run_exhaustive_check(tmp_path, "demo.py", _plan(), 10, 512)
    assert r.status == "unsupported" and r.checked == 0
    assert not (tmp_path / "imported").exists()


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux supervision required",
)
def test_reported_eligibility_matches_the_declared_filter_and_classified_prefix(
    tmp_path,
):
    from maid_runner.core.semantic_execution import validate_exhaustive_evidence

    plan = _plan((), ("False",), (("ok", "True"),))
    empty = _run(tmp_path, "def maximum(): return 1", plan)
    assert empty.excluded == 1
    with pytest.raises(ValueError):
        validate_exhaustive_evidence(
            plan,
            replace(
                empty,
                checked=1,
                eligible=1,
                passed=1,
                excluded=0,
                status="satisfied",
                diagnostic=None,
            ),
        )
    partial = _plan(((0, 2), (0, 0)), ("a < 1",))
    run = _run(tmp_path, plan=partial)
    assert run.excluded == 2 and run.eligible == 1
    with pytest.raises(ValueError):
        validate_exhaustive_evidence(
            partial,
            replace(
                run,
                checked=0,
                eligible=0,
                passed=0,
                excluded=1,
                status="inconclusive",
                diagnostic="timeout",
                complete=False,
            ),
        )


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux supervision required",
)
def test_known_witnesses_constrain_remaining_union_counts_and_order(tmp_path):
    from maid_runner.core.semantic_execution import validate_exhaustive_evidence

    plan = _plan(
        (None,), rules=(("positive", "result > 0"), ("nonzero", "result != 0"))
    )
    result = _run(tmp_path, "def maximum(a): return int(a)", plan)
    assert result.violating == 1 and all(r.violations == 1 for r in result.properties)
    both = replace(result, violating=2, passed=0)
    with pytest.raises(ValueError):
        validate_exhaustive_evidence(plan, both)
    first, second = result.properties
    later = replace(second, first_failure=replace(second.first_failure, inputs=(True,)))
    with pytest.raises(ValueError):
        validate_exhaustive_evidence(plan, replace(both, properties=(first, later)))
    with pytest.raises(ValueError):
        validate_exhaustive_evidence(
            plan, replace(both, properties=(replace(first, violations=2), later))
        )


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux supervision required",
)
def test_residual_union_cannot_assign_violations_before_first_witnesses(tmp_path):
    from maid_runner.core.semantic_execution import validate_exhaustive_evidence

    plan = _plan(((0, 2),), rules=(("low", "result >= 0"), ("high", "result <= 9")))
    result = _run(
        tmp_path, "def maximum(a):\n    if a: raise ValueError()\n    return 2", plan
    )
    assert result.complete and result.passed == 1 and result.violating == 2
    assert [prop.violations for prop in result.properties] == [2, 2]
    assert [p.first_failure.inputs for p in result.properties] == [(1,), (1,)]
    assert validate_exhaustive_evidence(plan, result) is None
    with pytest.raises(ValueError):
        validate_exhaustive_evidence(plan, replace(result, violating=3, passed=0))
