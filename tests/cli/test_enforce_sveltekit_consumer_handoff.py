"""Independent property and consumer approvals over one canonical Kit source."""

import json
import os
from pathlib import Path
import yaml
import pytest
from tests.cli.test_verify_sveltekit_pricing_leaf import (
    _verify,
    _write,
    LOCK,
    RED,
    LIVE,
)
from tests.integration.test_compare_sveltekit_pricing_builds import (
    _tree,
    _app,
    _stage,
    _same,
    HELPER,
    LIB,
)
from tests.cli.test_enforce_typescript_contract_impact import _cli
from tests.core.test_compare_semantic_contracts import _commit, _git

P = "manifests/provider.manifest.yaml"
C = "manifests/consumer.manifest.yaml"
HAND = ["verify", "--profile", "handoff", "--since", "HEAD", "--json"]
ASSESS = ["assess", "--since", "HEAD"]
SOURCE = LIB / "pricing.ts"


def _manifests():
    from tools.sveltekit_pricing import sveltekit_impact_manifests

    return sveltekit_impact_manifests()


def _lock(root, owner, revise=False):
    target = root / (SOURCE if owner == P else HELPER)
    original = target.read_bytes()
    target.write_text(RED if owner == P else _tree("divergent")[str(HELPER)])
    try:
        args = (
            ["plan", "revise", owner, "--reason", "Require behavioral pricing checks"]
            if revise
            else ["plan", "lock", owner]
        )
        _cli(root, args, 0)
    finally:
        target.write_bytes(original)
    path = root / ".maid/plan-locks" / (Path(owner).name.split(".")[0] + ".lock.json")
    assert json.loads(path.read_bytes())["red_evidence"]["red"]


def _root(tmp, case="correct", readonly=False):
    manifests = _manifests()
    app = _app(tmp, case)
    if readonly:
        (app / "read.ts").write_text("export const x=1")
        d = yaml.safe_load(manifests[C])
        d["files"]["read"].append("read.ts")
        manifests[C] = yaml.safe_dump(d)
    _write(app, manifests)
    marker = tmp / "ran"
    with (app / "src/routes/+page.server.ts").open("a") as f:
        f.write(
            "\nimport {writeFileSync} from 'node:fs';writeFileSync("
            + json.dumps(str(marker))
            + ",'built');\n"
        )
    _git(app, "init", "-q")
    _lock(app, C)
    _lock(app, P)
    assert marker.exists()
    marker.unlink()
    unchanged = (
        app / C,
        app / "tests/kit.test.ts",
        app / ".maid/plan-locks/consumer.lock.json",
    )
    frozen = [p.read_bytes() for p in unchanged]
    _commit(app)
    d = yaml.safe_load((app / P).read_text())
    d["verification"] = {"require": ["behavioral"]}
    (app / P).write_text(yaml.safe_dump(d))
    _lock(app, P, True)
    assert [p.read_bytes() for p in unchanged] == frozen
    assert _git(app, "diff", "--name-only") == P
    assert not marker.exists()
    return app, marker


def _gate(app, marker, failed):
    assessment = _cli(app, ASSESS + ["--json"])
    for cmd in (assessment["verify_argv"][1:] + ["--json"], HAND):
        marker.unlink(missing_ok=True)
        r = _cli(app, cmd, int(failed))
        assert marker.exists()
        assert r["contract_impact"]["full_scope"] and set(
            r["contract_impact"]["owners"]
        ) == {P, C}
        assert r["success"] is (not failed)
        assert {"file_tracking", "plan_lock"} <= set(r["passed_stages"])
        if failed:
            assert any(b["name"] == "tests" for b in r["findings"]["blocking"])
        else:
            assert "tests" in r["passed_stages"]


def test_sveltekit_impact_manifests_separate_leaf_and_app_approvals(tmp_path):
    from tools.sveltekit_pricing import sveltekit_impact_manifests

    docs = sveltekit_impact_manifests()
    assert set(docs) == {P, C}
    provider, consumer = (yaml.safe_load(docs[n]) for n in (P, C))
    assert "verification" not in provider
    [production] = provider["files"]["create"]
    assert (
        production["path"] == str(SOURCE)
        and "contract" not in production["artifacts"][0]
    )
    assert provider["validate"] == ["npx vitest run src/lib/tests/pricing.test.ts"]
    assert consumer["validate"] == ["npx vitest run tests/kit.test.ts"]
    assert str(SOURCE) in consumer["files"]["read"]
    assert {
        str(HELPER),
        "src/routes/+page.server.ts",
        "src/routes/+page.svelte",
        "vite.config.js",
        "vitest.config.ts",
        "svelte.config.js",
    } <= {f["path"] for f in consumer["files"]["scope"]}
    docs.clear()
    assert set(sveltekit_impact_manifests()) == {P, C} and not list(tmp_path.iterdir())


@LIVE
def test_requirement_only_assessment_widens_without_loading_the_app(tmp_path):
    app, marker = _root(tmp_path)
    tools = tmp_path / "bin"
    tools.mkdir()
    with pytest.MonkeyPatch.context() as mp:
        for name in ("node", "npx", "vitest", "vite"):
            command = tools / name
            command.write_text(f'#!/bin/sh\ntouch "{marker}"\nexit 1\n')
            command.chmod(0o755)
        mp.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
        data = _cli(app, ASSESS + ["--json"])
        text = _cli(app, ASSESS)
    impact = data["contract_impact"]
    assert impact["full_scope"] and set(impact["owners"]) == {P, C}
    assert not impact["observed_calls"] and not marker.exists()
    [change] = impact["comparison"]["changes"]
    assert change["after"]["owner"] == P and change["after"]["file_path"] == str(SOURCE)
    assert data["verify_command"] in text and impact["widening_reasons"][0] in text


@LIVE
def test_printed_verify_and_handoff_execute_the_unchanged_kit_comparison(tmp_path):
    app, marker = _root(tmp_path)
    _gate(app, marker, False)
    assert marker.read_text() == "built"


@LIVE
def test_green_leaf_cannot_mask_failed_prerender_after_cache_warmup(tmp_path):
    app, marker = _root(tmp_path, "divergent")
    leaf = _stage(app)
    _verify(leaf)
    _cli(app, ["test", "--manifest", P], 0)
    assert not marker.exists()
    _gate(app, marker, True)
    _same(app, leaf)


@LIVE
def test_authorized_repair_requires_both_fresh_verdicts_without_repinning(tmp_path):
    app, marker = _root(tmp_path, "divergent")
    leaf = _stage(app)
    paths = (
        app / C,
        app / "tests/kit.test.ts",
        app / ".maid/plan-locks/consumer.lock.json",
        leaf / LOCK,
    )
    pinned = [p.read_bytes() for p in paths]
    assert not _cli(app, HAND, 1)["success"] and marker.exists()
    marker.unlink()
    (app / HELPER).write_text(_tree("correct")[str(HELPER)])
    _verify(leaf)
    assert _cli(app, HAND)["success"] and marker.exists()
    _same(app, leaf)
    assert pinned == [p.read_bytes() for p in paths]


@LIVE
def test_passive_inspection_preserves_the_boundary_and_rejects_app_drift(tmp_path):
    app, marker = _root(tmp_path)
    live = _cli(app, HAND + ["--summary", "--obligations", P])
    assert (
        live["obligations"]["version"] == 7
        and live["obligations"]["contract_impact"]["full_scope"]
    )
    marker.unlink()
    f = tmp_path / "historical.json"
    f.write_text(json.dumps(live))
    args = ["obligations", P, "--report", str(f), "--json"]
    assert _cli(app, args)["success"] and not marker.exists()
    (app / HELPER).write_text(_tree("divergent")[str(HELPER)])
    assert "error" in _cli(app, args, 2) and not marker.exists()


@LIVE
def test_widened_selection_still_denies_changes_to_read_only_sources(tmp_path):
    app, _ = _root(tmp_path, readonly=True)
    (app / "read.ts").write_text("export const x=2")
    result = _cli(app, HAND + ["--keep-going"], 1)
    assert any(
        b["name"] == "changed_scope" and "read.ts" in str(b)
        for b in result["findings"]["blocking"]
    )
