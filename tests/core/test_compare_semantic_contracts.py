"""Effective semantic changes between real Git trees."""

import json
import subprocess
from maid_runner.core.diff_scope import DiffScopeBaseline


def _git(root, *args):
    return subprocess.check_output(
        [
            "git",
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.test",
            *args,
        ],
        cwd=root,
        text=True,
    ).strip()


def _commit(root):
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "fixture")
    return _git(root, "rev-parse", "HEAD")


def _doc(n="p"):
    a = dict(name=n, kind="function", args=[dict(name="x", type="int")], returns="int")
    if n == "p":
        a["contract"] = dict(
            domains=dict(x=dict(min=0, max=4)),
            requires=["x >= 0"],
            ensures=[dict(id="valid", expression="result == x")],
        )
    return dict(
        schema="2",
        type="feature",
        goal="check " + n,
        files=dict(create=[dict(path=n + ".py", artifacts=[a])], read=[f"test_{n}.py"]),
        validate=[f"python -m pytest -q test_{n}.py"],
    )


def _art(d):
    return d["files"]["create"][0]["artifacts"][0]


def _save(root, d, n="p", folder="manifests"):
    path = root / folder / (n + ".manifest.yaml")
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(d))
    return path


def _base(root, d=None, folder="manifests"):
    _git(root, "init", "-q")
    d = d or _doc()
    _save(root, d, folder=folder)
    _commit(root)
    return d


def _compare(root, ref="HEAD", source="since", folder="manifests"):
    from maid_runner.core.contract_changes import compare_semantic_contracts

    return compare_semantic_contracts(
        root, folder, DiffScopeBaseline(source, ref) if ref else None
    )


def _edited(root, d):
    _save(root, d)
    r = _compare(root)
    assert not r.widening_reasons and r.changes
    return r.changes


def test_provider_precondition_alone_changes_one_endpoint(tmp_path):
    from maid_runner.core.contract_changes import (
        ContractComparison,
        ContractChange,
        ContractEndpoint,
    )

    d = _base(tmp_path)
    _art(d)["contract"]["requires"] = ["x > 0"]
    _save(tmp_path, d)
    r = _compare(tmp_path)
    assert isinstance(r, ContractComparison) and r.baseline_commit == _git(
        tmp_path, "rev-parse", "HEAD"
    )
    assert r.current_digest and not r.widening_reasons
    (change,) = r.changes
    assert isinstance(change, ContractChange) and change.kind == "modified"
    a = change.after
    assert isinstance(a, ContractEndpoint) and a.digest != change.before.digest
    assert (a.owner, a.file_path, a.kind, a.qualified_name, a.signature) == (
        "manifests/p.manifest.yaml",
        "p.py",
        "function",
        "p",
        None,
    )


def test_manifest_and_artifact_requirements_include_uncontracted_required_properties(
    tmp_path,
):
    d = _doc()
    del _art(d)["contract"]
    _base(tmp_path, d)
    for obj in (d, _art(d)):
        obj["verification"] = {"require": ["property"]}
        assert _edited(tmp_path, d)[0].after.qualified_name == "p"
        obj.pop("verification")


def test_linked_assumption_guarantee_and_evidence_edits_reach_their_owners(tmp_path):
    d = _doc()
    d["assumptions"] = [
        dict(id="api", dependency="Provider", guarantee="Stable", evidence="mocked")
    ]
    _art(d)["assumption_ids"] = ["api"]
    _base(tmp_path, d)
    for k, v in [
        ("guarantee", "Changed"),
        ("evidence", "external"),
        ("dependency", "Different"),
    ]:
        a = d["assumptions"][0]
        old = a[k]
        a[k] = v
        assert _edited(tmp_path, d)[0].kind == "modified"
        a[k] = old


def test_domain_argument_order_strategy_and_generation_policy_change_identity(tmp_path):
    d = _doc()
    _art(d)["args"].append(dict(name="flag", type="bool"))
    _base(tmp_path, d)
    a = _art(d)
    a["args"].reverse()
    assert _edited(tmp_path, d)
    a["args"].reverse()
    c = a["contract"]
    c["domains"]["x"]["max"] = 5
    assert _edited(tmp_path, d)
    c["domains"]["x"]["max"] = 4
    c.update(
        strategy="generated",
        generation=dict(seed=1, examples=2, max_attempts=3, shrink_steps=0),
    )
    first = _edited(tmp_path, d)[0].after.digest
    c["generation"]["seed"] = 2
    assert _edited(tmp_path, d)[0].after.digest != first


def test_transition_fields_preserves_and_disclosure_are_compared(tmp_path):
    d = _doc()
    a = _art(d)
    a["args"].append(dict(name="state", type="dict"))
    c = a["contract"]
    c.update(
        mode="transition",
        state=dict(
            parameter="state",
            shape="dict",
            fields=[dict(name="a", type="bool"), dict(name="b", type="bool")],
        ),
        preserves=[dict(id="same", path="state.a")],
    )
    _base(tmp_path, d)
    c["state"]["fields"].reverse()
    assert _edited(tmp_path, d)
    c["state"]["fields"].reverse()
    c["preserves"][0]["path"] = "state.b"
    assert _edited(tmp_path, d)
    c["preserves"][0]["path"] = "state.a"
    c["counterexample_inputs"] = True
    assert _edited(tmp_path, d)


def test_formatting_defaults_mapping_order_and_outcome_are_semantic_noops(tmp_path):
    d = _doc()
    _art(d)["raises"] = ["ValueError", "TypeError"]
    _base(tmp_path, d)
    _art(d)["raises"].reverse()
    d["outcome"] = dict(status="partial", summary="observed")
    _art(d)["contract"].update(mode="pure", strategy="exhaustive")
    _save(tmp_path, d).write_text(
        "# formatted\n" + json.dumps(d, sort_keys=True, indent=2)
    )
    r = _compare(tmp_path)
    assert not r.changes and not r.widening_reasons


def test_add_remove_rename_and_supersession_retain_both_provider_paths(tmp_path):
    d = _base(tmp_path)
    d["supersedes"] = ["p"]
    d["files"]["create"][0]["path"] = "moved.py"
    _save(tmp_path, d, "new")
    changes = _compare(tmp_path).changes
    assert {x.kind for x in changes} == {"added", "removed"}
    assert [x.before.file_path for x in changes if x.before] == ["p.py"]
    assert [x.after.file_path for x in changes if x.after] == ["moved.py"]

    circular = _doc()
    circular["supersedes"] = ["new"]
    _save(tmp_path, circular)
    assert _compare(tmp_path).widening_reasons


def test_overloads_and_shared_owners_remain_distinct(tmp_path):
    d = _doc()
    a = _art(d)
    del a["contract"]
    a.update(signature="(int)", verification=dict(require=["property"]))
    d["files"]["create"][0]["artifacts"].append(dict(a, signature="(str)"))
    _base(tmp_path, d)
    d["verification"] = dict(require=["runtime"])
    _save(tmp_path, d, "other")
    changes = _edited(tmp_path, d)
    assert len({(x.after.owner, x.after.signature) for x in changes}) == 4


def test_since_and_merge_base_pin_distinct_historical_trees_without_checkout(tmp_path):
    d = _base(tmp_path)
    rev = _git(tmp_path, "rev-parse", "HEAD")
    _art(d)["contract"]["requires"] = ["x > 2"]
    _save(tmp_path, d)
    _commit(tmp_path)
    _git(tmp_path, "checkout", "-qb", "side", rev)
    (tmp_path / "note").write_text("unrelated")
    _save(tmp_path, d)
    side = _commit(tmp_path)
    _git(tmp_path, "checkout", "-q", "-")
    assert _compare(tmp_path, side).baseline_commit == side
    assert _compare(tmp_path, side, "base-ref").baseline_commit == rev
    assert _compare(tmp_path, side).changes == ()
    assert [c.kind for c in _compare(tmp_path, side, "base-ref").changes] == [
        "modified"
    ]
    assert _git(tmp_path, "status", "--porcelain") == ""


def test_custom_roots_include_untracked_active_files_and_ignore_inactive_drafts(
    tmp_path,
):
    d = _base(tmp_path, folder="spec")
    _save(tmp_path, d, "ignored", "spec/drafts")
    _save(tmp_path, d, "new", "spec")
    r = _compare(tmp_path, folder="spec")
    assert not r.widening_reasons and [x.after.owner for x in r.changes] == [
        "spec/new.manifest.yaml"
    ]


def test_missing_baseline_invalid_history_and_unknown_extensions_require_full_verification(
    tmp_path,
):
    d = _base(tmp_path)
    for ref in (None, "missing-ref", "--help"):
        assert _compare(tmp_path, ref).widening_reasons
    _art(d)["contract"]["unknown_rule"] = "never"
    _save(tmp_path, d)
    assert _compare(tmp_path).widening_reasons
    _commit(tmp_path)
    _save(tmp_path, _doc())
    assert _compare(tmp_path).widening_reasons


def test_unsafe_paths_and_mid_read_drift_never_report_an_empty_success(
    tmp_path, monkeypatch
):
    d = _base(tmp_path)
    from pathlib import Path

    original = Path.read_bytes
    target = tmp_path / "manifests/p.manifest.yaml"

    def read_then_edit(path):
        raw = original(path)
        if path == target:
            target.write_bytes(raw + b"\n")
        return raw

    with monkeypatch.context() as m:
        m.setattr(Path, "read_bytes", read_then_edit)
        assert _compare(tmp_path).widening_reasons
    assert _compare(tmp_path, folder="../outside").widening_reasons
    _git(tmp_path, "mv", "manifests/p.manifest.yaml", "manifests/old.manifest.yaml")
    (tmp_path / "manifests/p.manifest.yaml").symlink_to("old.manifest.yaml")
    assert _compare(tmp_path).widening_reasons
    (tmp_path / "manifests/p.manifest.yaml").unlink()
    d["files"]["create"][0]["path"] = "../outside.py"
    _save(tmp_path, d)
    assert _compare(tmp_path).widening_reasons


def test_metadata_comparison_does_not_import_targets_or_leak_values(tmp_path):
    d = _base(tmp_path)
    marker = tmp_path / "called"
    (tmp_path / "p.py").write_text(f"open({str(marker)!r},'w').close()")
    _art(d)["contract"]["requires"] = ["x > 923123"]
    _save(tmp_path, d)
    r = _compare(tmp_path)
    assert r.changes and "923123" not in repr(r) and not marker.exists()
