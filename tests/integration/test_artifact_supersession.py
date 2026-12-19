"""Artifact replacements in real v2 projects."""

from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from maid_runner.cli.commands._main import main
from maid_runner.coherence.checks.duplicate import DuplicateCheck
from maid_runner.coherence.checks.signature import SignatureCheck
from maid_runner.coherence.result import IssueType
from maid_runner.core.chain import ManifestChain
from maid_runner.core.manifest import load_manifest, save_manifest
from maid_runner.core.result import Severity
from maid_runner.core.types import ArtifactSpec
from maid_runner.graph.builder import GraphBuilder

BASE = Path("manifests/base.manifest.yaml")
ADD = Path("manifests/update.manifest.yaml")
SOURCE = Path("api.py")
OLD = Path("test_base.py")
NEW = Path("test_update.py")


def _source(arg="body", annotation="str", sibling=True):
    code = f"def submit({arg}: {annotation}) -> str:\n    return str({arg})\n"
    if sibling:
        code += "\ndef other() -> int:\n    value = 42\n    return value\n"
    SOURCE.write_text(code)


def _write(path, data):
    path.write_text(yaml.safe_dump(data))


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("manifests").mkdir()
    OLD.write_text(
        "from api import submit, other\ndef test_base():\n    assert submit(1) == '1'\n    assert other() == 42\n"
    )
    NEW.write_text(
        "from api import submit\ndef test_update():\n    assert submit(body='abc') == 'abc'\n"
    )
    original = dict(
        kind="function",
        name="submit",
        args=[dict(name="body", type="int")],
        returns="str",
    )
    sibling = dict(kind="function", name="other", args=[], returns="int")
    base = dict(
        schema="2",
        goal="Provide submission",
        type="feature",
        created="2026-06-01T00:00:00Z",
        files=dict(
            create=[dict(path="api.py", artifacts=[original, sibling])], read=[str(OLD)]
        ),
        validate=["python -m pytest -q test_base.py"],
    )
    update = deepcopy(base)
    update.update(
        created="2026-06-02T00:00:00Z",
        goal="Change submission",
        validate=["python -m pytest -q test_update.py"],
    )
    replacement = dict(original, replaces="base", args=[dict(name="body", type="str")])
    update["files"] = dict(
        edit=[dict(path="api.py", artifacts=[replacement])], read=[str(NEW)]
    )
    _write(BASE, base)
    _write(ADD, update)
    _source()
    return base, update, replacement


def _issues():
    manifests = ManifestChain("manifests").active_manifests()
    assert [m.slug for m in manifests] == ["base", "update"]
    graph = GraphBuilder().build_from_manifests(manifests)
    return {
        i.issue_type
        for check in (DuplicateCheck(), SignatureCheck())
        for i in check.run(graph, manifests)
    }


@pytest.mark.parametrize("arg,annotation", [("body", "str"), ("payload", "int")])
def test_replace_signature(project, arg, annotation, capsys):
    _, update, replacement = project
    replacement["args"] = [dict(name=arg, type=annotation)]
    _write(ADD, update)
    _source(arg, annotation)
    NEW.write_text(
        f"from api import submit\ndef test_update():\n    assert submit({arg}=1) == '1'\n"
    )
    parsed = load_manifest(ADD)
    artifact: ArtifactSpec = parsed.files_edit[0].artifacts[0]
    assert artifact.replaces == "base"
    save_manifest(parsed, ADD)
    assert load_manifest(ADD).files_edit == parsed.files_edit
    assert not _issues()
    assert main(["validate", "--mode", "behavioral"]) == 0
    assert main(["validate", "--mode", "implementation"]) == 0
    capsys.readouterr()
    _source("body", "int")
    assert main(["validate", "--mode", "implementation"]) != 0
    assert "submit" in capsys.readouterr().out
    _source(arg, annotation, False)
    assert main(["validate", "--mode", "implementation"]) != 0
    assert "other" in capsys.readouterr().out


def test_unmarked_change_warns(project):
    _, update, replacement = project
    del replacement["replaces"]
    _write(ADD, update)
    assert _issues() == {IssueType.DUPLICATE, IssueType.SIGNATURE_CONFLICT}


def test_draft_is_isolated(project):
    draft = ADD.parent / "drafts" / ADD.name
    draft.parent.mkdir()
    draft.write_text("# manifest-kind: draft\n" + ADD.read_text())
    ADD.unlink()
    assert main(["validate", str(draft), "--mode", "implementation"]) == 0
    assert main(["validate", "--mode", "implementation"]) != 0
    _source("body", "int")
    assert main(["validate", str(draft), "--mode", "implementation"]) != 0


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "future",
        "ambiguous",
        "competing",
        "stale",
        "inactive",
        "owner",
        "overload",
        "file",
    ],
)
def test_invalid_target(project, case):
    base, update, replacement = project
    entry = base["files"]["create"][0]
    original = entry["artifacts"][0]
    if case == "missing":
        replacement["replaces"] = "absent"
    elif case == "future":
        update["created"] = "2026-05-01T00:00:00Z"
    elif case == "ambiguous":
        entry["artifacts"].append(deepcopy(original))
    elif case in ("competing", "stale"):
        third = deepcopy(update)
        third["created"] = (
            "2026-06-03T00:00:00Z" if case == "competing" else "2026-06-01T12:00:00Z"
        )
        if case == "stale":
            del third["files"]["edit"][0]["artifacts"][0]["replaces"]
        _write(Path("manifests/third.manifest.yaml"), third)
    elif case == "inactive":
        update["supersedes"] = ["base"]
    elif case == "owner":
        original.update(kind="method", of="First")
        replacement.update(kind="method", of="Second")
    elif case == "overload":
        original["signature"] = "one"
        replacement["signature"] = "two"
    else:
        entry["path"] = "another.py"
    _write(BASE, base)
    _write(ADD, update)
    chain = ManifestChain("manifests")
    assert not chain.load_errors
    assert any(
        e.severity == Severity.ERROR
        and "replac" in e.message.lower()
        and "submit" in e.message
        for e in chain.diagnostics()
    )

    if case == "missing":
        assert main(["validate", str(ADD), "--mode", "implementation"]) != 0


def test_replacement_requires_its_own_behavioral_coverage(project, capsys):
    validate = ["validate", str(ADD), "--mode", "behavioral"]
    assert main(validate) == 0
    capsys.readouterr()
    NEW.write_text(
        "from api import other\ndef test_update():\n    assert other() == 42\n"
    )
    assert main(validate) != 0
    output = capsys.readouterr().out
    assert "E200" in output and "submit" in output


def test_locks_and_test_drift(project, capsys):
    ADD.unlink()
    _source("body", "int")
    SOURCE.write_text(SOURCE.read_text().replace("value = 42", "value = 0"))
    assert main(["plan", "lock", str(BASE)]) == 0
    SOURCE.write_text(
        "def submit(body: int) -> str:\n    return str(int(body))\n\ndef other() -> int:\n    value = 42\n    return value\n"
    )
    _write(ADD, project[1])
    assert main(["plan", "lock", str(ADD)]) == 0
    _source()
    verify = [
        "verify",
        "--no-changed-scope",
        "--require-plan-lock",
        "--require-red-evidence",
    ]
    assert main(verify) == 0
    capsys.readouterr()
    locked = ADD.read_bytes()
    del project[2]["replaces"]
    _write(ADD, project[1])
    assert main([*verify, "--keep-going"]) != 0
    assert "E702" in capsys.readouterr().out
    ADD.write_bytes(locked)
    OLD.write_text(OLD.read_text() + "    assert submit(2) == '2'\n")
    assert main(verify) != 0
    assert "E701" in capsys.readouterr().out


def test_unrelated_conflict_remains_visible(project):
    _, update, _ = project
    update["files"]["edit"][0]["artifacts"].append(
        dict(
            kind="function",
            name="other",
            args=[dict(name="x", type="int")],
            returns="str",
        )
    )
    _write(ADD, update)
    assert _issues() == {IssueType.DUPLICATE, IssueType.SIGNATURE_CONFLICT}


def test_exact_method_overload(project):
    base, update, replacement = project
    original = base["files"]["create"][0]["artifacts"][0]
    for spec in (original, replacement):
        spec.update(kind="method", of="Service", signature="primary")
    base["files"]["create"][0]["artifacts"].append(dict(original, of="Other"))
    _write(BASE, base)
    _write(ADD, update)
    assert not _issues()
    assert not ManifestChain("manifests").diagnostics()
