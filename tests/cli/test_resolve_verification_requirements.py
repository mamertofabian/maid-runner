"""Policy union, task selection and evidence scheduling."""

from dataclasses import replace
from pathlib import Path
import json
import yaml
from maid_runner.core.types import ArtifactKind, ArtifactSpec, FileSpec, Manifest
from maid_runner.cli.commands.verify import run_verify
from maid_runner.cli.commands._main import main


def _manifest(root=("runtime",), local=("runtime", "knockout"), path="lib.py"):
    a = ArtifactSpec(ArtifactKind.FUNCTION, "one", verification_require=local)
    b = ArtifactSpec(ArtifactKind.FUNCTION, "two")
    return Manifest(
        "demo",
        "manifests/demo.manifest.yaml",
        "demo",
        (("python", "test.py"),),
        files_create=(FileSpec(path, (a, b)),),
        verification_require=root,
    )


def _resolve(
    m,
    selected=True,
    stages=("schema", "behavioral", "implementation", "tests"),
    profile="handoff",
    explicit=(),
):
    from maid_runner.core.verification_requirements import (
        resolve_verification_requirements,
    )

    return resolve_verification_requirements(m, stages, profile, explicit, selected)


def _project(tmp_path, monkeypatch, kind="runtime"):
    monkeypatch.chdir(tmp_path)
    Path("manifests").mkdir()
    Path("lib.py").write_text(
        "def one() -> int:\n    n=1\n    return n\n\ndef two() -> int:\n    n=2\n    return n\n"
    )
    Path("test_demo.py").write_text(
        "from lib import one,two\n\ndef test_demo():\n    assert one()==1 and callable(two)\n"
    )
    arts = [
        dict(kind="function", name=name, args=[], returns="int")
        for name in ("one", "two")
    ]
    if kind:
        arts[0]["verification"] = {"require": [kind]}
    d = dict(
        schema="2",
        goal="demo",
        type="feature",
        files=dict(create=[dict(path="lib.py", artifacts=arts)], read=["test_demo.py"]),
        validate=["python -m pytest test_demo.py -q"],
    )
    p = Path("manifests/demo.manifest.yaml")
    p.write_text(yaml.safe_dump(d))
    return p


def test_resolver_unions_profiles_explicit_flags_and_both_scopes():
    from maid_runner.core.verification_requirements import (
        VerificationRequirement,
        resolve_verification_requirements,
    )

    rows = resolve_verification_requirements(
        _manifest(),
        ("schema", "artifact_coverage", "knockout"),
        "deep",
        ("knockout",),
        True,
    )
    assert all(isinstance(r, VerificationRequirement) for r in rows)
    ids = [r.obligation.obligation_id for r in rows]
    assert ids == sorted(set(ids))
    for alias in ("./lib.py", "././lib.py"):
        aliased = resolve_verification_requirements(
            _manifest(path=alias),
            ("schema", "artifact_coverage", "knockout"),
            "deep",
            ("knockout",),
            True,
        )
        assert aliased == rows
    assert _resolve(_manifest(path="src//lib.py")) == _resolve(
        _manifest(path="src/lib.py")
    )
    manifest = _manifest()
    repeated = replace(manifest, validate_commands=manifest.validate_commands * 2)
    assert _resolve(repeated) == _resolve(manifest)
    assert any(
        r.obligation.required and r.obligation.rule == "coverage"
        for r in _resolve(manifest, stages=())
    )
    runtime = next(
        r
        for r in rows
        if r.obligation.qualified_name == "one" and r.obligation.rule == "coverage"
    )
    assert runtime.obligation.required and runtime.origins == tuple(
        sorted(set(runtime.origins))
    )
    assert "manifest:manifests/demo.manifest.yaml" in runtime.origins and any(
        o.startswith("artifact:") for o in runtime.origins
    )
    assert any("profile:deep" in r.origins for r in rows)
    assert any("option:knockout" in r.origins for r in rows)
    assert not any(
        r.obligation.required
        and r.obligation.qualified_name == "two"
        and r.obligation.rule == "knockout"
        for r in rows
    )


def test_artifact_structural_and_behavioral_requests_keep_stage_scope():
    rows = _resolve(_manifest((), ("structural", "behavioral")))
    assert {
        r.obligation.rule
        for r in rows
        if r.obligation.scope == "stage"
        and any(o.startswith("artifact:") for o in r.origins)
    } == {"schema", "behavioral", "implementation", "tests"}
    assert not any(
        r.obligation.required for r in rows if r.obligation.scope == "artifact"
    )


def test_handoff_runs_only_requested_runtime_and_knockout_targets(
    tmp_path, monkeypatch, capsys
):
    p = _project(tmp_path, monkeypatch)
    d = yaml.safe_load(p.read_text())
    d["files"]["create"][0]["path"] = "./lib.py"
    d["files"]["create"][0]["artifacts"][0]["verification"]["require"].append(
        "knockout"
    )
    p.write_text(yaml.safe_dump(d))
    marker = tmp_path.parent / (tmp_path.name + ".unrequested")
    test = Path("test_demo.py")
    test.write_text(
        test.read_text()
        + f"    try:\n        two()\n    except NotImplementedError:\n        from pathlib import Path\n        Path({str(marker)!r}).touch()\n        raise\n"
    )
    main(
        [
            "verify",
            "--profile",
            "handoff",
            "--json",
            "--keep-going",
            "--no-changed-scope",
        ]
    )
    assert not marker.exists()
    rows = json.loads(capsys.readouterr().out)["requirements"]
    assert {
        (r["rule"], r["qualified_name"], r["status"])
        for r in rows
        if r["scope"] == "artifact" and r["required"]
    } == {("coverage", "one", "satisfied"), ("knockout", "one", "satisfied")}


def test_shared_profiles_and_declarations_schedule_compatible_producers_once(
    tmp_path, monkeypatch, capsys
):
    p = _project(tmp_path, monkeypatch)
    d = yaml.safe_load(p.read_text())
    d["files"]["create"][0]["path"] = "./lib.py"
    d["verification"] = {"require": ["runtime"]}
    p.write_text(yaml.safe_dump(d))
    log = tmp_path.parent / (tmp_path.name + ".runs")
    test = Path("test_demo.py")
    test.write_text(
        "from pathlib import Path\n"
        + test.read_text().replace("callable(two)", "two()==2")
        + f"    with Path({str(log)!r}).open('a') as f: f.write('hit\\n')\n"
    )
    main(
        ["verify", "--artifact-coverage", "--no-changed-scope", "--json", "--no-cache"]
    )
    rows = json.loads(capsys.readouterr().out)["requirements"]
    assert (
        len([r for r in rows if r["rule"] == "coverage" and r["status"] == "satisfied"])
        == 2
    )
    assert 1 <= len(log.read_text().splitlines()) <= 2


def test_incompatible_contexts_and_overloads_keep_separate_attribution():
    m = _manifest()
    spec = m.files_create[0]
    arts = tuple(replace(spec.artifacts[0], signature=s) for s in ("(str)", "(int)"))
    m = replace(m, files_create=(replace(spec, artifacts=arts),))
    second = replace(
        m,
        source_path="manifests/alternate.manifest.yaml",
        validate_commands=(("python", "different.py"),),
    )
    ids = [
        r.obligation.obligation_id
        for n in (m, second)
        for r in _resolve(n)
        if r.obligation.rule == "coverage"
    ]
    assert len(set(ids)) == 4


def test_task_exclusions_and_widening_match_existing_selection():
    m = _manifest()
    excluded = _resolve(m, False)
    assert excluded and {r.obligation.obligation_id for r in excluded} == {
        r.obligation.obligation_id for r in _resolve(m)
    }
    assert all(
        not r.obligation.required and r.obligation.status == "skipped"
        for r in _resolve(m, False)
    )
    assert any(r.obligation.required for r in _resolve(m, True))


def test_empty_unsupported_and_property_requests_survive_planning():
    for m in (
        _manifest(("property",), ()),
        replace(_manifest(), files_create=()),
        _manifest(("runtime",), (), "lib.ts"),
    ):
        rows = [
            r.obligation
            for r in _resolve(m)
            if r.obligation.required and r.obligation.evidence_kind != "stage"
        ]
        assert rows and all(r.status == "unsupported" for r in rows)


def test_limits_stale_cache_and_fail_fast_preserve_unmet_rows(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    first = run_verify("manifests", tmp_path)
    assert any(
        r.obligation.status == "satisfied" and r.obligation.rule == "coverage"
        for r in first.requirements
    )
    Path("test_demo.py").write_text(
        "from lib import one,two\n\ndef test_demo():\n    assert callable(one) and callable(two)\n"
    )
    second = run_verify("manifests", tmp_path)
    assert any(
        r.obligation.status != "satisfied" and r.obligation.rule == "coverage"
        for r in second.requirements
    )


def test_legacy_profiles_retain_existing_stage_selection(tmp_path, monkeypatch, capsys):
    _project(tmp_path, monkeypatch, None)
    base = {
        "schema",
        "behavioral",
        "implementation",
        "coherence",
        "file_tracking",
        "tests",
    }
    for profile in ("handoff", "pre-commit", "agent-retry", "deep", None):
        code = main(
            ["verify", "--summary", "--keep-going", "--json", "--no-changed-scope"]
            + (["--profile", profile] if profile else [])
        )
        payload = json.loads(capsys.readouterr().out)
        actual = set(payload["passed_stages"] + payload["skipped_stages"]) | {
            x["name"] for x in payload["findings"]["blocking"]
        }
        extra = {
            "handoff": {"plan_lock"},
            "pre-commit": {"plan_lock"},
            "deep": {"artifact_coverage", "knockout"},
        }.get(profile, set())
        assert actual == base | extra and "requirements" not in payload
        assert code == int(bool(extra))
    assert run_verify("manifests", tmp_path).requirements == ()


def test_expected_ids_survive_missing_observations_and_early_returns(
    tmp_path, monkeypatch
):
    _project(tmp_path, monkeypatch)
    Path("lib.py").write_text("def missing(): return 1\n")
    result = run_verify("manifests", tmp_path)
    assert result.expected_requirements
    assert {r.obligation.obligation_id for r in result.expected_requirements} == {
        r.obligation.obligation_id for r in result.requirements
    }
    assert any(
        r.obligation.status == "pending" and r.obligation.rule == "coverage"
        for r in result.requirements
    )
