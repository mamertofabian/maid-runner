"""End-to-end TypeScript property enforcement in trusted local projects."""

import hashlib
import json
import io
import os
import sys
import shutil
import subprocess
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from dataclasses import replace

import pytest
import yaml

from maid_runner.cli.commands._main import main
from maid_runner.core.manifest import load_manifest
from maid_runner.core.typescript_contract import prepare_typescript_contract
from maid_runner.core.typescript_evidence import run_typescript_check

ROOT = Path(__file__).resolve().parents[2]
MODULES = ROOT / "node_modules"
M = "manifests/math.manifest.yaml"
TS = "src/math.ts"
TEST = "tests/math.test.ts"
GOOD = "export function maximum(a: number, b: number): number { return Math.max(a,b); }"
BAD = GOOD.replace("Math.max(a,b)", "a !== 42 ? Math.max(a,b) : 0")
RED = GOOD.replace("Math.max(a,b)", "-1")
VERIFY = ["verify", "--no-changed-scope"]
VIEW = ["--summary", "--obligations", M, "--json"]


def _project(root, full=False, *, snapshot=False):
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "manifests").mkdir()
    (root / TS).write_text(BAD)
    (root / "package.json").write_text('{"type":"module"}')
    (root / "tsconfig.json").write_text(
        json.dumps(
            dict(
                files=[TS],
                compilerOptions=dict(
                    module="NodeNext",
                    moduleResolution="NodeNext",
                    target="ES2022",
                    strict=True,
                    types=[],
                    skipLibCheck=True,
                ),
            )
        )
    )
    (root / TEST).write_text(
        """import { expect, test } from 'vitest'
import { maximum } from '../src/math'
test('ordinary orders', () => {
  expect(maximum(5, 10)).toBe(10);
  expect(maximum(10, 5)).toBe(10);
  expect(maximum(-5, -10)).toBe(-5);
  expect(maximum(3, 3)).toBe(3);
})
"""
    )
    if snapshot:
        # The Python knockout copies this mixed project. Keep dependencies
        # and executable symlink targets entirely inside the fixture.
        shutil.copytree(
            MODULES,
            root / "node_modules",
            symlinks=True,
            ignore=shutil.ignore_patterns(".vite", ".cache"),
        )
    else:
        shutil.copytree(MODULES / "typescript", root / "node_modules/typescript")
        (root / "node_modules/vitest").symlink_to(
            MODULES / "vitest", target_is_directory=True
        )
        (root / "node_modules/.bin").mkdir()
        (root / "node_modules/.bin/vitest").symlink_to(MODULES / ".bin/vitest")
    a = dict(
        kind="function",
        name="maximum",
        args=[dict(name=n, type="number") for n in "ab"],
        returns="number",
    )
    bounds = (
        {n: dict(min=0, max=255) for n in "ab"}
        if full
        else dict(a=dict(min=42, max=42), b=dict(min=0, max=1))
    )
    a["contract"] = dict(
        domains=bounds,
        ensures=[
            dict(id=k, expression=e)
            for k, e in [
                ("lower-a", "result >= a"),
                ("lower-b", "result >= b"),
                ("member", "result == a or result == b"),
            ]
        ],
    )
    d = dict(
        schema="2",
        type="feature",
        goal="maximum",
        files=dict(create=[dict(path=TS, artifacts=[a])], read=[TEST]),
        validate=["npx vitest run " + TEST],
    )
    (root / M).write_text(yaml.safe_dump(d))
    return d


def _cli(root, args, code):
    out = io.StringIO()
    err = io.StringIO()
    with pytest.MonkeyPatch.context() as mp, redirect_stdout(out), redirect_stderr(err):
        mp.chdir(root)
        mp.setenv("npm_config_offline", "true")
        result = main(args)
    assert "SECRET" not in out.getvalue() + err.getvalue()
    assert result == code, (out.getvalue(), err.getvalue())
    return json.loads(out.getvalue()) if "--json" in args else out.getvalue()


LIVE = pytest.mark.skipif(
    not (
        sys.platform.startswith("linux")
        and shutil.which("node")
        and shutil.which("npx")
        and (MODULES / ".bin/vitest").is_file()
        and (MODULES / "typescript").is_dir()
        and subprocess.run(
            [
                "node",
                "-e",
                "process.exit([22,24,26].includes(+process.versions.node.split('.')[0]) ? 0 : 1)",
            ]
        ).returncode
        == 0
    ),
    reason="requires local compiler, Vitest and supported supervised Node",
)


def _write(root, d):
    (root / M).write_text(yaml.safe_dump(d))


def _save(root, report):
    path = root.parent / (root.name + ".json")
    path.write_text(json.dumps(report))
    return ["obligations", M, "--report", str(path), "--json"]


def _lock(root):
    (root / TS).write_text(RED)
    _cli(root, ["plan", "lock", M], 0)
    assert json.loads((root / ".maid/plan-locks/math.lock.json").read_text())[
        "red_evidence"
    ]["red"]
    (root / TS).write_text(BAD)


def _records(report):
    return [
        r for r in report["requirements"] if r["rule"] == "property" and r["required"]
    ]


@LIVE
def test_locked_vitest_maximum_passes_examples_then_fails_and_repairs_all_pairs(
    tmp_path,
):
    d = _project(tmp_path, True)
    art = d["files"]["create"][0]["artifacts"][0]
    contract = art.pop("contract")
    _write(tmp_path, d)
    _lock(tmp_path)
    verify = VERIFY + ["--require-plan-lock", "--require-red-evidence", "--json"]
    before = _cli(tmp_path, verify, 0)
    assert {"behavioral", "implementation", "tests"} <= {
        s["name"] for s in before["stages"] if s["success"]
    }
    art["contract"] = contract
    _write(tmp_path, d)
    (tmp_path / TS).write_text(RED)
    _cli(
        tmp_path,
        ["plan", "revise", M, "--reason", "Approve bounded integer contract"],
        0,
    )
    assert json.loads((tmp_path / ".maid/plan-locks/math.lock.json").read_text())[
        "red_evidence"
    ]["red"]
    (tmp_path / TS).write_text(BAD)
    report = _cli(tmp_path, verify + ["--packet"], 1)
    e = report["semantic_checks"][0]["evidence"]
    assert (e["checked"], e["violating"], e["status"]) == (65536, 256, "failed")
    assert [row["violations"] for row in e["properties"]] == [256, 255, 255]
    assert len(_records(report)) == 3 and all(
        r["status"] == "failed" for r in _records(report)
    )
    packet = json.loads((tmp_path / ".maid/last-failure-packet.json").read_text())
    assert packet["requirements"] == report["requirements"] and not packet.get(
        "counterexamples", {}
    ).get("records")
    (tmp_path / TS).write_text(GOOD)
    fixed = _cli(tmp_path, verify, 0)
    assert fixed["semantic_checks"][0]["evidence"]["passed"] == 65536
    assert all(r["status"] == "satisfied" for r in _records(fixed))


@LIVE
def test_runtime_knockout_and_missing_tool_requirements_block_independently(tmp_path):
    d = _project(tmp_path)
    (tmp_path / TS).write_text(GOOD)
    d["verification"] = dict(require=["runtime", "knockout"])
    _write(tmp_path, d)
    report = _cli(tmp_path, VERIFY + ["--keep-going", "--json"], 1)
    assert {
        r["rule"]: r["status"]
        for r in report["requirements"]
        if r["required"] and r["scope"] == "artifact"
    } == {"property": "satisfied", "coverage": "unsupported", "knockout": "unsupported"}
    del d["verification"]
    _write(tmp_path, d)
    fingerprint = _fixture_identity(tmp_path)
    coverage = _cli(
        tmp_path, VERIFY + ["--artifact-coverage", "--keep-going"] + VIEW, 0
    )
    assert (
        _cli(tmp_path, _save(tmp_path, coverage), 0)["obligations"]["inspection"]
        == "historical-unverified"
    )
    row = next(r for r in coverage["obligations"]["records"] if r["rule"] == "coverage")
    assert not row["required"] and row["status"] == "inconclusive"
    row.update(source="verification", diagnostic="Missing or inconsistent evidence")
    for req in coverage["requirements"]:
        if req["obligation_id"] == row["obligation_id"]:
            req["diagnostic"] = row["diagnostic"]
    _update_report(coverage, fingerprint)
    assert "error" in _cli(tmp_path, _save(tmp_path, coverage), 2)
    oversized = (GOOD + " " * 65536).encode()
    (tmp_path / TS).write_bytes(oversized)
    rejected = _cli(tmp_path, VERIFY + VIEW, 1)
    observation = rejected["obligations"]["semantic_checks"][0]["evidence"]
    assert observation["status"] == "unsupported" and observation["checked"] == 0
    assert (
        observation["source_digest"]
        == "sha256:" + hashlib.sha256(oversized).hexdigest()
    )
    assert observation["execution_digest"] is None
    read = _save(tmp_path, rejected)
    assert (
        _cli(tmp_path, read, 1)["obligations"]["inspection"] == "historical-unverified"
    )
    (tmp_path / TS).write_text(GOOD)
    assert "error" in _cli(tmp_path, read, 2)
    shutil.rmtree(tmp_path / "node_modules/typescript")
    missing = _cli(tmp_path, VERIFY + VIEW, 1)
    assert (
        _cli(tmp_path, _save(tmp_path, missing), 1)["obligations"]["inspection"]
        == "historical-unverified"
    )
    assert {r["status"] for r in _records(missing)} == {"unsupported"}
    missing_observation = missing["obligations"]["semantic_checks"][0]["evidence"]
    assert missing_observation["execution_digest"] is None
    missing_observation.update(status="inconclusive", diagnostic="predicate-overflow")
    for row in missing["obligations"]["records"]:
        if row["rule"] == "property":
            missing["obligations"]["counts"]["unsupported"] -= 1
            missing["obligations"]["counts"]["inconclusive"] += 1
            row.update(
                status="inconclusive", diagnostic="Incomplete or ambiguous evidence"
            )
    for row in _records(missing):
        row.update(status="inconclusive", diagnostic="Incomplete or ambiguous evidence")
    _update_report(missing, _fixture_identity(tmp_path))
    assert "error" in _cli(tmp_path, _save(tmp_path, missing), 2)
    delivery = _cli(tmp_path, VERIFY + ["--delivered", "wrong"] + VIEW, 1)
    assert (
        _cli(tmp_path, _save(tmp_path, delivery), 1)["obligations"]["inspection"]
        == "historical-unverified"
    )
    data = delivery["obligations"]
    record = next(r for r in data["records"] if r["rule"] == "delivery_attestation")
    assert record["status"] == "failed"
    record.update(status="pending", source=None, diagnostic=None)
    data["counts"]["failed"] -= 1
    data["counts"]["pending"] += 1
    _update_report(delivery, _fixture_identity(tmp_path))
    assert "error" in _cli(tmp_path, _save(tmp_path, delivery), 2)


@LIVE
def test_passive_v8_inspection_preserves_mixed_impact_and_rejects_substitution(
    tmp_path,
):
    d = _project(tmp_path)
    (tmp_path / ".gitignore").write_text("node_modules/\n.maid/\n")

    def git(*args):
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=fixture",
                "-c",
                "user.email=dev@example.com",
                *args,
            ],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "Record disposable TypeScript impact baseline")
    d["files"]["create"][0]["artifacts"][0]["contract"]["requires"] = ["a == 42"]
    _write(tmp_path, d)
    marker = tmp_path.parent / (tmp_path.name + ".started")
    bindir = tmp_path.parent / (tmp_path.name + ".tools")
    bindir.mkdir()
    node = bindir / "node"
    node.write_text(
        f'#!/bin/sh\ntouch "{marker}"\nexec "{shutil.which("node")}" "$@"\n'
    )
    node.chmod(0o755)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", str(bindir) + os.pathsep + os.environ["PATH"])
        report = _cli(
            tmp_path, VERIFY + ["--since", "HEAD", "--test-scope", "task"] + VIEW, 1
        )
        saved = report["obligations"]
        assert saved["version"] == 8 and saved["contract_impact"]["full_scope"]
        assert marker.exists()
        marker.unlink()
        assert (
            _cli(tmp_path, _save(tmp_path, report), 1)["obligations"]["inspection"]
            == "historical-unverified"
        )
        assert not marker.exists()
        lib = tmp_path / "node_modules/typescript/lib/lib.es5.d.ts"
        original = lib.read_bytes()
        lib.write_bytes(original + b" ")
        assert "error" in _cli(tmp_path, _save(tmp_path, report), 2)
        assert not marker.exists()
        lib.write_bytes(original)
        saved["semantic_checks"][0]["evidence"]["properties"][0]["violations"] = 0
        body = {k: v for k, v in saved.items() if k != "provenance"}
        saved["provenance"] = hashlib.sha256(
            json.dumps(
                [saved["context_digest"], False, body],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        assert "error" in _cli(tmp_path, _save(tmp_path, report), 2)
    assert not marker.exists()


@LIVE
def test_source_config_runtime_and_negative_resolution_drift_invalidate_reuse(tmp_path):
    from maid_runner.core.typescript_freshness import typescript_evidence_is_current

    _project(tmp_path)
    art = load_manifest(tmp_path / M).files_create[0].artifacts[0]
    plan = prepare_typescript_contract(TS, art)
    e = run_typescript_check(tmp_path, TS, plan, 30, 65536)
    assert typescript_evidence_is_current(tmp_path, TS, plan, e)
    assert not typescript_evidence_is_current(
        tmp_path, TS, plan, replace(e, runtime_version="v26.0.999")
    )
    report = _cli(tmp_path, VERIFY + VIEW, 1)
    saved = report["obligations"]
    fake = saved["semantic_checks"][0]["evidence"]
    fake["compiler_version"] = "5.9.999"
    payload = [
        "ts-nodenext-no-cache-v1",
        TS,
        "maximum",
        ["number", "number"],
        "number",
        fake["input_digests"],
        fake["runtime_version"],
        fake["compiler_version"],
        fake["emit_digest"],
    ]
    fake["execution_digest"] = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(payload, separators=(",", ":")).encode()
        ).hexdigest()
    )
    body = {k: v for k, v in saved.items() if k != "provenance"}
    saved["provenance"] = hashlib.sha256(
        json.dumps(
            [saved["context_digest"], False, body],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    assert "error" in _cli(tmp_path, _save(tmp_path, report), 2)
    assert not typescript_evidence_is_current(
        tmp_path,
        TS,
        plan,
        replace(
            e,
            compiler_version=fake["compiler_version"],
            execution_digest=fake["execution_digest"],
        ),
    )
    for name in (
        TS,
        "tsconfig.json",
        "src/package.json",
        "src/math.js",
        "node_modules/typescript/lib/lib.es5.d.ts",
    ):
        p = tmp_path / name
        contents = p.read_bytes() if p.exists() else None
        p.write_bytes((contents or b"") + b" ")
        assert not typescript_evidence_is_current(tmp_path, TS, plan, e)
        if contents is None:
            p.unlink()
        else:
            p.write_bytes(contents)
    assert typescript_evidence_is_current(tmp_path, TS, plan, e)


@LIVE
def test_throwing_export_cannot_disclose_inputs_in_packets_logs_or_replay(tmp_path):
    _project(tmp_path)
    # The ordinary Vitest command can exercise the same throwing export.
    (tmp_path / TS).write_text(
        GOOD.replace(
            "return Math",
            "if (a===5 || a===42) throw new Error('SECRET'+String(a)); return Math",
        )
    )
    for flags in (
        [],
        ["--summary"],
        ["--json", "--keep-going"],
        ["--summary", "--json"],
    ):
        output = _cli(tmp_path, VERIFY + flags + ["--packet"], 1)
        assert "output withheld" in str(output)
        saved = (tmp_path / ".maid/last-failure-packet.json").read_text()
        assert "SECRET" not in saved and "output withheld" in saved

    (tmp_path / TS).write_text(
        GOOD.replace(
            "return Math",
            "if (a===42) throw new Error('SECRET'+String(a)); return Math",
        )
    )
    report = _cli(tmp_path, VERIFY + ["--json", "--packet"], 1)
    e = report["semantic_checks"][0]["evidence"]
    assert e["status"] == "inconclusive" and all(
        p["first_failure"] is None for p in e["properties"]
    )
    packet = (tmp_path / ".maid/last-failure-packet.json").read_text()
    assert "SECRET" not in packet and not json.loads(packet).get(
        "counterexamples", {}
    ).get("records")
    assert "inconclusive" in _cli(tmp_path, VERIFY + ["--summary"], 1)
    incomplete = _cli(tmp_path, VERIFY + VIEW, 1)
    assert incomplete["obligations"]["semantic_checks"][0]["evidence"][
        "execution_digest"
    ]
    read = _save(tmp_path, incomplete)
    assert (
        _cli(tmp_path, read, 1)["obligations"]["inspection"] == "historical-unverified"
    )
    assert (
        _digest([_fixture_identity(tmp_path), incomplete["requirements"]])
        == incomplete["obligations"]["context_digest"]
    )
    changed = json.loads(json.dumps(incomplete))
    data = changed["obligations"]
    observation = data["semantic_checks"][0]["evidence"]
    assert observation["diagnostic"] == "worker-error"
    observation.update(status="unsupported", diagnostic="unsupported-target")
    for row in data["records"]:
        if row["rule"] == "property":
            data["counts"]["inconclusive"] -= 1
            data["counts"]["unsupported"] += 1
            row.update(status="unsupported", diagnostic="Backend unavailable")
    for row in _records(changed):
        row.update(status="unsupported", diagnostic="Backend unavailable")
    _update_report(changed, _fixture_identity(tmp_path))
    assert "error" in _cli(tmp_path, _save(tmp_path, changed), 2)
    read = _save(tmp_path, incomplete)
    lib = tmp_path / "node_modules/typescript/lib/lib.es5.d.ts"
    lib.write_bytes(lib.read_bytes() + b" ")
    assert "error" in _cli(tmp_path, read, 2)
    # Transplant an actual approved scalar record and recompute its case ID.
    from tools.semantic_parity import python_parity_project
    from maid_runner.core.counterexamples import read_counterexamples

    py = tmp_path.parent / (tmp_path.name + ".python")
    for name, text in python_parity_project("maximum").items():
        p = py / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    (py / "calc.py").write_text("def maximum(a: int,b: int)->int: return -1\n")
    _cli(py, ["plan", "lock", M], 0)
    (py / "calc.py").write_text(python_parity_project("maximum")["calc.py"])
    _cli(py, VERIFY + ["--packet", "--json"], 1)
    record = json.loads((py / ".maid/last-failure-packet.json").read_text())[
        "counterexamples"
    ]["records"][0]
    record.pop("counterexample_id")
    record.update(
        file_path=TS,
        project_id=hashlib.sha256(os.fsencode(tmp_path.resolve())).hexdigest(),
    )
    record["counterexample_id"] = (
        "ce1-"
        + hashlib.sha256(
            json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    moved = dict(
        json.loads(packet),
        counterexamples=dict(total=1, omitted=0, version=1, records=[record]),
    )
    destination = tmp_path / ".maid/last-failure-packet.json"
    destination.write_text(json.dumps(moved))
    assert read_counterexamples(destination)[0].file_path == TS
    marker = tmp_path / "executed"
    (tmp_path / TS).write_text(
        "import fs from 'node:fs'; fs.writeFileSync('executed','x');\n" + GOOD
    )
    assert "error" in _cli(
        tmp_path, ["replay", record["counterexample_id"], "--json"], 2
    )
    assert not marker.exists()

    # A consumer can call the same export from its own unbatched command.
    root = tmp_path / "consumer-project"
    _project(root)
    (root / TS).write_text(
        GOOD.replace(
            "return Math",
            "if (a===42) throw new Error('SECRET'+String(a)); return Math",
        )
    )
    (root / "src/consumer.ts").write_text(
        "export function price(n:number):number{return n+1}"
    )
    (root / "tests/consumer.test.ts").write_text(
        """import { expect, test } from 'vitest'
import { maximum } from '../src/math'
import { price } from '../src/consumer'
test('price', () => { expect(maximum(price(41),10)).toBe(42) })
"""
    )
    consumer = dict(
        schema="2",
        type="feature",
        goal="consumer",
        files=dict(
            create=[
                dict(
                    path="src/consumer.ts",
                    artifacts=[
                        dict(
                            kind="function",
                            name="price",
                            args=[dict(name="n", type="number")],
                            returns="number",
                        )
                    ],
                )
            ],
            read=["tests/consumer.test.ts", TS],
        ),
        validate=["npx vitest run tests/consumer.test.ts --reporter=verbose"],
    )
    (root / "manifests/consumer.manifest.yaml").write_text(yaml.safe_dump(consumer))
    result = _cli(root, VERIFY + ["--keep-going", "--json", "--packet"], 1)
    failed = next(stage for stage in result["stages"] if stage["name"] == "tests")
    assert not failed["success"] and "output withheld" in str(failed)
    output = (root / ".maid/last-failure-packet.json").read_text()
    assert "SECRET" not in output and "output withheld" in output


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _fixture_identity(tmp_path, mixed=False):
    """Compute the identity of our known, fixed fixture inputs independently."""
    from maid_runner.__version__ import __version__

    def file_hash(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    files = {
        name: file_hash(tmp_path / name)
        for name in (M, TS, TEST, "tsconfig.json", "package.json")
    }
    packet = ".maid/last-failure-packet.json"
    if (tmp_path / packet).exists():
        files[packet] = file_hash(tmp_path / packet)
    if mixed:
        for name in ("extra.py", "test_extra.py", "manifests/z.manifest.yaml"):
            files[name] = file_hash(tmp_path / name)
    env = dict(os.environ, npm_config_offline="true")
    for key in (
        "NODE_OPTIONS",
        "PYTEST_ADDOPTS",
        "PYTEST_XDIST_WORKER",
        "PYTEST_XDIST_WORKER_COUNT",
        "SHLVL",
        "_",
        "OLDPWD",
    ):
        env.pop(key, None)
    tool = shutil.which("npx")
    tools = {tool: file_hash(tool)}
    if mixed:
        python = shutil.which("python")
        tools[python] = file_hash(python)
    interpreter = os.path.realpath(sys.executable)
    return _digest(
        [
            __version__,
            sys.version,
            files,
            M,
            files[M],
            env,
            tools,
            [interpreter, file_hash(interpreter), os.path.realpath(sys.prefix)],
        ]
    )


def _update_report(report, fingerprint):
    data = report["obligations"]
    data["context_digest"] = _digest([fingerprint, report["requirements"]])
    data["provenance"] = _digest(
        [
            data["context_digest"],
            report["success"],
            {k: v for k, v in data.items() if k != "provenance"},
        ]
    )


@LIVE
def test_mixed_owner_fail_fast_and_trust_scope_preserve_required_ids(tmp_path):
    d = _project(tmp_path, snapshot=True)
    d["assumptions"] = [
        dict(id="gateway", dependency="Price", guarantee="integer", evidence="mocked")
    ]
    d["files"]["create"][0]["artifacts"][0]["assumption_ids"] = ["gateway"]
    _write(tmp_path, d)
    (tmp_path / "extra.py").write_text("def identity(x: int) -> int: return x\n")
    (tmp_path / "test_extra.py").write_text(
        "from extra import identity\ndef test_id(): assert identity(1)==1\n"
    )
    art = dict(
        kind="function",
        name="identity",
        args=[dict(name="x", type="int")],
        returns="int",
        contract=dict(
            domains=dict(x=dict(min=0, max=1)),
            ensures=[dict(id="same", expression="result == x")],
        ),
    )
    other = dict(
        schema="2",
        type="feature",
        goal="identity",
        files=dict(
            create=[dict(path="extra.py", artifacts=[art])], read=["test_extra.py"]
        ),
        validate=["python -m pytest -q test_extra.py"],
    )
    (tmp_path / "manifests/z.manifest.yaml").write_text(yaml.safe_dump(other))
    report = _cli(tmp_path, VERIFY + ["--fail-fast", "--json"], 1)
    rows = _records(report)
    assert {r["status"] for r in rows if r["manifest"] != M} == {"pending"}
    linked = set(report["trust_boundaries"]["declarations"][0]["obligation_ids"])
    assert {r["obligation_id"] for r in rows if r["manifest"] == M} <= linked
    assert not linked.intersection(
        r["obligation_id"] for r in rows if r["manifest"] != M
    )
    both = _cli(tmp_path, VERIFY + ["--keep-going"] + VIEW, 1)
    assert {c["manifest_path"] for c in both["obligations"]["semantic_checks"]} == {
        M,
        "manifests/z.manifest.yaml",
    }
    fingerprint = _fixture_identity(tmp_path, mixed=True)
    assert (
        _digest([fingerprint, both["requirements"]])
        == both["obligations"]["context_digest"]
    )
    assert (
        _cli(tmp_path, _save(tmp_path, both), 1)["obligations"]["inspection"]
        == "historical-unverified"
    )
    report = both["obligations"]
    removed = report["semantic_checks"].pop(0)
    assert removed["manifest_path"] == M
    for row in report["records"]:
        if row["obligation_id"] in removed["obligation_ids"]:
            report["counts"][row["status"]] -= 1
            report["counts"]["pending"] += 1
            row.update(status="pending", source=None, diagnostic=None)
    for row in both["requirements"]:
        if row["obligation_id"] in removed["obligation_ids"]:
            row.update(status="pending", diagnostic=None)
    _update_report(both, fingerprint)
    assert "error" in _cli(tmp_path, _save(tmp_path, both), 2)
    # Owner requirements can activate a Python producer even without
    # a run-wide flag. Reaching tests proves those producers ran.
    peer = tmp_path / "manifests/z.manifest.yaml"
    other["verification"] = {"require": ["runtime", "knockout"]}
    peer.write_text(yaml.safe_dump(other))
    implicit = _cli(tmp_path, VERIFY + ["--keep-going"] + VIEW, 1)
    assert (
        _cli(tmp_path, _save(tmp_path, implicit), 1)["obligations"]["inspection"]
        == "historical-unverified"
    )
    implicit_fingerprint = _fixture_identity(tmp_path, mixed=True)
    assert (
        _digest([implicit_fingerprint, implicit["requirements"]])
        == implicit["obligations"]["context_digest"]
    )
    for rule in ("coverage", "knockout"):
        altered = json.loads(json.dumps(implicit))
        target = next(
            r
            for r in altered["requirements"]
            if r["manifest"] == "manifests/z.manifest.yaml" and r["rule"] == rule
        )
        assert target["required"] and target["status"] == "satisfied"
        target.update(status="pending", diagnostic=None)
        _update_report(altered, implicit_fingerprint)
        assert "error" in _cli(tmp_path, _save(tmp_path, altered), 2)
    del other["verification"]
    peer.write_text(yaml.safe_dump(other))
    (tmp_path / TS).write_text(GOOD)
    assert _cli(tmp_path, VERIFY + ["--json"], 0)["success"]
    lib = tmp_path / "node_modules/typescript/lib/lib.es5.d.ts"
    size = lib.stat().st_size
    (tmp_path / "extra.py").write_text(
        """def identity(x: int) -> int:
    if x == 0:
        with open('node_modules/typescript/lib/lib.es5.d.ts', 'ab') as f:
            f.write(b' ')
    return x
"""
    )
    stale = _cli(tmp_path, VERIFY + ["--keep-going", "--json"], 1)
    assert lib.stat().st_size == size + 1
    assert {r["status"] for r in _records(stale) if r["manifest"] == M} == {
        "inconclusive"
    }
    (tmp_path / "test_extra.py").write_text(
        "from extra import identity\ndef test_id(): assert identity(1)==9, 'PYTHON_DIAGNOSTIC'\n"
    )
    output = _cli(tmp_path, VERIFY + ["--json", "--keep-going"], 1)
    assert "PYTHON_DIAGNOSTIC" in json.dumps(output)


def test_legacy_python_and_nonsemantic_projects_never_start_new_workers(tmp_path):
    from maid_runner.core.typescript_freshness import typescript_evidence_is_current

    assert not typescript_evidence_is_current(tmp_path, TS, None, None)
    (tmp_path / "manifests").mkdir()
    (tmp_path / "a.py").write_text("def f(x: int) -> int: return x+1\n")
    (tmp_path / "test_a.py").write_text(
        "from a import f\ndef test_one(): assert f(4)==5\n"
    )
    d = dict(
        schema="2",
        type="feature",
        goal="one",
        files=dict(
            create=[
                dict(
                    path="a.py",
                    artifacts=[
                        dict(
                            kind="function",
                            name="f",
                            args=[dict(name="x", type="int")],
                            returns="int",
                        )
                    ],
                )
            ],
            read=["test_a.py"],
        ),
        validate=["python -m pytest -q test_a.py"],
    )
    _write(tmp_path, d)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    node = bindir / "node"
    node.write_text("#!/bin/sh\ntouch unexpected\nexit 1\n")
    node.chmod(0o755)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", str(bindir) + os.pathsep + os.environ["PATH"])
        assert _cli(tmp_path, VERIFY + VIEW, 0)["obligations"]["version"] == 1
    assert not (tmp_path / "unexpected").exists()


@LIVE
def test_coherent_rewritten_history_cannot_replace_fresh_execution(tmp_path):
    _project(tmp_path)
    failed = _cli(tmp_path, VERIFY + VIEW, 1)
    assert failed["obligations"]["semantic_checks"][0]["evidence"]["violating"] == 2
    # Produce a coherent alternative history with all counts, rows, and
    # checksums regenerated, without changing any program bytes.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "maid_runner.core.typescript_evidence.run_typescript_cases",
            lambda root, program, cases, *limits: tuple(max(*c) for c in cases),
        )
        rewritten = _cli(tmp_path, VERIFY + VIEW, 0)
    assert rewritten["obligations"]["semantic_checks"][0]["evidence"]["violating"] == 0
    read = _save(tmp_path, rewritten)
    assert (
        _cli(tmp_path, read, 0)["obligations"]["inspection"] == "historical-unverified"
    )
    assert "historical-unverified" in _cli(tmp_path, read[:-1], 0)
    for original, scope, rule in (
        (failed, "command", "implementation"),
        (rewritten, "command", "implementation"),
        (rewritten, "stage", "coherence"),
    ):
        altered = json.loads(json.dumps(original))
        saved = altered["obligations"]
        record = next(
            r for r in saved["records"] if r["scope"] == scope and r["rule"] == rule
        )
        assert record["status"] == "satisfied"
        record.update(status="failed", diagnostic="Check failed")
        saved["counts"]["satisfied"] -= 1
        saved["counts"]["failed"] += 1
        body = {k: v for k, v in saved.items() if k != "provenance"}
        saved["provenance"] = hashlib.sha256(
            json.dumps(
                [saved["context_digest"], original["success"], body],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        assert "error" in _cli(tmp_path, _save(tmp_path, altered), 2)
    fingerprint = _fixture_identity(tmp_path)
    digest = _digest
    inconsistent = json.loads(json.dumps(rewritten))
    inconsistent["success"] = False
    _update_report(inconsistent, fingerprint)
    assert "error" in _cli(tmp_path, _save(tmp_path, inconsistent), 2)
    assert (
        digest([fingerprint, failed["requirements"]])
        == failed["obligations"]["context_digest"]
    )
    continued = _cli(tmp_path, VERIFY + ["--worktree-scope", "--keep-going"] + VIEW, 1)
    assert (
        _cli(tmp_path, _save(tmp_path, continued), 1)["obligations"]["inspection"]
        == "historical-unverified"
    )
    data = continued["obligations"]
    assert any(
        r["rule"] == "worktree_scope" and r["status"] == "failed"
        for r in data["records"]
    )
    assert data["semantic_checks"]
    data["semantic_checks"] = []
    for row in data["records"]:
        if row["rule"] == "property":
            data["counts"][row["status"]] -= 1
            data["counts"]["pending"] += 1
            row.update(status="pending", source=None, diagnostic=None)
    for row in _records(continued):
        row.update(status="pending", diagnostic=None)
    _update_report(continued, fingerprint)
    assert "error" in _cli(tmp_path, _save(tmp_path, continued), 2)
    for rule, status, diagnostic in (
        ("coherence", "pending", None),
        ("file_tracking", "pending", None),
        ("coherence", "skipped", "Stage skipped"),
        ("schema", "failed", "Check failed"),
        ("tests", "pending", None),
    ):
        altered = json.loads(json.dumps(failed))
        saved = altered["obligations"]
        record = next(
            r for r in saved["records"] if r["scope"] == "stage" and r["rule"] == rule
        )
        assert record["status"] == "satisfied"
        record.update(status=status, diagnostic=diagnostic)
        if status == "pending":
            record["source"] = None
        for row in altered["requirements"]:
            if row["obligation_id"] == record["obligation_id"]:
                row.update(status=status, diagnostic=diagnostic)
        saved["counts"]["satisfied"] -= 1
        saved["counts"][status] += 1
        saved["context_digest"] = digest([fingerprint, altered["requirements"]])
        saved["provenance"] = digest(
            [
                saved["context_digest"],
                False,
                {k: v for k, v in saved.items() if k != "provenance"},
            ]
        )
        assert "error" in _cli(tmp_path, _save(tmp_path, altered), 2)
    deep = _cli(tmp_path, VERIFY + ["--profile", "deep", "--keep-going"] + VIEW, 1)
    assert (
        _cli(tmp_path, _save(tmp_path, deep), 1)["obligations"]["inspection"]
        == "historical-unverified"
    )
    for rule in ("coverage", "knockout"):
        for status, diagnostic in (
            ("pending", None),
            ("satisfied", None),
            ("failed", "Check failed"),
        ):
            altered = json.loads(json.dumps(deep))
            saved = altered["obligations"]
            record = next(
                r
                for r in saved["records"]
                if r["rule"] == rule and r["scope"] == "artifact"
            )
            assert record["status"] == "inconclusive"
            saved["counts"]["inconclusive"] -= 1
            saved["counts"][status] += 1
            record.update(status=status, diagnostic=diagnostic)
            if status == "pending":
                record["source"] = None
            for row in altered["requirements"]:
                if row["obligation_id"] == record["obligation_id"]:
                    row.update(status=status, diagnostic=diagnostic)
            _update_report(altered, fingerprint)
            assert "error" in _cli(tmp_path, _save(tmp_path, altered), 2)
    for mutation in (
        dict(profile=False),
        dict(explicit=["knockout", "knockout"]),
        dict(explicit=["knockout"]),
        dict(selected=[]),
        dict(profile="deep"),
        dict(source="knockout"),
        dict(diagnostic="Check failed"),
    ):
        altered = json.loads(json.dumps(rewritten))
        saved = altered["obligations"]
        if "source" in mutation or "diagnostic" in mutation:
            command = next(r for r in saved["records"] if r["scope"] == "command")
            assert command["status"] == "satisfied"
            command.update(mutation)
        else:
            saved["policy"].update(mutation)
        body = {k: v for k, v in saved.items() if k != "provenance"}
        saved["provenance"] = hashlib.sha256(
            json.dumps(
                [saved["context_digest"], True, body],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        assert "error" in _cli(tmp_path, _save(tmp_path, altered), 2)
    assert (
        _cli(tmp_path, VERIFY + VIEW, 1)["obligations"]["semantic_checks"][0][
            "evidence"
        ]["violating"]
        == 2
    )
