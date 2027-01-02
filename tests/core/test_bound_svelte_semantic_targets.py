"""Exercise Kit boundaries with public metadata, binding and execution APIs."""

import os
import pytest
import yaml

from maid_runner.core.manifest import validate_manifest_schema, load_manifest
from maid_runner.core.semantic_backend import resolve_semantic_backend
from maid_runner.core.semantic_contract import semantic_contract_digest
from maid_runner.core.typescript_contract import (
    prepare_typescript_contract,
    prepare_typescript_transition,
)
from maid_runner.core.typescript_program import (
    resolve_typescript_program,
    resolve_typescript_transition_program,
)
from maid_runner.core.typescript_evidence import run_typescript_check
from maid_runner.core.typescript_generation import run_typescript_generated_check
from maid_runner.core.typescript_transition_evidence import (
    run_typescript_transition_check,
)
from tests.core.test_declare_typescript_contracts import _data, _art
from tests.core.test_declare_typescript_transitions import _data as transition, _load
from tests.core.test_resolve_typescript_programs import _project, GOOD, TS, LIVE


def _artifact(root, doc):
    file = root / "sample.manifest.yaml"
    file.write_text(yaml.safe_dump(doc))
    return load_manifest(file).files_create[0].artifacts[0]


def test_ordinary_shared_and_server_utilities_keep_typescript_identity(tmp_path):
    ref = _artifact(tmp_path, _data())
    for path in (
        "src/lib/pricing.ts",
        "src/lib/price#1.ts",
        "tools/C#/src/lib/pricing.ts",
        "src/hooks.server/helper.ts",
        "src/hooks/indexer.ts",
        "src/lib/server/discount.ts",
        "price.server.ts",
        "src/routes/group/pricing.ts",
        "svelte-tools/entry.ts",
        "src/lib/hooks.ts",
    ):
        doc = _data(path)
        assert not validate_manifest_schema(doc)
        art = _artifact(tmp_path, doc)
        assert resolve_semantic_backend(path, art, "property") == "typescript"
        assert prepare_typescript_contract(path, art).candidate_count == 65536
        assert semantic_contract_digest(art) == semantic_contract_digest(ref)
        assert resolve_semantic_backend(path, art, "runtime") is None
        assert resolve_semantic_backend(path, art, "knockout") is None


def test_kit_entrypoints_generated_paths_and_virtual_specifiers_fail_passively(
    tmp_path,
):
    doc = _data()
    _art(doc).update(
        args=[],
        returns="boolean",
        contract=dict(domains={}, ensures=[dict(id="ok", expression="result == True")]),
    )
    art = _artifact(tmp_path, doc)
    marker = tmp_path / "invoked"
    node = tmp_path / "node"
    node.write_text(f'#!/bin/sh\ntouch "{marker}"\nexit 1\n')
    node.chmod(0o755)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
        for path in (
            "src/routes/+page.server.ts",
            "app/src/routes/(store)/[item]/+layout@.ts",
            "src/routes/+layout.server.ts",
            "src/routes/+page.ts",
            "src/routes/+layout.ts",
            "src/routes/+server.ts",
            "src/hooks.ts",
            "src/hooks/index.ts",
            "src/hooks.client/index.ts",
            "src/hooks.server/index.ts",
            "src/hooks.server.ts",
            "src/hooks.client.ts",
            "src/lib/cart.remote.ts",
            "./.svelte-kit/generated/pricing.ts",
            "app/.svelte-kit/types/entry.ts",
            "src/routes/$types.ts",
            "./$lib/pricing.ts",
            "$env/static/private.ts",
            "$app/state.ts",
            "virtual:pricing.ts",
        ):
            assert resolve_semantic_backend(path, art, "property") is None, path
            with pytest.raises(ValueError):
                prepare_typescript_contract(path, art)
            data = _data(path)
            for section in ("create", "edit", "snapshot"):
                d = dict(
                    data,
                    files={
                        section: data["files"]["create"],
                        "read": data["files"]["read"],
                    },
                )
                if section == "snapshot":
                    d["type"] = "snapshot"
                assert any(
                    f"files.{section}.0.artifacts.0.contract" in e
                    for e in validate_manifest_schema(d)
                )
    assert not marker.exists()


def test_component_module_instance_and_rune_targets_get_located_diagnostics(tmp_path):
    for path, body in (
        ("Widget.svelte", "<script module>"),
        ("Widget.svelte", "<script>"),
        ("Widget.svelte", "<button>"),
        ("store.svelte.ts", "export const x=$state(0)"),
        ("store.svelte.ts", GOOD),
        ("store.svelte.js", "export const x=$state(0)"),
    ):
        (tmp_path / path).write_text(body + "PRIVATE")
        errors = validate_manifest_schema(_data(path))
        assert any(
            "files.create.0.artifacts.0.contract" in e and "svelte" in e.lower()
            for e in errors
        )
        assert "PRIVATE" not in str(errors) and "Python" not in str(errors)


def test_scalar_generated_and_transition_plans_cannot_be_rebound_to_kit_targets(
    tmp_path,
):
    generated = _data()
    _art(generated)["contract"].update(
        strategy="generated",
        generation=dict(seed=11, examples=3, max_attempts=10, shrink_steps=25),
    )
    for data, bind, run, resolve in (
        (
            _data(),
            prepare_typescript_contract,
            run_typescript_check,
            resolve_typescript_program,
        ),
        (
            generated,
            prepare_typescript_contract,
            run_typescript_generated_check,
            resolve_typescript_program,
        ),
        (
            transition(),
            prepare_typescript_transition,
            run_typescript_transition_check,
            resolve_typescript_transition_program,
        ),
    ):
        art = _load(tmp_path, data)
        plan = bind("lib.ts", art)
        for name in (
            "src/routes/+page.server.ts",
            "src/lib/price.svelte.ts",
            "$lib/cart.ts",
            ".svelte-kit/virtual.ts",
            "src/routes/Card.svelte",
        ):
            for operation in (run, resolve):
                with pytest.raises(ValueError):
                    operation(tmp_path, name, plan, 5, 65536)


@LIVE
def test_framework_only_sources_block_required_properties_without_running_project_code(
    tmp_path,
):
    _project(tmp_path)
    data = _data()
    _art(data)["contract"]["domains"] = {n: dict(min=0, max=1) for n in "ab"}
    plan = prepare_typescript_contract(TS, _artifact(tmp_path, data))
    positive = run_typescript_check(tmp_path, TS, plan, 15, 65536)
    assert (
        positive.complete and positive.checked == 4 and positive.status == "satisfied"
    )
    marker = tmp_path / "called"
    for body in (
        "import '$lib/other';" + GOOD,
        "import type {PageLoad} from './$types';" + GOOD,
        "import 'svelte';" + GOOD,
        "import 'virtual:kit';" + GOOD,
        "import '$app/server';" + GOOD,
        GOOD.replace("Math.max(a,b)", "$state(a)"),
        GOOD.replace("Math.max(a,b)", "getRequestEvent().locals.price"),
        f"import {{writeFileSync}} from 'node:fs';writeFileSync('{marker}','x');"
        + GOOD,
    ):
        (tmp_path / TS).write_text(body)
        result = run_typescript_check(tmp_path, TS, plan, 15, 65536)
        assert (
            not result.complete
            and not result.checked
            and result.status == "unsupported"
        )
        assert all(p.first_failure is None for p in result.properties)
        assert not marker.exists()


def test_nonsemantic_svelte_validation_and_python_contracts_keep_existing_behavior(
    tmp_path,
):
    for name in ("Widget.svelte", "state.svelte.ts", "src/routes/+page.server.ts"):
        d = _data(name)
        del _art(d)["contract"]
        assert not validate_manifest_schema(d)
        assert (
            resolve_semantic_backend(name, _artifact(tmp_path, d), "property") is None
        )
    py = _data("price.py")
    a = _art(py)
    a["returns"] = "int"
    for arg in a["args"]:
        arg["type"] = "int"
    assert (
        resolve_semantic_backend("price.py", _artifact(tmp_path, py), "property")
        == "python"
    )
