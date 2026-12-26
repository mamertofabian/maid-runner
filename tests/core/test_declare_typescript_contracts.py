"""Passive TypeScript declarations and independent binding checks."""

import hashlib
import json
from dataclasses import replace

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
from maid_runner.core.semantic_execution import run_exhaustive_check
from maid_runner.core.semantic_expressions import (
    accepts_semantic_inputs,
    failed_postconditions,
)
from maid_runner.core.types import (
    ArtifactSpec,
    ArtifactKind,
    ArgSpec,
    IntegerDomain,
    Postcondition,
    SemanticContract,
)

MAX = 2**53 - 1


def _data(name="src/math.ts"):
    art = dict(
        kind="function",
        name="maximum",
        args=[dict(name=k, type="number") for k in "ab"],
        returns="number",
        contract=dict(
            domains={k: dict(min=0, max=255) for k in "ba"},
            ensures=[
                dict(id=k, expression=v)
                for k, v in [
                    ("lower-a", "result >= a"),
                    ("lower-b", "result >= b"),
                    ("member", "result == a or result == b"),
                ]
            ],
        ),
    )
    return dict(
        schema="2",
        type="feature",
        goal="maximum",
        files=dict(
            create=[dict(path=name, artifacts=[art])], read=["tests/math.test.ts"]
        ),
        validate=["npx vitest run tests/math.test.ts"],
    )


def _art(d):
    return d["files"]["create"][0]["artifacts"][0]


def _save(root, d):
    p = root / "max.manifest.yaml"
    p.write_text(yaml.safe_dump(d))
    return p


def _single(expression):
    return ArtifactSpec(
        ArtifactKind.FUNCTION,
        "identity",
        args=(ArgSpec("x", "number"),),
        returns="number",
        contract=SemanticContract(
            (IntegerDomain("x", MAX, MAX),),
            (),
            (Postcondition("identity", expression),),
        ),
    )


def test_native_number_boolean_and_nullary_contracts_round_trip(tmp_path):
    from maid_runner.core.typescript_contract import prepare_typescript_contract

    for args in ([], [dict(name="flag", type="boolean")]):
        d = _data()
        a = _art(d)
        a.update(
            args=args,
            returns="boolean",
            contract=dict(
                ensures=[
                    dict(
                        id="valid",
                        expression="result == flag" if args else "result == True",
                    )
                ]
            ),
        )
        for section in ("create", "edit", "snapshot"):
            data = dict(
                d, files={section: d["files"]["create"], "read": d["files"]["read"]}
            )
            m = load_manifest(_save(tmp_path, data))
            art = m.all_file_specs[0].artifacts[0]
            plan = prepare_typescript_contract("src/math.ts", art)
            assert (
                plan.artifact == art
                and art.returns == "boolean"
                and plan.candidate_count == 1 + len(args)
            )
            if args:
                assert art.args[0].type == "boolean"
                assert failed_postconditions(plan, (False,), True) == ("valid",)
                with pytest.raises(ValueError):
                    accepts_semantic_inputs(plan, (0,))
            out = tmp_path / "out.json"
            save_manifest(m, out)
            assert load_manifest(out).all_file_specs == m.all_file_specs


def test_maximum_accepts_exact_product_before_filtering(tmp_path):
    d = _data()
    assert not validate_manifest_schema(d)
    from maid_runner.core.typescript_contract import prepare_typescript_contract

    m = load_manifest(_save(tmp_path, d))
    assert m.validate_commands == (tuple(d["validate"][0].split()),)
    art = m.files_create[0].artifacts[0]
    plan = prepare_typescript_contract("src/math.ts", art)
    assert plan.candidate_count == 65536 and art.returns == "number"
    assert [v.parameter for v in art.contract.domains] == ["a", "b"]
    assert failed_postconditions(plan, (42, 0), 0) == ("lower-a",)
    assert failed_postconditions(plan, (42, 1), 0) == ("lower-a", "lower-b", "member")
    _art(d)["contract"]["requires"] = ["False"]
    _art(d)["contract"]["domains"]["b"]["max"] = 256
    assert validate_manifest_schema(d)


def test_invalid_paths_mixed_languages_and_unsupported_modes_fail_closed(tmp_path):
    from maid_runner.core.typescript_contract import prepare_typescript_contract

    art = _single("result == x")
    from tools.semantic_parity import python_parity_project

    bank = yaml.safe_load(
        python_parity_project("withdrawal")["manifests/math.manifest.yaml"]
    )
    _art(bank)["args"][0]["type"] = "number"
    _art(bank)["contract"]["state"]["shape"] = "dataclass"
    assert not validate_manifest_schema(bank)
    for path in (
        "x.ts/",
        "x.ts/.",
        "x.py",
        "x.js",
        "x.d.ts",
        "x.svelte.ts",
        "x.mts",
        "x.cts",
        "x.tsx",
        "../x.ts",
        "/tmp/x.ts",
        "tests/x.test.ts",
    ):
        assert validate_manifest_schema(_data(path))
        with pytest.raises(ValueError):
            prepare_typescript_contract(path, art)
    for key in ("returns", "signature", "async", "args"):
        d = _data()
        if key == "args":
            _art(d)["args"][0]["type"] = "SECRET"
        else:
            _art(d)[key] = "SECRET"
        errors = validate_manifest_schema(d)
        assert errors and key in str(errors) and "SECRET" not in str(errors)
    for section in ("create", "edit", "snapshot"):
        d = _data()
        other = _data("./src/math.ts")["files"]["create"][0]
        other["artifacts"][0]["contract"]["domains"]["a"]["max"] = 42
        d["files"].setdefault(section, []).append(other)
        assert validate_manifest_schema(d)
    d = _data()
    d["files"]["create"][0]["artifacts"].append(_art(_data()))
    assert validate_manifest_schema(d)
    for value in (-1, True, 0.5, 1.0, MAX + 1, float("inf")):
        d = _data()
        _art(d)["contract"]["domains"]["a"]["max"] = value
        assert validate_manifest_schema(d)
    for change in (
        dict(strategy="generated"),
        dict(counterexample_inputs=1),
        dict(counterexample_inputs="true"),
        dict(counterexample_inputs=None),
        dict(mode="transition"),
        dict(generation=dict(seed=0, examples=1, max_attempts=2, shrink_steps=1)),
    ):
        d = _data()
        _art(d)["contract"].update(change)
        assert validate_manifest_schema(d)
    # Disclosure is a separately approved policy, never implicit in loading.
    digests = []
    for opt_in in (False, True):
        d = _data()
        _art(d)["contract"]["counterexample_inputs"] = opt_in
        assert not validate_manifest_schema(d)
        approved = load_manifest(_save(tmp_path, d))
        out = tmp_path / "roundtrip.json"
        save_manifest(approved, out)
        assert (
            load_manifest(out)
            .files_create[0]
            .artifacts[0]
            .contract.counterexample_inputs
            is opt_in
        )
        digests.append(compute_manifest_contract_hash(out))
    assert digests[0] != digests[1]
    for change in (
        dict(returns="int"),
        dict(type_parameters=("T",)),
        dict(is_async=True),
        dict(signature="other"),
        dict(args=(ArgSpec("x", "int"),)),
    ):
        with pytest.raises(ValueError):
            prepare_typescript_contract("x.ts", replace(art, **change))
    m = load_manifest(_save(tmp_path, _data()))
    out = tmp_path / "bad.yaml"
    with pytest.raises(ValueError):
        save_manifest(
            replace(m, files_create=(replace(m.files_create[0], path="x.py"),)), out
        )
    assert not out.exists()


def test_predicates_reject_unsafe_literals_and_detect_intermediate_overflow():
    from maid_runner.core.typescript_contract import prepare_typescript_contract

    def prepare(e):
        return prepare_typescript_contract("x.ts", _single(e))

    for e in (
        "result == 9007199254740992",
        "result == -9223372036854775808",
        "result / 1 == x",
        "result % 1 == x",
        "result == True",
        "eval(x)",
    ):
        with pytest.raises(ValueError):
            prepare(e)
    for e in ("result + 1 - 1 == x", "-result - 1 < 0", "x * 2 > x"):
        with pytest.raises(OverflowError):
            failed_postconditions(prepare(e), (MAX,), MAX)
    p = prepare("result == x or result + 1 > x")
    assert failed_postconditions(p, (MAX,), MAX) == ()
    for value in (True, MAX + 1, -MAX - 1, 1.0):
        with pytest.raises(ValueError):
            failed_postconditions(p, (MAX,), value)


def test_lock_rejects_changed_bounds_and_preserves_python_digest_vectors(tmp_path):
    d = _data()
    p = _save(tmp_path, d)
    approved = compute_manifest_contract_hash(p)
    assert manifest_hash_matches(approved, p)
    _art(d)["contract"]["domains"]["b"]["max"] = 254
    assert not manifest_hash_matches(approved, _save(tmp_path, d))
    ts = _single("result == x")
    py = replace(ts, args=(ArgSpec("x", "int"),), returns="int")
    payload = [
        [["x", "int"]],
        "int",
        [["x", MAX, MAX]],
        [],
        [["identity", "result == x"]],
    ]
    assert (
        semantic_contract_digest(py)
        == "v1:"
        + hashlib.sha256(
            json.dumps(payload, separators=(",", ":")).encode()
        ).hexdigest()
    )
    assert semantic_contract_digest(ts) != semantic_contract_digest(py)


def test_metadata_is_passive_and_no_python_worker_accepts_a_typescript_plan(tmp_path):
    from maid_runner.core.typescript_contract import prepare_typescript_contract

    marker = tmp_path / "called"
    src = tmp_path / "src"
    src.mkdir()
    (src / "math.ts").write_text("throw new Error('must not execute')")
    (src / "math.py").write_text(
        f"open({str(marker)!r},'w').close()\ndef maximum(a,b): return max(a,b)\n"
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", "")
        art = load_manifest(_save(tmp_path, _data())).files_create[0].artifacts[0]
        plan = prepare_typescript_contract("src/math.ts", art)
    for path in ("src/math.py", "src/math.ts"):
        with pytest.raises(ValueError):
            run_exhaustive_check(tmp_path, path, plan, 10, 65536)
    assert not marker.exists()
