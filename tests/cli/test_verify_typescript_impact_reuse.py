"""End-to-end checks on externally observed compiler launches, freshness and scheduling."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import subprocess
import textwrap
from importlib.resources import files
from pathlib import Path
import pytest
from tests.cli.test_enforce_typescript_contract_impact import (
    locked as locked,
    isolate as isolate,
    HAND,
    _capture,
    _cli,
    _ran,
    _log,
    _expected,
    _graph,
    _inspect,
)
from tests.core.test_trace_typescript_contract_impact import _src, _owners, ALL, M
from tests.core.test_resolve_typescript_impact_imports import LIVE
from tests.core.test_compare_semantic_contracts import _git
from tests.core.test_inventory_typescript_impact_inputs import _put

pytestmark = LIVE


def _calls(root):
    return (
        sum(" --impact " in line for line in _log(root).read_text().splitlines())
        if _log(root).exists()
        else 0
    )


def _change_during_tests(root, action):
    tool = Path(shutil.which("npx"))
    tool.write_text(tool.read_text().replace("exec ", action + "\nexec "))


def _impact(root):
    return _cli(root, ["assess", "--since", "HEAD", "--json"])["contract_impact"]


def _same_stat(path, original, new):
    st = path.stat()
    old = path.read_bytes()
    assert original in old and len(original) == len(new)
    path.write_bytes(old.replace(original, new, 1))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def test_published_requirement_edit_revalidates_unchanged_consumers_and_blocks_on_failure(
    tmp_path,
):
    repo = Path(__file__).resolve().parents[2]
    guide = (repo / "docs/semantic-verification.md").read_text()
    assert "typescript-contract-impact" in guide
    example = (
        (repo / "docs/reference/examples.rst")
        .read_text()
        .split(".. _typescript-contract-impact:")[1]
    )
    code = textwrap.dedent(
        example.split(".. code-block:: python\n\n", 1)[1].split(
            "\n.. end-impact-example", 1
        )[0]
    )
    import sys

    run = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=150,
    )
    assert run.returncode == 0, run.stderr[-1300:]
    assert (
        "blocked E" in run.stdout
        and "repaired" in run.stdout
        and "historical edge" in run.stdout
        and "full scope" in run.stdout
    )
    assert (
        _ran(tmp_path).count("tests/u.test.ts") == 2
    )  # the red control and the full fallback


def test_removed_imports_still_reach_unchanged_owners_after_cache_warmup(tmp_path):
    assert _capture(tmp_path)["success"]
    _put(tmp_path, "src/a.ts", _src("a"))
    _log(tmp_path).write_text("")
    data = _capture(tmp_path)
    assert _ran(tmp_path) == _expected()
    assert any(
        "baseline" in reason["snapshots"] and "src/a.ts" in reason["nodes"]
        for reason in data["obligations"]["contract_impact"]["reasons"]
    )


def test_unchanged_final_check_reuses_each_snapshot_without_waiving_freshness(tmp_path):
    first = _capture(tmp_path)
    assert _calls(tmp_path) == 2 and _ran(tmp_path) == _expected()
    assert _inspect(tmp_path, first)["success"] and _calls(tmp_path) == 2
    second = _capture(tmp_path)
    assert _calls(tmp_path) == 4 and _graph(first) == _graph(second)
    large = tmp_path / "large.txt"
    _put(tmp_path, ".gitignore", (tmp_path / ".gitignore").read_text() + "large.txt\n")
    large.write_bytes(b"x" * (33 << 20))
    _log(tmp_path).write_text("")
    assert (
        _capture(tmp_path)["success"]
        and _calls(tmp_path) == 2
        and _ran(tmp_path) == _expected()
    )
    large.unlink()
    # A warm import retarget outside the provider closure widens.
    meta = tmp_path / "package.json"
    package = json.loads(meta.read_bytes())
    package["exports"] = {"./route": "./src/p.ts"}
    meta.write_text(json.dumps(package))
    _put(tmp_path, "src/a.ts", _src("a", "import {p} from 'fixture/route';", "p(x)"))
    assert not _impact(tmp_path)["full_scope"]
    _same_stat(meta, b"./src/p.ts", b"./src/u.ts")
    assert _impact(tmp_path)["full_scope"]


def _edit_after_vitest(root, target):
    launcher = Path(shutil.which("npx"))
    original = launcher.read_text()
    before = target.read_bytes()
    try:
        launcher.write_text(
            original.replace("exec ", "")
            + f'rc=$?\necho "# edited" >> "{target}"\nexit "$rc"\n'
        )
        installed = target.read_bytes()
        report = _cli(root, HAND + ["--json"], 1)
        assert (
            "contract_impact" in str(report["findings"])
            and target.read_bytes() != installed
        )
        return report["contract_impact"]
    finally:
        target.write_bytes(before)
        launcher.write_text(original)


def test_byte_and_negative_lookup_changes_invalidate_warm_graphs(tmp_path):
    assert not _edit_after_vitest(tmp_path, Path(shutil.which("npx")))["full_scope"]
    first = _capture(tmp_path)
    _same_stat(tmp_path / "src/u.ts", b"return x;", b"return\tx;")
    fresh = _capture(tmp_path)
    assert _graph(fresh)["current"] != _graph(first)["current"]
    assert "error" in _inspect(tmp_path, first, 2)
    shadow = _put(tmp_path, "src/p.js", "export function p(){return 2}")
    assert _impact(tmp_path)["full_scope"]
    shadow.unlink()
    lock = tmp_path / "package-lock.json"
    raw = lock.read_bytes()
    _same_stat(lock, b"5.9.3", b"5.9.4")
    assert _impact(tmp_path)["full_scope"]
    lock.write_bytes(raw)
    ts = tmp_path / "node_modules/typescript/lib/typescript.js"
    _same_stat(ts, b"5.9.3", b"5.9.4")
    assert _impact(tmp_path)["full_scope"]


def test_same_bytes_in_distinct_roots_or_histories_keep_independent_identity(tmp_path):
    other = tmp_path.parent / (tmp_path.name + "-other")
    shutil.copytree(tmp_path, other, symlinks=True)
    a = _capture(tmp_path)
    b = _capture(other)
    assert _graph(a)["baseline"] != _graph(b)["baseline"]
    assert "error" in _inspect(other, a, 2)
    _git(other, "commit", "--allow-empty", "-qm", "same tree")
    assert _graph(_capture(other))["baseline"] != _graph(b)["baseline"]


def test_failed_and_concurrent_runs_cannot_exchange_partial_inputs(tmp_path):
    roots = [tmp_path, tmp_path.parent / (tmp_path.name + "-peer")]
    shutil.copytree(tmp_path, roots[1], symlinks=True)
    _put(roots[1], "src/u.ts", _src("u", value="x+1"))
    _put(roots[1], "src/u.js", "export {}")

    def verify(root):
        r = subprocess.run(
            ["maid", *HAND, "--json"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=75,
        )
        return r.returncode, json.loads(r.stdout)

    with ThreadPoolExecutor(2) as pool:
        ok, bad = pool.map(verify, roots)
    assert ok[0] == 0 and ok[1]["contract_impact"]["owners"] == list(_owners("pabcde"))
    assert bad[0] == 1 and bad[1]["contract_impact"]["full_scope"]
    (roots[1] / "src/u.js").unlink()
    assert verify(roots[1])[0] == 0


def _late_edit(root, command, pattern, count, args):
    # Inject a real edit while Git is rereading the graph after Vitest.
    # Only the failed verdict and observable edit are the evidence.
    tool = Path(shutil.which("npx")).parent
    git = shutil.which("git")
    hits = tool / "reads"
    changed = tool / "changed"
    _log(root).write_text("")
    wrapper = _put(
        tool,
        "git",
        f"""#!/bin/sh
set -e
case "$*" in
  *'{pattern}'*)
    if grep -q '^npx vitest run' "{_log(root)}"; then
        echo x >> "{hits}"
        if [ "$(wc -l < "{hits}")" -eq {count} ]; then
            {command}
            touch "{changed}"
        fi
    fi ;;
esac
exec "{git}" "$@"
""",
    )
    wrapper.chmod(0o755)
    try:
        result = _cli(root, args + ["--json"], 1)
        assert changed.exists() and "contract_impact" in str(result["findings"])
    finally:
        wrapper.unlink()


def test_stale_aggregate_evidence_and_whole_project_drift_remain_blocking(tmp_path):
    _capture(tmp_path)
    _put(tmp_path, ".maid/cache/contract-impact.json", '{"owners":[]}')
    _put(tmp_path, "src/e.ts", _src("e", value="x+1"))
    assert not _cli(tmp_path, HAND + ["--json"], 1)["success"]
    _put(tmp_path, "src/e.ts", _src("e"))
    launcher = Path(shutil.which("npx"))
    original = launcher.read_text()
    compiler = tmp_path / "node_modules/typescript/lib/typescript.js"
    before = compiler.stat()
    mutate = _put(
        launcher.parent,
        "change.py",
        """from pathlib import Path
import os
p=Path("node_modules/typescript/lib/typescript.js")
st=p.stat()
p.write_bytes(p.read_bytes().replace(b"5.9.3",b"5.9.4",1))
os.utime(p,ns=(st.st_atime_ns,st.st_mtime_ns))
""",
    )
    _change_during_tests(tmp_path, f'python "{mutate}"')
    result = _cli(tmp_path, HAND + ["--json"], 1)
    assert "contract_impact" in str(result["findings"])
    after = compiler.stat()
    assert (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
    launcher.write_text(original)
    shutil.copyfile(
        Path(__file__).resolve().parents[2]
        / "node_modules/typescript/lib/typescript.js",
        compiler,
    )
    _put(tmp_path, ".gitignore", (tmp_path / ".gitignore").read_text() + "src/u.js\n")
    shadow = _put(tmp_path, "src/u.js", "export function u(x){return x;}")
    assert _edit_after_vitest(tmp_path, tmp_path / "node_modules/vitest/dist/cli.js")[
        "full_scope"
    ]
    _change_during_tests(tmp_path, f'python "{mutate}"')
    wide = _cli(tmp_path, HAND + ["--json"], 1)
    assert wide["contract_impact"]["full_scope"] and "contract_impact" in str(
        wide["findings"]
    )
    launcher.write_text(original)
    shadow.unlink()
    shutil.copyfile(
        Path(__file__).resolve().parents[2]
        / "node_modules/typescript/lib/typescript.js",
        compiler,
    )
    _late_edit(tmp_path, f'python "{mutate}"', "ls-files --stage -z", 3, HAND)
    assert _impact(tmp_path)["full_scope"]
    shutil.copyfile(
        Path(__file__).resolve().parents[2]
        / "node_modules/typescript/lib/typescript.js",
        compiler,
    )
    _change_during_tests(tmp_path, "printf ' ' >> tsconfig.json")
    assert "contract_impact" in str(_cli(tmp_path, HAND + ["--json"], 1)["findings"])


def test_python_only_and_no_contract_runs_avoid_typescript_graph_startup(tmp_path):
    from tests.cli.test_enforce_contract_impact import _project, _VERIFY

    py = tmp_path.parent / (tmp_path.name + "-py")
    py.mkdir()
    with pytest.MonkeyPatch.context() as mp:
        _project(py, mp, small=True)
        assert _cli(py, _VERIFY + ["--json"])["success"]
    (tmp_path / M).write_text(_git(tmp_path, "show", "HEAD:" + M))
    assert not _impact(tmp_path)["owners"] and _calls(tmp_path) == 0
    assert not _log(tmp_path).exists()


def test_installed_bridge_and_missing_tools_have_explicit_distinct_outcomes(tmp_path):
    bridge = files("maid_runner.core").joinpath("ts_compiler_resolver.cjs")
    assert b"--impact" in bridge.read_bytes()
    assert _impact(tmp_path)["owners"] == list(_owners("pabcde"))
    shutil.rmtree(tmp_path / "node_modules/typescript")
    blocked = _impact(tmp_path)
    assert (
        blocked["full_scope"]
        and blocked["owners"] == list(_owners(ALL))
        and blocked["widening_reasons"]
    )


def test_moving_baseline_and_unrelated_worktree_edits_cannot_reuse_prior_impact(
    tmp_path,
):
    _git(tmp_path, "branch", "start")
    _git(tmp_path, "commit", "--allow-empty", "-qm", "next")
    _late_edit(
        tmp_path,
        f'"{shutil.which("git")}" branch -f start HEAD',
        "ls-tree -rtz",
        1,
        HAND[:-1] + ["start"],
    )
    assert _git(tmp_path, "rev-parse", "start") == _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "branch", "-f", "start", "HEAD^")
    launcher = Path(shutil.which("npx"))
    original = launcher.read_text()
    _git(tmp_path, "branch", "later", "HEAD")
    _git(tmp_path, "checkout", "-q", "--detach", "HEAD^")
    before = _git(tmp_path, "merge-base", "start", "HEAD")
    _change_during_tests(tmp_path, "git branch -f start later")
    shifted = _cli(tmp_path, HAND[:-2] + ["--base-ref", "start", "--json"], 1)
    assert "contract_impact" in str(shifted["findings"])
    assert (
        _git(tmp_path, "merge-base", "start", "HEAD")
        == before
        != _git(tmp_path, "rev-parse", "start")
    )
    launcher.write_text(original)
    _git(tmp_path, "branch", "-f", "start", "HEAD")
    _git(tmp_path, "checkout", "-q", "--detach", "later")
    _change_during_tests(tmp_path, "git branch -f start HEAD")
    bad = _cli(tmp_path, HAND[:-1] + ["start", "--json"], 1)
    assert "contract_impact" in str(bad["findings"])
    _change_during_tests(tmp_path, "echo release >> README.md")
    drift = _cli(tmp_path, HAND + ["--json"], 1)
    assert not drift["success"]
