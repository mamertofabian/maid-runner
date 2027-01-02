"""Compare snapshot-only edges with the pinned compiler on disposable projects."""

from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import pytest

from maid_runner.core.typescript_impact_snapshot import read_typescript_impact_snapshot
from tests.core.test_compare_semantic_contracts import _commit, _git
from tests.core.test_inventory_typescript_impact_inputs import _put

ROOT = Path(__file__).resolve().parents[2]
MODULES = ROOT / "node_modules"
NODE = shutil.which("node")
LIVE = pytest.mark.skipif(
    not (
        sys.platform.startswith("linux")
        and Path("/proc/self/task").is_dir()
        and NODE
        and (MODULES / "typescript/lib/typescript.js").is_file()
    ),
    reason="requires Linux, Node and local TS 5.9.3",
)
pytestmark = LIVE


def _json(root, file, obj):
    return _put(root, file, json.dumps(obj))


def _project(root, sources=None, vitest=False, options=None):
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _put(root, ".gitignore", "node_modules/\n.maid/\n")
    lock = json.loads((ROOT / "package-lock.json").read_bytes())
    deps = {"typescript": "5.9.3"}
    if vitest:
        deps["vitest"] = "4.1.7"
    _json(
        root,
        "package.json",
        dict(name="fixture", private=True, type="module", devDependencies=deps),
    )
    lock["packages"][""] = {"name": "fixture", "devDependencies": deps}
    lock["name"] = "fixture"
    _json(root, "package-lock.json", lock)
    if vitest:
        shutil.copytree(
            MODULES,
            root / "node_modules",
            symlinks=True,
            ignore=shutil.ignore_patterns(".vite", ".cache"),
        )
    else:
        shutil.copytree(MODULES / "typescript", root / "node_modules/typescript")
    _json(
        root,
        "tsconfig.json",
        dict(
            compilerOptions=options
            or dict(
                target="ES2022",
                module="NodeNext",
                moduleResolution="NodeNext",
                strict=True,
                noEmit=True,
                types=[],
            ),
            include=["**/*.ts"],
        ),
    )
    for path, src in (sources or {}).items():
        _put(root, path, src)
    return root


def _resolve(root, oid=None):
    from maid_runner.core.typescript_impact_resolution import (
        resolve_typescript_impact_imports,
    )

    return resolve_typescript_impact_imports(
        root, read_typescript_impact_snapshot(root, oid)
    )


def _incomplete(result):
    return (
        bool(result.widening_reasons)
        and result.edges == ()
        and result.resolver_digest is None
    )


def test_direct_import_forms_preserve_exact_provider_and_importer_paths(tmp_path):
    from maid_runner.core.typescript_impact_resolution import (
        TypeScriptImpactResolution,
        resolve_typescript_impact_imports,
    )

    _project(
        tmp_path,
        {
            "src/p.ts": "export default 5;export const n=1; export type T=number",
            "src/q.ts": "export const q=3",
            "src/e.ts": "export {}",
            "src/types.ts": "export type X=number",
            "src/i.ts": """import d,{n as local} from './p.js'
import * as Q from './q.js'
import './e.js'
import type {X} from './types.js'
export const v:X=d+local+Q.q""",
        },
    )
    snap = read_typescript_impact_snapshot(tmp_path, None)
    result = resolve_typescript_impact_imports(tmp_path, snap)
    assert (
        type(result) is TypeScriptImpactResolution
        and result.snapshot_digest == snap.digest
    )
    assert result.resolver_digest and not result.widening_reasons
    assert result.edges == tuple(
        ("src/" + n + ".ts", "src/i.ts") for n in ("e", "p", "q", "types")
    )


def test_renamed_star_and_recursive_barrels_retain_intermediates(tmp_path):
    _project(
        tmp_path,
        {
            "p.ts": "export const p=1;export default 5",
            "nested/index.ts": "export {p as value,default as d} from '../p.js';export * from '../b.js'",
            "b.ts": "export * from './nested/index.js';",
            "a.ts": "import {value,d} from './b.js';export const a=value+d",
        },
    )
    assert _resolve(tmp_path).edges == (
        ("b.ts", "a.ts"),
        ("b.ts", "nested/index.ts"),
        ("nested/index.ts", "b.ts"),
        ("p.ts", "nested/index.ts"),
    )


def test_native_resolution_and_snapshot_edges_agree_for_supported_esm(tmp_path):
    _project(
        tmp_path,
        {
            "a.b.ts": "export const a=1",
            "a/b.ts": "export const b=2",
            "a/index.ts": "export const c=3",
            "entry.ts": "import './a.b.js';import './a/b.js';import './a/index.js'",
        },
    )
    actual = _resolve(tmp_path)
    native = subprocess.check_output(
        [
            NODE,
            "-e",
            """
const ts=require('typescript'), path=require('node:path');
const src=path.resolve('entry.ts'), options={module:ts.ModuleKind.NodeNext,moduleResolution:ts.ModuleResolutionKind.NodeNext};
console.log(JSON.stringify(['./a.b.js','./a/b.js','./a/index.js'].map(s=>path.relative(process.cwd(),ts.resolveModuleName(s,src,options,ts.sys,undefined,undefined,ts.ModuleKind.ESNext).resolvedModule.resolvedFileName)).sort()))
""",
        ],
        cwd=tmp_path,
        text=True,
    )
    assert actual.edges == tuple((n, "entry.ts") for n in json.loads(native))


def test_historical_queries_never_observe_live_or_ancestor_candidates(tmp_path):
    root = _project(
        tmp_path / "root",
        {
            "p.ts": "export const x=1",
            "i.ts": "import {x} from './p.js';export const y=x",
        },
    )
    old = _commit(root)
    (root / "p.ts").unlink()
    assert _resolve(root, old).edges == (("p.ts", "i.ts"),)
    assert _incomplete(_resolve(root))
    broken = _commit(root)
    _put(root, "p.ts", "export const x=2")
    assert _incomplete(_resolve(root, broken))
    _put(tmp_path, "p.ts", "export const x=4")
    _put(root, "i.ts", "import '../p.js'")
    assert _incomplete(_resolve(root))

    _put(root, "i.ts", "import './p.js'")
    cfg = json.loads((root / "tsconfig.json").read_text())
    for path, extra in (
        ("../outside.ts", ["../*.ts"]),
        ("node_modules/lib/outside.ts", ["node_modules/lib/**/*.ts"]),
        ("venv/outside.ts", []),
        (".venv/outside.ts", ["*.venv/*.ts"]),
        (".maid/cache/outside.ts", ["*.maid/cache/*.ts"]),
        ("__pycache__/outside.ts", []),
    ):
        file = _put(root, path, "export const n=1")
        _json(root, "tsconfig.json", dict(cfg, include=["**/*.ts", *extra]))
        listed = subprocess.check_output(
            [NODE, "node_modules/typescript/bin/tsc", "--listFilesOnly"],
            cwd=root,
            text=True,
        )
        assert str(file.resolve()) in listed and str(root / "p.ts") in listed
        assert _incomplete(_resolve(root)), path
        if not extra or path.startswith((".venv/", ".maid/")):
            _git(root, "add", "-f", path)
            commit = _commit(root)
            assert (
                _git(root, "ls-tree", "--name-only", "-r", commit, "--", path) == path
            )
            file.unlink()
            assert _incomplete(_resolve(root, commit))
            file.parent.rmdir()
        else:
            file.unlink()
    _json(
        root, "tsconfig.json", dict(cfg, include=["**/*.ts", str(root.parent / "*.ts")])
    )
    assert _incomplete(_resolve(root))


def test_unsupported_loading_and_declaration_only_resolution_widen(tmp_path):
    _project(tmp_path, {"p.ts": "export const x=1"})
    _put(tmp_path, "i.ts", "import {missing} from './p.js'; export {missing}")
    _put(tmp_path, "i.ts", "import d from './p.js';export default d")
    _put(tmp_path, "p.ts", "export default 1;export default 2")
    assert _incomplete(_resolve(tmp_path))
    _put(tmp_path, "i.ts", "import {missing} from './p.js'; export {missing}")
    _put(tmp_path, "i.ts", "import {x} from './p.js';export const result=x()")
    _put(tmp_path, "p.ts", "export declare function x():string")
    assert _incomplete(_resolve(tmp_path))
    _put(tmp_path, "p.d.foo.ts", "export const x=1")
    _put(tmp_path, "p.ts", "export const x=1")
    _put(tmp_path, "i.ts", "import {x} from './p.d.foo.js';export const result=x")
    assert _incomplete(_resolve(tmp_path))
    (tmp_path / "p.d.foo.ts").unlink()
    _put(tmp_path, "i.ts", "import {missing} from './p.js';export {missing}")
    for provider in ("export {missing}", "export = 1", "export default absent"):
        _put(tmp_path, "p.ts", provider)
        if provider != "export {missing}":
            _put(tmp_path, "i.ts", "import './p.js'")
        assert _incomplete(_resolve(tmp_path))
    _put(tmp_path, "p.ts", "export const x=1")
    for src in (
        "export const reflective = ({} as any).constructor",
        "export const dynamic = ({} as any)['constructor']",
        "import * as ns from './p.js';export type T=ns.gone",
        "import type {x} from './p.js';export const y=x",
        "import './p.js';export function f(){import './p.js'}",
        "import './gone.js'",
        "import {missing} from './p.js';export {missing}",
        "const x='p';import(x);export {}",
        "require('./p.js');export {}",
        "const g=3",
        "declare global {interface X{}};export {}",
        "export const x =",
        "import 'not-installed'",
        "import type {X} from './dead.js'",
    ):
        _put(tmp_path, "i.ts", src)
        assert _incomplete(_resolve(tmp_path)), src
    _put(tmp_path, "dead.d.ts", "export type X=string")
    assert _incomplete(_resolve(tmp_path))
    (tmp_path / "dead.d.ts").unlink()
    _put(tmp_path, "i.ts", "import './p.js'")
    _put(tmp_path, "p.js", "export const x=2")
    assert _incomplete(_resolve(tmp_path))


def test_zero_import_modules_require_positive_coverage(tmp_path):
    from maid_runner.core.typescript_impact_resolution import (
        resolve_typescript_impact_imports,
    )

    _project(tmp_path, {"empty.ts": "export {}"})
    snap = read_typescript_impact_snapshot(tmp_path, None)
    resolved = resolve_typescript_impact_imports(tmp_path, snap)
    assert (
        resolved.edges == ()
        and resolved.resolver_digest
        and not resolved.widening_reasons
    )
    cfg = tmp_path / "tsconfig.json"
    raw = cfg.read_text()
    for config in [dict(extends=False), dict(extends=None), dict(extends=0)]:
        _json(tmp_path, "tsconfig.json", {**json.loads(raw), **config})
        assert _incomplete(_resolve(tmp_path))
    cfg.write_text(raw.replace('"strict": true', '"strict": "oops", "strict": true'))
    assert _incomplete(_resolve(tmp_path))
    options = json.loads(raw)["compilerOptions"]
    _json(
        tmp_path,
        "tsconfig.json",
        {"compilerOptions": dict(options, jsx="react-jsx", jsxImportSource="rt")},
    )
    assert _incomplete(_resolve(tmp_path))
    cfg.write_text(raw)
    for pragma in ("@jsxImportSource rt", "@jsxRuntime automatic"):
        _put(tmp_path, "empty.ts", "/** " + pragma + " */\nexport const i=1")
        assert _incomplete(_resolve(tmp_path))
    _put(tmp_path, "empty.ts", "export {}")
    options = json.loads(raw)["compilerOptions"]
    options.update(noEmit=False, allowImportingTsExtensions=True)
    _json(
        tmp_path, "tsconfig.json", {"compilerOptions": options, "include": ["**/*.ts"]}
    )
    assert _incomplete(_resolve(tmp_path))
    for kind in ("implicit", "helpers"):
        conf = json.loads(raw)
        options = conf["compilerOptions"]
        if kind == "implicit":
            del options["types"]
        else:
            options.update(target="ES5", importHelpers=True)
        _put(tmp_path, "empty.ts", "export async function f() { return 1; }")
        _json(tmp_path, "tsconfig.json", conf)
        assert _incomplete(_resolve(tmp_path))
    cfg.write_text(raw)
    _put(tmp_path, "empty.ts", "export {}")
    for bad in (
        replace(snap, source_paths=()),
        replace(snap, digest="v1:" + "0" * 64),
        replace(snap, files=snap.files[::-1]),
        replace(snap, files=snap.files + snap.files[:1]),
    ):
        assert _incomplete(resolve_typescript_impact_imports(tmp_path, bad))


def _node_peer(root, mp, script):
    tool = root.parent / (root.name + "-tools")
    tool.mkdir()
    peer = _put(tool, "node", "#!/bin/sh\n" + script + "\n")
    peer.chmod(0o755)
    mp.setenv("PATH", str(tool) + os.pathsep + os.environ["PATH"])


def test_missing_or_replaced_tools_and_invalid_replies_prevent_precision(tmp_path):
    _project(tmp_path, {"i.ts": "import './p.js'", "p.ts": "export {}"})
    from maid_runner.core.typescript_impact_resolution import (
        resolve_typescript_impact_imports,
    )

    snap = read_typescript_impact_snapshot(tmp_path, None)
    assert (
        snap.digest
        and not snap.widening_reasons
        and _resolve(tmp_path).edges == (("p.ts", "i.ts"),)
    )
    with pytest.MonkeyPatch.context() as mp:
        bindir = tmp_path.parent / (tmp_path.name + ".git-only")
        bindir.mkdir()
        (bindir / "git").symlink_to(shutil.which("git"))
        mp.setenv("PATH", str(bindir))
        assert _incomplete(resolve_typescript_impact_imports(tmp_path, snap))
    with pytest.MonkeyPatch.context() as mp:
        marker = tmp_path.parent / (tmp_path.name + ".observed")
        _node_peer(
            tmp_path,
            mp,
            f"""touch "{marker}"
"{NODE}" "$@" || exit $?
for last do :; done
printf '{{"edges":[]}}' >"$last" """,
        )
        assert _incomplete(_resolve(tmp_path)) and marker.exists()
    with pytest.MonkeyPatch.context() as mp:
        tool = tmp_path.parent / (tmp_path.name + "-tools")
        receipt = tool / "removed"
        (tool / "node").write_text(
            f"""#!/bin/sh
"{NODE}" "$@" || exit $?
exec "{NODE}" "{tool}/omit.cjs" "$@"
"""
        )
        (tool / "omit.cjs").write_text(
            """const fs=require("node:fs"),out=process.argv.at(-1);
const reply=JSON.parse(fs.readFileSync(out));
if(!reply.covered.includes("p.ts"))process.exit(1);
reply.covered=reply.covered.filter(x=>x!=="p.ts");
fs.writeFileSync(out,JSON.stringify(reply));fs.writeFileSync(__dirname+"/removed","1");"""
        )
        mp.setenv("PATH", str(tool) + os.pathsep + os.environ["PATH"])
        assert _incomplete(_resolve(tmp_path)) and receipt.exists()
    # Keep IDs, importer list and syntax valid while replacing one source.
    with pytest.MonkeyPatch.context() as mp:
        tool = tmp_path.parent / (tmp_path.name + "-tools")
        receipt = tool / "changed"
        (tool / "node").write_text(
            f"""#!/bin/sh
"{NODE}" "{tool}/change.cjs" "$@" || exit $?
exec "{NODE}" "$@"
"""
        )
        (tool / "change.cjs").write_text(
            """const fs=require("node:fs"),file=process.argv.at(-2);
const raw=fs.readFileSync(file,"utf8"), other=raw.replace("export {}","export { };");
if(raw===other)process.exit(1);
fs.writeFileSync(file,other);fs.writeFileSync(__dirname+"/changed","1");"""
        )
        mp.setenv("PATH", str(tool) + os.pathsep + os.environ["PATH"])
        assert _incomplete(_resolve(tmp_path)) and receipt.exists()
    pkg = json.loads((tmp_path / "package.json").read_text())
    lock = json.loads((tmp_path / "package-lock.json").read_text())
    for group in (
        "dependencies",
        "optionalDependencies",
        "overrides",
        "peerDependencies",
    ):
        for item, filename, source in (
            (pkg, "package.json", pkg),
            (lock["packages"][""], "package-lock.json", lock),
        ):
            item[group] = {"typescript": "4.0.0"}
            _json(tmp_path, filename, source)
            assert _incomplete(_resolve(tmp_path))
            del item[group]
            _json(tmp_path, filename, source)
        pkg[group] = lock["packages"][""][group] = {"typescript": "4.0.0"}
        _json(tmp_path, "package.json", pkg)
        _json(tmp_path, "package-lock.json", lock)
        assert _incomplete(_resolve(tmp_path))
        del pkg[group], lock["packages"][""][group]
        _json(tmp_path, "package.json", pkg)
        _json(tmp_path, "package-lock.json", lock)
    _json(tmp_path, "package.json", pkg)
    _json(tmp_path, "package-lock.json", lock)
    pinned = lock["packages"]["node_modules/typescript"]
    for change in (
        dict(link=True),
        dict(resolved="file:../other"),
        dict(name="other-ts"),
        dict(bin={"tsc": "foreign.js"}),
    ):
        lock["packages"]["node_modules/typescript"] = dict(pinned, **change)
        _json(tmp_path, "package-lock.json", lock)
        assert _incomplete(_resolve(tmp_path))
    lock["packages"]["node_modules/typescript"] = pinned
    _json(tmp_path, "package-lock.json", lock)
    shrink = json.loads(json.dumps(lock))
    shrink["packages"]["node_modules/typescript"]["version"] = "5.8.0"
    shrinkwrap = _json(tmp_path, "npm-shrinkwrap.json", shrink)
    prior = _commit(tmp_path)
    assert _incomplete(_resolve(tmp_path))
    shrinkwrap.unlink()
    assert _incomplete(_resolve(tmp_path, prior)) and _resolve(tmp_path).resolver_digest
    for old_node in (Path.home() / ".nvm/versions/node").glob("v20.*/bin/node"):
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("PATH", str(old_node.parent) + os.pathsep + os.environ["PATH"])
            assert _incomplete(_resolve(tmp_path))
        break
    lib = tmp_path / "node_modules/typescript/lib/typescript.js"
    marker = tmp_path.parent / (tmp_path.name + ".loaded")
    lib.write_text(
        f"require('fs').writeFileSync({json.dumps(str(marker))},'x');" + lib.read_text()
    )
    assert _incomplete(_resolve(tmp_path)) and not marker.exists()
    lib.unlink()
    assert _incomplete(_resolve(tmp_path))


def test_one_bounded_batch_never_executes_project_or_config_code(tmp_path):
    marker = tmp_path.parent / (tmp_path.name + ".called")
    _project(
        tmp_path,
        {
            "lib.ts": "throw new Error('PRIVATE');export const n=1;",
            **{f"i{i}.ts": "import './lib.js'" for i in range(30)},
        },
    )
    calls = tmp_path.parent / (tmp_path.name + ".calls")
    with pytest.MonkeyPatch.context() as mp:
        _node_peer(tmp_path, mp, f'echo "$@" >> "{calls}"\nexec "{NODE}" "$@"')
        result = _resolve(tmp_path)
        assert len(result.edges) == 30 and not result.widening_reasons
        assert len(
            calls.read_text().splitlines()
        ) == 1 and "PRIVATE" not in calls.read_text() + repr(result)
    _put(
        tmp_path,
        "vite.config.ts",
        f"import fs from 'node:fs'; fs.writeFileSync({json.dumps(str(marker))},'1');export default {{}}",
    )
    assert _incomplete(_resolve(tmp_path)) and not marker.exists()
