"""Strict v2 evidence declarations and plan-lock compatibility."""

import json
from dataclasses import replace
from pathlib import Path
import jsonschema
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


def _data():
    return dict(
        schema="2",
        goal="Measure execution",
        type="feature",
        files=dict(
            create=[
                dict(
                    path="demo.py",
                    artifacts=[
                        dict(kind="function", name="demo", args=[], returns="int")
                    ],
                )
            ],
            read=["test_demo.py"],
        ),
        validate=["python -m pytest test_demo.py -q"],
    )


def _art(data):
    return data["files"]["create"][0]["artifacts"][0]


def _write(root, data):
    p = root / "manifests/demo.manifest.yaml"
    p.parent.mkdir(exist_ok=True)
    p.write_text(yaml.safe_dump(data))
    return p


def test_root_and_artifact_requirements_round_trip_without_inheritance(tmp_path):
    data = _data()
    data["verification"] = {"require": ["runtime", "structural"]}
    _art(data)["verification"] = {"require": ["knockout"]}
    m = load_manifest(_write(tmp_path, data))
    assert m.verification_require == ("runtime", "structural")
    assert m.files_create[0].artifacts[0].verification_require == ("knockout",)
    for suffix in ("yaml", "json"):
        p = tmp_path / f"copy.{suffix}"
        save_manifest(m, p)
        copy = load_manifest(p)
        assert (
            copy.verification_require == m.verification_require
            and copy.files_create == m.files_create
        )
        original = p.read_bytes()
        for invalid in (None, False, [], ["runtime"], "", 0):
            spec = m.files_create[0]
            art = replace(spec.artifacts[0], verification_require=invalid)
            with pytest.raises(ValueError):
                save_manifest(
                    replace(m, files_create=(replace(spec, artifacts=(art,)),)), p
                )
            with pytest.raises(ValueError):
                save_manifest(replace(m, verification_require=invalid), p)
            assert p.read_bytes() == original
        with pytest.raises(ValueError):
            save_manifest(replace(m, verification_require=("unknown",)), p)
        assert load_manifest(p).verification_require == m.verification_require


def test_strict_schema_rejects_empty_duplicate_unknown_and_misplaced_requirements():
    for root in (True, False):
        for value in (
            None,
            [],
            {},
            {"require": []},
            {"require": "runtime"},
            {"require": ["runtime", "runtime"]},
            {"require": ["Runtime"]},
            {"require": ["fake"]},
            {"require": ["property"], "skip": True},
        ):
            d = _data()
            (d if root else _art(d))["verification"] = value
            assert validate_manifest_schema(d)
    d = _data()
    d["files"]["verification"] = {"require": ["runtime"]}
    assert validate_manifest_schema(d)


def test_schema_cli_and_generated_reference_expose_the_same_policy(capsys):
    assert main(["schema", "--version", "2"]) == 0
    schema = json.loads(capsys.readouterr().out)
    example = (
        Path(__file__).resolve().parents[2] / "docs/reference/examples.rst"
    ).read_text()
    for kind in ("runtime", "structural", "behavioral", "knockout", "property"):
        d = _data()
        d["verification"] = _art(d)["verification"] = {"require": [kind]}
        assert jsonschema.Draft7Validator(schema).is_valid(d)
        assert kind in example
    assert "verification_require" in example


def test_legacy_manifests_and_v1_conversion_keep_existing_defaults(tmp_path):
    for data in (
        _data(),
        dict(
            version="1",
            goal="old",
            creatableFiles=["demo.py"],
            expectedArtifacts=dict(
                file="demo.py", contains=[dict(type="function", name="demo")]
            ),
            validationCommand="echo ok",
        ),
    ):
        m = load_manifest(_write(tmp_path, data))
        assert (
            m.verification_require
            == m.files_create[0].artifacts[0].verification_require
            == ()
        )
        p = tmp_path / "plain.yaml"
        save_manifest(m, p)
        assert "verification" not in p.read_text()


def test_pre_feature_schema_rejects_both_declaration_locations():
    # v2.30.0 closed both property maps. Rebuild that boundary without vendoring the schema.
    schema = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "maid_runner/schemas/manifest.v2.schema.json"
        ).read_text()
    )
    for obj in (schema, schema["definitions"]["ArtifactSpec"]):
        assert obj["additionalProperties"] is False
        obj["properties"].pop("verification")
    old = jsonschema.Draft7Validator(schema)
    assert old.is_valid(_data())
    for root in (True, False):
        d = _data()
        (d if root else _art(d))["verification"] = {"require": ["runtime"]}
        assert not old.is_valid(d)


def _lock(root, artifact):
    data = _data()
    (_art(data) if artifact else data)["verification"] = {"require": ["runtime"]}
    if artifact:
        _art(data)["signature"] = "(int)"
        data["files"]["create"][0]["artifacts"].append(
            dict(
                kind="function", name="demo", signature="(str)", args=[], returns="int"
            )
        )
    p = _write(root, data)
    (root / "test_demo.py").write_text("def test_demo():\n    assert 1 == 2\n")
    assert main(["plan", "lock", str(p)]) == 0
    return data, p, root / ".maid/plan-locks/demo.lock.json"


def test_policy_tampering_breaks_lock_at_each_scope(tmp_path, monkeypatch):
    for artifact in (True, False):
        root = tmp_path / str(artifact)
        root.mkdir()
        monkeypatch.chdir(root)
        d, p, _ = _lock(root, artifact)
        assert main(["plan", "status", str(p)]) == 0
        del (_art(d) if artifact else d)["verification"]
        _write(root, d)
        assert main(["plan", "status", str(p)]) != 0


def test_policy_only_revisions_require_new_red_but_outcome_edits_do_not(
    tmp_path, monkeypatch
):
    for artifact in (True, False):
        root = tmp_path / str(artifact)
        root.mkdir()
        monkeypatch.chdir(root)
        d, p, path = _lock(root, artifact)
        lock = PlanLock.load(path)
        contract = json.loads(path.read_text())["_manifest_contract"]
        d["outcome"] = dict(status="partial", summary="observed")
        _write(root, d)
        assert revision_preserves_red_evidence(lock, p, root, contract)
        if artifact:
            first, second = d["files"]["create"][0]["artifacts"]
            second["verification"] = first.pop("verification")
            _write(root, d)
            assert not revision_preserves_red_evidence(lock, p, root, contract)
            first["verification"] = second.pop("verification")
        target = _art(d) if artifact else d
        target["verification"]["require"] = ["property"]
        _write(root, d)
        assert not revision_preserves_red_evidence(lock, p, root, contract)
        del target["verification"]
        (d if artifact else _art(d))["verification"] = {"require": ["runtime"]}
        _write(root, d)
        assert not revision_preserves_red_evidence(lock, p, root, contract)


def test_verify_blocks_required_property_without_evidence(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    Path("demo.py").write_text("def demo() -> int:\n    value=1\n    return value\n")
    Path("test_demo.py").write_text(
        "from demo import demo\n\ndef test_demo():\n    assert demo()==1\n"
    )
    from maid_runner.cli.commands._format import format_verify_result

    for artifact in (True, False):
        d = _data()
        (_art(d) if artifact else d)["verification"] = {"require": ["property"]}
        _write(tmp_path, d)
        result = run_verify("manifests", tmp_path)
        assert main(["verify", "--no-changed-scope", "--json"]) == 1
        for payload in (
            json.loads(format_verify_result(result, json_mode=True)),
            json.loads(capsys.readouterr().out),
        ):
            assert not payload["success"]
            assert any(
                not stage["success"]
                and stage["name"] == "requirements"
                and "property" in json.dumps(stage)
                for stage in payload["stages"]
            )


def test_explicit_red_preservation_rejects_policy_changes_without_rewriting_lock(
    tmp_path, monkeypatch, capsys
):
    for local in (True, False):
        root = tmp_path / str(local)
        root.mkdir()
        monkeypatch.chdir(root)
        data, path, lock = _lock(root, local)
        before = lock.read_bytes()
        (_art(data) if local else data)["verification"]["require"] = ["property"]
        _write(root, data)
        assert (
            main(
                [
                    "plan",
                    "revise",
                    str(path),
                    "--reason",
                    "different evidence",
                    "--preserve-red-evidence",
                ]
            )
            == 2
        )
        captured = capsys.readouterr()
        assert "verification" in (captured.out + captured.err).lower()
        assert lock.read_bytes() == before
