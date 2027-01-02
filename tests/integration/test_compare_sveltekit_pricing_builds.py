"""Compare real offline static builds and standalone evidence."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import pytest
from tests.cli.test_verify_sveltekit_pricing_leaf import (
    INPUTS,
    REPO,
    _approve,
    _modules,
    _verify,
    _write,
    LIVE,
)

FIXTURE = REPO / "tests/fixtures/sveltekit-pricing"
LIB = Path("src/lib")
HELPER = LIB / "server/discount.ts"
ROUTE = Path("src/routes/+page.server.ts")


def _tree(case):
    from tools.sveltekit_pricing import sveltekit_pricing_project

    return sveltekit_pricing_project(case)


def _app(tmp, case="correct"):
    tree = _tree(case)
    if not (FIXTURE / "node_modules/@sveltejs/kit").is_dir():
        pytest.skip(
            "run npm ci --prefix tests/fixtures/sveltekit-pricing before live acceptance"
        )
    root = tmp / "app"
    _write(root, tree)
    _modules(root, FIXTURE)
    return root


def _stage(app):
    inputs = {k: (app / LIB / k).read_text() for k in INPUTS}
    return _approve(app.parent / "standalone/src/lib", inputs)


def _same(root, leaf):
    for name in INPUTS:
        assert (root / LIB / name).read_bytes() == (leaf / name).read_bytes()


def _run(root, success=True):
    proc = subprocess.run(
        ["node", "node_modules/vitest/vitest.mjs", "run", "tests/kit.test.ts"],
        cwd=root,
        timeout=100,
        text=True,
        capture_output=True,
        env=dict(os.environ, npm_config_offline="true", NO_COLOR="1"),
    )
    output = proc.stdout + proc.stderr
    assert (proc.returncode == 0) == success, output[-2200:]
    return output


def _edit(f, a, b):
    s = f.read_text()
    assert a in s
    f.write_text(s.replace(a, b))


def test_sveltekit_pricing_project_preserves_the_leaf_and_uses_isolated_locked_tooling(
    tmp_path,
):
    from tools.sveltekit_pricing import pricing_leaf_project, sveltekit_pricing_project

    with pytest.raises(ValueError):
        sveltekit_pricing_project("unknown")
    for case in ("correct", "exclusive", "divergent"):
        tree = sveltekit_pricing_project(case)
        assert (
            set(
                (
                    "src/app.html",
                    "src/routes/+page.svelte",
                    str(ROUTE),
                    str(HELPER),
                    "tests/kit.test.ts",
                    "vitest.config.ts",
                )
            )
            <= tree.keys()
        )
        for key, value in pricing_leaf_project(
            "exclusive" if case == "exclusive" else "correct"
        ).items():
            assert tree["src/lib/" + key] == value
        for k in ("package.json", "package-lock.json"):
            assert tree[k] == (FIXTURE / k).read_text()
        pkg = json.loads(tree["package.json"])
        assert pkg["private"] and pkg["type"] == "module"
        assert json.loads(tree["package-lock.json"])["lockfileVersion"] == 3
        assert pkg["devDependencies"] == {
            "@sveltejs/kit": "2.70.4",
            "@sveltejs/adapter-static": "3.0.11",
            "@sveltejs/vite-plugin-svelte": "7.4.0",
            "typescript": "5.9.3",
            "vite": "8.4.5",
            "vitest": "4.1.7",
            "svelte": "5.63.0",
        }
        tree.clear()
        assert sveltekit_pricing_project(case)
    assert not list(tmp_path.iterdir())


@LIVE
def test_kit_build_consumes_the_declared_source_through_the_server_route(tmp_path):
    app = _app(tmp_path)
    assert "$lib/pricing" in (app / HELPER).read_text()
    assert "$lib/server/discount" in (app / ROUTE).read_text()
    marker = tmp_path / "built"
    with (app / ROUTE).open("a") as stream:
        stream.write(
            f'\nimport {{ writeFileSync }} from "node:fs"; writeFileSync({json.dumps(str(marker))}, "observed");'
        )
    _run(app)
    assert marker.read_text() == "observed" and not (app / ".svelte-kit").exists()
    assert not (app / "build").exists()


@LIVE
def test_node_and_prerender_match_all_302_prices_and_the_oracle(tmp_path):
    app = _app(tmp_path)
    leaf = _stage(app)
    _same(app, leaf)
    _verify(leaf)
    assert "302 prices matched" in _run(app)
    _same(app, leaf)
    config = app / LIB / "tsconfig.json"
    d = json.loads(config.read_text())
    d["compilerOptions"]["noEmit"] = True
    config.write_text(json.dumps(d))
    assert "standalone" in _run(app, False)


@LIVE
def test_exclusive_threshold_fails_even_when_both_builds_agree(tmp_path):
    app = _app(tmp_path, "exclusive")
    leaf = _stage(app)
    _verify(leaf, True)
    assert "price rule" in _run(app, False)
    _same(app, leaf)


@LIVE
def test_kit_only_divergence_fails_despite_a_green_leaf(tmp_path):
    app = _app(tmp_path, "divergent")
    leaf = _stage(app)
    _verify(leaf)
    assert "price mismatch" in _run(app, False)
    _same(app, leaf)


@LIVE
def test_identical_decoy_and_changed_build_inputs_cannot_stand_in_for_the_leaf(
    tmp_path,
):
    app = _app(tmp_path)
    (app / LIB / "decoy").mkdir()
    shutil.copyfile(app / LIB / "pricing.ts", app / LIB / "decoy/pricing.ts")
    _edit(app / HELPER, "$lib/pricing", "$lib/decoy/pricing")
    assert "pricing source" in _run(app, False)
    _edit(app / HELPER, "$lib/decoy/pricing", "$lib/pricing")
    route = app / ROUTE
    saved = route.read_text()
    route.write_text(
        "import {price} from '$lib/decoy/pricing';\n"
        + saved.replace("discount(n, m)", "price(n, m)")
    )
    assert "pricing source" in _run(app, False)
    route.write_text(
        saved.replace("function load()", "async function load()")
        .replace(
            "const rows = [];",
            "if (discount(0,false)!==0) throw Error('bad'); const {price} = await import('$lib/decoy/pricing'); const rows=[];",
        )
        .replace("discount(n, m)", "price(n, m)")
    )
    assert "pricing source" in _run(app, False)
    route.write_text(saved)
    page = app / "src/routes/+page.svelte"
    original = page.read_text()
    page.write_text(
        original.replace(
            "<script>", "<script>import {price} from '$lib/decoy/pricing';"
        ).replace(
            "prices(data.rows)", "prices(data.rows.map(([n,m])=>[n,m,price(n,m)]))"
        )
    )
    assert "pricing source" in _run(app, False)
    page.write_text(original)
    config = app / LIB / "tsconfig.json"
    config_text = config.read_text()
    config.write_text(
        json.dumps(dict(json.loads(config_text), files=["decoy/pricing.ts"]))
    )
    assert "standalone" in _run(app, False)
    config.write_text(config_text)
    target = app / LIB / "pricing.ts"
    original = target.read_bytes()
    with (app / ROUTE).open("a") as stream:
        stream.write(
            f'\nimport {{ appendFileSync }} from "node:fs"; appendFileSync({json.dumps(str(target))}," ");'
        )
    assert "changed" in _run(app, False) and target.read_bytes() != original


@LIVE
def test_malformed_missing_and_duplicate_pricing_rows_never_pass(tmp_path):
    app = _app(tmp_path)
    fn = app / HELPER
    original = fn.read_text()
    for expr in ("-0", "NaN", "Infinity", "'100'", "undefined", "null"):
        fn.write_text(
            "import { price } from '$lib/pricing'; export function discount(n:number,m:boolean){return n===100 && m ? "
            + expr
            + " : price(n,m)}"
        )
        assert "invalid price" in _run(app, False)
    fn.write_text(original)
    route = app / ROUTE
    for action in (
        "rows.pop()",
        "rows.push(rows[0])",
        "rows[1]=rows[0]",
        "rows[1][1]=1",
        "rows[1][0]=151",
    ):
        route.write_text(
            "import {discount} from '$lib/server/discount'; export const prerender=true;export function load(){ const rows=[]; for(let n=0;n<=150;n++)for(const m of [false,true]) rows.push([n,m,discount(n,m)]);"
            + action
            + ";return {rows}}"
        )
        assert "invalid rows" in _run(app, False)


def test_absent_framework_tools_or_a_failed_build_cannot_reuse_previous_output(
    tmp_path,
):
    tree = _tree("correct")
    missing = tmp_path / "unprovisioned"
    _write(missing, tree)
    if not shutil.which("node"):
        pytest.skip("Node unavailable for unprovisioned Vitest check")
    assert "MODULE_NOT_FOUND" in _run(missing, False)
    app = _app(tmp_path)
    (app / "build").mkdir()
    (app / "build/index.html").write_text("old")
    (app / ROUTE).write_text("invalid route !!!")
    assert "Kit build failed" in _run(app, False)
    assert (app / "build/index.html").read_text() == "old"
