"""Candidate ownership on independently versioned dependency graphs."""

from .test_compare_semantic_contracts import _compare, _git, _doc, _save, _commit, _art


def _owners(names):
    return tuple(sorted(f"manifests/{n}.manifest.yaml" for n in names))


def _project(root):
    _git(root, "init", "-q")
    for n, edges in dict(p="", a="p", b="", c="abe", d="c", e="d", u="").items():
        doc = _doc(n)
        if n == "b":
            doc["files"]["read"].append("p.py")
        _save(root, doc, n)
        (root / f"{n}.py").write_text(
            "".join(f"import {k}\n" for k in edges) + f"def {n}(x):return x\n"
        )
        (root / f"test_{n}.py").write_text(
            f"from {n} import {n}\ndef test_ok():assert {n}(2)==2"
        )
    _commit(root)
    _change(root)


def _change(root):
    d = _doc()
    _art(d)["contract"]["requires"] = ["x > 0"]
    _save(root, d)


def _impact(root, comparison=None):
    from maid_runner.core.contract_impact import trace_contract_dependents

    return trace_contract_dependents(root, "manifests", comparison or _compare(root))


def test_diamond_cycle_and_long_tail_reach_each_owner_once_without_control(tmp_path):
    from maid_runner.core.contract_impact import ContractImpact

    _project(tmp_path)
    r = _impact(tmp_path)
    assert isinstance(r, ContractImpact) and r.comparison == _compare(tmp_path)
    assert r.owners == _owners("pabcde") and not r.full_scope and not r.widening_reasons
    assert r.graph_digest and {x.owner for x in r.reasons} == set(r.owners)


def test_deleted_import_and_removed_read_keep_historical_reason_paths(tmp_path):
    _project(tmp_path)
    (tmp_path / "a.py").write_text("def a(x):return x")
    _save(tmp_path, _doc("b"), "b")
    r = _impact(tmp_path)
    assert r.owners == _owners("pabcde")
    for n, kind in [("a", "import"), ("b", "read")]:
        assert any(
            x.owner in _owners(n) and kind in x.edge_kinds and "baseline" in x.snapshots
            for x in r.reasons
        )

    # Both old edges still matter if this is the first contract on the file.
    d = _doc()
    del _art(d)["contract"]
    _save(tmp_path, d)
    _git(tmp_path, "restore", "a.py", "manifests/b.manifest.yaml")
    _commit(tmp_path)
    _change(tmp_path)
    (tmp_path / "a.py").write_text("def a(x):return x")
    _save(tmp_path, _doc("b"), "b")
    added = _impact(tmp_path)
    assert [change.kind for change in added.comparison.changes] == ["added"]
    assert not added.full_scope and added.owners == _owners("pabcde")
    assert len(added.reasons) == len(added.owners)
    by_owner = {x.owner: x for x in added.reasons}
    assert by_owner[_owners("p")[0]].snapshots == ("current",)
    assert "baseline" in by_owner[_owners("a")[0]].snapshots
    _commit(tmp_path)
    _save(tmp_path, d)
    removed = _impact(tmp_path)
    assert [change.kind for change in removed.comparison.changes] == ["removed"]
    assert removed.owners == _owners("p") and len(removed.reasons) == 1
    assert removed.reasons[0].snapshots == ("current",)


def test_renamed_provider_and_superseded_consumer_resolve_to_active_successors(
    tmp_path,
):
    _project(tmp_path)
    d = _doc()
    d["files"]["create"][0]["path"] = "provider.py"
    _save(tmp_path, d)
    (tmp_path / "p.py").rename(tmp_path / "provider.py")
    for name in ("test_p", "a"):
        (tmp_path / (name + ".py")).write_text("import provider")
    b = _doc("b")
    b["supersedes"] = ["b"]
    _save(tmp_path, b, "successor")
    r = _impact(tmp_path)
    assert not r.full_scope and r.owners == _owners(
        ["p", "a", "successor", "c", "d", "e"]
    )


def test_historical_consumers_continue_into_new_current_dependents(tmp_path):
    _project(tmp_path)
    (tmp_path / "a.py").write_text("def a(x):return x")
    (tmp_path / "u.py").write_text("import a")
    r = _impact(tmp_path)
    assert not r.full_scope and r.owners == _owners("pabcdeu")
    assert any(
        x.owner in _owners("u") and {"baseline", "current"} <= set(x.snapshots)
        for x in r.reasons
    )


def test_shared_owners_test_imports_and_ownerless_intermediates_propagate(tmp_path):
    _project(tmp_path)
    (tmp_path / "bridge.py").write_text("import p")
    (tmp_path / "test_u.py").write_text("import bridge")
    _save(tmp_path, _doc("a"), "second")
    r = _impact(tmp_path)
    assert not r.full_scope and r.owners == _owners([*"pabcdeu", "second"])

    (tmp_path / "test_u.py").write_text("import u")
    directory = tmp_path / "tests/pins"
    directory.mkdir(parents=True)
    (directory / "test_consumer.py").write_text(
        "import p\ndef test_example(): assert p.p(1)==1"
    )
    u = _doc("u")
    u["files"]["read"] = ["tests/pins"]
    u["validate"] = ["python -m pytest tests/pins"]
    _save(tmp_path, u, "u")
    impact = _impact(tmp_path)
    assert not impact.full_scope and _owners("u")[0] in impact.owners

    test = directory / "test_consumer.py"
    test.write_text("import u\ndef test_example(): assert u.u(1)==1")
    u["files"]["read"] = ["tests/pins/test_consumer.py"]
    u["validate"] = ["python -m pytest tests/pins/test_consumer.py"]
    _save(tmp_path, u, "u")
    (directory / "__init__.py").write_text("")
    for name in ("__init__.py", "conftest.py"):
        hook = directory.parent / name
        hook.write_text("import p")
        hooked = _impact(tmp_path)
        assert not hooked.full_scope and _owners("u")[0] in hooked.owners
        hook.unlink()
    assert _owners("u")[0] not in _impact(tmp_path).owners
    (directory / "test_consumer.py").unlink()
    (tmp_path / "test_extra.py").write_text(
        "import p\ndef test_extra(): assert p.p(1)==1"
    )
    u = _doc("u")
    for command in (
        'bash -c "python -m pytest test_u.py test_extra.py -q"',
        "python -m pytest -q",
    ):
        u["validate"] = [command]
        _save(tmp_path, u, "u")
        impact = _impact(tmp_path)
        assert _owners("u")[0] in impact.owners


def test_relative_imports_and_initializers_resolve_against_the_correct_snapshot(
    tmp_path,
):
    _project(tmp_path)
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from . import adapter")
    (pkg / "adapter.py").write_text("from p import p")
    (tmp_path / "u.py").write_text("import pkg")
    r = _impact(tmp_path)
    assert not r.full_scope and r.owners == _owners("pabcdeu")

    (tmp_path / "src").mkdir()
    (tmp_path / "src/p.py").write_text("def p(x):return x")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\npythonpath=["src"]\n'
    )
    assert _impact(tmp_path).full_scope


def test_stable_shortest_reasons_preserve_edge_kinds_without_claiming_calls(tmp_path):
    from maid_runner.core.contract_impact import ImpactReason

    _project(tmp_path)
    r = _impact(tmp_path)
    assert r == _impact(tmp_path)
    for reason in r.reasons:
        assert isinstance(reason, ImpactReason) and reason.seed.file_path == "p.py"
        assert (
            len(reason.nodes) == len(reason.edge_kinds) + 1 == len(reason.snapshots) + 1
        )
        assert "call" not in reason.edge_kinds
    assert any("read" in x.edge_kinds for x in r.reasons)
    assert not r.observed_calls


def test_observed_calls_never_filter_conservative_candidates(tmp_path, monkeypatch):
    _project(tmp_path)
    (tmp_path / "a.py").write_text("import p\nraise RuntimeError('do not load')")
    r = _impact(tmp_path)
    assert r.owners == _owners("pabcde") and r.observed_calls == ()
    (tmp_path / "plugin.py").write_text("import p")
    with monkeypatch.context() as mp:
        mp.setenv("PYTEST_PLUGINS", "plugin")
        assert _impact(tmp_path).full_scope
    cfg = tmp_path / "pytest.ini"
    cfg.write_text("[pytest]\naddopts = -p plugin\n")
    assert _impact(tmp_path).full_scope
    _save(tmp_path, _doc())
    _commit(tmp_path)
    cfg.unlink()
    _change(tmp_path)
    assert _impact(tmp_path).full_scope


def test_dynamic_unresolved_and_unsupported_imports_widen_scope(tmp_path):
    _project(tmp_path)
    for source in [
        "from importlib import import_module as load\nload(name)",
        "__import__(name)",
        """p = __builtins__["__import__"]("p")""",
        """p = globals()["__builtins__"]["__import__"]("p")""",
        """def helper(): pass
p = helper.__globals__["__builtins__"]["__import__"]("p")""",
        "from p.missing import item",
        "import missing_local",
        "from . import p",
        "import pkgutil\npkgutil.resolve_name('p:p')",
        "from runpy import run_module as load\nload('p')",
        "import builtins as b\nb.exec('import p')",
    ]:
        (tmp_path / "u.py").write_text(source)
        r = _impact(tmp_path)
        assert (
            r.full_scope and r.owners == _owners("pabcdeu") and r.widening_reasons
        ), source
    (tmp_path / "u.py").write_text("")
    for suffix in ("ts", "cc", "cxx", "scala", "swift", "lua", "sh"):
        source = tmp_path / f"unsupported.{suffix}"
        source.write_text("unsupported")
        assert _impact(tmp_path).full_scope, suffix
        source.unlink()


def test_missing_files_parse_failures_and_resource_limits_prevent_partial_success(
    tmp_path,
):
    _project(tmp_path)
    doc = _doc("u")
    doc["files"]["create"][0]["path"] = "unknown.custom"
    _save(tmp_path, doc, "u")
    assert _impact(tmp_path).full_scope
    doc = _doc("u")
    doc["validate"] = ["python -m pytest test_u.py test_absent.py"]
    _save(tmp_path, doc, "u")
    assert _impact(tmp_path).full_scope
    doc = _doc("u")
    doc["files"]["read"].append("missing.txt")
    _save(tmp_path, doc, "u")
    assert _impact(tmp_path).full_scope
    _save(tmp_path, _doc("u"), "u")
    (tmp_path / "u.py").write_text("invalid syntax !")
    assert _impact(tmp_path).full_scope
    (tmp_path / "u.py").unlink()
    assert _impact(tmp_path).full_scope


def test_stale_source_index_or_changed_comparison_cannot_narrow_selection(tmp_path):
    _project(tmp_path)
    comparison = _compare(tmp_path)
    before = _impact(tmp_path, comparison)
    (tmp_path / "u.py").write_text("import p")
    after = _impact(tmp_path, comparison)
    assert (
        after.owners == _owners("pabcdeu") and after.graph_digest != before.graph_digest
    )
    (tmp_path / "u.py").write_text("import unknown_dependency")
    wide = _impact(tmp_path, comparison)
    assert wide.full_scope and wide.graph_digest
    (tmp_path / "a.py").write_text("import p\n# changed")
    assert _impact(tmp_path, comparison).graph_digest != wide.graph_digest
    _save(tmp_path, _doc())
    assert _impact(tmp_path, comparison).full_scope


def test_empty_complete_comparison_adds_no_graph_impact(tmp_path):
    _project(tmp_path)
    _save(tmp_path, _doc())
    (tmp_path / "u.py").write_text("__import__(name)")
    r = _impact(tmp_path)
    assert not r.full_scope and not r.owners and not r.reasons


def test_incomplete_comparison_or_ambiguous_lineage_selects_all_active_owners(tmp_path):
    _project(tmp_path)
    r = _impact(tmp_path, _compare(tmp_path, None))
    assert r.full_scope and r.widening_reasons and r.owners == _owners("pabcdeu")
    (tmp_path / "manifests/a.manifest.yaml").unlink()
    assert _impact(tmp_path).full_scope
