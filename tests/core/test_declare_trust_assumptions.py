"""Public manifest and lock behavior for author-declared assumptions."""

import json
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
import jsonschema
import pytest
import yaml
from maid_runner.cli.commands._main import main
from maid_runner.core.manifest import (
    load_manifest,
    save_manifest,
    validate_manifest_schema,
)
from maid_runner.core.plan_lock import PlanLock, revision_preserves_red_evidence


def _data():
    a = dict(kind="function", name="charge", args=[], returns="int")
    return dict(
        schema="2",
        goal="charge",
        type="feature",
        assumptions=[
            dict(
                id="gateway",
                dependency="Fake bank",
                guarantee="Success means settlement",
                evidence="mocked",
            ),
            dict(
                id="rollback",
                dependency="Ledger",
                guarantee="Rollback is atomic",
                evidence="external",
            ),
        ],
        files=dict(
            create=[
                dict(
                    path="pay.py",
                    artifacts=[
                        dict(
                            a, signature="(int)", assumption_ids=["rollback", "gateway"]
                        ),
                        dict(a, signature="(str)"),
                    ],
                )
            ],
            read=["test_pay.py"],
        ),
        validate=["python -m pytest test_pay.py -q"],
    )


def _arts(d):
    return d["files"]["create"][0]["artifacts"]


def _write(root, d):
    p = root / "manifests/pay.manifest.yaml"
    p.parent.mkdir(exist_ok=True)
    p.write_text(yaml.safe_dump(d))
    return p


def test_yaml_and_json_preserve_assumptions_and_local_references(tmp_path):
    from maid_runner.core.types import Assumption, Manifest, ArtifactSpec

    d = _data()
    d["assumptions"].append(
        dict(d["assumptions"][0], id="global", evidence="unverified")
    )
    m: Manifest = load_manifest(_write(tmp_path, d))
    a: ArtifactSpec = m.files_create[0].artifacts[0]
    assert a.assumption_ids == ("rollback", "gateway")
    assert m.assumptions == tuple(Assumption(**item) for item in d["assumptions"])
    value = m.assumptions[0]
    assert (value.id, value.dependency, value.guarantee, value.evidence) == (
        "gateway",
        "Fake bank",
        "Success means settlement",
        "mocked",
    )
    with pytest.raises(FrozenInstanceError):
        value.id = "changed"
    assert a.contract_key() == replace(a, assumption_ids=()).contract_key()
    for ext in ("yaml", "json"):
        p = tmp_path / f"copy.{ext}"
        save_manifest(m, p)
        assert load_manifest(p).assumptions == m.assumptions
        assert load_manifest(p).files_create == m.files_create


def test_schema_cli_and_reference_describe_strict_trust_fields(capsys):
    assert main(["schema", "--version", "2"]) == 0
    schema = json.loads(capsys.readouterr().out)
    doc = (
        Path(__file__).resolve().parents[2] / "docs/reference/examples.rst"
    ).read_text()
    validator = jsonschema.Draft7Validator(schema)
    assert validator.is_valid(_data())
    for key in ("assumptions", "assumption_ids", "mocked", "external", "unverified"):
        assert key in doc and key in json.dumps(schema)
    old = json.loads(json.dumps(schema))
    del (
        old["properties"]["assumptions"],
        old["definitions"]["ArtifactSpec"]["properties"]["assumption_ids"],
    )
    assert not jsonschema.Draft7Validator(old).is_valid(_data())
    d = _data()
    d["assumptions"][0]["extra"] = "SECRET"
    assert not validator.is_valid(d)


def test_blank_oversized_unknown_and_duplicate_assumptions_are_rejected():
    d = _data()
    d["assumptions"][0].update(
        id="g" * 64, dependency="d" * 128, guarantee="ü" * 512, evidence="unverified"
    )
    _arts(d)[0]["assumption_ids"] = ["g" * 64]
    assert not validate_manifest_schema(d)
    for key, value in [
        ("id", "bad\n"),
        ("id", "a" * 65),
        ("id", "Upper"),
        ("evidence", "SECRET"),
        ("dependency", " "),
        ("dependency", "a" * 129),
        ("guarantee", "x" * 513),
        ("guarantee", "SECRET\x1b[31m"),
        ("dependency", "SECRET\u2028x"),
        ("id", "rollback"),
        ("extra", "SECRET"),
    ]:
        d = _data()
        d["assumptions"][0][key] = value
        errors = validate_manifest_schema(d)
        assert errors and "assumptions" in str(errors) and "SECRET" not in str(errors)
    for invalid in (None, [], [{}], ["SECRET"]):
        errors = validate_manifest_schema(dict(_data(), assumptions=invalid))
        assert errors and "SECRET" not in str(errors)


def test_references_reject_duplicates_dangling_ids_and_cross_manifest_lookup(tmp_path):
    from maid_runner.core.manifest import ManifestSchemaError

    assert load_manifest(_write(tmp_path, _data())).assumptions
    other = _data()
    other["assumptions"].pop()
    sibling = tmp_path / "manifests" / "other.manifest.yaml"
    sibling.write_text(yaml.safe_dump(other))
    with pytest.raises(ManifestSchemaError, match="assumption_ids"):
        load_manifest(sibling)
    for refs in (
        ["undeclared"],
        None,
        [],
        ["gateway", "gateway"],
        ["SECRET"],
        ["pay:gateway"],
        ["gateway\n"],
    ):
        d = _data()
        _arts(d)[0]["assumption_ids"] = refs
        errors = validate_manifest_schema(d)
        assert "assumption_ids" in str(errors) and "SECRET" not in str(errors)
    d = _data()
    del d["assumptions"]
    assert validate_manifest_schema(d)


def test_invalid_programmatic_assumptions_leave_destination_unchanged(tmp_path):
    m = load_manifest(_write(tmp_path, _data()))
    spec = m.files_create[0]
    for ext in ("yaml", "json"):
        dest = tmp_path / f"output.{ext}"
        dest.write_bytes(b"unchanged")
        for value in (False, None, [], ("absent",)):
            art = replace(spec.artifacts[0], assumption_ids=value)
            for bad in (
                replace(m, assumptions=value),
                replace(m, files_create=(replace(spec, artifacts=(art,)),)),
            ):
                with pytest.raises(ValueError):
                    save_manifest(bad, dest)
                assert dest.read_bytes() == b"unchanged"
        with pytest.raises(ValueError):
            save_manifest(
                replace(
                    m,
                    assumptions=(
                        replace(m.assumptions[0], dependency=""),
                        m.assumptions[1],
                    ),
                ),
                dest,
            )
        assert dest.read_bytes() == b"unchanged"


def test_legacy_inputs_keep_omitted_fields_and_existing_policy(tmp_path):
    data = _data()
    del data["assumptions"], _arts(data)[0]["assumption_ids"]
    data["verification"] = {"require": ["runtime"]}
    for d in (
        data,
        dict(
            version="1",
            goal="old",
            creatableFiles=["pay.py"],
            expectedArtifacts=dict(
                file="pay.py", contains=[dict(type="function", name="charge")]
            ),
            validationCommand="echo ok",
        ),
    ):
        m = load_manifest(_write(tmp_path, d))
        assert m.assumptions == m.files_create[0].artifacts[0].assumption_ids == ()
        dest = tmp_path / "out.yaml"
        save_manifest(m, dest)
        assert "assumption" not in dest.read_text()
        assert load_manifest(dest).verification_require == (
            ("runtime",) if d is data else ()
        )


def _locked(root, monkeypatch):
    monkeypatch.chdir(root)
    d = _data()
    path = _write(root, d)
    Path("test_pay.py").write_text("def test_payment():\n    assert 0 == 1\n")
    assert main(["plan", "lock", str(path)]) == 0
    lock = root / ".maid/plan-locks/pay.lock.json"
    return d, path, lock


def _reject_change(root, d, path, lock):
    prior = lock.read_bytes()
    _write(root, d)
    assert main(["plan", "status", str(path)]) != 0
    assert not revision_preserves_red_evidence(
        PlanLock.load(lock), path, root, json.loads(prior)["_manifest_contract"]
    )
    assert (
        main(
            [
                "plan",
                "revise",
                str(path),
                "--reason",
                "different assumption",
                "--preserve-red-evidence",
            ]
        )
        == 2
    )
    assert lock.read_bytes() == prior


def test_lock_status_detects_changed_guarantees_and_evidence(tmp_path, monkeypatch):
    d, path, lock = _locked(tmp_path, monkeypatch)
    assert main(["plan", "status", str(path)]) == 0
    for key, value in (
        ("guarantee", "Updated"),
        ("evidence", "unverified"),
        ("dependency", "Other"),
    ):
        d = _data()
        d["assumptions"][0][key] = value
        _reject_change(tmp_path, d, path, lock)


def test_red_preservation_rejects_link_moves_between_overloads(tmp_path, monkeypatch):
    d, path, lock = _locked(tmp_path, monkeypatch)
    first, second = _arts(d)
    second["assumption_ids"] = first.pop("assumption_ids")
    _reject_change(tmp_path, d, path, lock)
    assert not first.get("assumption_ids")


def test_outcome_only_revisions_preserve_assumption_locks(tmp_path, monkeypatch):
    d, path, lock = _locked(tmp_path, monkeypatch)
    d["outcome"] = dict(status="partial", summary="Recorded observations")
    _write(tmp_path, d)
    assert main(["plan", "status", str(path)]) == 0
    assert revision_preserves_red_evidence(
        PlanLock.load(lock),
        path,
        tmp_path,
        json.loads(lock.read_bytes())["_manifest_contract"],
    )
