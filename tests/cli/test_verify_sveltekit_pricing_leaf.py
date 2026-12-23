"""Real offline leaf approval, live evidence and repair for a Kit utility."""

from pathlib import Path
import hashlib
import os
import json
import shutil
import subprocess

import pytest
import yaml
from tests.cli.test_enforce_typescript_verification import _cli, LIVE
from maid_runner.core.manifest import load_manifest, validate_manifest_schema

REPO = Path(__file__).resolve().parents[2]
MANIFEST = "manifests/pricing.manifest.yaml"
TEST = "tests/pricing.test.ts"
LOCK = ".maid/plan-locks/pricing.lock.json"
INPUTS = ("pricing.ts", MANIFEST, TEST, "package.json", "tsconfig.json")
VERIFY = [
    "verify",
    "--no-changed-scope",
    "--require-plan-lock",
    "--require-red-evidence",
    "--json",
]
VIEW = ["--summary", "--obligations", MANIFEST]
RED = "export function price(subtotal:number, member:boolean):number {return -1;}"


def _leaf(case):
    from tools.sveltekit_pricing import pricing_leaf_project

    return pricing_leaf_project(case)


def _write(root, tree):
    for name, body in tree.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)


def _modules(root, source=REPO):
    shutil.copytree(
        source / "node_modules",
        root / "node_modules",
        symlinks=True,
        ignore=shutil.ignore_patterns(".vite", ".cache", ".vite-temp"),
    )


def _approve(root, tree):
    _write(root, tree)
    _modules(root)
    target = root / "pricing.ts"
    target.write_text(RED)
    try:
        _cli(root, ["plan", "lock", MANIFEST], 0)
    finally:
        target.write_text(tree["pricing.ts"])
    assert json.loads((root / LOCK).read_bytes())["red_evidence"]["red"]
    assert {(n, (root / n).read_bytes()) for n in INPUTS} == {
        (n, tree[n].encode()) for n in INPUTS
    }
    return root


def _setup(tmp, case):
    return _approve(tmp / "src/lib", _leaf(case))


def _verify(root, failed=False):
    data = _cli(root, VERIFY + VIEW, int(failed))
    report = data["obligations"]
    assert (
        report["version"] == 8
        and report["provenance"]
        and data["success"] == (not failed)
    )
    assert {"behavioral", "implementation", "file_tracking", "plan_lock", "tests"} <= {
        x["rule"] for x in report["records"] if x["status"] == "satisfied"
    }
    [check] = report["semantic_checks"]
    e = check["evidence"]
    assert check["method"] == "exhaustive" and e["file_path"] == "pricing.ts"
    assert (
        e["source_digest"]
        == "sha256:" + hashlib.sha256((root / "pricing.ts").read_bytes()).hexdigest()
    )
    assert e["emit_digest"] and e["complete"]
    assert (e["candidates"], e["eligible"], e["checked"], e["violating"]) == (
        302,
        302,
        302,
        int(failed),
    )
    assert [
        (x["property_id"], x["violations"], x["first_failure"]) for x in e["properties"]
    ] == [("payable", int(failed), None)]
    [row] = [x for x in data["requirements"] if x["rule"] == "property"]
    assert row["required"] and row["status"] == ("failed" if failed else "satisfied")
    return data


def test_pricing_leaf_project_is_fresh_deterministic_and_rejects_unknown_cases(
    tmp_path,
):
    from tools.sveltekit_pricing import pricing_leaf_project

    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        project = pricing_leaf_project("correct")
        assert set(project) == set(INPUTS) and all(
            type(x) is str for x in project.values()
        )
        assert not list(tmp_path.iterdir())
        untouched = project.copy()
        project.clear()
        assert pricing_leaf_project("correct") == untouched
        other = pricing_leaf_project("exclusive")
        assert {p for p in other if other[p] != untouched[p]} == {"pricing.ts"}
        assert untouched["pricing.ts"].replace(">=", ">") == other["pricing.ts"]
        with pytest.raises(ValueError):
            pricing_leaf_project("unknown")


def test_pricing_package_binds_the_declared_leaf_and_native_signature(tmp_path):
    data = _leaf("correct")
    _write(tmp_path, data)
    pkg = json.loads(data["package.json"])
    assert pkg["type"] == "module" and not {
        "imports",
        "exports",
        "workspaces",
    }.intersection(pkg)
    assert pkg["devDependencies"] == dict(typescript="5.9.3", vitest="4.1.7")
    config = json.loads(data["tsconfig.json"])
    assert config["files"] == ["pricing.ts"]
    opts = config["compilerOptions"]
    assert (
        opts["target"] == "ES2022"
        and opts["module"] == opts["moduleResolution"] == "NodeNext"
        and opts["strict"]
        and opts["types"] == []
    )
    assert not validate_manifest_schema(yaml.safe_load(data[MANIFEST]))
    doc = yaml.safe_load(data[MANIFEST])
    contract = doc["files"]["create"][0]["artifacts"][0]["contract"]
    assert contract["domains"] == {"subtotal": {"min": 0, "max": 150}}
    assert contract["ensures"] == [
        dict(
            id="payable",
            expression="(member and subtotal >= 100 and result == subtotal - 10) or ((not member or subtotal < 100) and result == subtotal)",
        )
    ]
    assert doc["validate"] == ["npx vitest run tests/pricing.test.ts"]
    m = load_manifest(tmp_path / MANIFEST)
    [f] = m.files_create
    [a] = f.artifacts
    assert f.path == "pricing.ts" and a.name == "price" and a.returns == "number"
    assert [(x.name, x.type) for x in a.args] == [
        ("subtotal", "number"),
        ("member", "boolean"),
    ]
    assert not a.contract.requires and not a.contract.counterexample_inputs


@LIVE
def test_locked_ordinary_examples_pass_for_both_thresholds(tmp_path):
    for case in ("correct", "exclusive"):
        root = _setup(tmp_path / case, case)
        for mode in ("schema", "behavioral", "implementation"):
            _cli(root, ["validate", MANIFEST, "--mode", mode], 0)
        _cli(root, ["test", "--manifest", MANIFEST], 0)
    correct = _leaf("correct")["pricing.ts"]
    for subtotal, member, price in (
        (99, "true", 99),
        (101, "true", 91),
        (100, "false", 100),
    ):
        (root / "pricing.ts").write_text(
            correct.replace(
                "{",
                f"{{ if (subtotal === {subtotal} && member === {member}) return -1;",
                1,
            )
        )
        result = subprocess.run(
            ["node", "node_modules/vitest/vitest.mjs", "run", TEST],
            cwd=root,
            env=dict(os.environ, NO_COLOR="1"),
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert (
            result.returncode == 1
            and f"expected -1 to be {price}" in result.stderr + result.stdout
        )


@LIVE
def test_exclusive_threshold_fails_exactly_one_of_302_eligible_prices(tmp_path):
    root = _setup(tmp_path, "exclusive")
    _verify(root, True)
    subprocess.run(
        ["node", "node_modules/typescript/bin/tsc", "--outDir", "emit"],
        cwd=root,
        check=True,
        timeout=20,
    )
    observed = json.loads(
        subprocess.check_output(
            [
                "node",
                "--input-type=module",
                "-e",
                """import {price} from './emit/pricing.js';
    const rows=[];for(let n=0;n<=150;n++)for(const m of [false,true]) rows.push([n,m,price(n,m)]);console.log(JSON.stringify(rows))""",
            ],
            cwd=root,
            timeout=10,
        )
    )
    assert [
        (n, m, v) for n, m, v in observed if v != n - (10 if m and n >= 100 else 0)
    ] == [(100, True, 100)]


@LIVE
def test_repaired_prices_clear_the_same_property_without_rewriting_approval(tmp_path):
    root = _setup(tmp_path, "exclusive")
    pinned = {n: (root / n).read_bytes() for n in (TEST, MANIFEST, LOCK)}
    bad = _verify(root, True)
    _write(root, {"pricing.ts": _leaf("correct")["pricing.ts"]})
    good = _verify(root)
    assert all((root / n).read_bytes() == raw for n, raw in pinned.items())
    assert (
        good["obligations"]["semantic_checks"][0]["evidence"]["emit_digest"]
        != bad["obligations"]["semantic_checks"][0]["evidence"]["emit_digest"]
    )


@LIVE
def test_pricing_reports_stay_leaf_scoped_and_reject_stale_inputs(tmp_path):
    root = _setup(tmp_path, "correct")
    report = tmp_path / "view.json"
    report.write_text(json.dumps(_verify(root)))
    args = ["obligations", MANIFEST, "--report", str(report), "--json"]
    assert _cli(root, args, 0)["obligations"]["inspection"] == "historical-unverified"
    (root / "pricing.ts").write_text(_leaf("exclusive")["pricing.ts"])
    assert "error" in _cli(root, args, 2)
