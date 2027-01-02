"""Exact Git and working byte inventories alongside existing typed endpoint changes."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
import json
import os
import pytest
from tests.core.test_compare_semantic_contracts import (
    _art,
    _save,
    _base,
    _git,
    _commit,
    _compare,
)
from tests.core.test_declare_typescript_transitions import _data as _withdrawal


def _doc(name="p", contract=True):
    a = dict(
        kind="function",
        name=name,
        args=[dict(name="x", type="number")],
        returns="number",
    )
    if contract:
        a["contract"] = dict(
            domains=dict(x=dict(min=0, max=3)),
            ensures=[dict(id="identity", expression="result == x")],
        )
    test = "tests/" + name + ".test.ts"
    return dict(
        schema="2",
        goal=name,
        type="feature",
        files=dict(
            create=[dict(path="src/" + name + ".ts", artifacts=[a])], read=[test]
        ),
        validate=["npx vitest run " + test],
    )


def _read(root, commit=None):
    from maid_runner.core.typescript_impact_snapshot import (
        read_typescript_impact_snapshot,
    )

    return read_typescript_impact_snapshot(root, commit)


def _put(root, path, text):
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def test_native_scalar_generated_and_state_changes_preserve_endpoint_identity(tmp_path):
    for i, d in enumerate((_doc(), _withdrawal())):
        root = tmp_path / str(i)
        root.mkdir()
        _base(root, d)
        for mode in (
            ("requires", "policy", "counterexample_inputs")
            if i == 0
            else ("order", "preserves", "predicate")
        ):
            changed = deepcopy(d)
            c = _art(changed)["contract"]
            if mode == "requires":
                c["requires"] = ["x > 0"]
            elif mode == "policy":
                c.update(
                    strategy="generated",
                    generation=dict(seed=7, examples=2, max_attempts=5, shrink_steps=1),
                )
            elif mode == "order":
                c["state"]["fields"].reverse()
            elif mode == "preserves":
                c["preserves"][0]["path"] = "account.balance"
            elif mode == "predicate":
                c["ensures"][1][
                    "expression"
                ] = "account.balance == old(account.balance)"
            else:
                c[mode] = True
            _save(root, changed)
            (one,) = _compare(root).changes
            assert (
                one.kind == "modified"
                and one.before.owner == one.after.owner
                and one.before.digest != one.after.digest
            )


def test_requirement_only_and_assumption_edits_include_uncontracted_callables(tmp_path):
    d = _doc(contract=False)
    d["assumptions"] = [
        dict(id="api", dependency="P", guarantee="first", evidence="mocked")
    ]
    _art(d)["assumption_ids"] = ["api"]
    _base(tmp_path, d)
    for mode in ("manifest", "local", "guarantee", "evidence"):
        changed = deepcopy(d)
        if mode in ("manifest", "local"):
            (changed if mode == "manifest" else _art(changed))["verification"] = dict(
                require=["behavioral"]
            )
        else:
            changed["assumptions"][0][mode] = "external"
        _save(tmp_path, changed)
        result = _compare(tmp_path)
        assert not result.widening_reasons and [x.kind for x in result.changes] == [
            "modified"
        ]


def test_formatting_defaults_outcomes_and_resolver_edits_are_not_contract_changes(
    tmp_path,
):
    d = _doc()
    _put(tmp_path, "tsconfig.json", '{"compilerOptions":{"paths":{"p":["./old.ts"]}}}')
    _base(tmp_path, d)
    before = _read(tmp_path)
    d["outcome"] = dict(status="partial", summary="notes")
    _art(d)["contract"].update(mode="pure", strategy="exhaustive", requires=[])
    _save(tmp_path, d).write_text("# cosmetic\n" + json.dumps(d, sort_keys=True))
    assert _read(tmp_path).digest == before.digest
    _put(tmp_path, "tsconfig.json", '{"compilerOptions":{"paths":{"p":["./new.ts"]}}}')
    assert _read(tmp_path).digest != before.digest
    c = _compare(tmp_path)
    assert not c.changes and not c.widening_reasons


def test_removals_moves_and_replacements_retain_both_owner_paths(tmp_path):
    d = _doc()
    _put(tmp_path, "src/p.ts", "export function p(x:number){return x}")
    _base(tmp_path, d)
    d["supersedes"] = ["p"]
    d["files"]["create"][0]["path"] = "src/moved.ts"
    _save(tmp_path, d, "successor")
    r = _compare(tmp_path)
    assert {c.kind for c in r.changes} == {"removed", "added"}
    assert {e.file_path for c in r.changes for e in (c.before, c.after) if e} == {
        "src/p.ts",
        "src/moved.ts",
    }
    assert "src/p.ts" in _read(tmp_path).source_paths


def test_pinned_history_and_live_inputs_never_borrow_files(tmp_path):
    from maid_runner.core.typescript_impact_snapshot import TypeScriptImpactSnapshot

    root = tmp_path
    path = _put(root, "src/p.ts", "PRIVATE")
    _put(root, "configs/base.jsonc", "{}")
    _base(root, _doc(), folder="plans")
    old = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-qb", "side")
    path.write_text("side")
    other = _commit(root)
    _git(root, "checkout", "-qb", "next", old)
    path.write_text("next")
    _commit(root)
    path.write_text("staged")
    _git(root, "add", "src/p.ts")
    path.write_text("latest")
    (root / "configs/base.jsonc").unlink()
    _put(root, "src/new.ts", "export {}")
    _save(root, _doc("new"), "new", folder="plans")
    base = _compare(root, other, "base-ref", folder="plans")
    assert base.baseline_commit == old and base.changes
    assert _compare(root, other, folder="plans").baseline_commit == other
    original = _read(root, old)
    current = _read(root)
    assert (
        type(original) is TypeScriptImpactSnapshot
        and original.commit == old
        and current.commit is None
    )
    with pytest.raises(FrozenInstanceError):
        original.digest = "bad"
    assert original.files == (("configs/base.jsonc", b"{}"), ("src/p.ts", b"PRIVATE"))
    assert current.source_paths == ("src/new.ts", "src/p.ts")
    assert dict(current.files)["src/p.ts"] == b"latest"
    assert "configs/base.jsonc" not in dict(current.files)
    assert "PRIVATE" not in repr(original) and not original.widening_reasons
    assert (
        original.digest
        and original.digest != current.digest
        and _read(root, old) == original
    )


def test_ignored_new_candidates_and_equal_stat_edits_change_inventory(tmp_path):
    _put(tmp_path, ".gitignore", "ignored/\n")
    src = _put(tmp_path, "src/p.ts", "export const x=1")
    _base(tmp_path, _doc())
    a = _read(tmp_path)
    stat = src.stat()
    src.write_text("export const x=2")
    os.utime(src, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    b = _read(tmp_path)
    _put(tmp_path, "ignored/new.ts", "export {}")
    c = _read(tmp_path)
    assert (
        len({a.digest, b.digest, c.digest}) == 3 and "ignored/new.ts" in c.source_paths
    )
    _put(tmp_path, ".maid/cache/noise.ts", "noise")
    _put(tmp_path, "node_modules/foreign/index.ts", "export {}")
    assert c == _read(tmp_path)
    _put(tmp_path, "src/p.js", "shadow")
    assert _read(tmp_path).digest != c.digest
    assert not _compare(tmp_path).changes
    first = tmp_path / "one"
    first.mkdir()
    _base(first, _doc())
    expected = {
        p: "{}"
        for p in (
            ".gitignore",
            "nested/package.json",
            ".maid/helper.ts",
            ".maid/outcomes.json/source.ts",
            ".maid/tsconfig.json",
            "shared/custom.json",
            "tsconfig.json",
            "nested/tsconfig.json",
            "package-lock.json",
            "pnpm-workspace.yaml",
            "vitest.config.ts",
            "src/helpers.d.ts",
            "tests/x.test.ts",
            "src/barrel.ts",
        )
    }
    expected["tsconfig.json"] = '{"extends":"./shared/custom.json"}'
    for name, value in expected.items():
        _put(first, name, value)
    for name in (
        "run-review-request.json",
        "run-review.json",
        "outcomes-enrichment-prompt.json",
        "serve.pid",
        "run-reviews/last.json",
    ):
        _put(first, ".maid/" + name, "noise")
    oid = _commit(first)
    _git(first, "commit", "--allow-empty", "-qm", "same tree")
    second = tmp_path / "two"
    second.mkdir()
    for name, value in expected.items():
        _put(second, name, value)
    snapshots = [
        _read(first, oid),
        _read(first, _git(first, "rev-parse", "HEAD")),
        _read(first),
        _read(second),
    ]
    import socket

    with pytest.MonkeyPatch.context() as mp, socket.socket(socket.AF_UNIX) as server:
        mp.chdir(first)
        server.bind(".maid/serve.sock")
        assert _read(first) == snapshots[2]
    for side in snapshots:
        assert side.digest and not side.widening_reasons
        assert dict(side.files) == {k: v.encode() for k, v in expected.items()}
    assert len({side.digest for side in snapshots}) == 4
    for name, value in expected.items():
        _put(first, name, value + " ")
        changed = _read(first)
        assert (
            changed.digest
            and changed.digest != snapshots[2].digest
            and dict(changed.files)[name] == (value + " ").encode()
        )
        _put(first, name, value)
    assert _read(first, oid) == snapshots[0]


def test_unsafe_incomplete_or_oversize_snapshots_cannot_be_precise(tmp_path):
    _base(tmp_path, _doc())
    src = _put(tmp_path, "src/a.ts", "export {}")
    import subprocess

    blob = _git(tmp_path, "hash-object", "-w", str(src))

    def tree(lines):
        return subprocess.check_output(
            ["git", "mktree"], cwd=tmp_path, text=True, input=lines
        ).strip()

    row = f"100644 blob {blob}\tfoo.ts\n"
    sub = tree(row)
    histories = [
        _git(tmp_path, "commit-tree", tree(row + extra), "-m", "ambiguous")
        for extra in (row, f"040000 tree {sub}\t.\n", f"040000 tree {sub}\tfoo.ts\n")
    ]
    assert all(_read(tmp_path, ref).widening_reasons for ref in histories)
    doc = tmp_path / "alias.md"
    doc.symlink_to(src)
    linked = _commit(tmp_path)
    assert _read(tmp_path, linked).widening_reasons
    doc.unlink()
    _git(tmp_path, "add", "-u")
    _git(
        tmp_path,
        "update-index",
        "--add",
        "--cacheinfo",
        "160000," + linked + ",dependency",
    )
    assert _read(tmp_path).widening_reasons
    (tmp_path / "dependency").mkdir()
    assert _read(tmp_path).widening_reasons
    _git(tmp_path, "update-index", "--force-remove", "dependency")
    (tmp_path / "dependency").rmdir()
    assert _read(tmp_path).digest and "src/a.ts" not in repr(_read(tmp_path))
    link = tmp_path / "link.ts"
    link.symlink_to(src)
    oid = _commit(tmp_path)
    for snapshot in (_read(tmp_path), _read(tmp_path, oid)):
        assert not snapshot.files and not snapshot.digest and snapshot.widening_reasons
    link.unlink()
    link.hardlink_to(src)
    assert _read(tmp_path).widening_reasons
    link.unlink()
    _put(tmp_path, "src/A.ts", "export {}")
    assert not _read(tmp_path).digest
    (tmp_path / "src/A.ts").unlink()
    with src.open("wb") as f:
        f.truncate(128 * 1024 * 1024 + 1)
    assert _read(tmp_path).widening_reasons


def test_missing_history_and_invalid_equal_chains_widen_without_node(tmp_path):
    data = _doc()
    _art(data)["contract"]["unknown"] = True
    _base(tmp_path, data)
    marker = tmp_path / "called"
    node = _put(tmp_path, "bin/node", "#!/bin/sh\ntouch " + str(marker) + "\n")
    node.chmod(0o755)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", str(node.parent) + os.pathsep + os.environ["PATH"])
        assert _compare(tmp_path).widening_reasons
        for ref in ("HEAD", "--all", "0" * 40, "../invalid"):
            bad = _read(tmp_path, ref)
            assert bad.widening_reasons and not bad.digest and not bad.files
    assert not marker.exists()
