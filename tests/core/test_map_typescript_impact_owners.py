"""Declared reverse edges for the exact sources and test selectors of one side."""

from dataclasses import replace
import os
import subprocess
import pytest
from maid_runner.core.types import (
    Manifest,
    FileSpec,
    FileMode,
    ScopeSpec,
    AcceptanceConfig,
    ArtifactSpec,
    ArtifactKind,
)
from tests.core.test_compare_semantic_contracts import _commit
from tests.core.test_inventory_typescript_impact_inputs import _read, _put
from tests.core.test_resolve_typescript_impact_imports import _project, LIVE, _resolve

P = "src/p.ts"
A = "src/a.ts"
TEST = "tests/a.test.ts"
OTHER = "tests/other.test.ts"
OWNER = "plans/a.manifest.yaml"
RUN = ("npx", "vitest", "run")


def _manifest():
    return Manifest(
        "a",
        OWNER,
        "test",
        ((*RUN, TEST),),
        files_create=(FileSpec(A, (ArtifactSpec(ArtifactKind.FUNCTION, "a"),)),),
    )


def _source(root):
    for name in (A, P, TEST, OTHER):
        _put(root, name, "export {}")
    return _read(root)


def _edges(snapshot, *items):
    from maid_runner.core.typescript_impact_owners import typescript_impact_owner_edges

    return typescript_impact_owner_edges(snapshot, items)


def test_present_sources_shared_owners_and_multiple_outputs_are_bidirectional(tmp_path):
    from maid_runner.core.typescript_impact_owners import typescript_impact_owner_edges

    s = _source(tmp_path)
    a = _manifest()
    p = replace(a.files_create[0], path=P, mode=FileMode.SNAPSHOT)
    b = replace(
        a,
        slug="b",
        source_path="plans/b.manifest.yaml",
        files_create=(),
        files_edit=(replace(a.files_create[0], mode=FileMode.EDIT),),
        files_snapshot=(p,),
    )
    expected = {(f, m.source_path, "owner") for f, m in ((A, a), (A, b), (P, b))}
    expected |= {(m, f, "provides") for f, m, _ in expected}
    expected |= {(TEST, m.source_path, "test") for m in (a, b)}
    assert (
        typescript_impact_owner_edges(s, (a, b))
        == tuple(sorted(expected))
        == _edges(s, b, a)
    )


@LIVE
def test_declared_reads_and_test_imports_compose_without_inventing_call_evidence(
    tmp_path,
):
    _project(
        tmp_path,
        {P: "export const p=1", A: "export const a=2", TEST: "import '../src/p.js'"},
    )
    snap = _read(tmp_path)
    assert _resolve(tmp_path).edges == ((P, TEST),)
    m = _manifest()
    assert (TEST, OWNER, "test") in _edges(snap, m) and (
        P,
        OWNER,
        "read",
    ) not in _edges(snap, m)
    _put(tmp_path, TEST, "export {}")
    assert _resolve(tmp_path).edges == () and (P, OWNER, "read") in _edges(
        _read(tmp_path), replace(m, files_read=(P,))
    )


def test_historical_directory_members_do_not_come_from_the_checkout(tmp_path):
    from tests.core.test_compare_semantic_contracts import _git

    _git(tmp_path, "init", "-q")
    _source(tmp_path)
    oid = _commit(tmp_path)
    (tmp_path / OTHER).unlink()
    _put(tmp_path, "tests/new.test.ts", "export {}")
    m = replace(
        _manifest(), validate_commands=((*RUN, "tests"),), files_read=("tests",)
    )
    for s, path in (
        (_read(tmp_path, oid), OTHER),
        (_read(tmp_path), "tests/new.test.ts"),
    ):
        for kind in ("test", "read"):
            assert {n for n, _, k in _edges(s, m) if k == kind} == {TEST, path}


def test_validate_and_acceptance_targets_preserve_distinct_owners(tmp_path):
    s = _source(tmp_path)
    a = replace(_manifest(), acceptance=AcceptanceConfig(((*RUN, OTHER),)))
    b = replace(
        _manifest(),
        source_path="plans/b.manifest.yaml",
        slug="b",
        validate_commands=(("vitest", "run", OTHER),),
    )
    for manifests in ((a, b), (b, a)):
        assert {edge for edge in _edges(s, *manifests) if edge[-1] == "test"} == {
            (TEST, OWNER, "test"),
            (OTHER, OWNER, "test"),
            (OTHER, b.source_path, "test"),
        }


@LIVE
def test_overlapping_vitest_filters_cover_all_matches_or_widen(tmp_path):
    files = (TEST, "nested/" + TEST, OTHER)
    _project(
        tmp_path,
        {
            A: "export const a=1",
            **{k: "import {test} from 'vitest';test('ok',()=>{})" for k in files},
        },
        vitest=True,
    )
    output = subprocess.check_output(
        ["npx", "vitest", "list", TEST, "--filesOnly"],
        cwd=tmp_path,
        text=True,
        env=dict(os.environ, npm_config_offline="true"),
    )
    assert "nested/" + TEST in output and OTHER not in output
    cases = (([TEST, "-t", OTHER], set(files[:2])), (["nothing.test.ts"], set()))
    for filters, expected in cases:
        actual = subprocess.run(
            ["npx", "vitest", "list", *filters, "--filesOnly"],
            cwd=tmp_path,
            text=True,
            capture_output=True,
            env=dict(os.environ, npm_config_offline="true"),
        )
        assert set(actual.stdout.strip().splitlines()) == expected
    for filters, _ in cases:
        with pytest.raises(ValueError):
            _edges(
                _read(tmp_path),
                replace(_manifest(), validate_commands=((*RUN, *filters),)),
            )
    edges = _edges(_read(tmp_path), _manifest())
    assert {n for n, _, k in edges if k == "test"} == set(files[:2])

    def listed():
        return set(
            subprocess.check_output(
                ["npx", "vitest", "list", "tests/", "--filesOnly"],
                cwd=tmp_path,
                text=True,
                env=dict(os.environ, npm_config_offline="true"),
            )
            .strip()
            .splitlines()
        )

    _put(tmp_path, "tests-old/b.test.ts", "export {}")
    folder = replace(_manifest(), validate_commands=((*RUN, "tests/"),))
    assert listed() == set(files)
    assert {n for n, _, k in _edges(_read(tmp_path), folder) if k == "test"} == listed()
    for ext in ("mtsx", "ctsx", "mjsx", "cjsx"):
        name = "tests/special.test." + ext
        file = _put(tmp_path, name, "export {}")
        assert name in listed()
        with pytest.raises(ValueError):
            _edges(_read(tmp_path), folder)
        file.unlink()
    from tests.core.test_compare_semantic_contracts import _git

    for sub in (".venv", ".pytest_cache", ".maid/cache"):
        name = sub + "/" + TEST
        file = _put(tmp_path, name, "import '../../src/p.js'")
        assert name in listed()
        _git(tmp_path, "add", "-f", name)
        oid = _commit(tmp_path)
        with pytest.raises(ValueError):
            _edges(_read(tmp_path), folder)
        file.unlink()
        with pytest.raises(ValueError):
            _edges(_read(tmp_path, oid), folder)
        assert _edges(_read(tmp_path), folder)
        file.symlink_to(tmp_path / TEST)
        with pytest.raises(ValueError):
            _edges(_read(tmp_path), folder)
        file.unlink()


def test_implicit_discovery_wrappers_and_nonexecuting_modes_cannot_certify_edges(
    tmp_path,
):
    s = _source(tmp_path)
    for cmd in (
        RUN,
        (*RUN, "--passWithNoTests", TEST),
        (*RUN, "--config", TEST),
        (*RUN, "--root", "x", TEST),
        (*RUN, "--help", TEST),
        (*RUN, "-t", TEST),
        (*RUN, "*.ts"),
        ("npx", "vitest", "list", TEST),
        ("npm", "test", TEST),
        ("echo", TEST),
        ("sh", "-c", "vitest run " + TEST),
    ):
        with pytest.raises(ValueError):
            _edges(s, replace(_manifest(), validate_commands=(cmd,)))
    _put(tmp_path, "vitest.config.ts", "export default {}")
    with pytest.raises(ValueError):
        _edges(_read(tmp_path), _manifest())
    assert _edges(s, _manifest())


def test_retired_absent_and_scope_only_paths_do_not_create_owners(tmp_path):
    s = _source(tmp_path)
    m = _manifest()
    absent = replace(m.files_create[0], path=P, status="absent")
    scoped = replace(
        m,
        files_snapshot=(absent,),
        files_scope=(ScopeSpec(OTHER, "permission only"),),
        supersedes=("old",),
    )
    assert _edges(s, scoped) == _edges(s, m)
    assert all(
        "old" not in edge and P not in edge and OTHER not in edge
        for edge in _edges(s, scoped)
    )

    # The effective chain preserves file entries with no artifacts left.
    previous = replace(
        m, files_create=(replace(m.files_create[0], artifacts=()),), files_read=(P,)
    )
    new = replace(
        m,
        slug="new",
        source_path="plans/new.manifest.yaml",
        files_create=(),
        files_edit=(replace(m.files_create[0], mode=FileMode.EDIT),),
    )
    expected = {
        (A, new.source_path, "owner"),
        (new.source_path, A, "provides"),
        (P, OWNER, "read"),
        (TEST, OWNER, "test"),
        (TEST, new.source_path, "test"),
    }
    assert set(_edges(s, previous, new)) == expected
    partial = replace(
        previous,
        files_create=(FileSpec(A, (ArtifactSpec(ArtifactKind.FUNCTION, "survivor"),)),),
    )
    assert set(_edges(s, partial, new)) == expected | {
        (A, OWNER, "owner"),
        (OWNER, A, "provides"),
    }


def test_missing_linked_or_ambiguous_inputs_prevent_partial_edges(tmp_path):
    s = _source(tmp_path)
    m = _manifest()
    for bad in (
        replace(m, files_read=("missing.ts",)),
        replace(m, files_read=("../p.ts",)),
        replace(m, source_path=A),
        replace(m, validate_commands=((*RUN, "missing.test.ts"),)),
    ):
        with pytest.raises(ValueError):
            _edges(s, bad)
    for stale in (
        replace(s, digest="v1:" + "0" * 64),
        replace(s, files=s.files[:-1]),
        replace(s, source_paths=()),
        replace(s, files=tuple((k, b"changed") for k, _ in s.files)),
    ):
        with pytest.raises(ValueError):
            _edges(stale, m)
    (tmp_path / A).unlink()
    assert (A, OWNER, "owner") in _edges(s, m)
    with pytest.raises(ValueError):
        _edges(_read(tmp_path), m)
    (tmp_path / A).symlink_to(tmp_path / P)
    with pytest.raises(ValueError):
        _edges(_read(tmp_path), m)
    with pytest.raises(ValueError):
        _edges(s, m, m)


def test_acceptance_only_edge_selects_the_owner_without_authorizing_execution(tmp_path):
    s = _source(tmp_path)
    m = replace(_manifest(), acceptance=AcceptanceConfig(((*RUN, OTHER),)))
    assert (OTHER, OWNER, "test") in _edges(s, m)
    assert m.validate_commands == ((*RUN, TEST),)
    assert (OTHER, OWNER, "test") not in _edges(s, replace(m, acceptance=None))
