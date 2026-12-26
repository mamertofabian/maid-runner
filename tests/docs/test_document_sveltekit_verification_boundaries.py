"""Run the published example and independently observe its MAID invocations."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
import pytest

ROOT = Path(__file__).resolve().parents[2]
ANCHOR = "sveltekit-pricing"
GUIDE = ROOT / "docs/semantic-verification.md"
EXAMPLES = ROOT / "docs/reference/examples.rst"


def _section():
    marker = f".. _{ANCHOR}:"
    assert marker in EXAMPLES.read_text()
    return (
        EXAMPLES.read_text().split(marker, 1)[1].split(".. end-sveltekit-pricing", 1)[0]
    )


def _program():
    return textwrap.dedent(
        _section()
        .split(".. code-block:: python\n\n", 1)[1]
        .split("\n.. end-pricing-program", 1)[0]
    )


def _execute(tmp, ready):
    executable = shutil.which("maid")
    assert executable
    log = tmp / "observed"
    peer = tmp / "maid"
    peer.write_text(
        f"""#!{sys.executable}
import sys,subprocess,json
from pathlib import Path
args=sys.argv[1:]
r=subprocess.run([{executable!r},*args],capture_output=True)
if args[0] in ('verify','assess'):
    with Path({str(log)!r}).open('a') as f:
        print(json.dumps([str(Path.cwd()),args,r.returncode,json.loads(r.stdout)]),file=f)
sys.stdout.buffer.write(r.stdout)
sys.stderr.buffer.write(r.stderr)
sys.exit(r.returncode)
"""
    )
    peer.chmod(0o755)
    env = dict(
        os.environ,
        npm_config_offline="true",
        PATH=str(tmp) + (os.pathsep + os.environ["PATH"] if ready else ""),
    )
    proc = subprocess.run(
        [sys.executable, "-c", _program()],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=155,
    )
    if not ready:
        assert proc.returncode and "Missing" in proc.stderr and not log.exists()
        return []
    assert proc.returncode == 0, (proc.stdout[-500:], proc.stderr[-1200:])
    return [json.loads(s) for s in log.read_text().splitlines()]


def _live(tmp):
    if not (
        ROOT / "tests/fixtures/sveltekit-pricing/node_modules/@sveltejs/kit"
    ).is_dir() or not shutil.which("node"):
        pytest.skip("Install the optional Kit fixture before live acceptance")
    return _execute(tmp, True)


def test_guide_links_to_a_complete_sveltekit_compatibility_table(tmp_path):
    guide = GUIDE.read_text()
    assert "reference/examples.rst#" + ANCHOR in guide
    for phrase in (
        "ordinary",
        "shared",
        "server-only",
        "hooks",
        ".svelte.ts",
        ".svelte.js",
        "module script",
        "instance script",
        "reactiv",
        "DOM",
        "JavaScript",
    ):
        assert any(
            line.startswith("|") and phrase.lower() in line.lower()
            for line in guide.splitlines()
        ), phrase
    assert "npm ci --prefix tests/fixtures/sveltekit-pricing" in _section()


def test_unsupported_examples_distinguish_declaration_execution_and_impact(tmp_path):
    text = GUIDE.read_text() + _section()
    for token in (
        "$lib",
        "SSR",
        "compileModule",
        "preprocess",
        "hydration",
        "browser",
        "E200",
        "widen",
        "svelte.dev/docs/svelte",
        "svelte.dev/docs/kit",
        "virtual:",
        "$types",
    ):
        assert token in text, token
    assert "pricing_leaf_project" in text and "sveltekit_impact_manifests" in _program()


def test_documented_commands_report_missing_tools_without_claiming_success(tmp_path):
    assert _execute(tmp_path, False) == []


def test_published_pricing_workflow_proves_the_threshold_and_kit_only_failures(
    tmp_path,
):
    observed = _live(tmp_path)
    leaf = [
        (rc, d["semantic_checks"][0]["evidence"])
        for _, a, rc, d in observed
        if a[0] == "verify" and d.get("semantic_checks")
    ]
    assert [(rc, e["checked"], e["violating"]) for rc, e in leaf] == [
        (1, 302, 1),
        (0, 302, 0),
        (0, 302, 0),
    ]
    assert all(e["file_path"] == "pricing.ts" for _, e in leaf)
    failed = [
        d
        for _, a, rc, d in observed
        if a[0] == "verify" and rc == 1 and not d.get("semantic_checks")
    ]
    assert failed and any(
        x["name"] == "tests" for x in failed[0]["findings"]["blocking"]
    )


def test_published_repair_rechecks_both_roots_with_correct_scope(tmp_path):
    runs = _live(tmp_path)
    [assessment] = [d for _, a, _, d in runs if a[0] == "assess"]
    app = [
        (root, args, rc, d)
        for root, args, rc, d in runs
        if args[0] == "verify" and not d.get("semantic_checks")
    ]
    assert [row[2] for row in app] == [1, 0]
    assert all(row[1] == assessment["verify_argv"][1:] + ["--json"] for row in app)
    impact = assessment["contract_impact"]
    assert impact["full_scope"] and impact["widening_reasons"]
    assert set(impact["owners"]) == {
        "manifests/provider.manifest.yaml",
        "manifests/consumer.manifest.yaml",
    }
    assert all(row[3]["contract_impact"]["owners"] == impact["owners"] for row in app)
    assert len({root for root, *_ in runs}) == 2
    assert all(not Path(root).exists() for root, *_ in runs)
