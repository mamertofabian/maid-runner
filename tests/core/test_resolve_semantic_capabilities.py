"""Eligibility must be resolvable without running a project."""

from dataclasses import replace

import pytest

from maid_runner.core.manifest import load_manifest
from maid_runner.core.plan_lock import compute_manifest_contract_hash

from maid_runner.core.semantic_contract import semantic_contract_digest
from maid_runner.core.semantic_expressions import (
    prepare_semantic_contract,
    accepts_semantic_inputs,
)
from maid_runner.core.transition_contract import prepare_transition
from maid_runner.core.types import (
    ArtifactKind,
    ArtifactSpec,
    ArgSpec,
    IntegerDomain,
    Postcondition,
    SemanticContract,
    FileSpec,
    Manifest,
    GenerationPolicy,
)
from maid_runner.core.verification_requirements import resolve_verification_requirements
from tools.semantic_parity import python_parity_project


def _artifact():
    return ArtifactSpec(
        ArtifactKind.FUNCTION,
        "price",
        args=(ArgSpec("x", "int"), ArgSpec("member", "bool")),
        returns="int",
        contract=SemanticContract(
            (IntegerDomain("x", 0, 2),), (), (Postcondition("valid", "result >= x"),)
        ),
    )


def _rows(art, path):
    m = Manifest(
        "price",
        "manifests/price.manifest.yaml",
        "charge",
        (),
        files_create=(FileSpec(path, (art,)),),
    )
    return {
        r.obligation.rule: r.obligation.status
        for r in resolve_verification_requirements(m, (), None, (), True)
        if r.obligation.required
    }


def test_python_capabilities_follow_mode_strategy_and_evidence_kind():
    from maid_runner.core.semantic_backend import resolve_semantic_backend

    art = _artifact()
    for kind in ("property", "runtime", "knockout"):
        assert resolve_semantic_backend("src/price.py", art, kind) == "python"
    generated = replace(
        art.contract, strategy="generated", generation=GenerationPolicy(11, 3, 10, 5)
    )
    assert (
        resolve_semantic_backend(
            "price.py", replace(art, contract=generated), "property"
        )
        == "python"
    )
    for contract in (
        None,
        replace(art.contract, mode="transition"),
        replace(art.contract, strategy="random"),
        replace(art.contract, requires=("missing == 0",)),
    ):
        assert (
            resolve_semantic_backend(
                "price.py", replace(art, contract=contract), "property"
            )
            is None
        )


def test_unknown_conflicting_and_nonproduction_bindings_have_no_backend():
    from maid_runner.core.semantic_backend import resolve_semantic_backend

    art = _artifact()
    for path in (
        "../price.py",
        "/price.py",
        "test_price.py",
        "price.ts",
        "price.svelte.ts",
        "price.js",
        "price.svelte",
        "price.xyz",
    ):
        for kind in ("property", "runtime", "knockout"):
            assert resolve_semantic_backend(path, art, kind) is None
    assert resolve_semantic_backend("price.py", art, "future") is None
    for invalid in (
        replace(art, signature="(int,bool)"),
        replace(art, is_async=True),
        replace(art, returns="number"),
        replace(art, kind=ArtifactKind.METHOD, of="Shop"),
    ):
        assert resolve_semantic_backend("price.py", invalid, "property") is None


def test_planning_preserves_methods_and_independent_unsupported_requirements():
    from maid_runner.core.semantic_backend import resolve_semantic_backend

    method = ArtifactSpec(
        ArtifactKind.METHOD,
        "price",
        of="Shop",
        verification_require=("runtime", "knockout", "property"),
    )
    assert resolve_semantic_backend("price.py", method, "runtime") == "python"
    assert resolve_semantic_backend("price.py", method, "knockout") == "python"
    assert _rows(method, "price.py") == {
        "coverage": "pending",
        "knockout": "pending",
        "property": "unsupported",
    }
    assert _rows(method, "price.ts") == {
        "coverage": "unsupported",
        "knockout": "unsupported",
        "property": "unsupported",
    }
    assert _rows(_artifact(), "price.py") == {"property": "pending"}
    conflict = replace(_artifact(), signature="(int,bool)")
    manifest = Manifest(
        "price",
        "manifests/price.manifest.yaml",
        "charge",
        (),
        files_create=(FileSpec("price.py", (conflict,)),),
    )
    rows = resolve_verification_requirements(manifest, (), None, (), True)
    (prop,) = [r for r in rows if r.obligation.rule == "property"]
    assert prop.obligation.signature == conflict.signature
    assert prop.origins and prop.obligation.status == "unsupported"
    assert _rows(_artifact(), "price.ts") == {"property": "unsupported"}


def test_passive_binding_preserves_native_hashes_and_does_not_import(tmp_path):
    from maid_runner.core.semantic_backend import resolve_semantic_backend

    path = tmp_path / "math.manifest.yaml"
    path.write_text(python_parity_project("maximum")["manifests/math.manifest.yaml"])
    marker = tmp_path / "imported"
    (tmp_path / "calc.py").write_text(f"open({str(marker)!r},'w').close()")
    before = compute_manifest_contract_hash(path)
    art = load_manifest(path).files_create[0].artifacts[0]
    digest = semantic_contract_digest(art)
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        assert resolve_semantic_backend("calc.py", art, "property") == "python"
        assert _rows(art, "calc.py") == {"property": "pending"}
    assert not marker.exists() and compute_manifest_contract_hash(path) == before
    assert semantic_contract_digest(art) == digest


def test_boolean_integer_and_transition_plans_retain_exact_domains():
    from maid_runner.core.semantic_backend import resolve_semantic_backend

    art = _artifact()
    assert resolve_semantic_backend("price.py", art, "property") == "python"
    plan = prepare_semantic_contract(art)
    assert plan.candidate_count == 6 and accepts_semantic_inputs(plan, (2, True))
    for args in ((True, False), (0, 1), (3, True)):
        with pytest.raises(ValueError):
            accepts_semantic_inputs(plan, args)
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as root:
        p = Path(root) / "math.manifest.yaml"
        p.write_text(
            python_parity_project("withdrawal")["manifests/math.manifest.yaml"]
        )
        state = load_manifest(p).files_create[0].artifacts[0]
        assert resolve_semantic_backend("bank.py", state, "property") == "python"
        assert prepare_transition(state).candidate_count == 40
