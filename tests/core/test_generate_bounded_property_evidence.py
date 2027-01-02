"""Public generated verification with real bounded worker fixtures."""

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
import pytest
import yaml
from maid_runner.core.manifest import (
    load_manifest,
    save_manifest,
    validate_manifest_schema,
)
from maid_runner.core.semantic_contract import semantic_contract_digest
from maid_runner.core.semantic_execution import run_exhaustive_check
from maid_runner.core.semantic_expressions import prepare_semantic_contract
from maid_runner.cli.commands._main import main

live = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="requires supervision",
)
M = "manifests/check.manifest.yaml"
POLICY = dict(seed=7, examples=6, max_attempts=40, shrink_steps=12)
GOOD = "def measure(x: int) -> int:\n    return x + 0\n"
BAD = "def measure(x: int) -> int:\n    return x + 1\n"


def _data():
    c = dict(
        strategy="generated",
        generation=POLICY.copy(),
        domains={"x": {"min": 0, "max": 100}},
        ensures=[dict(id="identity", expression="result == x")],
    )
    a = dict(
        kind="function",
        name="measure",
        args=[dict(name="x", type="int")],
        returns="int",
        contract=c,
    )
    return dict(
        schema="2",
        type="feature",
        goal="measure",
        files=dict(
            create=[dict(path="meter.py", artifacts=[a])], read=["test_meter.py"]
        ),
        validate=["python -m pytest test_meter.py -q"],
    )


def _c(d):
    return d["files"]["create"][0]["artifacts"][0]["contract"]


def _setup(root, d=None, src=GOOD):
    p = root / M
    p.parent.mkdir(exist_ok=True)
    p.write_text(yaml.safe_dump(d or _data()))
    (root / "meter.py").write_text(src)
    (root / "test_meter.py").write_text(
        "from meter import measure\ndef test_zero():\n    assert measure(0)>=0\n"
    )
    return load_manifest(p)


def _plan(root, d=None, src=GOOD):
    return prepare_semantic_contract(_setup(root, d, src).files_create[0].artifacts[0])


def _run(root, d=None, src=GOOD, seconds=8):
    from maid_runner.core.generated_evidence import run_generated_check

    return run_generated_check(root, "meter.py", _plan(root, d, src), seconds, 65536)


def test_strict_generated_policy_round_trips_and_locks_every_budget(
    tmp_path, monkeypatch
):
    from maid_runner.core.types import GenerationPolicy, SemanticContract

    monkeypatch.chdir(tmp_path)
    m = _setup(tmp_path)
    a = m.files_create[0].artifacts[0]
    c = a.contract
    assert isinstance(c, SemanticContract) and c.strategy == "generated"
    assert isinstance(c.generation, GenerationPolicy)
    g = c.generation
    assert (g.seed, g.examples, g.max_attempts, g.shrink_steps) == (7, 6, 40, 12)
    save_manifest(m, Path("out.json"))
    assert load_manifest("out.json").files_create == m.files_create
    Path("test_meter.py").write_text("def test_measure():\n    assert False\n")
    assert main(["plan", "lock", M]) == 0
    for field in POLICY:
        d = _data()
        _c(d)["generation"][field] += 1
        Path(M).write_text(yaml.safe_dump(d))
        assert semantic_contract_digest(
            load_manifest(M).files_create[0].artifacts[0]
        ) != semantic_contract_digest(a)
        assert main(["plan", "status", M]) != 0
        assert (
            main(
                ["plan", "revise", M, "--reason", "changed", "--preserve-red-evidence"]
            )
            == 2
        )
    for k, v in (
        ("examples", True),
        ("max_attempts", 5),
        ("seed", 2**32),
        ("seed", -1),
        ("shrink_steps", 1001),
        ("examples", 0),
        ("examples", 10001),
        ("max_attempts", 100001),
        ("other", 0),
    ):
        d = _data()
        _c(d)["generation"][k] = v
        assert validate_manifest_schema(d)
    for key in POLICY:
        d = _data()
        del _c(d)["generation"][key]
        assert validate_manifest_schema(d)


def test_default_exhaustive_digest_and_product_cap_remain_unchanged(tmp_path):
    d = _data()
    del _c(d)["strategy"], _c(d)["generation"]
    a = _plan(tmp_path, d).artifact
    expected = [
        [["x", "int"]],
        "int",
        [["x", 0, 100]],
        [],
        [["identity", "result == x"]],
    ]
    assert (
        semantic_contract_digest(a)
        == "v1:"
        + hashlib.sha256(
            json.dumps(expected, separators=(",", ":")).encode()
        ).hexdigest()
    )
    assert a.contract.strategy == "exhaustive" and a.contract.generation is None
    _c(d)["domains"]["x"]["max"] = 65536
    assert validate_manifest_schema(d)
    d = _data()
    _c(d)["strategy"] = "exhaustive"
    assert validate_manifest_schema(d)


@live
def test_generated_large_ranges_are_lazy_and_exactly_typed(tmp_path):
    d = _data()
    _c(d)["domains"]["x"] = dict(min=-(2**63), max=2**63 - 1)
    plan = _plan(tmp_path, d)
    assert plan.candidate_count == 2**64
    with pytest.raises(ValueError):
        run_exhaustive_check(tmp_path, "meter.py", plan, 5, 100)
    assert _run(tmp_path, d).status == "satisfied"
    assert _run(tmp_path, d, "def measure(x): return True").status == "failed"


@live
def test_seeded_generation_repeats_with_the_same_backend_version(tmp_path):
    from maid_runner.core.generated_evidence import (
        GeneratedEvidence,
        run_generated_check,
        validate_generated_evidence,
    )

    src = "def measure(x):\n    with open('seen','a') as f: f.write(str(x)+' ')\n    return x"
    plan = _plan(tmp_path, src=src)
    r = run_generated_check(tmp_path, "meter.py", plan, 10, 65536)
    assert (
        isinstance(r, GeneratedEvidence)
        and r.backend_version
        and r.status == "satisfied"
    )
    assert (r.file_path, r.function_name, r.policy) == (
        "meter.py",
        "measure",
        plan.artifact.contract.generation,
    )
    assert (
        r.contract_digest == semantic_contract_digest(plan.artifact)
        and r.source_digest
        and r.diagnostic is None
    )
    assert (
        r.attempts == r.eligible
        and r.distinct == 6
        and r.rejected == r.shrink_attempts == 0
    )
    assert validate_generated_evidence(plan, r) is None
    seen = (tmp_path / "seen").read_text()
    assert len(set(seen.split())) == 6
    (tmp_path / "seen").unlink()
    assert (
        run_generated_check(tmp_path, "meter.py", plan, 10, 65536) == r
        and (tmp_path / "seen").read_text() == seen
    )
    for bad in (
        replace(r, distinct=2),
        replace(r, rejected=7),
        replace(r, attempts=True),
        replace(r, properties=()),
        replace(r, backend_version=None),
    ):
        with pytest.raises(ValueError):
            validate_generated_evidence(plan, bad)


@live
def test_only_eligible_inputs_reach_the_target(tmp_path):
    d = _data()
    _c(d)["requires"] = ["x > 0"]
    r = _run(tmp_path, d, "def measure(x):\n    assert x>0\n    return x")
    assert (
        r.status == "satisfied"
        and r.distinct == 6
        and r.attempts == r.rejected + r.eligible
        and r.rejected > 0
    )


@live
def test_exhausted_filters_and_duplicate_inputs_are_inconclusive(tmp_path):
    d = _data()
    _c(d)["requires"] = ["False"]
    r = _run(tmp_path, d)
    assert (
        r.status == "inconclusive"
        and r.attempts == r.rejected <= 40
        and r.eligible == 0
    )
    d = _data()
    _c(d)["domains"]["x"]["max"] = 0
    r = _run(tmp_path, d)
    assert r.status == "inconclusive" and r.distinct == 1


def test_missing_hypothesis_is_unsupported_without_fallback(tmp_path, monkeypatch):
    import importlib.metadata

    real = importlib.metadata.version

    def absent(name):
        if name == "hypothesis":
            raise importlib.metadata.PackageNotFoundError(name)
        return real(name)

    d = _data()
    del _c(d)["generation"], _c(d)["strategy"]
    p = _plan(tmp_path, d)
    before = run_exhaustive_check(tmp_path, "meter.py", p, 10, 512)
    monkeypatch.setattr(importlib.metadata, "version", absent)
    assert run_exhaustive_check(tmp_path, "meter.py", p, 10, 512) == before
    r = _run(tmp_path, src="open('executed','w').close()\n" + GOOD)
    assert r.status == "unsupported" and not r.backend_version and r.attempts == 0
    assert not (tmp_path / "executed").exists()


@live
def test_guaranteed_violation_preserves_original_and_bounded_shrink(tmp_path):
    from maid_runner.core.generated_evidence import (
        GeneratedProperty,
        validate_generated_evidence,
    )

    d = _data()
    _c(d)["domains"]["x"] = dict(min=-100, max=-5)
    r = _run(tmp_path, d, BAD)
    assert r.status == "failed" and r.eligible == 1
    (prop,) = r.properties
    assert (
        isinstance(prop, GeneratedProperty)
        and prop.property_id == "identity"
        and prop.status == "failed"
    )
    assert prop.original.actual == prop.original.inputs[0] + 1
    assert 1 <= r.shrink_attempts <= 12
    assert prop.original.inputs == (-100,) and prop.minimized.inputs == (-5,)
    assert prop.original.reason == prop.minimized.reason == "violation"
    assert prop.minimized.actual == -4
    if prop.minimized:
        assert abs(prop.minimized.inputs[0]) < abs(prop.original.inputs[0])
    with pytest.raises(ValueError):
        validate_generated_evidence(
            _plan(tmp_path, d), replace(r, properties=(replace(prop, original=None),))
        )
    _c(d)["generation"]["shrink_steps"] = 0
    assert _run(tmp_path, d, BAD).shrink_attempts == 0


@live
def test_shrinking_keeps_the_same_property_and_failure_reason(tmp_path):
    d = _data()
    _c(d)["ensures"].append(dict(id="nonnegative", expression="result >= 0"))
    _c(d)["requires"] = ["x > 0"]
    r = _run(
        tmp_path, d, "def measure(x):\n    if x<5: raise RuntimeError()\n    return x+1"
    )
    assert r.status == "failed"
    assert any(p.original for p in r.properties)
    for p in r.properties:
        if not p.original:
            assert p.status == "inconclusive"
        if p.minimized:
            assert p.minimized.reason == p.original.reason and p.minimized.inputs[0] > 0


@live
def test_timeouts_and_source_drift_prevent_sampled_success(tmp_path):
    assert (
        _run(tmp_path, src="import time\ntime.sleep(10)\n" + GOOD, seconds=0.5).status
        == "inconclusive"
    )
    r = _run(tmp_path, src="open('meter.py','w').close()\n" + GOOD)
    assert r.status == "inconclusive" and r.diagnostic == "stale"


@live
def test_mixed_strategy_verdicts_and_counts_stay_separate(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    d = _data()
    _setup(tmp_path, d)
    other = _data()
    del _c(other)["generation"], _c(other)["strategy"]
    Path("manifests/other.manifest.yaml").write_text(
        yaml.safe_dump(other).replace("meter", "peer")
    )
    Path("peer.py").write_text(GOOD)
    Path("test_peer.py").write_text(
        Path("test_meter.py").read_text().replace("meter", "peer")
    )
    assert main(["verify", "--json", "--no-changed-scope"]) == 0
    checks = {
        r["method"]: r["evidence"]
        for r in json.loads(capsys.readouterr().out)["semantic_checks"]
    }
    assert checks["generated"]["distinct"] == 6 and "passed" not in checks["generated"]
    assert checks["exhaustive"]["passed"] == 101
    from maid_runner.cli.commands.verify import run_verify
    from maid_runner.core.result import SemanticCheck

    actual: tuple[SemanticCheck, ...] = run_verify(
        "manifests", tmp_path
    ).semantic_checks
    assert {r.method: r.evidence.status for r in actual} == {
        "generated": "satisfied",
        "exhaustive": "satisfied",
    }


@live
def test_passive_generated_reports_reject_tampering_and_downgrades(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    marker = tmp_path.parent / (tmp_path.name + ".imports")
    _setup(
        tmp_path, src=f"with open({str(marker)!r},'a') as sink: sink.write('x')\n" + BAD
    )
    report = tmp_path.parent / (tmp_path.name + ".json")
    assert (
        main(
            ["verify", "--no-changed-scope", "--summary", "--obligations", M, "--json"]
        )
        == 1
    )
    data = json.loads(capsys.readouterr().out)
    assert data["obligations"]["version"] == 5
    before = marker.read_bytes()
    report.write_text(json.dumps(data))
    args = ["obligations", M, "--report", str(report), "--json"]
    assert main(args) == 1 and json.loads(capsys.readouterr().out) == data
    for field, value in (("version", 4), ("semantic_checks", [])):
        report.write_text(
            json.dumps(
                dict(data, obligations=dict(data["obligations"], **{field: value}))
            )
        )
        assert main(args) == 2

    check = data["obligations"]["semantic_checks"][0]
    for change in (
        dict(attempts=0),
        dict(policy=dict(POLICY, seed=8)),
        dict(properties=[]),
    ):
        evidence = dict(check["evidence"], **change)
        body = dict(
            data["obligations"], semantic_checks=[dict(check, evidence=evidence)]
        )
        del body["provenance"]
        raw = json.dumps(
            [body["context_digest"], data["success"], body],
            sort_keys=True,
            separators=(",", ":"),
        )
        body["provenance"] = hashlib.sha256(raw.encode()).hexdigest()
        report.write_text(json.dumps(dict(data, obligations=body)))
        assert main(args) == 2
    assert marker.read_bytes() == before


@live
def test_predicate_overflow_counts_real_invocation_and_never_retries(tmp_path):
    d = _data()
    _c(d)["generation"]["examples"] = 1
    _c(d)["ensures"][0]["expression"] = "result + 9223372036854775807 > x"
    r = _run(
        tmp_path,
        d,
        "def measure(x):\n    with open('calls','a') as f:f.write('x')\n    return 1",
    )
    assert r.status == "inconclusive" and r.diagnostic == "predicate-overflow"
    assert (tmp_path / "calls").read_text() == "x"
    assert r.attempts == r.eligible == r.distinct == 1 and r.rejected == 0


@live
def test_invalid_backend_and_impossible_sampling_states_are_refused(tmp_path):
    from maid_runner.core.generated_evidence import validate_generated_evidence

    r = _run(tmp_path)
    p = _plan(tmp_path)
    for status, reason in (
        ("unsupported", "missing-backend"),
        ("inconclusive", "search-exhausted"),
    ):
        rows = tuple(replace(prop, status=status) for prop in r.properties)
        invalid = replace(r, properties=rows, status=status, diagnostic=reason)
        if status == "unsupported":
            invalid = replace(
                invalid,
                attempts=0,
                eligible=0,
                distinct=0,
                backend_version={"junk": True},
            )
        with pytest.raises(ValueError):
            validate_generated_evidence(p, invalid)
    with pytest.raises(ValueError):
        validate_generated_evidence(p, replace(r, attempts=r.attempts + 1, rejected=1))


@live
def test_mandatory_lower_corner_constrains_counts_and_original_witness(tmp_path):
    from maid_runner.core.generated_evidence import validate_generated_evidence

    d = _data()
    _c(d)["generation"].update(examples=1, shrink_steps=0)
    p = _plan(tmp_path, d)
    ok = _run(tmp_path, d)
    assert ok.status == "satisfied" and ok.attempts == 1
    with pytest.raises(ValueError):
        validate_generated_evidence(p, replace(ok, attempts=2, eligible=2))
    failure = _run(tmp_path, d, BAD)
    (row,) = failure.properties
    assert row.original.inputs == (0,)
    changed = replace(row, original=replace(row.original, inputs=(3,), actual=4))
    with pytest.raises(ValueError):
        validate_generated_evidence(p, replace(failure, properties=(changed,)))
    _c(d)["domains"]["x"]["max"] = 0
    _c(d)["requires"] = ["x > 0"]
    excluded = _run(tmp_path, d)
    assert excluded.eligible == 0
    with pytest.raises(ValueError):
        validate_generated_evidence(
            _plan(tmp_path, d), replace(ok, contract_digest=excluded.contract_digest)
        )
