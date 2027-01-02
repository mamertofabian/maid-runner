"""Exercise the real Node process and the request/response file boundary."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from dataclasses import replace
import pytest

from .test_resolve_typescript_programs import (
    LIVE,
    TS,
    GOOD,
    BAD,
    _project,
    _resolve,
    _supported,
)

WORKER = Path(__file__).resolve().parents[2] / "maid_runner/core/ts_semantic_worker.cjs"
MAX = 2**53 - 1


def _raw(root, body, rows, corrupt=False, **override):
    request = root / "input.json"
    response = root / "output.json"
    response.unlink(missing_ok=True)
    source = "export function run(a) {" + body + "}"
    packet = dict(
        version=1,
        nonce="a" * 32,
        digest="sha256:" + "1" * 64,
        count=len(rows),
        rows=rows,
        source=source,
        emit="sha256:" + hashlib.sha256(source.encode()).hexdigest(),
        name="run",
        params=["number"],
        result="number",
    )
    packet.update(override)
    raw = json.dumps(packet, separators=(",", ":"), ensure_ascii=False).encode()
    request.write_bytes(raw.replace("�".encode(), b"\xff") if corrupt else raw)
    p = subprocess.run(
        [
            "node",
            "--no-warnings",
            "--experimental-vm-modules",
            str(WORKER),
            str(request),
            str(response),
        ],
        cwd=root,
        capture_output=True,
        timeout=15,
    )
    assert b"SECRET" not in p.stderr + p.stdout
    if p.returncode:
        assert not response.exists()
        return None
    return json.loads(response.read_text())["rows"]


@LIVE
def test_named_exports_match_native_esm_without_namespace_receiver(tmp_path):
    from maid_runner.core.typescript_worker import run_typescript_cases

    _project(tmp_path)
    program = _resolve(tmp_path)
    cases = ((1, 2), (-2, -1), (0, 0), (MAX, -MAX))
    (tmp_path / "native.mjs").write_bytes(program.emitted_js)
    native = subprocess.check_output(
        [
            "node",
            "--input-type=module",
            "-e",
            f"import {{maximum}} from './native.mjs'; console.log(JSON.stringify({json.dumps(cases)}.map(args=>maximum(...args))))",
        ],
        cwd=tmp_path,
    )
    assert (
        run_typescript_cases(tmp_path, program, cases, 20, 65536)
        == tuple(json.loads(native))
        == (2, -1, 0, MAX)
    )
    assert _raw(
        tmp_path, "return this === undefined ? a : 0;", [[0, [["i", "1"]]]]
    ) == [[0, ["i", "1"]]]
    for altered in (
        replace(program, emitted_js=b"export function maximum(){return 0;}"),
        replace(program, execution_digest="stale"),
    ):
        with pytest.raises(ValueError):
            run_typescript_cases(tmp_path, altered, cases, 20, 65536)


@LIVE
def test_case_isolation_survives_worker_recycling_and_mutation(tmp_path):
    rows = [[i, [["i", str(i)]]] for i in range(1025)]
    assert _raw(
        tmp_path,
        "const n=globalThis.n || Object.prototype.dirty || 0; globalThis.n=1;Object.prototype.dirty=1;Math.max=()=>0;return a+n;",
        rows,
    ) == [[i, ["i", str(i)]] for i in range(1025)]


@LIVE
def test_tagged_values_reject_coercion_and_unsafe_numbers_before_serialization(
    tmp_path,
):
    from maid_runner.core.typescript_worker import run_typescript_cases

    _project(tmp_path)
    program = _resolve(tmp_path)
    for args in ((True, 1), (2**53, 0), (0, -0.0), (0,), (float("nan"), 1)):
        with pytest.raises(ValueError):
            run_typescript_cases(tmp_path, program, (args,), 10, 65536)
    with pytest.raises(ValueError):
        run_typescript_cases(tmp_path, program, ((0, 0),) * 65537, 10, 65536)
    from maid_runner.core.typescript_program import resolve_typescript_program
    from maid_runner.core.typescript_contract import prepare_typescript_contract
    from maid_runner.core.types import ArgSpec, SemanticContract, Postcondition
    from .test_resolve_typescript_programs import _plan

    (tmp_path / TS).write_text(
        "export function maximum(flag:boolean):boolean{return !flag}"
    )
    a = replace(
        _plan().artifact,
        args=(ArgSpec("flag", "boolean"),),
        returns="boolean",
        contract=SemanticContract((), (), (Postcondition("flip", "result != flag"),)),
    )
    bool_program = resolve_typescript_program(
        tmp_path, TS, prepare_typescript_contract(TS, a), 15, 65536
    )
    yes, no = run_typescript_cases(
        tmp_path, bool_program, ((False,), (True,)), 10, 65536
    )
    assert yes is True and no is False
    for expr in (
        "-0",
        "2**53",
        "0.1",
        "NaN",
        "Infinity",
        "true",
        "undefined",
        "null",
        "1n",
        "Promise.resolve(a)",
        "({valueOf(){return 1}})",
    ):
        assert _raw(tmp_path, f"return {expr};", [[0, [["i", "0"]]]]) is None
    assert _raw(tmp_path, "/* � */return a;", [[0, [["i", "1"]]]], corrupt=True) is None
    for identity in ({"nonce": ["a" * 32]}, {"digest": ["sha256:" + "1" * 64]}):
        assert _raw(tmp_path, "return a;", [[0, [["i", "1"]]]], **identity) is None
    for wire in (["1"], True, 1, "-0", "+1", "01", "1e1", "9007199254740992", "1.0"):
        assert _raw(tmp_path, "return a;", [[0, [["i", wire]]]]) is None


def _peer(root, mp):
    # Put a controllable executable at the runtime boundary. Delegate compiler work
    # unchanged, and exercise the receiver with deliberately malformed responses.
    exe = root / "node"
    exe.write_text(
        '#!/bin/sh\ncase "$*" in *ts_semantic_compiler.cjs*|*typescript/bin/tsc*) exec '
        + shutil.which("node")
        + ' "$@";; esac\nexec '
        + shutil.which("node")
        + ' peer.cjs "$@"\n'
    )
    exe.chmod(0o755)
    mp.setenv("PATH", str(root) + os.pathsep + os.environ["PATH"])
    return _resolve(root)


@LIVE
def test_protocol_rejects_wrong_identity_order_lengths_and_invalid_termination(
    tmp_path,
):
    from maid_runner.core.typescript_worker import run_typescript_cases

    _project(tmp_path)
    with pytest.MonkeyPatch.context() as mp:
        program = _peer(tmp_path, mp)

        def invoke(change):
            (tmp_path / "peer.cjs").write_text(
                """const fs=require('node:fs'); const [input,output]=process.argv.slice(-2);
const {version,nonce,digest,count}=JSON.parse(fs.readFileSync(input));
const p={version,nonce,digest,count,rows:[[0,['i','1']],[1,['i','2']]]};
let suffix='';let prefix='';let duplicate=false;
"""
                + change
                + ";fs.writeFileSync(output,prefix+(duplicate?'{'+JSON.stringify('count')+':3,'+JSON.stringify(p).slice(1):JSON.stringify(p))+suffix);"
            )
            return run_typescript_cases(tmp_path, program, ((0, 1), (1, 2)), 20, 65536)

        assert invoke("") == (1, 2)
        for change in (
            "duplicate=true",
            "prefix=' ';suffix='x'",
            "suffix='\\n'",
            "prefix='{';suffix='}'",
            "p.rows[0][0]=false",
            "p.rows[1][1][1]='9007199254740992'",
            "p.nonce='other'",
            "p.digest='bad'",
            "p.version=0",
            "p.rows.reverse()",
            "p.rows.pop()",
            "p.rows[1][0]=0",
            "p.count=3",
            "p.rows[0][1][1]='01'",
            "p.rows[0][1]=['b',true]",
            "suffix='{}'",
            "process.exitCode=2",
            "process.exit(0)",
            "suffix='x'.repeat(9000000)",
        ):
            with pytest.raises((OSError, ValueError)):
                invoke(change)


@LIVE
def test_deadline_memory_flood_and_descendant_cleanup_block_partial_success(tmp_path):
    from maid_runner.core.typescript_worker import run_typescript_cases

    _project(tmp_path)
    with pytest.MonkeyPatch.context() as mp:
        program = _peer(tmp_path, mp)
        for body in (
            """const fs=require('node:fs');const [input,output]=process.argv.slice(-2);
const {version,nonce,digest,count}=JSON.parse(fs.readFileSync(input));
fs.writeFileSync(output,JSON.stringify({version,nonce,digest,count,rows:[[0,['i','1']]]}));
process.stdout.write('SECRET'.repeat(128));process.stderr.write('SECRET'.repeat(128));""",
            "const c=require('child_process').spawn(process.execPath,['-e','setInterval(()=>{},5000)']); require('fs').writeFileSync('pid',String(c.pid));setInterval(()=>{},5000);",
        ):
            (tmp_path / "peer.cjs").write_text(body)
            with pytest.raises(OSError) as ex:
                run_typescript_cases(tmp_path, program, ((0, 1),), 1.5, 1024)
            assert "SECRET" not in str(ex.value)
        assert not Path("/proc", (tmp_path / "pid").read_text()).exists()
    assert _raw(tmp_path, "throw Error('SECRET');", [[0, [["i", "1"]]]]) is None


def test_missing_runtime_flags_preloads_and_context_dependence_are_unsupported(
    tmp_path,
):
    from maid_runner.core.typescript_worker import run_typescript_cases
    from maid_runner.core.typescript_program import TypeScriptProgram

    with pytest.MonkeyPatch.context() as mp:
        if _supported():
            _project(tmp_path)
            program = _resolve(tmp_path)
            for expr in ("import.meta.url.length", "this.x", "Date.now()"):
                (tmp_path / TS).write_text(GOOD.replace("Math.max(a,b)", expr))
                with pytest.raises((RuntimeError, ValueError, OSError)):
                    _resolve(tmp_path)
            (tmp_path / TS).write_text(GOOD)
            mp.setenv("NODE_OPTIONS", "--require ./preload.cjs")
            with pytest.raises(RuntimeError):
                run_typescript_cases(tmp_path, program, ((0, 0),), 10, 65536)
        else:
            program = TypeScriptProgram(
                TS,
                "maximum",
                "",
                b"",
                "",
                "",
                "",
                "",
                (),
                "",
                ("number", "number"),
                "number",
            )
        mp.delenv("NODE_OPTIONS", raising=False)
        mp.setenv("PATH", "")
        with pytest.raises(RuntimeError):
            run_typescript_cases(tmp_path, program, ((0, 0),), 10, 65536)


@LIVE
def test_full_maximum_batch_preserves_all_ordered_results(tmp_path):
    from maid_runner.core.typescript_worker import run_typescript_cases

    _project(tmp_path, BAD)
    program = _resolve(tmp_path)
    cases = tuple((a, b) for a in range(256) for b in range(256))
    results = run_typescript_cases(tmp_path, program, cases, 30, 65536)
    assert len(results) == 65536 and results == tuple(
        0 if a == 42 else max(a, b) for a, b in cases
    )
    assert sum(v != max(*args) for v, args in zip(results, cases, strict=True)) == 256
