"""Descendant file deletions and historical symbol removal contracts."""

import json
from pathlib import Path

import pytest

from maid_runner.core.chain import ManifestChain
from maid_runner.core.supersession_audit import SupersessionAuditor


def _manifest(directory, slug, files, **kwargs):
    contract = dict(schema="2", type="fix", goal=slug, files=files, validate=["pytest"])
    (directory / f"{slug}.manifest.yaml").write_text(
        json.dumps(dict(contract, **kwargs))
    )


@pytest.mark.parametrize(
    "scenario", ["descendant", "unrelated", "undeclared", "present", "dangling", "loop"]
)
def test_historical_symbol_removals_follow_only_an_effective_descendant_deletion(
    tmp_path: Path, scenario: str
):
    directory = tmp_path / "manifests"
    directory.mkdir()
    path = "module.ts"
    obsolete = {"kind": "interface", "name": "Obsolete"}
    member = {"kind": "attribute", "of": "Obsolete", "name": "id", "type": "string"}
    missed = {"kind": "interface", "name": "NeverAccountedFor"}
    keep = {"kind": "interface", "name": "Keep"}
    _manifest(
        directory,
        "a",
        {"create": [{"path": path, "artifacts": [obsolete, member, missed]}]},
    )
    _manifest(
        directory,
        "b",
        {"edit": [{"path": path, "artifacts": [keep]}]},
        supersedes=["a"],
        removed_artifacts=[dict(obsolete, file=path)],
    )
    _manifest(
        directory,
        "c",
        {"edit": [{"path": path, "artifacts": [keep]}]},
        supersedes=["b"],
    )
    if scenario != "undeclared":
        _manifest(
            directory,
            "d",
            {"delete": [{"path": path}]},
            supersedes=[] if scenario == "unrelated" else ["c"],
        )
    if scenario == "present":
        (tmp_path / path).write_text("export interface Obsolete { id: string }")
    elif scenario == "loop":
        (tmp_path / path).symlink_to(path)
    elif scenario == "dangling":
        (tmp_path / path).symlink_to("missing.ts")

    violations = SupersessionAuditor(tmp_path).find_violations(
        ManifestChain(directory, project_root=tmp_path)
    )
    dropped = {v.artifact_key for v in violations if v.superseding_slug == "b"}
    assert dropped == (
        {"interface:NeverAccountedFor"}
        if scenario == "descendant"
        else {
            "interface:Obsolete",
            "attribute:Obsolete.id",
            "interface:NeverAccountedFor",
        }
    )

    if scenario in {"present", "dangling", "loop"}:
        assert {v.artifact_key for v in violations if v.superseding_slug == "d"} == {
            "interface:Keep"
        }


def test_later_deletion_preserves_the_member_contract_of_a_replacement_owner(tmp_path):
    directory = tmp_path / "manifests"
    directory.mkdir()
    path = "module.ts"
    original = {"kind": "interface", "name": "Contact"}
    member = {"kind": "attribute", "of": "Contact", "name": "id", "type": "string"}
    _manifest(
        directory, "a", {"create": [{"path": path, "artifacts": [original, member]}]}
    )
    _manifest(
        directory,
        "b",
        {"edit": [{"path": path, "artifacts": [{"kind": "class", "name": "Contact"}]}]},
        supersedes=["a"],
        removed_artifacts=[dict(original, file=path)],
    )
    _manifest(directory, "c", {"delete": [{"path": path}]}, supersedes=["b"])
    violations = SupersessionAuditor(tmp_path).find_violations(
        ManifestChain(directory, project_root=tmp_path)
    )
    assert [(v.superseding_slug, v.artifact_key) for v in violations] == [
        ("b", "attribute:Contact.id")
    ]


def test_replacing_parent_directory_with_a_file_retires_its_declared_child(tmp_path):
    directory = tmp_path / "manifests"
    directory.mkdir()
    path = "parent/module.ts"
    (tmp_path / "parent").write_text("retired directory")
    original = {"kind": "interface", "name": "Contact"}
    _manifest(directory, "a", {"create": [{"path": path, "artifacts": [original]}]})
    _manifest(
        directory,
        "b",
        {"edit": [{"path": path, "artifacts": [{"kind": "class", "name": "Keep"}]}]},
        supersedes=["a"],
        removed_artifacts=[dict(original, file=path)],
    )
    _manifest(directory, "c", {"delete": [{"path": path}]}, supersedes=["b"])
    assert (
        SupersessionAuditor(tmp_path).find_violations(
            ManifestChain(directory, project_root=tmp_path)
        )
        == ()
    )
