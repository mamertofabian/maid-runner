"""Exercise the published TypeScript project offline through the real MAID CLI."""

import importlib.metadata
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import textwrap
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
import yaml
from maid_runner.cli.commands._main import main
from maid_runner.core.counterexamples import read_counterexamples

ROOT = Path(__file__).resolve().parents[2]
MODULES = ROOT / "node_modules"
M = Path("manifests/math.manifest.yaml")
TS = Path("src/math.ts")
TEST = Path("tests/math.test.ts")
LOCK = Path(".maid/plan-locks/math.lock.json")
PACKET = Path("../math.packet.json")
REPORT = Path("../math.report.json")
pytestmark = pytest.mark.skipif(
    not (
        sys.platform.startswith("linux")
        and Path("/proc/self/task").is_dir()
        and shutil.which("node")
        and shutil.which("npx")
        and (MODULES / "typescript").is_dir()
        and (MODULES / ".bin/vitest").is_file()
        and subprocess.run(
            [
                "node",
                "-e",
                "process.exit([22,24,26].includes(+process.versions.node.split('.')[0])?0:1)",
            ]
        ).returncode
        == 0
    ),
    reason="requires local TypeScript, Vitest and supervised Node",
)


def _block(key):
    marker = ".. ts-repair-example " + key + "\n"
    doc = (ROOT / "docs/reference/examples.rst").read_text()
    assert doc.count(marker) == 1, key
    block = (
        doc.split(marker)[1]
        .split("\n\n", 1)[1]
        .split("\n\n.. end-ts-repair-example")[0]
    )
    return textwrap.dedent(block).strip() + "\n"


def _run(root, key, code=0, case_id=""):
    cmd = shlex.split(_block(key).replace("$CASE_ID", case_id))
    assert cmd.pop(0) == "maid"
    out, err = io.StringIO(), io.StringIO()
    with pytest.MonkeyPatch.context() as mp, redirect_stdout(out), redirect_stderr(err):
        mp.chdir(root)
        mp.setenv("npm_config_offline", "true")
        if key == "verify":
            assert cmd[-2:] == [">", str(REPORT)]
            cmd = cmd[:-2]
        rc = main(cmd)
    assert rc == code, (out.getvalue(), err.getvalue())
    if key == "verify":
        (root / REPORT).write_text(out.getvalue())
    return json.loads(out.getvalue()) if "--json" in cmd else out.getvalue()


def _setup(tmp, mode="disclose"):
    root = tmp / "project"
    for path, key in (
        (M, "manifest"),
        (TS, "red"),
        (TEST, "test"),
        (Path("package.json"), "package"),
        (Path("tsconfig.json"), "config"),
    ):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(_block(key))
    shutil.copytree(MODULES / "typescript", root / "node_modules/typescript")
    (root / "node_modules/vitest").symlink_to(
        MODULES / "vitest", target_is_directory=True
    )
    (root / "node_modules/.bin").mkdir()
    (root / "node_modules/.bin/vitest").symlink_to(MODULES / ".bin/vitest")
    if mode:
        _patch(root, mode)
    _run(root, "lock")
    assert json.loads((root / LOCK).read_text())["red_evidence"]["red"]
    (root / TS).write_text(_block("faulty"))
    return root


def _patch(root, key):
    data = yaml.safe_load((root / M).read_text())
    data["files"]["create"][0]["artifacts"][0]["contract"].update(
        yaml.safe_load(_block(key))
    )
    (root / M).write_text(yaml.safe_dump(data))


def _verify(root, code=1):
    return _run(root, "verify", code)["obligations"]["semantic_checks"][0]["evidence"]


def _record(root):
    selected = subprocess.run(
        [sys.executable, "-c", _block("selector")],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    record = next(
        r
        for r in read_counterexamples((root / PACKET).resolve())
        if r.counterexample_id == selected
    )
    assert (
        record.manifest_path,
        record.file_path,
        record.function_name,
        record.property_id,
        record.role,
    ) == (str(M), str(TS), "maximum", "lower-a", "original")
    return record


def test_published_project_passes_four_examples_and_blocks_on_semantic_failure(
    tmp_path,
):
    root = _setup(tmp_path, None)
    assert [
        line.strip()
        for line in (root / TEST).read_text().splitlines()
        if "expect(maximum(" in line
    ] == [
        "expect(maximum(5, 10)).toBe(10);",
        "expect(maximum(10, 5)).toBe(10);",
        "expect(maximum(-5, -10)).toBe(-5);",
        "expect(maximum(3, 3)).toBe(3);",
    ]
    for doc in ("semantic-verification.md", "agent-retry-protocol.md"):
        assert (
            "reference/examples.rst#repair-a-typescript-maximum"
            in (ROOT / "docs" / doc).read_text()
        )
    assert (
        "Repair a TypeScript maximum"
        in (ROOT / "docs/reference/examples.rst").read_text()
    )
    _run(root, "validate")
    run = subprocess.run(
        shlex.split(_block("ordinary")),
        cwd=root,
        capture_output=True,
        text=True,
        env=dict(os.environ, npm_config_offline="true"),
    )
    assert run.returncode == 0, run.stderr
    e = _verify(root)
    assert (
        e["checked"] == 65536
        and e["violating"] == 256
        and e["passed"] == 65536 - 256
        and e["status"] == "failed"
    )


def test_default_and_locked_disclosure_paths_follow_the_documented_commands(tmp_path):
    root = _setup(tmp_path, None)
    assert _verify(root)["violating"] == 256
    assert not json.loads((root / PACKET).read_text()).get("counterexamples")
    lock = (root / LOCK).read_bytes()
    _patch(root, "disclose")
    (root / TS).write_text(_block("red"))
    _run(root, "approve")
    assert (root / LOCK).read_bytes() != lock and json.loads((root / LOCK).read_text())[
        "red_evidence"
    ]["red"]
    (root / TS).write_text(_block("faulty"))
    assert _verify(root)["violating"] == 256
    before = {p: (root / p).read_bytes() for p in (REPORT, PACKET, LOCK)}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "maid_runner.core.typescript_evidence.run_typescript_cases",
            lambda *a, **kw: pytest.fail("inspection ran target"),
        )
        assert (
            _run(root, "inspect", 1)["obligations"]["inspection"]
            == "historical-unverified"
        )
    assert all((root / p).read_bytes() == v for p, v in before.items())
    case = _record(root)
    assert (
        case.witness.inputs == (42, 0)
        and _run(root, "replay", 1, case.counterexample_id)["status"] == "reproduced"
    )


def test_singleton_repair_leaves_255_pairs_and_replaces_the_packet(tmp_path):
    root = _setup(tmp_path)
    assert _verify(root)["violating"] == 256
    case = _record(root)
    before = (root / PACKET).read_bytes()
    (root / TS).write_text(_block("partial"))
    assert _run(root, "replay", 0, case.counterexample_id)["status"] == "satisfied"
    assert (root / PACKET).read_bytes() == before and _verify(root)["violating"] == 255
    replacement = _record(root)
    assert (
        replacement.witness.inputs == (42, 1)
        and replacement.counterexample_id != case.counterexample_id
    )


def test_full_repair_clears_packet_and_preserves_test_pins(tmp_path):
    root = _setup(tmp_path)
    before = {p: (root / p).read_bytes() for p in (M, TEST, LOCK)}
    assert _verify(root)["violating"] == 256
    case = _record(root)
    (root / TS).write_text(_block("fixed"))
    e = _verify(root, 0)
    assert e["violating"] == 0 and e["passed"] == 65536
    assert json.loads((root / PACKET).read_text())["exit_code"] == 0
    assert "error" in _run(root, "replay", 2, case.counterexample_id)
    assert all((root / p).read_bytes() == v for p, v in before.items())


def test_published_sample_and_reduction_show_distinct_evidence_strength(tmp_path):
    pytest.importorskip("hypothesis")
    root = _setup(tmp_path / "negative", "generated")
    e = _verify(root)
    assert e["attempts"] == 1 and e["shrink_attempts"] == 2
    records = read_counterexamples((root / PACKET).resolve())
    assert [
        (r.role, r.witness.inputs) for r in records if r.property_id == "lower-a"
    ] == [("original", (42, -100)), ("minimized", (42, -5))]
    root = _setup(tmp_path / "miss", "miss")
    e = _verify(root, 0)
    assert e["status"] == "satisfied" and e["distinct"] == 1


def test_missing_extra_and_permanent_regression_require_explicit_recovery(tmp_path):
    root = _setup(tmp_path / "missing", "generated")
    original = importlib.metadata.version

    def absent(name):
        if name == "hypothesis":
            raise importlib.metadata.PackageNotFoundError(name)
        return original(name)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(importlib.metadata, "version", absent)
        assert _verify(root)["status"] == "unsupported"
    root = _setup(tmp_path / "regression")
    old = json.loads((root / LOCK).read_text())
    with (root / TEST).open("a") as f:
        f.write(_block("regression"))
    _run(root, "revise")
    new = json.loads((root / LOCK).read_text())
    assert new["red_evidence"]["red"] and new["test_hashes"] != old["test_hashes"]
    (root / TS).write_text(_block("fixed"))
    assert _verify(root, 0)["passed"] == 65536
