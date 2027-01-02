"""Project-aware import edges never substitute types or ambient packages for runtime code."""

import json
import os
import subprocess
from tests.core.test_compare_semantic_contracts import _commit
from tests.core.test_inventory_typescript_impact_inputs import _put
from tests.core.test_resolve_typescript_impact_imports import (
    LIVE,
    NODE,
    _project,
    _json,
    _resolve,
    _incomplete,
)

pytestmark = LIVE
BUNDLE = dict(
    target="ES2022",
    module="ESNext",
    moduleResolution="Bundler",
    strict=True,
    types=[],
    noEmit=True,
)


def _update(root, filename, **kw):
    data = json.loads((root / filename).read_text())
    _json(root, filename, {**data, **kw})


def _alias(root, source="a"):
    _project(
        root,
        {
            "src/a.ts": "export const x=1",
            "src/b.ts": "export const x=2",
            "src/i.ts": "import {x} from '@code/x';export const y=x",
        },
    )
    _json(
        root,
        "tsconfig.json",
        {"extends": "./cfg/base.json", "include": ["src/**/*.ts"]},
    )
    _put(
        root,
        "cfg/base.json",
        "// shared\n"
        + json.dumps(
            {
                "compilerOptions": dict(
                    BUNDLE, baseUrl="../src", paths={"@code/*": ["first/*", source]}
                )
            }
        ),
    )


def _exports(root, choices):
    _update(root, "package.json", exports=choices)


def test_local_extends_and_ordered_aliases_resolve_against_each_tree(tmp_path):
    _alias(tmp_path)
    baseline = _commit(tmp_path)
    old = _resolve(tmp_path, baseline)
    assert old.edges == (("src/a.ts", "src/i.ts"),)
    config = tmp_path / "cfg/base.json"
    config.write_text(config.read_text().replace('"a"', '"b"'))
    new = _resolve(tmp_path)
    assert (
        new.edges == (("src/b.ts", "src/i.ts"),)
        and old.resolver_digest != new.resolver_digest
    )
    assert _resolve(tmp_path, baseline) == old
    answer = subprocess.check_output(
        [
            NODE,
            "-e",
            """const ts=require('typescript'),path=require('node:path');
const cfg=ts.getParsedCommandLineOfConfigFile(path.resolve('tsconfig.json'),{},ts.sys);
console.log(ts.resolveModuleName('@code/x',path.resolve('src/i.ts'),cfg.options,ts.sys).resolvedModule.resolvedFileName);""",
        ],
        cwd=tmp_path,
        text=True,
    )
    assert answer.strip() == str(tmp_path / "src/b.ts")
    raw = config.read_text()
    for wrong in ("/snapshot/src", "../../snapshot/src"):
        config.write_text(raw.replace("../src", wrong))
        assert _incomplete(_resolve(tmp_path))

    _update(tmp_path, "tsconfig.json", extends="./cfg/base.jsonc")
    _put(tmp_path, "cfg/base.jsonc.json", "{}")
    _put(tmp_path, "cfg/base.jsonc", raw.replace("../src", "/snapshot/src"))
    assert _incomplete(_resolve(tmp_path))
    _json(
        tmp_path,
        "tsconfig.json",
        dict(compilerOptions=dict(BUNDLE, baseUrl=".", paths={"alias/*": ["*"]})),
    )
    _put(tmp_path, "src/i.ts", "import 'alias/../snapshot/src/a'")
    assert _incomplete(_resolve(tmp_path))

    _put(tmp_path, "node_modules/shadow/index.ts", "export const x=2")
    for key, value, source in (
        ("@*", "*", "@node_modules/shadow"),
        ("@code/*", "node_*", "@code/modules/shadow"),
    ):
        _json(
            tmp_path,
            "tsconfig.json",
            dict(
                compilerOptions=dict(
                    BUNDLE, baseUrl=".", paths={key: [value, "src/a.ts"]}
                )
            ),
        )
        _put(tmp_path, "src/i.ts", f"import {{x}} from '{source}';export const y=x")
        paths = subprocess.check_output(
            [NODE, "node_modules/typescript/bin/tsc", "--listFilesOnly"],
            cwd=tmp_path,
            text=True,
        )
        assert "node_modules/shadow/index.ts" in paths and _incomplete(
            _resolve(tmp_path)
        )

    root = tmp_path / "project"
    _project(
        root,
        {
            "src/a.ts": "export const x=1",
            "i.ts": "import {x} from 'a';export default x",
        },
    )
    outside = _put(tmp_path, "snapshot/src/a.ts", "export const x=2")
    template = "${configDir}"
    for raw in (template, "$" + "{CONFIGDIR}"):
        _json(
            root,
            "tsconfig.json",
            dict(compilerOptions=dict(BUNDLE, baseUrl=raw + "/../snapshot/src")),
        )
        listed = subprocess.check_output(
            [NODE, "node_modules/typescript/bin/tsc", "--listFilesOnly"],
            cwd=root,
            text=True,
        )
        if raw == template:
            assert str(outside) in listed
        assert _incomplete(_resolve(root))
    _put(root, "i.ts", "export {}")
    for patch in (
        dict(files=[template + "../snapshot/src/a.ts"]),
        dict(include=["**/*.ts", template + "../snapshot/src/*.ts"]),
    ):
        _json(
            root,
            "tsconfig.json",
            dict(compilerOptions=BUNDLE, include=["**/*.ts"]) | patch,
        )
        listed = subprocess.check_output(
            [NODE, "node_modules/typescript/bin/tsc", "--listFilesOnly"],
            cwd=root,
            text=True,
        )
        assert str(outside) in listed and _incomplete(_resolve(root))

    hidden = tmp_path / "hidden"
    _alias(hidden)
    base = (hidden / "cfg/base.json").read_text()
    _put(hidden, "cfg/base.md", base)
    _put(hidden, "cfg/base.md.json", base.replace('"a"', '"b"'))
    _update(hidden, "tsconfig.json", extends="./cfg/base.md")
    commit = _commit(hidden)
    output = subprocess.check_output(
        [NODE, "node_modules/typescript/bin/tsc", "--showConfig"], cwd=hidden, text=True
    )
    assert json.loads(output)["compilerOptions"]["paths"]["@code/*"][-1] == "a"
    assert _incomplete(_resolve(hidden))
    (hidden / "cfg/base.md").unlink()
    assert _incomplete(_resolve(hidden, commit))

    shadow = tmp_path / "shadow"
    _alias(shadow)
    _update(shadow, "package.json", dependencies={"@code/x": "1.0.0"})
    assert _incomplete(_resolve(shadow))
    _update(shadow, "package.json", dependencies={})
    assert _resolve(shadow).edges == (("src/a.ts", "src/i.ts"),)
    _json(
        shadow,
        "node_modules/@code/x/package.json",
        dict(name="@code/x", exports="./shadow.ts"),
    )
    _put(shadow, "node_modules/@code/x/shadow.ts", "export const x=3")
    _put(
        shadow,
        "src/i.ts",
        "import {x} from /*alias*/ '@code/x';export default x; export type * as A from './a'",
    )
    resolved = subprocess.check_output(
        [
            NODE,
            "--input-type=module",
            "-e",
            "console.log(import.meta.resolve('@code/x'))",
        ],
        cwd=shadow,
        text=True,
    )
    assert resolved.strip().endswith("/node_modules/@code/x/shadow.ts") and _incomplete(
        _resolve(shadow)
    )


def test_package_self_exports_conditions_and_wildcards_select_source(tmp_path):
    _project(
        tmp_path,
        {
            "src/a.ts": "export default 1",
            "src/b.ts": "export default 2",
            "src/i.ts": "import a from 'fixture/ui/x';export default a",
        },
    )
    _exports(
        tmp_path,
        {
            "./ui/*": "./src/b.ts",
            "./ui/x": {"import": "./src/a.ts", "require": "./src/b.ts"},
        },
    )
    supported = json.loads((tmp_path / "package.json").read_text())["exports"]
    _exports(tmp_path, {"./ui/*": "./src/a.ts", "./ui/*x": "./src/b.ts"})
    native = subprocess.check_output(
        [
            NODE,
            "--input-type=module",
            "-e",
            "console.log(import.meta.resolve('fixture/ui/x'))",
        ],
        cwd=tmp_path,
        text=True,
    )
    assert native.strip().endswith("/src/a.ts") and _incomplete(_resolve(tmp_path))
    _exports(tmp_path, supported)
    original = _commit(tmp_path)
    assert _resolve(tmp_path).edges == (("src/a.ts", "src/i.ts"),)
    _exports(tmp_path, {"./ui/*": "./src/b.ts"})
    assert _resolve(tmp_path).edges == (("src/b.ts", "src/i.ts"),)
    assert _resolve(tmp_path, original).edges == (("src/a.ts", "src/i.ts"),)
    _exports(tmp_path, {"./ui/x": {"import": "./missing.ts", "default": "./src/a.ts"}})
    probe = subprocess.check_output(
        [
            NODE,
            "--input-type=module",
            "-e",
            "console.log(import.meta.resolve('fixture/ui/x'))",
        ],
        cwd=tmp_path,
        text=True,
    )
    assert probe.strip().endswith("/missing.ts") and _incomplete(_resolve(tmp_path))
    _exports(tmp_path, {"./ui/x": None})
    assert _incomplete(_resolve(tmp_path))

    _put(tmp_path, "Node_Modules/a.ts", "export default 3")
    _put(tmp_path, "src/Node_Modules/a.ts", "export default 4")
    for spec, bindings in (
        ("fixture/x", {"./x": "./Node_Modules/a.ts"}),
        ("fixture/Node_Modules/a", {"./*": "./src/*.ts"}),
    ):
        _put(tmp_path, "src/i.ts", f"import a from '{spec}';export default a")
        _exports(tmp_path, bindings)
        native = subprocess.run(
            [
                NODE,
                "--input-type=module",
                "-e",
                f"console.log(import.meta.resolve('{spec}'))",
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )
        assert native.returncode and "ERR_INVALID" in native.stderr
        assert _incomplete(_resolve(tmp_path))


def _workspace(root):
    _project(
        root,
        {
            "packages/p/p.ts": "export const x=1",
            "packages/a/a.ts": "import {x} from '../p/p.js';export const a=x",
        },
    )
    _update(root, "package.json", workspaces=["packages/p", "packages/a"])
    _json(
        root,
        "tsconfig.json",
        {
            "files": [],
            "references": [{"path": "./packages/a"}, {"path": "./packages/p"}],
        },
    )
    for n in ("p", "a"):
        _json(
            root,
            f"packages/{n}/package.json",
            {"name": "@work/" + n, "type": "module", "exports": {".": f"./{n}.ts"}},
        )
        _json(
            root,
            f"packages/{n}/tsconfig.json",
            dict(
                files=[n + ".ts"],
                compilerOptions=dict(BUNDLE, composite=True, noEmit=False),
                references=[{"path": "../p"}] if n == "a" else [],
            ),
        )


def test_referenced_projects_and_local_workspaces_preserve_consumer_edges(tmp_path):
    _workspace(tmp_path)
    assert _resolve(tmp_path).edges == (("packages/p/p.ts", "packages/a/a.ts"),)
    _put(tmp_path, "packages/a/a.ts", "export const a=5")
    fresh = _resolve(tmp_path)
    assert not fresh.widening_reasons and fresh.edges == ()
    _put(tmp_path, "packages/a/a.ts", "import {x} from '@work/p';export const a=x")
    _update(
        tmp_path,
        "packages/a/tsconfig.json",
        compilerOptions=dict(
            BUNDLE,
            composite=True,
            noEmit=False,
            baseUrl=".",
            paths={"@work/p": ["../p/p.ts"]},
        ),
    )
    assert _resolve(tmp_path).edges == (("packages/p/p.ts", "packages/a/a.ts"),)

    cfg = tmp_path / "packages/a/tsconfig.json"
    source = tmp_path / "packages/a/a.ts"
    pkg = tmp_path / "packages/p/package.json"
    originals = {file: file.read_text() for file in (cfg, source, pkg)}
    for specifier in ("typescript", "@other/p"):
        if specifier == "typescript":
            pkg.write_text(originals[pkg].replace("@work/p", specifier))
        else:
            _json(
                tmp_path,
                "node_modules/@other/p/package.json",
                dict(name=specifier, exports="./other.ts"),
            )
            _put(tmp_path, "node_modules/@other/p/other.ts", "export const x=9")
        for file in (cfg, source):
            file.write_text(originals[file].replace("@work/p", specifier))
        answer = subprocess.check_output(
            [
                NODE,
                "--input-type=module",
                "-e",
                f"console.log(import.meta.resolve('{specifier}'))",
            ],
            cwd=source.parent,
            text=True,
        )
        assert "/node_modules/" in answer and _incomplete(_resolve(tmp_path))
        for file, raw in originals.items():
            file.write_text(raw)
    assert _resolve(tmp_path).edges == (("packages/p/p.ts", "packages/a/a.ts"),)
    path = tmp_path / "packages/a/package.json"
    base = path.read_bytes()
    _update(tmp_path, "packages/a/package.json", dependencies={"@work/p": "9.9.9"})
    assert _incomplete(_resolve(tmp_path))
    path.write_bytes(base)
    lock = tmp_path / "package-lock.json"
    raw = lock.read_bytes()
    data = json.loads(raw)
    data["packages"]["packages/a/node_modules/@work/p"] = {"version": "9.9.9"}
    lock.write_text(json.dumps(data))
    assert _incomplete(_resolve(tmp_path))
    lock.write_bytes(raw)
    assert _resolve(tmp_path).resolver_digest
    _json(
        tmp_path,
        "packages/a/node_modules/@work/p/package.json",
        {"name": "@work/p", "exports": "./custom.ts"},
    )
    _put(tmp_path, "packages/a/node_modules/@work/p/custom.ts", "export const x=12")
    actual = subprocess.check_output(
        [
            NODE,
            "--input-type=module",
            "-e",
            "console.log(import.meta.resolve('@work/p'))",
        ],
        cwd=tmp_path / "packages/a",
        text=True,
    )
    assert actual.strip().endswith("/custom.ts") and _incomplete(_resolve(tmp_path))


def test_ambiguous_ownership_links_and_stale_declarations_widen(tmp_path):
    _workspace(tmp_path)
    assert _resolve(tmp_path).resolver_digest
    for path, patch in [
        ("packages/p/tsconfig.json", dict(references=[dict(path="../a")])),
        ("packages/a/tsconfig.json", dict(files=["a.ts", "../p/p.ts"])),
        ("packages/p/package.json", dict(type="commonjs")),
        ("packages/p/package.json", dict(name="@work/a")),
        (
            "tsconfig.json",
            dict(
                references=[
                    dict(path="./packages/a"),
                    dict(path="/snapshot/packages/p"),
                ]
            ),
        ),
        ("tsconfig.json", dict(extends="../external.json")),
        ("tsconfig.json", dict(workspaces=["bad"])),
    ]:
        original = (tmp_path / path).read_bytes()
        _update(tmp_path, path, **patch)
        assert _incomplete(_resolve(tmp_path)), patch
        (tmp_path / path).write_bytes(original)
    _put(tmp_path, "packages/p/p.d.ts", "export declare const x:number")
    assert _incomplete(_resolve(tmp_path))
    (tmp_path / "packages/p/p.d.ts").unlink()
    (tmp_path / "packages/alias").symlink_to(
        tmp_path / "packages/p", target_is_directory=True
    )
    assert _incomplete(_resolve(tmp_path))


def test_value_and_type_resolution_disagreement_cannot_hide_an_implementation(tmp_path):
    _project(
        tmp_path,
        {
            "a.ts": "export const x=1",
            "b.ts": "export const x=2",
            "i.ts": "import {x} from 'fixture/x';export const y=x",
        },
    )
    _exports(tmp_path, {"./x": {"types": "./a.ts", "import": "./b.ts"}})
    assert _incomplete(_resolve(tmp_path))
    _exports(tmp_path, {"./x": {"import": "./b.ts"}})
    assert _resolve(tmp_path).edges == (("b.ts", "i.ts"),)


def test_pinned_vitest_is_a_narrow_test_only_terminal(tmp_path):
    test = "tests/entry.test.ts"
    _project(
        tmp_path,
        {
            "p.ts": "export const x=1",
            test: "import {test,expect} from 'vitest'; import {x} from '../p.js'; test('x',()=>expect(x).toBe(1))",
        },
        vitest=True,
    )
    assert _resolve(tmp_path).edges == (("p.ts", test),)
    subprocess.run(
        ["npx", "vitest", "run", test],
        cwd=tmp_path,
        env=dict(os.environ, npm_config_offline="true"),
        capture_output=True,
        check=True,
    )
    for name in ("vitest", "other"):
        _put(tmp_path, "p.ts", f"import '{name}';export const x=1")
        assert _incomplete(_resolve(tmp_path))
    _put(tmp_path, "p.ts", "export const x=1")
    cfg = (tmp_path / "tsconfig.json").read_bytes()
    _put(tmp_path, "vitest.ts", "export const local=1")
    _update(
        tmp_path,
        "tsconfig.json",
        compilerOptions=dict(BUNDLE, baseUrl=".", paths={"vitest": ["./vitest.ts"]}),
    )
    assert _incomplete(_resolve(tmp_path))
    (tmp_path / "tsconfig.json").write_bytes(cfg)
    (tmp_path / "vitest.ts").unlink()
    lock = tmp_path / "package-lock.json"
    good = lock.read_bytes()
    broken = json.loads(good)
    del broken["packages"]["node_modules/vitest"]
    lock.write_text(json.dumps(broken))
    commit = _commit(tmp_path)
    lock.write_bytes(good)
    assert _incomplete(_resolve(tmp_path, commit))
    assert _resolve(tmp_path).edges == (("p.ts", test),)
    import shutil

    _json(
        tmp_path,
        "tests/node_modules/vitest/package.json",
        dict(name="vitest", exports="./custom.js"),
    )
    _put(
        tmp_path,
        "tests/node_modules/vitest/custom.d.ts",
        "export declare function test(): void",
    )
    assert _incomplete(_resolve(tmp_path))
    shutil.rmtree(tmp_path / "tests/node_modules")
    assert _resolve(tmp_path).edges == (("p.ts", test),)
    vite = tmp_path / "node_modules/vite"
    vite.rename(tmp_path / "node_modules/other-vite")
    assert _incomplete(_resolve(tmp_path))
    (tmp_path / "node_modules/other-vite").rename(vite)
    changed = json.loads(good)
    changed["packages"]["node_modules/vite"]["version"] = "7.0.0"
    lock.write_text(json.dumps(changed))
    oid = _commit(tmp_path)
    lock.write_bytes(good)
    assert _incomplete(_resolve(tmp_path, oid))
    _put(tmp_path, "node_modules/vitest/node_modules/vite/package.json", "{}")
    assert _incomplete(_resolve(tmp_path))
    shutil.rmtree(tmp_path / "node_modules/vitest/node_modules")
    assert _resolve(tmp_path).edges == (("p.ts", test),)
    for name in ("@vitest/runner", "@rolldown/binding-linux-x64-gnu"):
        path = tmp_path / "node_modules" / name
        if not path.exists() and name.startswith("@rolldown/"):
            path = next((tmp_path / "node_modules/@rolldown").glob("binding-*"))
        moved = tmp_path / "node_modules/saved"
        path.rename(moved)
        assert _incomplete(_resolve(tmp_path))
        moved.rename(path)
        assert _resolve(tmp_path).resolver_digest
    local = _put(tmp_path, "node_modules/.bin/node", "#!/bin/sh\nexit 55\n")
    local.chmod(0o755)
    assert _incomplete(_resolve(tmp_path))
    local.unlink()
    shadow = _put(
        tmp_path, "node_modules/@vitest/node_modules/tinyrainbow/index.js", "throw 1"
    )
    assert _incomplete(_resolve(tmp_path))
    shutil.rmtree(shadow.parent.parent)
    cli = tmp_path / "node_modules/vitest/vitest.mjs"
    mode = cli.stat().st_mode
    cli.chmod(0o644)
    assert _incomplete(_resolve(tmp_path))
    cli.chmod(mode)
    assert _resolve(tmp_path).resolver_digest
    _put(tmp_path, "node_modules/vitest/vitest.mjs", "throw 1")
    assert _incomplete(_resolve(tmp_path))


def test_missing_configs_and_new_higher_priority_candidates_invalidate_resolution(
    tmp_path,
):
    _alias(tmp_path)
    cfg = tmp_path / "cfg/base.json"
    raw = cfg.read_bytes()
    cfg.unlink()
    old = _commit(tmp_path)
    cfg.write_bytes(raw)
    assert _incomplete(_resolve(tmp_path, old))
    _put(tmp_path, "src/first/x.ts", "export const x=4")
    first = _resolve(tmp_path)
    assert first.edges == (("src/first/x.ts", "src/i.ts"),)
    (tmp_path / "src/first/x.ts").unlink()
    assert _resolve(tmp_path).edges == (("src/a.ts", "src/i.ts"),)
    _update(tmp_path, "package.json", devDependencies={"typescript": "5.8.0"})
    assert _incomplete(_resolve(tmp_path))


def test_reused_sessions_cannot_cross_roots_or_equal_stat_config_edits(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    _alias(a)
    _alias(b, "b")
    assert _resolve(b).edges == (("src/b.ts", "src/i.ts"),)
    old = _resolve(a)
    cfg = a / "cfg/base.json"
    stat = cfg.stat()
    cfg.write_text(cfg.read_text().replace('"a"', '"b"'))
    os.utime(cfg, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert _resolve(a).edges == _resolve(b).edges != old.edges
    assert _resolve(a).resolver_digest != _resolve(b).resolver_digest


def test_project_and_runner_condition_mismatch_widens_without_union_loss(tmp_path):
    _project(
        tmp_path,
        {
            "src/p.ts": "export const x=1",
            "src/q.ts": "export const x=2",
            "src/i.ts": "import {x} from 'fixture/x';export const y=x",
        },
        vitest=True,
    )
    _exports(tmp_path, {"./x": {"development": "./src/p.ts", "import": "./src/q.ts"}})
    assert _incomplete(_resolve(tmp_path))
    _exports(tmp_path, {"./x": {"import": "./src/q.ts"}})
    assert _resolve(tmp_path).edges == (("src/q.ts", "src/i.ts"),)
    _put(tmp_path, "src/i.ts", "const a=require('./p.js');export default a;")
    assert _incomplete(_resolve(tmp_path))

    _update(tmp_path, "package.json", name="path", exports={".": "./src/p.ts"})
    _put(tmp_path, "src/i.ts", "import {x} from 'path';export const y=x")
    assert _incomplete(_resolve(tmp_path))

    _update(tmp_path, "package.json", name="fixture", exports={}, workspaces=["p"])
    _update(tmp_path, "tsconfig.json", compilerOptions=BUNDLE)
    _put(tmp_path, "src/i.ts", "export {}")
    _json(
        tmp_path,
        "p/package.json",
        dict(name="pkg", type="module", types="./a.ts", main="./b.ts"),
    )
    _put(tmp_path, "p/a.ts", "export const x=1")
    _put(tmp_path, "p/b.ts", "export const x=2")
    _put(
        tmp_path,
        "i.test.ts",
        "import {x} from './p'; import {test,expect} from 'vitest';test('actual',()=>expect(x).toBe(2))",
    )
    subprocess.run(
        ["npx", "vitest", "run", "i.test.ts"],
        cwd=tmp_path,
        env=dict(os.environ, npm_config_offline="true"),
        capture_output=True,
        check=True,
    )
    assert _incomplete(_resolve(tmp_path))

    other = tmp_path / "separate"
    _project(
        other,
        {
            "README": "export const x=2",
            "README.ts": "export const x=1",
            "i.test.ts": "import {x} from './README';import {test,expect} from 'vitest';test('actual',()=>expect(x).toBe(2))",
        },
        vitest=True,
        options=BUNDLE,
    )
    subprocess.run(
        ["npx", "vitest", "run", "i.test.ts"],
        cwd=other,
        env=dict(os.environ, npm_config_offline="true"),
        capture_output=True,
        check=True,
    )
    assert _incomplete(_resolve(other))

    redirect = tmp_path / "redirect"
    _project(
        redirect,
        {
            "src/i.ts": "import {x} from 'lib'; export default x",
            "fallback.ts": "export const x=1",
            "packages/p/p.ts": "export const x=3",
        },
        options=dict(BUNDLE, baseUrl=".", paths={"lib": ["packages/p", "fallback.ts"]}),
    )
    _update(redirect, "package.json", workspaces=["packages/p"])
    _json(
        redirect,
        "packages/p/package.json",
        dict(name="p", type="module", types="../../node_modules/shadow/index.ts"),
    )
    _put(redirect, "node_modules/shadow/index.ts", "export const x=2")
    listing = subprocess.check_output(
        [NODE, "node_modules/typescript/bin/tsc", "--listFilesOnly"],
        cwd=redirect,
        text=True,
    )
    assert "node_modules/shadow/index.ts" in listing and _incomplete(_resolve(redirect))
    custom = tmp_path / "environment"
    test = "import {test,expect} from 'vitest';test('actual',()=>expect(2).toBe(2))"
    _project(
        custom,
        {
            "i.test.ts": test,
            "env.ts": "export default {name:'env',viteEnvironment:'ssr',setup(){throw new Error('CUSTOM_ENV')}}",
        },
        vitest=True,
    )
    assert _resolve(custom).resolver_digest
    for directive in ("vitest", "jest"):
        _put(custom, "i.test.ts", "// @" + directive + "-environment env\n" + test)
        run = subprocess.run(
            ["npx", "vitest", "run", "i.test.ts"],
            cwd=custom,
            env=dict(os.environ, npm_config_offline="true"),
            capture_output=True,
            text=True,
        )
        assert run.returncode == 1 and "CUSTOM_ENV" in run.stderr + run.stdout
        assert _incomplete(_resolve(custom))
    _put(custom, "a.ts", "export const x=1")
    for package in ("fixture", "@vite/env", "@vite/client"):
        _update(custom, "package.json", name=package, exports={".": "./a.ts"})
        _put(
            custom,
            "i.test.ts",
            f"import {{x}} from '{package}'; import {{test,expect}} from 'vitest';test('actual',()=>expect(x).toBe(1))",
        )
        run = subprocess.run(
            ["npx", "vitest", "run", "i.test.ts"],
            cwd=custom,
            env=dict(os.environ, npm_config_offline="true"),
            capture_output=True,
            text=True,
        )
        if package == "fixture":
            assert run.returncode == 0 and _resolve(custom).edges == (
                ("a.ts", "i.test.ts"),
            )
        else:
            assert run.returncode and _incomplete(_resolve(custom))
