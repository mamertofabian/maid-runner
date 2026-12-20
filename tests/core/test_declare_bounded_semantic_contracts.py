"""Contract shape, binding, identity, and lock behavior."""

import json
from dataclasses import replace
from pathlib import Path
import pytest
import yaml
from maid_runner.cli.commands._main import main
from maid_runner.cli.commands.verify import run_verify
from maid_runner.core.manifest import (
    load_manifest,
    save_manifest,
    validate_manifest_schema,
)
from maid_runner.core.plan_lock import PlanLock, revision_preserves_red_evidence


def _artifact():
    return dict(
        kind="function",
        name="maximum",
        args=[dict(name=n, type="int") for n in "ab"],
        returns="int",
        contract=dict(
            domains={n: dict(min=0, max=255) for n in "ba"},
            requires=[],
            ensures=[
                dict(id="lower-a", expression="result >= a"),
                dict(id="lower-b", expression="result >= b"),
            ],
        ),
    )


def _data(art, path="numbers_demo.py"):
    return dict(
        schema="2",
        goal="maximum",
        type="feature",
        files=dict(create=[dict(path=path, artifacts=[art])], read=["test_demo.py"]),
        validate=["python -m pytest test_demo.py -q"],
    )


def _write(root, a):
    path = root / "manifests/demo.manifest.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(_data(a), sort_keys=False))
    return path


def test_maximum_and_boolean_contracts_round_trip_without_implicit_policy_edits(
    tmp_path,
):
    from maid_runner.core.types import IntegerDomain, Postcondition, SemanticContract

    a = _artifact()
    a["args"].append(dict(name="flag", type="bool"))
    a["contract"]["domains"]["b"]["max"] = 127
    a["contract"]["requires"] = ["flag or a >= b"]
    m = load_manifest(_write(tmp_path, a))
    art = m.files_create[0].artifacts[0]
    c = art.contract
    assert isinstance(c, SemanticContract) and c.requires == ("flag or a >= b",)
    assert c.domains == (IntegerDomain("a", 0, 255), IntegerDomain("b", 0, 127))
    assert [(d.parameter, d.minimum, d.maximum) for d in c.domains] == [
        ("a", 0, 255),
        ("b", 0, 127),
    ]
    assert c.ensures[0] == Postcondition("lower-a", "result >= a")
    assert [(p.id, p.expression) for p in c.ensures] == [
        ("lower-a", "result >= a"),
        ("lower-b", "result >= b"),
    ]
    assert art.contract_key() == replace(art, contract=None).contract_key()
    for suffix in ("yaml", "json"):
        path = tmp_path / f"out.{suffix}"
        save_manifest(m, path)
        assert load_manifest(path).files_create == m.files_create
        assert "verification" not in path.read_text()


def test_closed_schema_rejects_unknown_fields_nulls_and_duplicate_property_ids():
    assert not validate_manifest_schema(_data(_artifact()))
    for change in (
        None,
        {},
        dict(ensures=[]),
        dict(ensures=[dict(id="a", expression=" ")]),
        dict(extra=1),
        dict(requires=None),
        dict(ensures=[dict(id="x", expression=e) for e in ("True", "False")]),
        dict(ensures=[dict(id="Bad", expression="True")]),
    ):
        a = _artifact()
        a["contract"] = dict(a["contract"], **change) if change else change
        assert validate_manifest_schema(_data(a))


def test_bindings_reject_missing_reversed_extra_and_noninteger_domains():
    for bounds in (
        {},
        {"a": {"min": 0, "max": 1}},
        {"c": {"min": 0, "max": 1}},
        *[
            {"a": dict(min=v, max=2), "b": dict(min=0, max=3)}
            for v in (3, False, 1.0, 0.1, "1")
        ],
    ):
        a = _artifact()
        a["contract"]["domains"] = bounds
        assert validate_manifest_schema(_data(a))
    a = _artifact()
    a["args"][0]["type"] = "bool"
    assert validate_manifest_schema(_data(a))


def test_unsupported_kinds_and_ambiguous_parameters_are_rejected():
    for change in (
        dict(kind="method", of="C"),
        dict(signature="(int)"),
        {"async": True},
        dict(returns="str"),
        dict(name="x.y"),
    ):
        assert validate_manifest_schema(_data(dict(_artifact(), **change)))
    for name in ("a", "result", "if", "*args", "é"):
        a = _artifact()
        a["args"] = [dict(name=n, type="bool") for n in "ab"]
        a["contract"] = dict(ensures=[dict(id="ok", expression="True")])
        assert not validate_manifest_schema(_data(a))
        a["args"][1]["name"] = name
        assert validate_manifest_schema(_data(a))
    a = _artifact()
    a["args"][0]["default"] = "0"
    assert validate_manifest_schema(_data(a))
    for path in ("calc.ts", "../escape.py", "/outside.py", "tests/test_demo.py"):
        assert validate_manifest_schema(_data(_artifact(), path))


def test_programmatic_save_validates_before_replacing_files(tmp_path):
    m = load_manifest(_write(tmp_path, _artifact()))
    spec = m.files_create[0]
    a = spec.artifacts[0]
    path = tmp_path / "copy.json"
    path.write_text("safe")
    for bad in (
        False,
        {},
        replace(a.contract, ensures=()),
        replace(a.contract, domains=a.contract.domains * 2),
    ):
        with pytest.raises(ValueError):
            save_manifest(
                replace(
                    m,
                    files_create=(
                        replace(spec, artifacts=(replace(a, contract=bad),)),
                    ),
                ),
                path,
            )
        assert path.read_text() == "safe"


def test_zero_argument_and_legacy_manifests_keep_their_shapes(tmp_path):
    a = _artifact()
    a["args"] = []
    a["contract"] = dict(ensures=[dict(id="positive", expression="result > 0")])
    m = load_manifest(_write(tmp_path, a))
    p = tmp_path / "copy.json"
    save_manifest(m, p)
    assert json.loads(p.read_text())["files"]["create"][0]["artifacts"][0]["args"] == []
    del a["args"]
    assert validate_manifest_schema(_data(a))
    del a["contract"]
    save_manifest(load_manifest(_write(tmp_path, a)), p)
    assert "contract" not in p.read_text()


def test_schema_cli_and_reference_explain_the_compatibility_boundary(capsys):
    import jsonschema

    assert main(["schema", "--version", "2"]) == 0
    schema = json.loads(capsys.readouterr().out)
    assert jsonschema.Draft7Validator(schema).is_valid(_data(_artifact()))
    del schema["definitions"]["ArtifactSpec"]["properties"]["contract"]
    assert not jsonschema.Draft7Validator(schema).is_valid(_data(_artifact()))
    assert (
        "ensures:"
        in (
            Path(__file__).resolve().parents[2] / "docs/reference/examples.rst"
        ).read_text()
    )


def test_canonical_digest_separates_stable_ids_from_changed_expressions(tmp_path):
    from maid_runner.core.semantic_contract import semantic_contract_digest

    a = _artifact()

    def digest():
        return semantic_contract_digest(
            load_manifest(_write(tmp_path, a)).files_create[0].artifacts[0]
        )

    original = digest()
    a["contract"]["ensures"].reverse()
    assert digest() == original
    a["contract"]["ensures"][0]["expression"] = "result > b"
    assert digest() != original
    a = _artifact()
    a["args"].reverse()
    assert digest() != original


def test_lock_and_both_revision_paths_detect_semantic_changes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = _write(tmp_path, _artifact())
    Path("test_demo.py").write_text("def test_demo():\n    assert False\n")
    assert main(["plan", "lock", str(p)]) == 0
    path = Path(".maid/plan-locks/demo.lock.json")
    original = path.read_bytes()
    lock = PlanLock.load(path)
    snapshot = json.loads(original)["_manifest_contract"]
    d = _data(_artifact())
    d["outcome"] = dict(status="partial", summary="Observed")
    p.write_text(yaml.safe_dump(d))
    assert revision_preserves_red_evidence(lock, p, tmp_path, snapshot)
    for kind in ("domain", "requires", "id", "expression", "binding", "path"):
        a = _artifact()
        c = a["contract"]
        if kind == "domain":
            c["domains"]["a"]["max"] = 12
        elif kind == "requires":
            c["requires"] = ["a > 0"]
        elif kind == "path":
            pass
        elif kind == "binding":
            a["args"].reverse()
        else:
            c["ensures"][0][kind] = "different" if kind == "id" else "result > a"
        p.write_text(
            yaml.safe_dump(
                _data(a, "other.py" if kind == "path" else "numbers_demo.py")
            )
        )
        assert main(["plan", "status", str(p)]) != 0
        assert not revision_preserves_red_evidence(lock, p, tmp_path, snapshot)
        assert (
            main(
                [
                    "plan",
                    "revise",
                    str(p),
                    "--reason",
                    "changed",
                    "--preserve-red-evidence",
                ]
            )
            == 2
        )
        assert path.read_bytes() == original


def test_metadata_operations_never_import_project_code(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("numbers_demo.py").write_text("open('invoked','w').close()")
    p = _write(tmp_path, _artifact())
    assert load_manifest(p).files_create[0].artifacts[0].contract
    assert main(["validate", str(p), "--mode", "schema"]) == 0
    assert main(["obligations", str(p)]) == 1
    assert not Path("invoked").exists()


def _gate(root, art):
    _write(root, art)
    Path("numbers_demo.py").write_text(
        "def maximum(a:int,b:int)->int:\n    return 0 if a==42 else max(a,b)\n"
    )
    Path("test_demo.py").write_text(
        "from numbers_demo import maximum\ndef test_demo():\n    assert maximum(2,1)==2 and maximum(1,2)==2\n"
    )
    return run_verify("manifests", root)


def test_required_property_without_contract_cannot_pass(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    a = _artifact()
    del a["contract"]
    a["verification"] = {"require": ["property"]}
    assert any(
        r.obligation.status == "unsupported" for r in _gate(tmp_path, a).requirements
    )


def test_faulty_contract_alone_blocks_verify_without_explicit_policy(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    a = _artifact()
    a["contract"]["domains"] = {
        k: dict(min=v, max=v) for k, v in (("a", 42), ("b", 10))
    }
    result = _gate(tmp_path, a)
    assert any(s.name == "tests" and s.success for s in result.stages)
    assert any(not s.success and s.name == "requirements" for s in result.stages)
    assert main(["verify", "--json", "--no-changed-scope", "--keep-going"]) == 1
    assert any(
        r["required"] and r["rule"] == "property" and r["status"] != "satisfied"
        for r in json.loads(capsys.readouterr().out)["requirements"]
    )
