"""Seeded TypeScript sampling through the public verifier and Python controller."""

from dataclasses import replace
import importlib.metadata
import importlib.util
import os

import pytest
import yaml

from maid_runner.core.manifest import (
    load_manifest,
    save_manifest,
    validate_manifest_schema,
)
from maid_runner.core.plan_lock import (
    compute_manifest_contract_hash,
    manifest_hash_matches,
)
from maid_runner.core.semantic_contract import semantic_contract_digest
from maid_runner.core.typescript_contract import prepare_typescript_contract
from maid_runner.core.typescript_evidence import run_typescript_check
from tests.cli.test_enforce_typescript_verification import (
    GOOD,
    LIVE,
    M,
    TS,
    VERIFY,
    VIEW,
    _cli,
    _project,
    _save,
    _write,
)


def _setup(root, a=(0, 255), b=(0, 255), examples=3, attempts=10, requires=()):
    d = _project(root)
    c = d["files"]["create"][0]["artifacts"][0]["contract"]
    c.update(
        strategy="generated",
        generation=dict(
            seed=11, examples=examples, max_attempts=attempts, shrink_steps=25
        ),
        domains={k: dict(min=lo, max=hi) for k, (lo, hi) in zip("ab", (a, b))},
        requires=list(requires),
    )
    _write(root, d)
    return d


def _plan(root):
    art = load_manifest(root / M).files_create[0].artifacts[0]
    return prepare_typescript_contract(TS, art)


def _run(root, plan):
    from maid_runner.core.typescript_generation import run_typescript_generated_check

    return run_typescript_generated_check(root, TS, plan, 30, 65536)


def _generated():
    if not importlib.util.find_spec("hypothesis"):
        pytest.skip("optional generated extra unavailable")


def test_generated_policy_round_trips_and_changes_invalidate_approval(tmp_path):
    a = dict(
        kind="function",
        name="maximum",
        args=[dict(name="a", type="number")],
        returns="number",
        contract=dict(
            domains={"a": {"min": 0, "max": 1}},
            ensures=[dict(id="ok", expression="result == a")],
        ),
    )
    d = dict(
        schema="2",
        goal="identity",
        type="feature",
        files=dict(create=[dict(path=TS, artifacts=[a])]),
        validate=["npx vitest run tests/math.test.ts"],
    )
    a = d["files"]["create"][0]["artifacts"][0]
    policy = dict(seed=0, examples=1, max_attempts=1, shrink_steps=0)
    a["contract"].update(strategy="generated", generation=policy)
    assert validate_manifest_schema(d) == []
    path = tmp_path / "demo.manifest.yaml"
    path.write_text(yaml.safe_dump(d))
    m = load_manifest(path)
    out = tmp_path / "out.json"
    save_manifest(m, out)
    assert load_manifest(out).files_create == m.files_create
    approved = compute_manifest_contract_hash(path)
    for malformed in (
        dict(policy, unknown=True),
        {k: v for k, v in policy.items() if k != "seed"},
    ):
        a["contract"]["generation"] = malformed
        assert validate_manifest_schema(d)
    for k in policy:
        for invalid in (True, 0.5, -1):
            a["contract"]["generation"] = dict(policy, **{k: invalid})
            assert validate_manifest_schema(d)
    for k, value in (
        ("seed", 2**32),
        ("examples", 10001),
        ("max_attempts", 100001),
        ("shrink_steps", 1001),
    ):
        a["contract"]["generation"] = dict(policy, **{k: value})
        assert validate_manifest_schema(d)
    for changed in (
        dict(seed=1),
        dict(max_attempts=2),
        dict(shrink_steps=1),
        dict(examples=2, max_attempts=2),
    ):
        a["contract"]["generation"] = {**policy, **changed}
        path.write_text(yaml.safe_dump(d))
        assert not manifest_hash_matches(approved, path)


@LIVE
def test_large_safe_domains_are_lazy_and_exhaustive_limit_remains(tmp_path):
    _generated()
    _setup(tmp_path, a=(0, 65536), b=(0, 0))
    (tmp_path / TS).write_text(GOOD)
    plan = _plan(tmp_path)
    assert plan.candidate_count == 65537
    assert _run(tmp_path, plan).status == "satisfied"
    with pytest.raises(ValueError):
        prepare_typescript_contract(
            TS,
            replace(
                plan.artifact,
                contract=replace(
                    plan.artifact.contract, strategy="exhaustive", generation=None
                ),
            ),
        )
    huge = tmp_path / "huge"
    _setup(huge, a=(-(2**53 - 1), 2**53 - 1), b=(0, 65536))
    (huge / TS).write_text(GOOD)
    assert _run(huge, _plan(huge)).distinct == 3


@LIVE
def test_lower_corner_seed_and_multiple_failed_rules_are_deterministic(tmp_path):
    from maid_runner.core.typescript_generation import (
        TypeScriptGeneratedEvidence,
        validate_typescript_generated_evidence,
        typescript_generated_evidence_is_current,
    )

    _generated()
    _setup(tmp_path, a=(42, 42), b=(1, 10))
    plan = _plan(tmp_path)
    e = _run(tmp_path, plan)
    assert isinstance(e, TypeScriptGeneratedEvidence) and e == _run(tmp_path, plan)
    assert e.backend_version == importlib.metadata.version("hypothesis")
    assert (
        e.protocol_version
        and e.execution_digest
        and e.emit_digest
        and e.input_digests
        and e.runtime_version
        and e.compiler_version
    )
    assert (
        e.status == "failed"
        and e.attempts == e.eligible == e.distinct == 1
        and e.rejected == e.shrink_attempts == 0
    )
    assert len(e.properties) == 3 and all(
        p.status == "failed" and p.original is None and p.minimized is None
        for p in e.properties
    )
    validate_typescript_generated_evidence(plan, e)
    assert typescript_generated_evidence_is_current(tmp_path, TS, plan, e)
    for change in (
        dict(attempts=2, eligible=2),
        dict(attempts=True),
        dict(distinct=0),
        dict(properties=e.properties[::-1]),
        dict(backend_version="0.0.1"),
        dict(execution_digest=None),
        dict(status="satisfied"),
        dict(policy=replace(e.policy, seed=12)),
    ):
        with pytest.raises(ValueError):
            validate_typescript_generated_evidence(plan, replace(e, **change))
    from maid_runner.core.generated_evidence import run_generated_check
    from maid_runner.core.semantic_expressions import prepare_semantic_contract
    from maid_runner.core.types import ArgSpec

    later = tmp_path / "later"
    d = _setup(later, a=(0, 15), b=(0, 0), examples=8, attempts=20, requires=("a > 0",))
    (later / TS).write_text(GOOD.replace("Math.max(a,b)", "a >= 4 ? 0 : Math.max(a,b)"))
    (later / "sample.py").write_text(
        "def maximum(a,b): return 0 if a>=4 else max(a,b)\n"
    )
    for seed in (11, 42):
        c = d["files"]["create"][0]["artifacts"][0]["contract"]
        c["generation"].update(seed=seed, shrink_steps=0)
        _write(later, d)
        ts = _plan(later)
        py = prepare_semantic_contract(
            replace(
                ts.artifact, args=tuple(ArgSpec(k, "int") for k in "ab"), returns="int"
            )
        )
        reference = run_generated_check(later, "sample.py", py, 20, 65536)
        sample = _run(later, ts)
        assert sample == _run(later, ts)
        assert (
            reference.status == sample.status == "failed"
            and sample.rejected >= 1
            and sample.attempts > 1
        )
        assert (sample.attempts, sample.rejected, sample.eligible, sample.distinct) == (
            reference.attempts,
            reference.rejected,
            reference.eligible,
            reference.distinct,
        )
        assert [p.status for p in sample.properties] == [
            p.status for p in reference.properties
        ]
    # An error after the first violating tuple must not change that verdict.
    c["generation"]["seed"] = 11
    _write(later, d)
    control = _run(later, _plan(later))
    first_bad = (
        run_generated_check(
            later,
            "sample.py",
            prepare_semantic_contract(
                replace(
                    _plan(later).artifact,
                    args=tuple(ArgSpec(k, "int") for k in "ab"),
                    returns="int",
                )
            ),
            20,
            65536,
        )
        .properties[0]
        .original.inputs[0]
    )
    (later / TS).write_text(
        GOOD.replace(
            "return Math.max(a,b);",
            f"if(a>=4 && a!=={first_bad}) throw Error('later'); return a>=4 ? 0 : Math.max(a,b);",
        )
    )
    early = _run(later, _plan(later))
    assert early.status == "failed" and early.attempts == control.attempts
    (tmp_path / TS).write_text(
        GOOD.replace("return Math.max(a,b);", "if(b>1) throw Error('later'); return 0;")
    )
    first = _run(tmp_path, plan)
    assert first.status == "failed" and first.attempts == 1
    assert typescript_generated_evidence_is_current(tmp_path, TS, plan, first)
    config = tmp_path / "tsconfig.json"
    config.write_text(config.read_text() + " ")
    assert not typescript_generated_evidence_is_current(tmp_path, TS, plan, first)


@LIVE
def test_duplicate_draws_filters_and_early_exhaustion_never_inflate_coverage(tmp_path):
    _generated()
    _setup(tmp_path, a=(0, 0), b=(0, 0), examples=2, attempts=3)
    e = _run(tmp_path, _plan(tmp_path))
    assert (
        e.status == "inconclusive" and e.distinct == 1 and e.attempts == e.eligible >= 2
    )
    sparse = tmp_path / "sparse"
    _setup(
        sparse,
        a=(-10000, 10000),
        b=(0, 0),
        examples=2,
        attempts=100000,
        requires=("a == 0",),
    )
    (sparse / TS).write_text(GOOD.replace("Math.max(a,b)", "-1"))
    sparse_result = _run(sparse, _plan(sparse))
    assert (
        sparse_result.status == "failed"
        and sparse_result.eligible == 1
        and sparse_result.rejected >= 1
    )
    root = tmp_path / "filtered"
    _setup(root, a=(0, 0), b=(0, 0), requires=("False",))
    (root / TS).write_text(
        GOOD.replace("return Math.max(a,b);", "throw Error('excluded');")
    )
    filtered = _run(root, _plan(root))
    assert (
        filtered.status == "inconclusive" and filtered.diagnostic == "search-exhausted"
    )
    assert (
        filtered.attempts == filtered.rejected > 0
        and filtered.distinct == filtered.eligible == 0
    )


@LIVE
def test_missing_generator_and_interrupted_batches_block_required_checks(tmp_path):
    from maid_runner.core.typescript_generation import run_typescript_generated_check

    _setup(tmp_path)
    plan = _plan(tmp_path)
    original = importlib.metadata.version

    def unavailable(name):
        if name == "hypothesis":
            raise importlib.metadata.PackageNotFoundError(name)
        return original(name)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(importlib.metadata, "version", unavailable)
        e = _run(tmp_path, plan)
        assert (
            e.status == "unsupported"
            and e.attempts == 0
            and e.diagnostic == "missing-backend"
        )
        missing = _cli(tmp_path, VERIFY + ["--json"], 1)
        assert {
            r["status"] for r in missing["requirements"] if r["rule"] == "property"
        } == {"unsupported"}
    _generated()
    assert (
        run_typescript_generated_check(tmp_path, TS, plan, 0.001, 65536).status
        == "inconclusive"
    )
    (tmp_path / TS).write_text(
        GOOD.replace("return Math.max(a,b);", "throw Error('SECRET');")
    )
    interrupted = _run(tmp_path, plan)
    assert interrupted.status == "inconclusive" and "SECRET" not in repr(interrupted)
    assert interrupted.execution_digest and interrupted.input_digests
    from maid_runner.core.typescript_generation import (
        typescript_generated_evidence_is_current,
    )

    assert typescript_generated_evidence_is_current(tmp_path, TS, plan, interrupted)
    (tmp_path / "tsconfig.json").write_text("{}")
    assert not typescript_generated_evidence_is_current(tmp_path, TS, plan, interrupted)


@LIVE
def test_sampled_success_cannot_discharge_exhaustive_maximum(tmp_path):
    _generated()
    _setup(tmp_path, examples=1, attempts=1)
    plan = _plan(tmp_path)
    sample = _run(tmp_path, plan)
    assert sample.status == "satisfied" and sample.distinct == 1
    with pytest.raises(ValueError):
        run_typescript_check(tmp_path, TS, plan, 30, 65536)
    art = plan.artifact
    exhaustive = prepare_typescript_contract(
        TS,
        replace(
            art, contract=replace(art.contract, strategy="exhaustive", generation=None)
        ),
    )
    with pytest.raises(ValueError):
        _run(tmp_path, exhaustive)
    assert semantic_contract_digest(art) != semantic_contract_digest(
        exhaustive.artifact
    )
    e = run_typescript_check(tmp_path, TS, exhaustive, 30, 65536)
    assert (e.checked, e.violating) == (65536, 256)


@LIVE
def test_mixed_v9_reports_check_generator_policy_identity_and_freshness(tmp_path):
    _generated()
    _setup(tmp_path, a=(42, 42), b=(-100, -5))
    (tmp_path / "extra.py").write_text("def echo(x:int)->int: return x\n")
    (tmp_path / "test_extra.py").write_text(
        "from extra import echo\ndef test_echo(): assert echo(1)==1\n"
    )
    a = dict(
        kind="function",
        name="echo",
        args=[dict(name="x", type="int")],
        returns="int",
        contract=dict(
            domains=dict(x=dict(min=1, max=2)),
            ensures=[dict(id="same", expression="result == x")],
        ),
    )
    (tmp_path / "manifests/z.manifest.yaml").write_text(
        yaml.safe_dump(
            dict(
                schema="2",
                type="feature",
                goal="echo",
                files=dict(
                    create=[dict(path="extra.py", artifacts=[a])],
                    read=["test_extra.py"],
                ),
                validate=["python -m pytest -q test_extra.py"],
            )
        )
    )
    saved = _cli(tmp_path, VERIFY + ["--keep-going"] + VIEW, 1)
    view = saved["obligations"]
    assert view["version"] == 9 and {c["method"] for c in view["semantic_checks"]} == {
        "generated",
        "exhaustive",
    }
    check = next(c for c in view["semantic_checks"] if c["method"] == "generated")
    assert [r["status"] for r in check["evidence"]["properties"]] == [
        "failed",
        "inconclusive",
        "failed",
    ]
    assert all(
        p["original"] is None and p["minimized"] is None
        for p in check["evidence"]["properties"]
    )
    read = _save(tmp_path, saved)
    assert (
        _cli(tmp_path, read, 1)["obligations"]["inspection"] == "historical-unverified"
    )
    assert "sampled" in _cli(tmp_path, VERIFY + ["--summary"], 1)
    lib = tmp_path / "node_modules/typescript/lib/lib.es5.d.ts"
    lib.write_bytes(lib.read_bytes() + b" ")
    assert "error" in _cli(tmp_path, read, 2)


def test_python_only_and_existing_exhaustive_contracts_preserve_behavior(tmp_path):
    from tools.semantic_parity import python_parity_project
    from maid_runner.core.typescript_generation import (
        validate_typescript_generated_evidence,
    )

    for name, data in python_parity_project("empty").items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data)
    stub = tmp_path / "bin"
    stub.mkdir()
    node = stub / "node"
    node.write_text("#!/bin/sh\ntouch started\nexit 1\n")
    node.chmod(0o755)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", str(stub) + os.pathsep + os.environ["PATH"])
        result = _cli(tmp_path, VERIFY + VIEW, 1)
    assert not (tmp_path / "started").exists()
    assert result["obligations"]["version"] == 4
    with pytest.raises(ValueError):
        validate_typescript_generated_evidence(None, None)
