"""Real Git, approved locks and offline Vitest for TypeScript impact selection."""

import os
import json
import shutil
import yaml
import hashlib
from copy import deepcopy
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
import pytest
from maid_runner.cli.commands._main import main
from tests.core.test_trace_typescript_contract_impact import (
    _diamond,
    _owner,
    _owners,
    ALL,
    M,
    _src,
)
from tests.core.test_inventory_typescript_impact_inputs import _put
from tests.core.test_compare_semantic_contracts import _commit, _git, _save
from tests.core.test_resolve_typescript_impact_imports import LIVE

pytestmark = LIVE


def _cli(root, args, code=0):
    out = StringIO()
    with pytest.MonkeyPatch.context() as mp, redirect_stdout(out), redirect_stderr(out):
        mp.chdir(root)
        mp.setenv("npm_config_offline", "true")
        rc = main(args)
    assert rc == code, out.getvalue()[:3000]
    return json.loads(out.getvalue()) if "--json" in args else out.getvalue()


def _lock(root, n):
    path = root / f"src/{n}.ts"
    original = path.read_bytes()
    path.write_text(_src(n, value="x+1"))
    old = (root / ".maid/plan-locks" / (n + ".lock.json")).exists()
    try:
        _cli(
            root,
            ["plan", "revise" if old else "lock", _owner(n)]
            + (
                [
                    "--reason",
                    "Exercise the revised owner contract with failing validation",
                ]
                if old
                else []
            ),
        )
    finally:
        path.write_bytes(original)
    assert json.loads((root / ".maid/plan-locks" / (n + ".lock.json")).read_bytes())[
        "red_evidence"
    ]["red"]


def _prepare(root):
    _diamond(root, commit=False)
    for n in ALL:
        _lock(root, n)
    _commit(root)
    d = yaml.safe_load((root / M).read_text())
    d["verification"] = dict(require=["behavioral"])
    _save(root, d)
    _lock(root, "p")


@pytest.fixture(scope="module")
def locked(tmp_path_factory):
    root = tmp_path_factory.mktemp("approved")
    _prepare(root)
    return root


@pytest.fixture(autouse=True)
def isolate(locked, tmp_path, monkeypatch):
    shutil.copytree(locked, tmp_path, dirs_exist_ok=True, symlinks=True)
    marker = _log(tmp_path)
    tools = tmp_path.parent / (tmp_path.name + "-tools")
    for name in ("npx", "node"):
        tool = _put(
            tools,
            name,
            f'#!/bin/sh\nprintf "%s\\n" "{name} $*" >> "{marker}"\nexec "{shutil.which(name)}" "$@"\n',
        )
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("npm_config_offline", "true")


def _log(root):
    return root.parent / (root.name + ".runs")


def _ran(root):
    return sorted(
        item
        for line in _log(root).read_text().splitlines()
        if line.startswith("npx vitest run ")
        for item in line.split()[3:]
    )


def _expected(names="pabcde"):
    return sorted(f"tests/{n}.test.ts" for n in names)


def _edit(root, n, **fields):
    d = yaml.safe_load((root / _owner(n)).read_text())
    d.update(fields)
    _save(root, d, n)
    _lock(root, n)


def _baseline(root):
    # Keep the provider's approved requirement as the only pending manifest edit.
    pending = (root / M).read_bytes()
    (root / M).write_text(_git(root, "show", "HEAD:" + M))
    _commit(root)
    (root / M).write_bytes(pending)


HAND = [
    "verify",
    "--profile",
    "handoff",
    "--file-tracking-scope",
    "task",
    "--since",
    "HEAD",
]
VIEW = ["--summary", "--obligations", M, "--json"]


def _capture(root, cmd=HAND):
    return _cli(root, cmd + VIEW)


def _inspect(root, data, code=0):
    f = _put(root.parent, root.name + ".saved", json.dumps(data))
    return _cli(root, ["obligations", M, "--report", str(f), "--json"], code)


def _seal(d):
    report = d["obligations"]
    report.pop("provenance")
    report["provenance"] = hashlib.sha256(
        json.dumps(
            [report["context_digest"], d["success"], report],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def _graph(d):
    return d["obligations"]["typescript_impact"]


def test_assess_preserves_command_and_reports_exact_candidates_without_running_project_code(
    tmp_path,
):
    result = _cli(tmp_path, ["assess", "--since", "HEAD", "--json"])
    assert result["verify_command"] in _cli(tmp_path, ["assess", "--since", "HEAD"])
    impact = result["contract_impact"]
    assert not impact["full_scope"] and impact["owners"] == list(_owners("pabcde"))
    assert not impact["observed_calls"] and impact["reasons"] and not _ran(tmp_path)
    assert result["verify_argv"][-2:] == ["--since", "HEAD"]


def test_printed_verify_and_handoff_block_an_unchanged_failing_transitive_owner(
    tmp_path,
):
    _cli(tmp_path, HAND)
    bad = tmp_path / "src/e.ts"
    good = bad.read_text()
    bad.write_text(_src("e", value="x+1"))
    _baseline(tmp_path)
    assert _git(tmp_path, "diff", "--name-only") == M
    assessed = _cli(tmp_path, ["assess", "--since", "HEAD", "--json"])
    for cmd in (assessed["verify_argv"][1:], HAND):
        _log(tmp_path).write_text("")
        report = _cli(tmp_path, cmd + ["--json"], 1)
        assert not report["success"] and "plan_lock" in str(report["passed_stages"])
        assert "tests" in str(report["findings"]) and _ran(tmp_path) == _expected()
    bad.write_text(good)
    assert _cli(tmp_path, HAND + ["--json"])["success"]


def test_shared_commands_and_multiple_policies_retain_owner_attribution(tmp_path):
    for n in "ab":
        _edit(
            tmp_path,
            n,
            assumptions=[
                dict(
                    id="remote" + n,
                    dependency="Example",
                    guarantee="Stable",
                    evidence="external",
                )
            ],
            validate=["npx vitest run tests/a.test.ts tests/b.test.ts"],
            verification={"require": ["behavioral"]},
        )
    _baseline(tmp_path)
    _log(tmp_path).write_text("")
    r = _capture(tmp_path)
    assert _ran(tmp_path) == _expected()
    assert sorted(
        row["manifest"]
        for row in r["requirements"]
        if row["rule"] == "tests" and row["status"] == "satisfied"
    ) == list(_owners("abp"))
    assert sorted(r["obligations"]["trust_boundaries"]["selected"]) == list(
        _owners("ab")
    )
    assert _inspect(tmp_path, r)["success"]


def test_full_and_changed_scope_checks_remain_independent_of_impact(tmp_path):
    # Give the bridge explicit tracking in the repository-wide control.
    _edit(
        tmp_path,
        "p",
        files=dict(
            yaml.safe_load((tmp_path / M).read_text())["files"],
            scope=[dict(path="src/bridge.ts", reason="Barrel")],
            read=["tests/p.test.ts"],
        ),
    )
    _log(tmp_path).write_text("")
    r = _capture(
        tmp_path,
        ["verify", "--since", "HEAD", "--require-plan-lock", "--require-red-evidence"],
    )
    assert _ran(tmp_path) == _expected(ALL) and _inspect(tmp_path, r)["success"]
    forged = deepcopy(r)
    _graph(forged)["scopes"]["test_scope"] = "task"
    _seal(forged)
    assert "error" in _inspect(tmp_path, forged, 2)
    _edit(
        tmp_path,
        "p",
        files=dict(
            create=yaml.safe_load((tmp_path / M).read_text())["files"]["create"],
            read=["tests/p.test.ts", "src/bridge.ts"],
        ),
    )
    lock = tmp_path / ".maid/plan-locks/e.lock.json"
    before = lock.read_bytes()
    _put(tmp_path, "src/bridge.ts", "export {p} from './p.js';\n")
    result = _cli(tmp_path, HAND + ["--keep-going", "--json"], 1)
    assert "changed_scope" in str(result["findings"]) and lock.read_bytes() == before


def test_missing_baselines_incomplete_graphs_and_midrun_drift_block_or_widen(tmp_path):
    assert "E116" in str(_cli(tmp_path, ["assess", "--since", "missing", "--json"], 2))
    assert "E115" in str(_cli(tmp_path, ["assess", "--json"], 2))
    _put(tmp_path, "vite.config.ts", "export default {}")
    assert _cli(tmp_path, ["assess", "--since", "HEAD", "--json"])["contract_impact"][
        "full_scope"
    ]
    (tmp_path / "vite.config.ts").unlink()
    tool = Path(shutil.which("npx"))
    tool.write_text(tool.read_text().replace("exec ", "echo ' ' >> src/u.ts\nexec "))
    r = _cli(tmp_path, HAND + ["--json"], 1)
    assert "contract_impact" in str(r["findings"])
    for target in (".maid/plan-locks/e.lock.json", "README.md"):
        tool.write_text(tool.read_text().replace("src/u.ts", target))
        changed = _cli(tmp_path, HAND + ["--json"], 1)
        assert "contract_impact" in str(changed["findings"])
        tool.write_text(tool.read_text().replace(target, "src/u.ts"))
    _commit(tmp_path)
    plan = tmp_path / M
    plan.write_text("# formatting only\n" + plan.read_text())
    prior = (tmp_path / "src/u.ts").read_bytes()
    _log(tmp_path).write_text("")
    empty = _cli(tmp_path, HAND + ["--json"], 1)
    assert (
        empty["contract_impact"]["owners"] == []
        and not empty["contract_impact"]["full_scope"]
    )
    assert (tmp_path / "src/u.ts").read_bytes() != prior and _ran(
        tmp_path
    ) == _expected("p")
    assert (
        "contract_impact" in str(empty["findings"])
        and " --impact " not in _log(tmp_path).read_text()
    )


def test_v11_saved_graph_reconstructs_selection_without_starting_node(tmp_path):
    import socket

    # Use the relative address so long checkout or pytest paths fit AF_UNIX.
    with socket.socket(socket.AF_UNIX) as daemon, pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        daemon.bind(".maid/serve.sock")
        r = _capture(tmp_path)
        assert _inspect(tmp_path, r)["success"]
    (tmp_path / ".maid/serve.sock").unlink()
    assert _ran(tmp_path) == _expected()
    _log(tmp_path).unlink()
    view = _inspect(tmp_path, r)["obligations"]
    assert view["version"] == 11 and view["inspection"] == "historical-unverified"
    graph = _graph(r)
    assert graph["selected"] == list(_owners("pabcde")) and graph["ordinary"] == [M]
    assert all(graph[s]["edges"] for s in ("baseline", "current"))
    assert not any(
        x in json.dumps(graph)
        for x in (str(tmp_path), "export function", "./bridge.js", "devDependencies")
    )
    assert not _log(tmp_path).exists()
    assert r["obligations"]["provenance"]
    _seal(r)
    assert _inspect(tmp_path, r)["success"] and not _log(tmp_path).exists()


def test_stale_or_inconsistent_reports_cannot_authorize_live_verification(tmp_path):
    r = _capture(tmp_path)
    _log(tmp_path).unlink()
    for edit in (
        lambda d: _graph(d)["current"]["edges"].pop(),
        lambda d: _graph(d)["baseline"]["edges"].reverse(),
        lambda d: _graph(d)["current"].update(resolver_digest="fake"),
        lambda d: _graph(d)["current"].update(secret="extra"),
        lambda d: d["obligations"]["contract_impact"]["owners"].pop(),
        lambda d: d["obligations"].pop("version"),
        lambda d: d["obligations"].update(version=7),
        lambda d: d["obligations"].pop("typescript_impact"),
    ):
        fake = deepcopy(r)
        edit(fake)
        _seal(fake)
        assert "error" in _inspect(tmp_path, fake, 2)
    forged = deepcopy(r)
    o = forged["obligations"]
    o.pop("typescript_impact")
    o["version"] = 7
    _seal(forged)
    assert "error" in _inspect(tmp_path, forged, 2)
    _put(tmp_path, "src/u.ts", _src("u", value="x+1"))
    assert "error" in _inspect(tmp_path, r, 2) and not _log(tmp_path).exists()
    _put(tmp_path, "src/e.ts", _src("e", value="x+1"))
    assert not _cli(tmp_path, HAND + ["--json"], 1)["success"]


def test_historical_v7_to_v10_and_python_only_paths_keep_their_behavior(tmp_path):
    # Exercise Python v7 directly. Pinned suites exercise v8–v10.
    from tests.cli.test_enforce_contract_impact import _project, _VERIFY

    py = tmp_path.parent / (tmp_path.name + "-python")
    py.mkdir()
    with pytest.MonkeyPatch.context() as mp:
        _project(py, mp, small=True)
        legacy = _capture(py, _VERIFY)
        assert legacy["obligations"]["version"] == 7 and _inspect(py, legacy) == legacy
        fake = deepcopy(legacy)
        report = fake["obligations"]
        scopes = dict(
            test_scope="task",
            plan_lock_scope="repository",
            file_tracking_scope="repository",
        )
        report["version"] = 11
        report["typescript_impact"] = dict(
            scopes=scopes,
            mode="task",
            widened=False,
            ordinary=[M],
            selected=report["contract_impact"]["owners"],
            baseline={"unknown": "extra"},
            current=None,
        )
        report["context_digest"] = hashlib.sha256(
            json.dumps(
                [report["context_digest"], scopes],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        _seal(fake)
        assert "error" in _inspect(py, fake, 2)
    assert not _log(tmp_path).exists()
    r = _capture(
        tmp_path,
        [
            "verify",
            "--require-plan-lock",
            "--file-tracking-scope",
            "task",
            "--since",
            "HEAD",
        ],
    )
    assert r["obligations"]["version"] == 11
    assert (
        _graph(r)["scopes"]["test_scope"] == "repository"
        and _ran(tmp_path) == _expected()
    )


def test_unsupported_required_producers_and_missing_evidence_cannot_pass(tmp_path):
    _edit(tmp_path, "e", verification=dict(require=["runtime", "knockout"]))
    _baseline(tmp_path)
    r = _cli(tmp_path, HAND + ["--json"], 1)
    assert {
        row["rule"]
        for row in r["requirements"]
        if row["manifest"] == _owner("e") and row["status"] == "unsupported"
    } == {"coverage", "knockout"}
    # A missing independent plan lock still blocks the handoff.
    (tmp_path / ".maid/plan-locks/p.lock.json").unlink()
    denied = _cli(tmp_path, HAND + ["--keep-going", "--json"], 1)
    assert "plan_lock" in str(denied["findings"])


def test_behavioral_only_provider_without_semantic_checks_binds_the_precise_report(
    tmp_path,
):
    o = _capture(tmp_path)["obligations"]
    assert (
        o["version"] == 11
        and "semantic_checks" not in o
        and o["policy"]["selected"] == [M]
    )
    assert o["typescript_impact"]["scopes"] == dict(
        test_scope="task", file_tracking_scope="task", plan_lock_scope="repository"
    )


def test_prior_full_scope_without_pinned_tools_never_requires_node_on_inspection(
    tmp_path,
):
    _put(tmp_path, "package.json", '{"type":"module"}')
    r = _capture(tmp_path)
    assert (
        r["obligations"]["version"] == 7
        and r["obligations"]["contract_impact"]["full_scope"]
    )
    _log(tmp_path).unlink()
    assert _inspect(tmp_path, r)["success"] and not _log(tmp_path).exists()


def test_resealed_reports_cannot_drop_changed_owners_outside_impact_or_switch_scope(
    tmp_path,
):
    _edit(tmp_path, "u", goal="Ordinary owner changed independently")
    _log(tmp_path).write_text("")
    r = _capture(tmp_path)
    assert _ran(tmp_path) == _expected(ALL)
    assert (
        _graph(r)["ordinary"] == list(_owners("pu"))
        and _owner("u") not in r["obligations"]["contract_impact"]["owners"]
    )
    assert _inspect(tmp_path, r)["success"]
    for keys in (("ordinary",), ("selected",), ("ordinary", "selected")):
        f = deepcopy(r)
        for key in keys:
            _graph(f)[key].remove(_owner("u"))
        _seal(f)
        assert "error" in _inspect(tmp_path, f, 2)
    f = deepcopy(r)
    _graph(f)["scopes"]["plan_lock_scope"] = "task"
    _seal(f)
    assert "error" in _inspect(tmp_path, f, 2)


def test_acceptance_dependencies_never_replace_required_validate_results(tmp_path):
    _put(tmp_path, "tests/extra.test.ts", (tmp_path / "tests/p.test.ts").read_text())
    _edit(tmp_path, "u", acceptance=dict(tests=["npx vitest run tests/extra.test.ts"]))
    _baseline(tmp_path)
    _log(tmp_path).write_text("")
    r = _capture(tmp_path)
    assert not r["obligations"]["contract_impact"]["full_scope"] and _ran(
        tmp_path
    ) == _expected(ALL)
    _put(tmp_path, "src/u.ts", _src("u", value="x+1"))
    assert not _cli(tmp_path, HAND + ["--json"], 1)["success"]
