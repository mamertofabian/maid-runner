"""Read-only assessment including root selection and risk scoring before impact."""

import json
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import pytest

from maid_runner.cli.commands._main import main
from maid_runner.core.coverage_recommendation import recommend_coverage
from maid_runner.core.ts_module_paths import clear_ts_resolution_cache
from tests.core.test_inventory_typescript_impact_inputs import _doc, _put
from tests.core.test_compare_semantic_contracts import _commit, _git, _save
from tests.core.test_resolve_typescript_impact_imports import LIVE


def _assess(root, *args, code=0, text=False):
    out = StringIO()
    with pytest.MonkeyPatch.context() as mp, redirect_stdout(out), redirect_stderr(out):
        mp.chdir(root)
        rc = main(["assess", *args] + ([] if text else ["--json"]))
    assert rc == code, out.getvalue()
    return out.getvalue() if text else json.loads(out.getvalue())


def _setup(root):
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _put(root, ".gitignore", "node_modules/\n")
    _put(root, "src/p.ts", "export function p(x:number):number{return x}")
    _put(
        root,
        "consumer.ts",
        "import {z} from 'unclassified_external';export const result=z",
    )
    _save(root, _doc(contract=False), folder="plans")
    base = _commit(root)
    doc = _doc(contract=False)
    doc["verification"] = dict(require=["behavioral"])
    _save(root, doc, folder="plans")
    return base


def _monitor(root):
    marker = root.parent / (root.name + ".monitor")
    script = _put(
        root.parent,
        root.name + ".sh",
        f'#!/bin/sh\necho called >> "{marker}"\nexit 1\n',
    )
    script.chmod(0o755)
    _git(root, "config", "core.fsmonitor", str(script))
    _git(root, "status", "--porcelain")
    assert marker.exists()
    marker.unlink()
    return marker


def _compiler(root):
    marker = root.parent / (root.name + ".compiled")
    _put(
        root,
        "node_modules/typescript/package.json",
        '{"name":"typescript","main":"index.js"}',
    )
    _put(
        root,
        "node_modules/typescript/index.js",
        f"require('fs').writeFileSync({json.dumps(str(marker))},'x');module.exports={{}};",
    )
    return marker


def test_automatic_manifest_discovery_and_explicit_roots_keep_git_passive(tmp_path):
    oid = _setup(tmp_path)
    marker = _monitor(tmp_path)
    for extra in ([], ["--manifest-dir", "plans"]):
        data = _assess(tmp_path, "--since", oid, *extra)
        assert (
            data["manifest_dir"] == "plans"
            and data["verify_argv"][-2:] == ["--since", oid]
            and not marker.exists()
        )
        assert data["verify_command"] in _assess(
            tmp_path, "--since", oid, *extra, text=True
        )
    assert not marker.exists()
    with pytest.MonkeyPatch.context() as mp:
        plugins = tmp_path.parent / (tmp_path.name + "-plugins")
        ran = plugins / "called"
        _put(
            plugins,
            "passive_fixture-1.dist-info/METADATA",
            "Name: passive-fixture\nVersion: 1\n",
        )
        _put(
            plugins,
            "passive_fixture-1.dist-info/entry_points.txt",
            "[maid_runner.validators]\nprobe = passive_fixture:Probe\n",
        )
        _put(
            plugins,
            "passive_fixture.py",
            f"from pathlib import Path\nPath({str(ran)!r}).touch()\n",
        )
        mp.syspath_prepend(str(plugins))
        _put(tmp_path, "untracked.example", "payload")
        data = _assess(tmp_path, "--since", oid)
        assert (
            "untracked.example" in data["signals"]["changed_paths"] and not ran.exists()
        )
        recommend_coverage(tmp_path, manifest_dir="plans", use_cache=False)
        assert ran.exists()


@LIVE
def test_unresolved_imports_never_load_a_project_selected_compiler(tmp_path):
    base = _setup(tmp_path)
    marker = _compiler(tmp_path)
    try:
        data = _assess(tmp_path, "--since", base)
        assert data["contract_impact"]["full_scope"] and not marker.exists()
        recommend_coverage(tmp_path, manifest_dir="plans", use_cache=False)
        assert marker.exists()
    finally:
        clear_ts_resolution_cache()


def test_git_monitor_filter_and_diff_markers_stay_untouched(tmp_path):
    oid = _setup(tmp_path)
    _git(tmp_path, "config", "filter.impact.clean", "touch ../executed; cat")
    _put(tmp_path, ".gitattributes", "*.ts filter=impact")
    _put(tmp_path, "src/p.ts", "export function p(x:number):number{return 2}")
    marker = tmp_path.parent / "executed"
    _git(tmp_path, "diff", "--stat")
    assert marker.exists()
    marker.unlink()
    out = _assess(tmp_path, "--since", oid, code=2)
    assert "filter" in str(out).lower() and not marker.exists()
    _git(tmp_path, "config", "--unset", "filter.impact.clean")
    _git(tmp_path, "config", "diff.impact.textconv", "touch ../executed; cat")
    _put(tmp_path, ".gitattributes", "*.ts diff=impact")
    _git(tmp_path, "diff", "--textconv", "src/p.ts")
    assert marker.exists()
    marker.unlink()
    assert (
        _assess(tmp_path, "--since", oid)["verify_argv"][-1] == oid
        and not marker.exists()
    )
    _git(tmp_path, "config", "diff.external", "touch ../executed; :")
    _git(tmp_path, "diff", "--ext-diff", "--", "plans/p.manifest.yaml")
    assert marker.exists()
    marker.unlink()
    assert _assess(tmp_path, "--base-ref", oid)["verify_argv"][-2:] == [
        "--base-ref",
        oid,
    ]
    assert not marker.exists()

    parent = tmp_path / "parent"
    child = parent / "embedded"
    _setup(parent)
    _setup(child)
    base = _commit(parent)
    _git(child, "config", "filter.impact.clean", "touch ../nested-ran; cat")
    _put(child, ".gitattributes", "*.ts filter=impact")
    # Of equal length, or Git may report the change without reading the file.
    _put(child, "src/p.ts", "export function p(x:number):number{return 3}")
    nested = parent / "nested-ran"
    _git(parent, "diff", "--name-status")
    assert nested.exists()
    nested.unlink()
    result = _assess(parent, "--since", base, code=2)
    assert "submodule" in str(result).lower() and not nested.exists()


def test_baseline_and_repository_identity_cannot_be_redirected(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    oid = _setup(a)
    _setup(b)
    _put(b, "different.ts", "export {}")
    (a / "consumer.ts").rename(a / "renamed.ts")
    _put(a, "node_modules/not-tracked.ts", "export {}")
    expected = _assess(a, "--since", oid)
    assert {"consumer.ts", "renamed.ts"}.issubset(expected["signals"]["changed_paths"])
    assert "node_modules/not-tracked.ts" not in expected["signals"]["changed_paths"]
    assert expected["contract_impact"]["comparison"]["baseline_commit"] == oid
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("GIT_DIR", str(b / ".git"))
        mp.setenv("GIT_WORK_TREE", str(b))
        assert _assess(a, "--since", oid) == expected
    assert "E116" in str(_assess(a, "--since", "unknown-ref", code=2))
    assert "E116" in str(_assess(a, "--since", oid, "--base-ref", oid, code=2))

    outer = tmp_path / "outer"
    child = outer / "sub"
    child.mkdir(parents=True)
    _git(outer, "init", "-q")
    _put(outer, "mod.py", "def unrelated(): return 1")
    module = _put(child, "mod.py", "def value(): return 2")
    _commit(outer)
    module.write_text("def value(): return 3")
    for extra in ([], ["--manifest-dir", "plans"]):
        view = _assess(child, "--since", "HEAD", *extra)
        assert view["signals"]["changed_paths"] == ["mod.py"]
        assert (
            view["signals"]["public_artifact_changes"] == 0
            and view["contract_impact"]["full_scope"]
        )

    history = tmp_path / "history"
    inner = history / "nested"
    inner.mkdir(parents=True)
    _git(history, "init", "-q")
    _put(inner, "a.py", "")
    target = _put(
        inner, "module.py", "def inner(n):\n    if n: return 1\n    return 0\n"
    )
    _commit(history)
    target.write_text(target.read_text().replace("return 1", "return 2"))
    for setting in ("false", "true"):
        _git(history, "config", "diff.relative", setting)
        result = _assess(inner, "--since", "HEAD")
        assert result["tier"] == "high" and result["profile"] == "deep"

    from tests.core.validation.test_merge_head_since_baseline import _conflicted_merge

    merge = tmp_path / "merge"
    merge.mkdir()
    head = _conflicted_merge(merge)
    for flag, ref, label in (
        ("--since", "HEAD", "current"),
        ("--since", head, "incoming"),
        ("--base-ref", "HEAD", "incoming"),
    ):
        view = _assess(merge, flag, ref)
        assert view["signals"]["changed_paths"] == [
            "src/conflict.py",
            f"src/{label}.py",
        ]
        assert view["verify_argv"][-2:] == [flag, ref]


def test_missing_resolution_cannot_reduce_the_risk_floor(tmp_path):
    _setup(tmp_path)
    oid = _commit(tmp_path)
    _put(
        tmp_path,
        "consumer.ts",
        "import {z} from 'another_unknown';export const result=z",
    )
    before = _assess(tmp_path, "--since", oid, "--manifest-dir", "plans")
    with pytest.MonkeyPatch.context() as mp:
        d = tmp_path.parent / (tmp_path.name + "-git")
        d.mkdir()
        import shutil

        (d / "git").symlink_to(shutil.which("git"))
        mp.setenv("PATH", str(d))
        after = _assess(tmp_path, "--since", oid, "--manifest-dir", "plans")
    assert before["signals"]["changed_paths"] == ["consumer.ts"]
    assert before["tier"] == after["tier"] == "high"
    assert before["profile"] == after["profile"] == "deep"
    assert any("unresolved" in item.lower() for item in after["rationale"])


def test_python_only_assessment_and_ordinary_coverage_remain_compatible(tmp_path):
    _git(tmp_path, "init", "-q")
    _put(tmp_path, "main.py", "def main(): return 1")
    oid = _commit(tmp_path)
    _put(tmp_path, "main.py", "def main(): return 2")
    assert "E115" in str(_assess(tmp_path, code=2))
    before = recommend_coverage(tmp_path, use_cache=False)
    data = _assess(tmp_path, "--since", oid)
    assert (
        data["profile"] == "handoff"
        and data["tier"] == "medium"
        and not (tmp_path / ".maid/cache").exists()
    )
    assert before.candidates == recommend_coverage(tmp_path, use_cache=False).candidates
    _git(tmp_path, "config", "filter.inactive.clean", "cat")
    assert _assess(tmp_path, "--since", oid) == data


@LIVE
def test_failed_assessment_restores_live_resolution_policy(tmp_path):
    oid = _setup(tmp_path)
    marker = _compiler(tmp_path)
    try:
        assert "E116" in str(_assess(tmp_path, "--since", "unknown-ref", code=2))
        assert not marker.exists()
        recommend_coverage(tmp_path, manifest_dir="plans", use_cache=False)
        assert marker.exists()
        marker.unlink()
        clear_ts_resolution_cache()
        assert (
            _assess(tmp_path, "--since", oid)["manifest_dir"] == "plans"
            and not marker.exists()
        )
    finally:
        clear_ts_resolution_cache()
