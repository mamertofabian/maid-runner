"""Real compiler builds and execution identity under the restricted ESM profile."""

from dataclasses import replace
import hashlib
import os
import subprocess
import json
from pathlib import Path
import shutil
import sys
import pytest

from maid_runner.core.types import (
    ArtifactKind,
    ArtifactSpec,
    ArgSpec,
    IntegerDomain,
    Postcondition,
    SemanticContract,
)
from maid_runner.core.typescript_contract import prepare_typescript_contract

TS = "src/math.ts"
GOOD = "export function maximum(a: number, b: number): number { return Math.max(a,b); }"
BAD = GOOD.replace("Math.max(a,b)", "a !== 42 ? Math.max(a,b) : 0")
COMPILER = Path(__file__).resolve().parents[2] / "node_modules/typescript"


def _supported():
    if (
        not sys.platform.startswith("linux")
        or not COMPILER.is_dir()
        or not shutil.which("node")
    ):
        return False
    return (
        subprocess.run(
            [
                "node",
                "-e",
                "process.exit([22,24,26].includes(+process.versions.node.split('.')[0]) ? 0 : 1)",
            ]
        ).returncode
        == 0
    )


LIVE = pytest.mark.skipif(
    not _supported(), reason="requires local TypeScript and Linux Node supervision"
)


def _project(root, source=GOOD):
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / TS).write_text(source)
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
    shutil.copytree(COMPILER, root / "node_modules/typescript")


def _plan():
    rules = tuple(
        Postcondition(k, e)
        for k, e in [
            ("lower-a", "result >= a"),
            ("lower-b", "result >= b"),
            ("member", "result == a or result == b"),
        ]
    )
    c = SemanticContract(tuple(IntegerDomain(k, 0, 255) for k in "ab"), (), rules)
    return prepare_typescript_contract(
        TS,
        ArtifactSpec(
            ArtifactKind.FUNCTION,
            "maximum",
            args=tuple(ArgSpec(k, "number") for k in "ab"),
            returns="number",
            contract=c,
        ),
    )


def _resolve(root, timeout=15):
    from maid_runner.core.typescript_program import resolve_typescript_program

    return resolve_typescript_program(root, TS, _plan(), timeout, 65536)


@LIVE
def test_native_build_and_isolated_emit_agree_on_entry_bytes_and_identity(tmp_path):
    from maid_runner.core.typescript_program import TypeScriptProgram

    _project(tmp_path)
    program = _resolve(tmp_path)
    assert isinstance(program, TypeScriptProgram)
    assert (
        program.file_path,
        program.export_name,
        program.parameter_types,
        program.return_type,
    ) == (TS, "maximum", ("number", "number"), "number")
    assert (
        program.runtime_version
        == subprocess.check_output([program.runtime_path, "-v"], text=True).strip()
    )
    assert (
        program.compiler_version
        == json.loads((COMPILER / "package.json").read_text())["version"]
    )
    assert program == _resolve(tmp_path)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", os.environ["PATH"] + ":/nonexistent")
        assert program.execution_digest != _resolve(tmp_path).execution_digest
    inputs = dict(program.input_digests)
    for name in (
        TS,
        "tsconfig.json",
        "package.json",
        "node_modules/typescript/lib/typescript.js",
        "node_modules/typescript/lib/lib.es5.d.ts",
    ):
        assert (
            inputs[name]
            == "sha256:" + hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
        )
    for name in ("src/math.js", "src/package.json", "src/tsconfig.json"):
        assert inputs[name] == "absent"
    assert program.input_digests == tuple(sorted(program.input_digests))
    assert (
        program.execution_digest
        and program.source_digest
        == "sha256:" + hashlib.sha256(GOOD.encode()).hexdigest()
    )
    tsc = tmp_path / "node_modules/typescript/lib/_tsc.js"
    before = tsc.read_bytes()
    tsc.write_bytes(
        b"if (require('node:module').getCompileCacheDir?.() || process.env.NODE_DISABLE_COMPILE_CACHE!=='1') process.exit(13);\n"
        + before
    )
    assert _resolve(tmp_path).emitted_js == program.emitted_js
    tsc.unlink()
    with pytest.raises(RuntimeError):
        _resolve(tmp_path)
    tsc.write_text(
        """const fs=require('node:fs');const out=process.argv[process.argv.indexOf('--outDir')+1];
fs.mkdirSync(out,{recursive:true});fs.writeFileSync(out+'/math.js','export const unexpected=1');"""
    )
    with pytest.raises((ValueError, OSError, RuntimeError)):
        _resolve(tmp_path)
    tsc.write_bytes(before)
    assert not (tmp_path / "src/math.js").exists()
    subprocess.run(
        [
            program.runtime_path,
            "node_modules/typescript/bin/tsc",
            "-p",
            "tsconfig.json",
        ],
        cwd=tmp_path,
        check=True,
    )
    assert (tmp_path / "src/math.js").read_bytes() == program.emitted_js
    assert (
        program.emit_digest
        == "sha256:" + hashlib.sha256(program.emitted_js).hexdigest()
    )


@LIVE
def test_compiler_rejects_mismatched_exports_and_nonprimitive_signatures(tmp_path):
    _project(tmp_path)
    from maid_runner.core.typescript_program import resolve_typescript_program

    art = _plan().artifact
    contract = SemanticContract(
        (IntegerDomain("this", 0, 2), IntegerDomain("b", 0, 2)),
        (),
        (Postcondition("lower", "result >= b"),),
    )
    shifted = replace(
        art, args=(ArgSpec("this", "number"), ArgSpec("b", "number")), contract=contract
    )
    (tmp_path / TS).write_text(
        "export function maximum(this: number,b: number): number { return b; }"
    )
    with pytest.raises((ValueError, RuntimeError)):
        resolve_typescript_program(
            tmp_path, TS, prepare_typescript_contract(TS, shifted), 10, 65536
        )
    for source in (
        GOOD.replace("export ", ""),
        GOOD.replace("a: number", "x: number").replace("a,b", "x,b"),
        GOOD.replace("a: number", "a: any"),
        GOOD.replace("a: number", "a: number | string"),
        GOOD.replace("): number", ")"),
        GOOD.replace("maximum(", "maximum<T>("),
        GOOD.replace("function", "async function"),
        GOOD.replace("b: number", "b: number=1"),
        GOOD.replace("export", "export default"),
        "export function maximum(a: number,b:number):number; " + GOOD,
        GOOD.replace("Math.max(a,b)", "true"),
    ):
        (tmp_path / TS).write_text(source)
        with pytest.raises((OSError, RuntimeError, ValueError)):
            _resolve(tmp_path)


@LIVE
def test_imports_reexports_transforms_and_ambiguous_package_scopes_are_rejected(
    tmp_path,
):
    _project(tmp_path)
    package = tmp_path / "package.json"
    for invalid in (
        rb'{"t\u0079pe":"module"}',
        rb'{"type":"m\u006fdule"}',
        '{"type":"module"}'.encode("utf-16"),
        b'{"type":"module","bad":NaN}',
    ):
        package.write_bytes(invalid)
        with pytest.raises((ValueError, RuntimeError)):
            _resolve(tmp_path)
    package.write_text('{"type":"module"}')
    for bad in (
        "Math.random()",
        "globalThis.Math.max(a,b)",
        "+(import.meta.url)",
        "Math['max'](a,b)",
    ):
        (tmp_path / TS).write_text(GOOD.replace("Math.max(a,b)", bad))
        with pytest.raises((ValueError, RuntimeError, OSError)):
            _resolve(tmp_path)
    for pre in (
        "import './other.js';",
        "export * from './other.js';",
        "void import('./other.js');",
        "declare function require(n:string):void; require('fs');",
    ):
        (tmp_path / TS).write_text(pre + GOOD)
        with pytest.raises((ValueError, RuntimeError, OSError)):
            _resolve(tmp_path)
    (tmp_path / TS).write_text(GOOD)
    config = tmp_path / "tsconfig.json"
    orig = config.read_text()
    for setting in (
        {"paths": {"*": ["./src/*"]}},
        {"noEmit": True},
        {"plugins": [{"name": "example"}]},
    ):
        data = json.loads(orig)
        data["compilerOptions"].update(setting)
        config.write_text(json.dumps(data))
        with pytest.raises((ValueError, RuntimeError, OSError)):
            _resolve(tmp_path)
    config.write_text(orig)
    # A compiler transformation could inject imports on all three emission paths.
    compiler = tmp_path / "node_modules/typescript/lib/typescript.js"
    original = compiler.read_bytes()
    injected = "import './helper.js';export function maximum(a,b){return Math.max(a,b)}"
    with compiler.open("a") as f:
        f.write(
            """
const baseTS=module.exports;
module.exports={...baseTS,createProgram(...args) {
  const p=baseTS.createProgram(...args);
  p.emit=(_,write)=>{ write(require('node:path').resolve('src/math.js'),INJECT);return {emitSkipped:false,diagnostics:[]}; };
  return p;
},transpileModule(){return {outputText:INJECT, diagnostics:[]}}};
""".replace(
                "INJECT", json.dumps(injected)
            )
        )
    tsc = compiler.parent / "_tsc.js"
    native = tsc.read_bytes()
    tsc.write_text(
        """const fs=require('node:fs');const out=process.argv[process.argv.indexOf('--outDir')+1];
fs.mkdirSync(out,{recursive:true});fs.writeFileSync(out+'/math.js',INJECT);""".replace(
            "INJECT", json.dumps(injected)
        )
    )
    with pytest.raises(RuntimeError):
        _resolve(tmp_path)
    tsc.write_bytes(native)
    compiler.write_bytes(original)
    (tmp_path / "src/package.json").write_text('{"type":"commonjs"}')
    with pytest.raises(RuntimeError):
        _resolve(tmp_path)


def test_local_compiler_is_required_and_stale_output_cannot_shadow_source(tmp_path):
    from maid_runner.core.typescript_program import resolve_typescript_program

    if (
        not COMPILER.is_dir()
        or not shutil.which("node")
        or not sys.platform.startswith("linux")
    ):
        with pytest.raises(RuntimeError):
            resolve_typescript_program(tmp_path, TS, _plan(), 10, 65536)
        return
    _project(tmp_path)
    (tmp_path / "src/math.js").write_text("export function maximum(){return 0}")
    with pytest.raises(RuntimeError):
        _resolve(tmp_path)
    (tmp_path / "src/math.js").unlink()
    pkg = tmp_path / "node_modules/typescript/package.json"
    original = json.loads(pkg.read_text())
    (pkg.parent / "other.cjs").write_text("throw Error('wrong compiler')")
    for change in (
        {"main": "./other.cjs"},
        {"bin": {"tsc": "./other.cjs"}},
        {"exports": "./other.cjs"},
    ):
        pkg.write_text(json.dumps({**original, **change}))
        with pytest.raises(RuntimeError):
            _resolve(tmp_path)
    pkg.write_text(json.dumps(original))
    (tmp_path / "node_modules").rename(tmp_path / "hidden")
    with pytest.raises(RuntimeError):
        _resolve(tmp_path)


@LIVE
def test_same_size_source_config_and_resolution_changes_invalidate_programs(tmp_path):
    _project(tmp_path)
    from maid_runner.core.typescript_program import resolve_typescript_program

    original = _resolve(tmp_path)
    art = _plan().artifact
    contracted = prepare_typescript_contract(
        TS, replace(art, contract=replace(art.contract, requires=("a >= b",)))
    )
    assert (
        resolve_typescript_program(tmp_path, TS, contracted, 15, 65536).execution_digest
        != original.execution_digest
    )
    lib = tmp_path / "node_modules/typescript/lib/lib.es5.d.ts"
    before = lib.read_bytes()
    lib.write_bytes(before + b"\n")
    assert _resolve(tmp_path).execution_digest != original.execution_digest
    lib.write_bytes(before)
    (tmp_path / TS).write_text(GOOD.replace("max(", "min("))
    changed = _resolve(tmp_path)
    assert (
        original.execution_digest != changed.execution_digest
        and original.emit_digest != changed.emit_digest
    )
    (tmp_path / "tsconfig.json").write_text(
        (tmp_path / "tsconfig.json").read_text() + " "
    )
    assert _resolve(tmp_path).execution_digest != changed.execution_digest
    base = tmp_path / "base.json"
    base.write_text('{"compilerOptions":{"strict":true}}')
    config = tmp_path / "tsconfig.json"
    options = json.loads(config.read_text())
    options["extends"] = "./base.json"
    config.write_text(json.dumps(options))
    extended = _resolve(tmp_path)
    base.write_text(base.read_text() + " ")
    assert _resolve(tmp_path).execution_digest != extended.execution_digest
    for sub in ("lib", "bin"):
        boundary = tmp_path / f"node_modules/typescript/{sub}/package.json"
        boundary.write_text('{"type":"commonjs"}')
        with pytest.raises(RuntimeError):
            _resolve(tmp_path)
        boundary.unlink()
    (tmp_path / "link.ts").hardlink_to(tmp_path / TS)
    with pytest.raises(RuntimeError):
        _resolve(tmp_path)


@LIVE
def test_compiler_timeout_output_limits_and_preloads_fail_without_project_writes(
    tmp_path,
):
    _project(tmp_path)
    with pytest.raises(OSError):
        _resolve(tmp_path, 0.001)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("NODE_OPTIONS", "--require ./preload.cjs")
        (tmp_path / "preload.cjs").write_text(
            "require('fs').writeFileSync('touched','x')"
        )
        with pytest.raises(RuntimeError):
            _resolve(tmp_path)
    assert not (tmp_path / "touched").exists()
    compiler = tmp_path / "node_modules/typescript/lib/typescript.js"
    clean = compiler.read_bytes()
    # An invalid protocol must fail before launching the project CLI.
    with pytest.MonkeyPatch.context() as mp:
        exe = tmp_path / "node"
        mp.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
        for payload in (
            "{}",
            '{"emitted":1,"runtime":"v26.0.0","compiler":"5.9.3","source":"x"}',
        ):
            exe.write_text(
                "#!/bin/sh\ncase $1 in *compiler.cjs) echo '"
                + payload
                + '\' >"$3";; *) echo called >called;; esac\n'
            )
            exe.chmod(0o755)
            with pytest.raises(ValueError):
                _resolve(tmp_path)
            assert not (tmp_path / "called").exists()
    with compiler.open("a") as f:
        f.write(
            "\nprocess.on('exit',()=>require('node:fs').mkdirSync('node_modules/@typescript/lib-es5',{recursive:true}));\n"
        )
    with pytest.raises((OSError, RuntimeError)):
        _resolve(tmp_path)
    assert (tmp_path / "node_modules/@typescript/lib-es5").is_dir()
    shutil.rmtree(tmp_path / "node_modules/@typescript")
    compiler.write_bytes(clean)
    with compiler.open("a") as f:
        f.write("\nrequire('node:fs').appendFileSync('tsconfig.json',' ');\n")
    with pytest.raises(OSError):
        _resolve(tmp_path)
    compiler.write_text("process.stderr.write('SECRET'.repeat(200000));")
    with pytest.raises(OSError) as ex:
        _resolve(tmp_path)
    assert "SECRET" not in str(ex.value)
    assert not (tmp_path / "src/math.js").exists()
