"""Exact accounting, typed evidence and disclosure for supervised TypeScript leaves."""

from dataclasses import asdict, replace
import json
import pytest
from .test_resolve_typescript_programs import (
    LIVE,
    TS,
    GOOD,
    BAD,
    _plan,
    _project,
    _supported,
)
from maid_runner.core.typescript_contract import prepare_typescript_contract
from maid_runner.core.types import (
    ArgSpec,
    IntegerDomain,
    Postcondition,
    SemanticContract,
)
from maid_runner.core.manifest import load_manifest
from maid_runner.core.semantic_expressions import prepare_semantic_contract
from maid_runner.core.semantic_execution import run_exhaustive_check
from tools.semantic_parity import python_parity_project


def _run(root, plan=None):
    from maid_runner.core.typescript_evidence import run_typescript_check

    return run_typescript_check(root, TS, plan or _plan(), 30, 65536)


def _simple(args, returns, domains, expr):
    c = SemanticContract(domains, (), (Postcondition("ok", expr),))
    art = replace(_plan().artifact, args=args, returns=returns, contract=c)
    return prepare_typescript_contract(TS, art)


@LIVE
def test_faulty_and_repaired_maximum_have_exact_union_and_rule_counts(tmp_path):
    from maid_runner.core.typescript_evidence import (
        TypeScriptEvidence,
        validate_typescript_evidence,
    )

    _project(tmp_path, BAD)
    e = _run(tmp_path)
    assert isinstance(e, TypeScriptEvidence) and e.complete and e.status == "failed"
    assert (e.candidates, e.eligible, e.checked, e.passed, e.violating) == (
        65536,
        65536,
        65536,
        65280,
        256,
    )
    assert [(r.property_id, r.violations, r.first_failure) for r in e.properties] == [
        ("lower-a", 256, None),
        ("lower-b", 255, None),
        ("member", 255, None),
    ]
    assert validate_typescript_evidence(_plan(), e) is None
    assert (
        e.backend_version == "typescript-v1"
        and e.emit_digest
        and e.execution_digest
        and e.compiler_version
        and e.runtime_version
        and e.input_digests
    )
    for wrong in (
        replace(e, violating=255, passed=65281),
        replace(e, status="satisfied"),
        replace(e, properties=e.properties[::-1]),
        replace(e, violating=767, passed=64769),
    ):
        with pytest.raises(ValueError):
            validate_typescript_evidence(_plan(), wrong)
    (tmp_path / TS).write_text(GOOD)
    fixed = _run(tmp_path)
    assert (
        fixed.status == "satisfied" and fixed.passed == 65536 and fixed.violating == 0
    )
    assert fixed.execution_digest != e.execution_digest


@LIVE
def test_shared_order_filters_cases_and_preserves_boolean_and_nullary_types(tmp_path):
    _project(
        tmp_path,
        "export function maximum(a:number, b:boolean):boolean {if (a===1) throw Error('excluded'); return b && a===2;}",
    )
    plan = _simple(
        (ArgSpec("a", "number"), ArgSpec("b", "boolean")),
        "boolean",
        (IntegerDomain("a", 0, 2),),
        "result == (b and a == 2)",
    )
    art = plan.artifact
    plan = prepare_typescript_contract(
        TS, replace(art, contract=replace(art.contract, requires=("a != 1",)))
    )
    e = _run(tmp_path, plan)
    assert e.status == "satisfied" and (e.checked, e.excluded) == (4, 2)
    from maid_runner.core.typescript_evidence import validate_typescript_evidence

    with pytest.raises(ValueError):
        validate_typescript_evidence(
            plan, replace(e, eligible=3, excluded=3, checked=3, passed=3)
        )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "maid_runner.core.typescript_evidence.run_typescript_cases",
            lambda *args, **kwargs: (False, False, False),
        )
        partial = _run(tmp_path, plan)
        assert not partial.complete and partial.status == "inconclusive"
    (tmp_path / TS).write_text("export function maximum():boolean{return true}")
    nullary = _run(tmp_path, _simple((), "boolean", (), "result == True"))
    assert nullary.status == "satisfied" and nullary.checked == 1


@LIVE
def test_empty_domain_overflow_and_invalid_results_cannot_satisfy_properties(tmp_path):
    _project(tmp_path)
    art = _plan().artifact
    for predicate in ("False", "a + 9007199254740991 > 0"):
        plan = prepare_typescript_contract(
            TS, replace(art, contract=replace(art.contract, requires=(predicate,)))
        )
        e = _run(tmp_path, plan)
        assert e.status == "inconclusive" and not e.passed
    plan = _simple((), "number", (), "result == 1")
    for body in (
        "return -0;",
        "return 1/2;",
        "throw Error('SECRET');",
        "return 2**53;",
    ):
        (tmp_path / TS).write_text("export function maximum(): number {" + body + "}")
        e = _run(tmp_path, plan)
        assert (
            e.status == "inconclusive"
            and not e.complete
            and "SECRET" not in json.dumps(asdict(e))
        )


def test_incomplete_transport_or_mutation_discards_success_within_total_budget(
    tmp_path,
):
    from maid_runner.core.typescript_evidence import run_typescript_check

    e = run_typescript_check(tmp_path, TS, _plan(), 10, 65536)
    assert e.status == "unsupported" and not e.complete
    if _supported():
        _project(tmp_path)
        e = run_typescript_check(tmp_path, TS, _plan(), 0.001, 65536)
        assert e.status == "inconclusive" and not e.complete and e.passed == 0
        # An exhausted deadline must interrupt a long filtered scan even when
        # every tuple is excluded, including revalidation of its accounting.
        import itertools
        import time

        original_product = itertools.product
        clock = time.monotonic
        art = _plan().artifact
        filtered = prepare_typescript_contract(
            TS, replace(art, contract=replace(art.contract, requires=("False",)))
        )
        for pass_number in (2, 3, 4):
            elapsed = visits = 0

            def monitored(*domains, **kwargs):
                nonlocal elapsed, visits
                for case in original_product(*domains, **kwargs):
                    if len(domains) == 2 and all(
                        isinstance(d, range) and len(d) == 256 for d in domains
                    ):
                        visits += 1
                        if visits == (pass_number - 1) * 65536 + 1:
                            elapsed = 100
                    yield case

            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(itertools, "product", monitored)
                mp.setattr(time, "monotonic", lambda: clock() + elapsed)
                result = _run(tmp_path, filtered)
            assert result.status == "inconclusive" and not result.complete
            assert elapsed == 100
            assert visits < pass_number * 65536

        def drift(*args, **kwargs):
            (tmp_path / "tsconfig.json").write_text("{}")
            return (1,)

        (tmp_path / TS).write_text("export function maximum():number{return 1}")
        plan = _simple((), "number", (), "result == 1")
        with pytest.MonkeyPatch.context() as mp:
            for invalid in ((), (True,), (1, 1)):
                mp.setattr(
                    "maid_runner.core.typescript_evidence.run_typescript_cases",
                    lambda *args, **kwargs: invalid,
                )
                assert _run(tmp_path, plan).status == "inconclusive"
            mp.setattr(
                "maid_runner.core.typescript_evidence.run_typescript_cases", drift
            )
            assert _run(tmp_path, plan).status == "inconclusive"


@LIVE
def test_sanitized_evidence_rejects_forged_counts_ids_and_numeric_aliases(tmp_path):
    from maid_runner.core.typescript_evidence import validate_typescript_evidence

    _project(tmp_path, "export function maximum():number{return 1}")
    plan = _simple((), "number", (), "result == 1")
    e = _run(tmp_path, plan)
    assert validate_typescript_evidence(plan, e) is None and e.status == "satisfied"
    from maid_runner.core.semantic_execution import validate_exhaustive_evidence

    with pytest.raises(ValueError):
        validate_exhaustive_evidence(
            plan, replace(e, execution_digest=None, input_digests=())
        )
    from maid_runner.core.semantic_invocation import evaluate_semantic_cases

    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("NODE_OPTIONS", "--no-warnings")
        unsupported = _run(tmp_path, plan)
    assert unsupported.status == "unsupported" and unsupported.execution_digest is None
    assert validate_typescript_evidence(plan, unsupported) is None
    with pytest.raises(ValueError):
        validate_typescript_evidence(
            plan,
            replace(
                unsupported, status="inconclusive", diagnostic="predicate-overflow"
            ),
        )
    with pytest.raises(ValueError):
        validate_typescript_evidence(
            plan,
            replace(
                e,
                complete=False,
                status="unsupported",
                diagnostic="unsupported-target",
                eligible=0,
                checked=0,
                passed=0,
            ),
        )
    for value in (0, 1):
        calls = []
        saved = []

        def observe(inputs):
            calls.append(inputs)
            return value, (), None

        with pytest.raises(ValueError):
            evaluate_semantic_cases(plan, unsupported, observe, saved.append)
        assert not calls and not saved

    from pathlib import Path

    real = Path.read_bytes

    def missing(path):
        if path.name == "ts_semantic_worker.cjs":
            raise FileNotFoundError
        return real(path)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Path, "read_bytes", missing)
        absent = _run(tmp_path, plan)
        assert (
            absent.status == "inconclusive"
            and absent.execution_digest is None
            and not absent.input_digests
        )
        assert validate_typescript_evidence(plan, absent) is None
    for change in (
        dict(checked=True),
        dict(complete=1),
        dict(source_digest="sha256:" + "0" * 64),
        dict(emit_digest="sha256:" + "0" * 64),
        dict(execution_digest="sha256:" + "0" * 64),
        dict(compiler_version="fake"),
        dict(eligible=0),
        dict(passed=0),
        dict(execution_digest=None),
        dict(backend_version="python"),
        dict(properties=()),
        dict(properties=e.properties * 2),
        dict(properties=(replace(e.properties[0], property_id="different"),)),
        dict(contract_digest="wrong"),
        dict(input_digests=()),
    ):
        with pytest.raises(ValueError):
            validate_typescript_evidence(plan, replace(e, **change))


@LIVE
def test_python_signatures_witnesses_and_coverage_remain_unchanged(tmp_path):
    from maid_runner.core.typescript_evidence import run_typescript_check

    for name, data in python_parity_project("maximum").items():
        p = tmp_path / name
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_text(data)
    plan = prepare_semantic_contract(
        load_manifest(tmp_path / "manifests/math.manifest.yaml")
        .files_create[0]
        .artifacts[0]
    )
    with pytest.raises(ValueError):
        run_typescript_check(tmp_path, TS, plan, 30, 65536)
    e = run_exhaustive_check(tmp_path, "calc.py", plan, 30, 65536)
    assert (e.checked, e.violating, e.properties[0].first_failure.inputs) == (
        65536,
        256,
        (42, 0),
    )
