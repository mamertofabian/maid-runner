"""Reverse TS contract selection over two real Git inventories."""

import os
import json
from dataclasses import replace
import pytest
from tests.core.test_inventory_typescript_impact_inputs import _put, _doc
from tests.core.test_compare_semantic_contracts import (
    _art,
    _commit,
    _git,
    _compare,
    _save,
)
from tests.core.test_resolve_typescript_impact_imports import (
    _project,
    LIVE,
    _json,
    _node_peer,
    NODE,
)
from maid_runner.core.contract_impact import trace_contract_dependents

M = "manifests/p.manifest.yaml"
ALL = "pabcdeu"


def _owner(name):
    return f"manifests/{name}.manifest.yaml"


def _owners(names):
    return tuple(sorted(_owner(k) for k in names))


def _trace(root, comparison=None):
    return trace_contract_dependents(root, "manifests", comparison or _compare(root))


def _src(n, imports="", value="x"):
    return f"{imports}export function {n}(x: number): number {{return {value};}}\n"


def _diamond(root, commit=True):
    _project(root, vitest=True)
    sources = {
        "p": _src("p"),
        "a": _src("a", "import {p} from './bridge.js';", "p(x)"),
        "b": _src("b"),
        "c": _src(
            "c",
            "import {a} from './a.js';import {b} from './b.js';import './e.js';",
            "b(a(x))",
        ),
        "d": _src("d", "import {c} from './c.js';", "c(x)"),
        "e": _src("e"),
        "u": _src("u"),
    }
    _put(root, "src/bridge.ts", "export {p} from './p.js'")
    for n, src in sources.items():
        _put(root, f"src/{n}.ts", src)
        imports = "import {d} from '../src/d.js';" if n == "e" else ""
        test = "expect(d(1)).toBe(1);" if n == "e" else ""
        _put(
            root,
            f"tests/{n}.test.ts",
            f"import {{test,expect}} from 'vitest'; import {{{n}}} from '../src/{n}.js';{imports}test('{n}',()=>{{expect({n}(1)).toBe(1);{test}}});",
        )
        d = _doc(n, False)
        if n == "p":
            d["files"]["read"].append("src/bridge.ts")
        if n == "b":
            d["files"]["read"].append("src/p.ts")
        _save(root, d, n)
    if commit:
        return _commit(root)


def _change(root):
    d = json.loads((root / M).read_text())
    d["verification"] = dict(require=["behavioral"])
    _save(root, d)


@LIVE
def test_behavioral_requirement_only_reaches_the_diamond_cycle_and_tail(tmp_path):
    oid = _diamond(tmp_path)
    _change(tmp_path)
    r = _trace(tmp_path)
    assert len(r.comparison.changes) == 1 and r.comparison.baseline_commit == oid
    assert (
        not r.full_scope
        and r.owners == _owners("pabcde")
        and r.graph_digest
        and not r.widening_reasons
    )
    assert {reason.owner for reason in r.reasons} == set(r.owners)
    e = next(reason for reason in r.reasons if reason.owner == _owner("e"))
    assert e.edge_kinds[-1] in ("read", "test") and "tests/e.test.ts" in e.nodes


@LIVE
def test_removed_edges_and_new_contracts_retain_historical_paths(tmp_path):
    _diamond(tmp_path)
    _change(tmp_path)
    _put(tmp_path, "src/a.ts", _src("a"))
    r = _trace(tmp_path)
    assert not r.full_scope and r.owners == _owners("pabcde")
    a = next(x for x in r.reasons if x.owner == _owner("a"))
    assert "src/bridge.ts" in a.nodes and "baseline" in a.snapshots
    _commit(tmp_path)
    _save(tmp_path, _doc("p", False))
    after = _trace(tmp_path)
    assert not after.full_scope and after.owners == _owners("pbcde")
    root = tmp_path / "first"
    _diamond(root, commit=False)
    _put(root, "src/solo.ts", _src("solo"))
    _put(root, "src/u.ts", _src("u", "import './solo.js';"))
    _commit(root)
    _put(root, "src/u.ts", _src("u"))
    _put(root, "tests/solo.test.ts", "export {}")
    doc = _doc("solo", False)
    doc["verification"] = {"require": ["behavioral"]}
    _save(root, doc, "solo")
    added = _trace(root)
    assert not added.full_scope and added.owners == _owners(["solo", "u"])
    assert any(
        row.owner == _owner("u")
        and ("import", "baseline") in zip(row.edge_kinds, row.snapshots)
        for row in added.reasons
    )


@LIVE
def test_renamed_owners_and_multi_output_successors_reach_current_consumers(tmp_path):
    _diamond(tmp_path)
    _change(tmp_path)
    doc = _doc("a", False)
    doc["supersedes"] = ["a"]
    doc["files"]["create"].append(
        dict(path="src/extra.ts", artifacts=[_art(_doc("extra", False))])
    )
    _save(tmp_path, doc, "next")
    _put(tmp_path, "src/a.ts", _src("a"))
    _put(tmp_path, "src/extra.ts", _src("extra"))
    _put(tmp_path, "src/u.ts", _src("u", "import './extra.js';"))
    r = _trace(tmp_path)
    assert not r.full_scope and r.owners == _owners(
        ["p", "next", "b", "c", "d", "e", "u"]
    )
    assert "successor" in {k for x in r.reasons for k in x.edge_kinds}


def _cross(root, old_link):
    _diamond(root, commit=False)

    def layout(before):
        _put(
            root, "src/mid.ts", "import './p.js'" if before == old_link else "export {}"
        )
        _put(
            root,
            "src/u.ts",
            _src("u", "" if before == old_link else "import './mid.js';"),
        )

    layout(True)
    _commit(root)
    layout(False)
    _change(root)
    return _trace(root)


@LIVE
def test_ownerless_paths_can_cross_from_deleted_to_new_edges(tmp_path):
    r = _cross(tmp_path, True)
    assert not r.full_scope and _owner("u") in r.owners
    assert any(
        "src/mid.ts" in x.nodes and set(x.snapshots) == {"baseline", "current"}
        for x in r.reasons
        if x.owner == _owner("u")
    )


@LIVE
def test_stable_reasons_deduplicate_shared_owners_without_claiming_calls(tmp_path):
    _diamond(tmp_path, commit=False)
    peer = _doc("a", False)
    peer["files"]["edit"] = peer["files"].pop("create")
    _save(tmp_path, peer, "peer")
    _commit(tmp_path)
    _change(tmp_path)
    first = _trace(tmp_path)
    assert (
        not first.full_scope
        and first == _trace(tmp_path)
        and first.owners == _owners([*"pabcde", "peer"])
    )
    assert len(first.reasons) == len(first.owners) and not first.observed_calls
    for row in first.reasons:
        assert len(row.nodes) - 1 == len(row.snapshots) == len(row.edge_kinds)
        assert row.nodes[-1] == row.owner and row.nodes[0] == "src/p.ts"


@LIVE
def test_alias_retarget_and_new_resolution_candidates_change_graph_identity(tmp_path):
    _diamond(tmp_path, commit=False)
    pkg = json.loads((tmp_path / "package.json").read_text())
    pkg["exports"] = {"./route": "./src/p.ts"}
    _json(tmp_path, "package.json", pkg)
    _put(tmp_path, "src/a.ts", _src("a", "import 'fixture/route';"))
    _change(tmp_path)
    _commit(tmp_path)
    _put(tmp_path, "README", "notes")
    _put(tmp_path, "src/p.ts", "/** identity */\n" + _src("p") + "\n")
    assert not _trace(tmp_path).owners and not _trace(tmp_path).full_scope
    for name in ("vite.config.ts", "vitest.config.ts", "vitest.workspace.ts"):
        root = (
            tmp_path.parent
            / tmp_path.name.replace("test_", "cfg_")
            / name.split(".")[0]
            / name
        )
        _diamond(root, commit=False)
        _change(root)
        cfg = _put(root, name, "export default { resolve: {alias:{app:'./src/p.ts'}} }")
        _commit(root)
        cfg.write_text(cfg.read_text().replace("/p.ts", "/u.ts"))
        widened = _trace(root)
        assert (
            not widened.comparison.changes
            and widened.full_scope
            and widened.owners == _owners(ALL)
        )
    import subprocess

    BUNDLE = dict(
        target="ES2022",
        module="ESNext",
        moduleResolution="Bundler",
        skipLibCheck=True,
        types=[],
        noEmit=True,
    )

    for i, kind in enumerate(("paths.txt", "paths.md", "line")):
        project = tmp_path.parent / (tmp_path.name + f"-cfg-{i}")
        _diamond(project, commit=False)
        _change(project)
        _put(project, "src/a.ts", _src("a", "import 'route';"))
        if kind == "line":
            path = "tsconfig.json"
            text = (
                '{\n// note\u2028"compilerOptions":'
                + json.dumps(dict(BUNDLE, baseUrl=".", paths={"route": ["./src/p.ts"]}))
                + ',\n"include":["**/*.ts"]}'
            )
        else:
            path = kind
            _json(
                project, "tsconfig.json", dict(extends="./" + kind, include=["**/*.ts"])
            )
            text = json.dumps(
                dict(
                    compilerOptions=dict(
                        BUNDLE, baseUrl=".", paths={"route": ["./src/p.ts"]}
                    )
                )
            )
        for target in ("p", "u"):
            _put(project, path, text.replace("p.ts", target + ".ts"))
            actual = subprocess.check_output(
                [NODE, "node_modules/typescript/bin/tsc", "--traceResolution"],
                cwd=project,
                text=True,
            )
            assert (
                f"Module name 'route' was successfully resolved to '{project}/src/{target}.ts'"
                in actual
            )
            if target == "p":
                _commit(project)
        impact = _trace(project)
        assert (
            not impact.comparison.changes
            and impact.full_scope
            and impact.widening_reasons
        )
    hidden = tmp_path.parent / (tmp_path.name + "-reference")
    _diamond(hidden, commit=False)
    _change(hidden)
    _put(hidden, "src/a.ts", _src("a", "import {p} from 'route';", "p(x)"))
    _put(hidden, "src/u.ts", _src("u") + "export function p(x:number){return x+1}")
    _json(hidden, "tsconfig.json", dict(files=[], references=[dict(path="./.venv")]))
    for provider in ("p", "u"):
        _json(
            hidden,
            ".venv/tsconfig.json",
            dict(
                compilerOptions=dict(
                    BUNDLE,
                    baseUrl="..",
                    rootDir="..",
                    composite=True,
                    paths={"route": ["./src/" + provider + ".ts"]},
                ),
                include=["../src/**/*.ts"],
            ),
        )
        output = subprocess.check_output(
            [
                NODE,
                "node_modules/typescript/bin/tsc",
                "--project",
                ".venv",
                "--traceResolution",
            ],
            cwd=hidden,
            text=True,
        )
        assert (
            f"Module name 'route' was successfully resolved to '{hidden}/src/{provider}.ts'"
            in output
        )
        (hidden / ".venv/tsconfig.tsbuildinfo").unlink(missing_ok=True)
        if provider == "p":
            _commit(hidden)
    impact = _trace(hidden)
    assert (
        not impact.comparison.changes and impact.full_scope and impact.widening_reasons
    )

    excluded = tmp_path.parent / (tmp_path.name + "-excluded")
    _diamond(excluded, commit=False)
    _change(excluded)
    _put(excluded, "src/a.ts", _src("a", "import {p} from 'route';", "p(x)"))
    _json(
        excluded,
        "tsconfig.json",
        dict(
            compilerOptions=dict(
                BUNDLE, baseUrl=".", paths={"route": [".venv/route.ts", "src/p.ts"]}
            ),
            include=["**/*.ts"],
        ),
    )
    _commit(excluded)
    for path in ("src/p.ts", ".venv/route.ts"):
        if path.startswith(".venv"):
            _put(excluded, path, _src("p", value="x+1"))
        out = subprocess.check_output(
            [NODE, "node_modules/typescript/bin/tsc", "--traceResolution"],
            cwd=excluded,
            text=True,
        )
        assert (
            f"Module name 'route' was successfully resolved to '{excluded}/{path}'"
            in out
        )
    assert _trace(excluded).full_scope

    ambient = tmp_path.parent / (tmp_path.name + "-ambient")
    _diamond(ambient, commit=False)
    _change(ambient)
    _put(
        ambient,
        "tests/u.test.ts",
        "import {test,expect} from 'vitest';import {p} from 'route'; test('binding',()=>expect(p(1)).toBe(1))",
    )
    _commit(ambient)
    for folder, code in (("node_modules", 0), ("tests/node_modules", 1)):
        _json(
            ambient,
            folder + "/route/package.json",
            dict(name="route", type="module", exports="./index.js"),
        )
        _put(ambient, folder + "/route/index.js", "export const p=x=>x+" + str(code))
        run = subprocess.run(
            ["npx", "vitest", "run", "tests/u.test.ts"],
            cwd=ambient,
            env=dict(os.environ, npm_config_offline="true"),
            capture_output=True,
        )
        assert run.returncode == code
    assert _trace(ambient).full_scope

    suffix = tmp_path.parent / (tmp_path.name + "-suffix")
    _diamond(suffix, commit=False)
    _change(suffix)
    _json(
        suffix,
        "tsconfig.json",
        dict(compilerOptions=dict(BUNDLE, moduleSuffixes=["/.venv/index", ""])),
    )
    _commit(suffix)
    for target in ("src/p.ts", "src/p/.venv/index.ts"):
        if ".venv" in target:
            _put(suffix, target, _src("p", value="x+1"))
        out = subprocess.check_output(
            [NODE, "node_modules/typescript/bin/tsc", "--traceResolution"],
            cwd=suffix,
            text=True,
        )
        assert (
            f"Module name './p.js' was successfully resolved to '{suffix}/{target}'"
            in out
        )
    assert _trace(suffix).full_scope
    _json(suffix, "tsconfig.json", dict(compilerOptions=BUNDLE))
    _put(
        suffix,
        "src/bridge.ts",
        '/// <reference path="../.venv/ambient.d.ts" />\nexport {p} from "./p.js";export const bar:number=BAR;',
    )
    _put(suffix, ".venv/ambient.d.ts", "declare const BAR:number;")
    _commit(suffix)
    _put(suffix, ".venv/ambient.d.ts", "declare const BAR:string;")
    assert _trace(suffix).full_scope
    _put(suffix, "src/bridge.ts", 'export {p} from "./p.js"')
    _put(
        suffix,
        "tests/u.test.ts",
        "import {test,expect} from 'vitest'; test('binding',async ()=>{const app=await import // loading\n (`../.venv/route`); expect(app.p(1)).toBe(1)})",
    )
    for route, code in (("route/index.ts", 0), ("route.ts", 1)):
        _put(suffix, ".venv/" + route, "export const p=(x:number)=>x+" + str(code))
        if not code:
            _commit(suffix)
        run = subprocess.run(
            ["npx", "vitest", "run", "tests/u.test.ts"],
            cwd=suffix,
            env=dict(os.environ, npm_config_offline="true"),
            capture_output=True,
        )
        assert run.returncode == code
    assert _trace(suffix).full_scope

    for name, spec in (("direct", "../.venv/route"), ("self", "fixture/route")):
        project = tmp_path.parent / (tmp_path.name + "-" + name)
        _diamond(project, commit=False)
        _change(project)
        if name == "self":
            info = json.loads((project / "package.json").read_text())
            info["exports"] = {"./route": "./.venv/route.js"}
            _json(project, "package.json", info)
        _put(
            project,
            "tests/u.test.ts",
            f"import {{test,expect}} from 'vitest';import {{p}} from '{spec}'; test('route',()=>expect(p(1)).toBe(1))",
        )
        for code in (0, 1):
            route = (
                ("route.ts" if code else "route/index.ts")
                if name == "direct"
                else ("route.js" if code else "route.ts")
            )
            _put(project, ".venv/" + route, "export const p=x=>x+" + str(code))
            if code == 0:
                _commit(project)
            run = subprocess.run(
                ["npx", "vitest", "run", "tests/u.test.ts"],
                cwd=project,
                env=dict(os.environ, npm_config_offline="true"),
                capture_output=True,
            )
            assert run.returncode == code
        assert _trace(project).full_scope
    isolated = tmp_path.parent / (tmp_path.name + "-ambient-types")
    project = isolated / "project"
    _diamond(project, commit=False)
    _change(project)
    implicit = dict(BUNDLE)
    del implicit["types"]
    _json(project, "tsconfig.json", dict(compilerOptions=implicit))
    _put(project, "src/u.ts", _src("u", value="x + EXTRA"))
    _put(
        isolated, "node_modules/@types/extra/index.d.ts", "declare const EXTRA:number;"
    )
    _commit(project)
    for code in (0, 2):
        if code:
            _put(
                project,
                "node_modules/@types/extra/index.d.ts",
                "declare const EXTRA:string;",
            )
        run = subprocess.run(
            [NODE, "node_modules/typescript/bin/tsc", "--listFiles"],
            cwd=project,
            capture_output=True,
            text=True,
        )
        assert (
            run.returncode == code
            and str(
                (project if code else isolated) / "node_modules/@types/extra/index.d.ts"
            )
            in run.stdout
        )
    assert _trace(project).full_scope
    for i, extra_options in enumerate(
        (
            dict(baseUrl="."),
            dict(paths={"fixture/*": ["*/route.ts"]}, baseUrl="."),
            dict(),
        )
    ):
        alternate = tmp_path.parent / (tmp_path.name + f"-secondary-{i}")
        _diamond(alternate, commit=False)
        _change(alternate)
        if i == 2:
            _json(
                alternate,
                "base-package.json",
                dict(compilerOptions=dict(moduleSuffixes=["/.venv/index", ""])),
            )
            _json(
                alternate,
                "tsconfig.json",
                dict(extends="./base-package.json", compilerOptions=BUNDLE),
            )
            candidate = "src/p/.venv/index.ts"
        else:
            key = ("node_modules/route", "node_modules")[i]
            info = json.loads((alternate / "package.json").read_text())
            info["exports"] = {"./" + key: "./src/p.ts"}
            _json(alternate, "package.json", info)
            _json(
                alternate,
                "tsconfig.json",
                dict(compilerOptions=dict(BUNDLE, **extra_options)),
            )
            _put(
                alternate,
                "src/u.ts",
                _src("u", f"import {{p}} from 'fixture/{key}';", "p(x)"),
            )
            candidate = ("fixture/node_modules/route.ts", "node_modules/route.ts")[i]
        _commit(alternate)
        for code in (0, 2):
            if code:
                _put(alternate, candidate, "export const p=(x:number)=>String(x);")
            run = subprocess.run(
                [NODE, "node_modules/typescript/bin/tsc", "--traceResolution"],
                cwd=alternate,
                capture_output=True,
                text=True,
            )
            assert run.returncode == code
            if code:
                assert (
                    str(alternate / candidate) in run.stdout and "TS2322" in run.stdout
                )
        assert _trace(alternate).full_scope

    dynamic = tmp_path.parent / (tmp_path.name + "-vitest-loader")
    _diamond(dynamic, commit=False)
    _change(dynamic)
    _put(
        dynamic,
        "tests/u.test.ts",
        "import {test,expect,vi} from 'vitest';test('binding',async()=>{const app=await vi.importActual('../.venv/route');expect(app.p(1)).toBe(1)})",
    )
    for route, code in (("route/index.ts", 0), ("route.ts", 1)):
        _put(dynamic, ".venv/" + route, "export const p=(x:number)=>x+" + str(code))
        if not code:
            _commit(dynamic)
        run = subprocess.run(
            ["npx", "vitest", "run", "tests/u.test.ts"],
            cwd=dynamic,
            env=dict(os.environ, npm_config_offline="true"),
            capture_output=True,
        )
        assert run.returncode == code
    assert _trace(dynamic).full_scope

    runtime = tmp_path.parent / (tmp_path.name + "-runtime")
    _diamond(runtime, commit=False)
    _change(runtime)
    _put(
        runtime,
        "vite.config.ts",
        "import {readFileSync} from 'node:fs';import {resolve} from 'node:path';export default {resolve:{alias:{app:resolve('src',readFileSync('target.txt','utf8'))}}}",
    )
    _put(
        runtime,
        "tests/a.test.ts",
        "import {test,expect} from 'vitest';import * as app from 'app';test('binding',()=>expect(Object.keys(app)).toContain('p'))",
    )
    for provider, code in (("p.ts", 0), ("u.ts", 1)):
        _put(runtime, "target.txt", provider)
        if not code:
            _commit(runtime)
        run = subprocess.run(
            ["npx", "vitest", "run", "tests/a.test.ts"],
            cwd=runtime,
            env=dict(os.environ, npm_config_offline="true"),
            capture_output=True,
        )
        assert run.returncode == code
    assert _trace(runtime).full_scope

    switched = []
    dump = json.dumps

    def change_resolution(obj, *args, **kw):
        if isinstance(obj, dict) and "compilerOptions" in obj and not switched:
            switched.append(True)
            altered = json.loads((tmp_path / "package.json").read_text())
            altered["exports"]["./route"] = "./src/u.ts"
            (tmp_path / "package.json").write_text(dump(altered))
        return dump(obj, *args, **kw)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(json, "dumps", change_resolution)
        drift = _trace(tmp_path)
    assert switched and drift.full_scope and not drift.reasons
    pkg["exports"]["./route"] = "./src/b.ts"
    _json(tmp_path, "package.json", pkg)
    alone = _trace(tmp_path)
    assert not alone.comparison.changes and alone.full_scope and alone.widening_reasons
    _save(tmp_path, _doc("p", False))
    changed = _trace(tmp_path)
    assert not changed.full_scope and changed.owners == _owners("pabcde")
    shadow = tmp_path / "src/p.js"
    with pytest.MonkeyPatch.context() as mp:
        _node_peer(tmp_path, mp, f'touch "{shadow}"\nexec "{NODE}" "$@"')
        drift = _trace(tmp_path)
        assert shadow.exists() and drift.full_scope and not drift.reasons
    assert _trace(tmp_path).full_scope
    variant = tmp_path / "variant"
    _diamond(variant, commit=False)
    _change(variant)
    provider = json.loads((variant / M).read_text())
    provider["files"]["create"][0]["path"] = "src/p.tsx"
    (variant / "src/p.ts").rename(variant / "src/p.tsx")
    _save(variant, provider)
    _commit(variant)
    _json(variant, "package.json", pkg)
    different = _trace(variant)
    assert (
        different.full_scope
        and different.owners == _owners(ALL)
        and not different.comparison.changes
    )

    # A second contract must not mask an independently retargeted test.
    extra = tmp_path.parent / (tmp_path.name + "-parallel")
    _diamond(extra, commit=False)
    _change(extra)
    _put(
        extra,
        "tests/u.test.ts",
        "import {test,expect} from 'vitest';import * as app from 'fixture/route';test('binding',()=>expect(Object.keys(app)).toContain('p'))",
    )
    for module, code in (("p", 0), ("b", 1)):
        pkg["exports"]["./route"] = "./src/" + module + ".ts"
        _json(extra, "package.json", pkg)
        if code == 0:
            _commit(extra)
        run = subprocess.run(
            ["npx", "vitest", "run", "tests/u.test.ts"],
            cwd=extra,
            env=dict(os.environ, npm_config_offline="true"),
            capture_output=True,
        )
        assert run.returncode == code
    assert _trace(extra).full_scope
    other = _doc("a", False)
    other["verification"] = dict(require=["behavioral"])
    _save(extra, other, "a")
    both = _trace(extra)
    assert both.full_scope and both.owners == _owners(ALL) and both.widening_reasons


@LIVE
def test_stale_index_equal_stat_edits_and_forged_comparisons_cannot_narrow(tmp_path):
    _diamond(tmp_path)
    _change(tmp_path)
    _put(tmp_path, ".maid/cache/dependency-index.json", "{}")
    lock = tmp_path / "package-lock.json"
    old = lock.read_bytes()
    damaged = json.loads(old)
    damaged["packages"][""] = []
    lock.write_text(json.dumps(damaged))
    assert _trace(tmp_path).full_scope
    lock.write_bytes(old)
    src = _put(tmp_path, "src/u.ts", _src("u", "import './u.js';"))
    r = _trace(tmp_path)
    assert not r.full_scope and _owner("u") not in r.owners
    assert _trace(tmp_path, replace(r.comparison, changes=())).full_scope
    with pytest.MonkeyPatch.context() as mp:
        owner = tmp_path / _owner("peer")
        _node_peer(tmp_path, mp, f'cp "{tmp_path/M}" "{owner}"\nexec "{NODE}" "$@"')
        changed = _trace(tmp_path)
        assert owner.exists() and changed.full_scope and not changed.reasons
        assert _owner("peer") in changed.owners or (
            not changed.owners and not changed.graph_digest
        )
        owner.unlink()
    stat = src.stat()
    src.write_text(src.read_text().replace("'./u.js'", "'./p.js'"))
    os.utime(src, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    b = _trace(tmp_path, r.comparison)
    assert (
        not b.full_scope
        and b.graph_digest != r.graph_digest
        and _owner("u") in b.owners
    )
    _put(tmp_path, "src/unknown.svelte", "")
    assert _trace(tmp_path).full_scope


@LIVE
def test_incomplete_mixed_or_ambiguous_history_widens_both_sides(tmp_path):
    _diamond(tmp_path, commit=False)
    other = _put(tmp_path, "extra.py", "pass")
    _commit(tmp_path)
    other.unlink()
    _change(tmp_path)
    r = _trace(tmp_path)
    assert r.full_scope and r.widening_reasons and r.owners == _owners(ALL)
    _commit(tmp_path)
    _save(tmp_path, _doc("p", False))
    (tmp_path / _owner("a")).unlink()
    assert _trace(tmp_path).full_scope
    assert _trace(tmp_path, _compare(tmp_path, ref=None)).full_scope
    invalid = tmp_path / "bad-lock"
    _diamond(invalid, commit=False)
    _change(invalid)
    _commit(invalid)
    data = json.loads((invalid / "package-lock.json").read_bytes())
    data["packages"][""] = []
    _json(invalid, "package-lock.json", data)
    assert _trace(invalid).full_scope

    from pathlib import Path

    root = tmp_path / "drift"
    _diamond(root, commit=False)
    _change(root)
    _commit(root)
    steady = _compare(root)
    assert not steady.changes
    opened = Path.open

    def change_at_read(file, *args, **kwargs):
        if file == root / "package.json" and not switched:
            switched.append(True)
            _save(root, _doc("p", False))
        return opened(file, *args, **kwargs)

    switched = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Path, "open", change_at_read)
        drift = _trace(root, steady)
    assert (
        switched and drift.full_scope and not drift.reasons and _compare(root).changes
    )


def test_empty_and_python_only_comparisons_never_start_typescript(tmp_path):
    import subprocess
    from tests.core.test_compare_semantic_contracts import _base, _doc as python_doc

    p = tmp_path / "python"
    p.mkdir()
    _base(p)
    _put(p, "p.py", "def p(x):return x")
    _put(p, "test_p.py", "import p")
    _commit(p)
    d = python_doc()
    _art(d)["contract"]["requires"] = ["x>1"]
    _save(p, d)

    def guard(cmd, *args, **kwargs):
        assert not any(str(s).endswith("node") or str(s) == "--impact" for s in cmd)
        return launch(cmd, *args, **kwargs)

    t = tmp_path / "ts"
    t.mkdir()
    _base(t, _doc())
    (t / M).write_text("# no change\n" + (t / M).read_text())
    launch = subprocess.Popen
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess, "Popen", guard)
        assert _trace(p).owners == (_owner("p"),)
        forged = replace(
            _compare(p), baseline_commit=_git(p, "rev-parse", "HEAD^{tree}")
        )
        assert _trace(p, forged).full_scope
        assert not _trace(t).owners and not _trace(t).full_scope

    if LIVE.args[0]:
        return
    for mode in (
        "export-paths-with-base",
        "workspace",
        "inherited-base",
        "inherited-paths",
        "quoted",
        "slashes",
        "comments",
        "export-null",
        "export-exact",
        "paths",
        "export-base",
        "export-paths",
        "json",
        "baseUrl",
    ):
        r = tmp_path / mode
        _diamond(r, commit=False)
        _change(r)
        if mode == "workspace":
            pkg = json.loads((r / "package.json").read_bytes())
            _json(r, "package.json", dict(pkg, workspaces=["src"]))
            _json(
                r,
                "src/package.json",
                dict(name="inner", type="module", exports={"./p": "./p.ts"}),
            )
            _put(r, "src/a.ts", _src("a", "import {p} from 'inner/p';", "p(x)"))
        elif mode.startswith("inherited"):
            options = (
                dict(baseUrl="../src")
                if mode == "inherited-base"
                else dict(paths={"fixture/p": ["../src/p.ts"]})
            )
            _json(r, "cfg/base.json", dict(compilerOptions=options))
            _json(
                r,
                "tsconfig.json",
                dict(
                    json.loads((r / "tsconfig.json").read_text()),
                    extends="./cfg/base.json",
                ),
            )
        elif mode == "quoted":
            test = r / "tests/a.test.ts"
            test.write_text(
                test.read_text().replace("{test,expect}", '{test,"expect" as expect}')
            )
        elif mode == "slashes":
            _put(r, "src/bridge.ts", "export {p} from './/p.js'")
        elif mode == "comments":
            test = r / "tests/a.test.ts"
            test.write_text(
                test.read_text().replace(
                    "{test,expect}", "{test, /* note */ // assertions\n expect}"
                )
            )
        elif mode == "json":
            _json(r, "fixtures/example.json", dict(value=2))
        else:
            config = json.loads((r / "tsconfig.json").read_bytes())
            if mode == "export-paths-with-base":
                config["compilerOptions"].update(
                    baseUrl="./src", paths={"fixture/p": ["../src/p.ts"]}
                )
            elif "paths" in mode:
                config["compilerOptions"]["paths"] = {"fixture/p": ["./src/p.ts"]}
            elif mode in ("export-base", "baseUrl"):
                config["compilerOptions"]["baseUrl"] = "."
            if mode.startswith("export"):
                pkg = json.loads((r / "package.json").read_bytes())
                spec = "fixture/p"
                exports = {"./p": "./src/p.ts"}
                if mode == "export-null":
                    exports["./private"] = None
                if mode == "export-exact":
                    spec = "fixture/core"
                    exports = {"./*": "./src/*.ts", "./core": "./src/p.ts"}
                _json(r, "package.json", dict(pkg, exports=exports))
                _put(r, "src/a.ts", _src("a", f"import {{p}} from '{spec}';", "p(x)"))
            _json(r, "tsconfig.json", config)
        _commit(r)
        (r / M).write_text("# format only\n" + (r / M).read_text())
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(subprocess, "Popen", guard)
            clean = _trace(r)
        assert not clean.full_scope and not clean.owners, mode
        _save(r, _doc("p", False))
        assert _trace(r).owners == _owners("pabcde")

    project = tmp_path / "override" / "root"
    _diamond(project, commit=False)
    _change(project)
    _put(project, "src/u.ts", _src("u", value="Math.abs(x)"))
    _commit(project)
    runner = project / "node_modules/vitest/vitest.mjs"
    original = runner.read_bytes()
    assert not _trace(project).full_scope

    def both():
        active = (project / M).read_bytes()
        unchanged = _trace(project)
        _save(project, _doc("p", False))
        changed = _trace(project)
        (project / M).write_bytes(active)
        return unchanged, changed

    mode = runner.stat().st_mode
    runner.unlink()
    missing = both()
    runner.write_bytes(original + b" ")
    runner.chmod(mode)
    altered = both()
    runner.write_bytes(original)
    library = (project / "node_modules/typescript/lib/lib.es5.d.ts").read_text()
    changed = []
    dump = json.dumps

    def override(value, *args, **kwargs):
        if isinstance(value, dict) and "compilerOptions" in value and not changed:
            changed.append(
                _put(
                    project,
                    "node_modules/@typescript/lib-es5/index.d.ts",
                    library.replace("abs(x: number): number", "abs(x: number): string"),
                )
            )
        return dump(value, *args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(json, "dumps", override)
        drift = _trace(project)
    assert changed and drift.full_scope and drift.owners == _owners(ALL)
    changed[0].unlink()
    changed[0].parent.rmdir()
    changed[0].parent.parent.rmdir()
    cases = []
    for base in (project, project.parent):
        candidate = _put(
            base,
            "node_modules/@typescript/lib-es5/index.d.ts",
            library.replace("abs(x: number): number", "abs(x: number): string"),
        )
        cases.extend(both())
        candidate.unlink()
        candidate.parent.rmdir()
    cases.extend((*missing, *altered))
    assert all(x.full_scope and x.owners == _owners(ALL) for x in cases), cases
    for i, exports in enumerate(
        ({"./p": {"import": "./src/p.ts"}}, {"./*": "./src/*.ts"})
    ):
        root = tmp_path / str(i)
        _diamond(root, commit=False)
        _change(root)
        pkg = json.loads((root / "package.json").read_bytes())
        _json(root, "package.json", dict(pkg, exports=exports))
        _put(root, "src/a.ts", _src("a", "import {p} from 'fixture/p';", "p(x)"))
        _commit(root)
        (root / M).write_text("# only formatting\n" + (root / M).read_text())
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(subprocess, "Popen", guard)
            control = _trace(root)
        assert not control.full_scope and not control.owners
        _save(root, _doc("p", False))
        assert _trace(root).owners == _owners("pabcde")


@LIVE
def test_current_to_baseline_crossings_do_not_lose_unowned_hops(tmp_path):
    r = _cross(tmp_path, False)
    assert not r.full_scope and _owner("u") in r.owners
    assert any(
        "src/mid.ts" in x.nodes and set(x.snapshots) == {"baseline", "current"}
        for x in r.reasons
        if x.owner == _owner("u")
    )
