"""Compare ordinary gates and graph selections with the oldest supporting runner."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys


from tests.performance.test_typescript_verification_adoption import (
    BASELINES,
    CHECK,
    FIRST,
    GRAPH,
    ROOT,
    RUNNERS,
    SAMPLED,
    SEVEN,
    SIX,
    _by,
    _faulty,
    _invalid,
    _launched,
    _live,
    _shim,
    _smoke,
    _tracer,
)


def test_first_supported_baselines_use_matching_approvals_and_tools(
    tmp_path, monkeypatch
):
    from tools.typescript_adoption import typescript_baselines

    mapping = typescript_baselines()
    assert mapping == BASELINES
    mapping.clear()
    assert typescript_baselines() == BASELINES
    _live()
    code, report, _ = _smoke("handoff", "replay")
    assert code == 0, report["failures"]
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()
    runners = report["runners"]
    assert set(runners) == {"candidate", FIRST, SAMPLED}
    assert runners["candidate"]["revision"] == head
    helpers = {
        "ts_compiler_resolver.cjs",
        "ts_semantic_compiler.cjs",
        "ts_semantic_worker.cjs",
    }
    for name, runner in runners.items():
        assert helpers <= set(runner["helpers"])
        if name != "candidate":
            assert runner["revision"] == name
            # The packaged helpers are those of the revision itself.
            shown = subprocess.run(
                ["git", "show", f"{name}:maid_runner/core/ts_semantic_worker.cjs"],
                cwd=ROOT,
                capture_output=True,
            ).stdout
            digest = hashlib.sha256(shown).hexdigest()
            assert runner["helpers"]["ts_semantic_worker.cjs"] == digest
    assert len({runner["content"] for runner in runners.values()}) == 3
    rows = _by(report["rows"])
    for workload in ("handoff", "replay"):
        old, new = rows[workload, "baseline"], rows[workload, "candidate"]
        assert (old["revision"], new["revision"]) == (BASELINES[workload], head)
        for key in ("project", "tools", "command", "approval", "verdict"):
            assert old[key] == new[key], (workload, key)
        # Each runner captured its own failing evidence for the same pins.
        assert old["approval"]["red"] is True and old["approval"]["pins"]
        for row in (old, new):
            loaded = runners[
                "candidate" if row["runner"] == "candidate" else row["revision"]
            ]
            assert row["loaded"] == {"content": loaded["content"], "elsewhere": 0}
    assert rows["handoff", "candidate"]["verdict"]["checked"] == 1024
    assert "plan_lock" in rows["handoff", "candidate"]["verdict"]["passed"]

    # An archive of another revision under the baseline's name must not pass.
    _shim(
        tmp_path / "swapped",
        "git",
        f'case "$*" in *archive*) exec "$REAL" -C "{ROOT}" archive --format=tar '
        'HEAD;; esac\nexec "$REAL" "$@"',
    )
    code, report, _ = _faulty(monkeypatch, tmp_path / "swapped", "validate")
    assert _invalid(code, report)
    assert any("wrong-runner" in reason for reason in report["failures"])
    # A missing object is reported. It is neither fetched nor replaced.
    calls = tmp_path / "calls"
    _shim(
        tmp_path / "absent",
        "git",
        f'printf "%s\\n" "$*" >> "{calls}"\n'
        f'case "$*" in *{SAMPLED[:8]}*) exit 128;; esac\nexec "$REAL" "$@"',
    )
    code, report, _ = _faulty(monkeypatch, tmp_path / "absent", "generated")
    assert (code, report["failures"], report["rows"]) == (2, ["missing-baseline"], [])
    assert "fetch" not in calls.read_text()
    # Everything but Node is there.
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("git", "strace"):
        (tools / name).symlink_to(shutil.which(name))
    with monkeypatch.context() as patch:
        patch.setenv("PATH", str(tools))
        code, report, _ = _smoke("validate")
    assert (code, report["failures"], report["rows"]) == (2, ["missing-node"], [])

    # A copy of the tools without the installed package trees.
    copy = tmp_path / "checkout"
    for name in ("tools", "maid_runner"):
        shutil.copytree(ROOT / name, copy / name)
    found = subprocess.run(
        ["git", "rev-parse", "--absolute-git-dir"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout.strip()
    (copy / ".git").write_text(f"gitdir: {found}\n")
    for only, reason in (("validate", "missing-packages"), ("kit", "missing-kit")):
        done = subprocess.run(
            [
                *(sys.executable, "-m", "tools.measure_semantic_adoption"),
                *("--suite", "typescript", "--smoke", "--only", only),
            ],
            cwd=copy,
            env={
                **{k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
                # The copy shares the real index, which must stay as it is.
                "GIT_OPTIONAL_LOCKS": "0",
            },
            capture_output=True,
            text=True,
        )
        assert done.returncode == 2, done.stderr
        assert json.loads(done.stdout)["failures"] == [reason]
        if only == "validate":
            (copy / "node_modules").symlink_to(ROOT / "node_modules")


def test_graph_launch_counts_exclude_supervisors_and_test_commands(
    tmp_path, monkeypatch
):
    _live()
    code, report, _ = _smoke("graph", "consumers")
    assert code == 0, report["failures"]
    rows = _by(report["rows"])
    selected = rows["graph", "candidate"]
    assert selected["verdict"] == {
        "owners": SIX,
        "full_scope": False,
        "widened": [],
        "manifests": 7,
    }
    checked = rows["consumers", "candidate"]
    assert checked["exit"] == 0
    assert checked["verdict"]["owners"] == SIX
    assert {"tests", "plan_lock"} <= set(checked["verdict"]["passed"])
    for row in (selected, checked):
        assert _launched(row) == {"worker": 0, "compiler": 0, "graph": 2}
        launches = row["trace"]["cold"]["launches"]
        # Each graph process has its own supervisor.
        assert launches["supervisor"] >= 2 and launches["other"] == 0
        assert row["trace"]["cold"]["process_starts"] > sum(
            launches[kind] for kind in ("graph", "supervisor")
        )
    assert selected["trace"]["cold"]["launches"]["test"] == 0
    assert checked["trace"]["cold"]["launches"]["test"] > 0
    compared = {comparison["workload"] for comparison in report["comparisons"]}
    if platform.machine() == "x86_64":
        assert compared == {"graph", "consumers"} and report["excluded"] == []
        assert rows["graph", "baseline"]["verdict"] == selected["verdict"]
    else:
        # The old release knows no packages for this machine. Its wider run is
        # shown, but neither timed nor called slower or less precise.
        assert compared == set()
        assert {key for key in rows if key[1] == "baseline"} == set()
        assert [
            (e["workload"], e["runner"], e["revision"], e["reason"])
            for e in report["excluded"]
        ] == [
            (name, "baseline", GRAPH, "baseline-pins-other-machine")
            for name in ("graph", "consumers")
        ]
        for entry in report["excluded"]:
            assert entry["observed"]["owners"] == SEVEN
            assert entry["observed"]["full_scope"] is True
            assert not {"series", "seconds"} & set(entry)

    normal = selected["trace"]["cold"]["launches"]
    graph = ("node", "/scratch/bridge.cjs", "--impact", "/scratch/a", "/scratch/b")
    # The start of the real supervisor, which repeats the supervised command.
    program = "\nimport ctypes\nimport json\nimport os\nimport signal\n"
    supervisor = ("python", "-I", "-B", "-c", program, "/scratch/status", *graph)
    # A Node process without a known purpose is never ignored.
    unknown = ("node", "/scratch/server.js")
    unexpected = ["graph:candidate:unexpected-launches"]
    for number, (added, kind, expected) in enumerate(
        (
            (supervisor, "supervisor", []),
            (unknown, "other", unexpected),
            (graph, "graph", unexpected),
        )
    ):
        folder = tmp_path / str(number)
        _tracer(folder, added)
        code, report, _ = _faulty(monkeypatch, folder, "graph")
        # With a baseline to compare, one more process is a finding of its own.
        found = [f for f in report["failures"] if "extra-processes" not in f]
        assert found == expected and code == int(bool(report["failures"]))
        counted = _by(report["rows"])["graph", "candidate"]["trace"]["cold"]
        assert counted["launches"] == {**normal, kind: normal[kind] + 1}


def test_ordinary_gates_list_extra_work_below_fixed_limits():
    _live()
    code, report, _ = _smoke("assess", "handoff", "deep")
    assert code == 0, report["failures"]
    # A runner that does less makes these numbers smaller. They are then
    # lowered on purpose, so none of them is ever a loose limit.
    assert report["ceilings"] == {
        "assess": {"full_scans": 3, "process_starts": 26},
        "handoff": {"full_scans": 6},
    }
    found = {
        c["workload"]: {
            i["count"]: (i["added"], bool(i["reason"]))
            for i in c["increases"]
            if i["state"] == "cold"
        }
        for c in report["comparisons"]
    }
    assert found == {
        "assess": {"full_scans": (3, True), "process_starts": (26, True)},
        "handoff": {"full_scans": (6, True)},
        "deep": {},
    }
    rows, native = _by(report["rows"]), _by(report["native"])
    calibrations = _by(report["calibrations"])
    # Both gates that run cases are calibrated. An assessment runs none.
    checked = {(name, runner) for name in ("handoff", "deep") for runner in RUNNERS}
    assert set(calibrations) == set(native) == checked
    for key in checked:
        assert calibrations[key]["phases"] == {
            "exhaustive": {"batches": 1, "submitted": 1024, "judged": 1024}
        }
        assert calibrations[key]["public"]["violating"] == 0
        assert (native[key]["compared"], native[key]["mismatches"]) == (1024, 0)
        assert native[key]["module"] == calibrations[key]["module"]
    for runner in RUNNERS:
        assert _launched(rows["assess", runner]) == dict.fromkeys(CHECK, 0)
        assert rows["assess", runner]["verdict"]["changed_paths"] == 0
        for name in ("handoff", "deep"):
            row = rows[name, runner]
            assert row["exit"] == 0 and _launched(row) == CHECK
            assert row["verdict"]["checked"] == 1024
        assert "knockout" in rows["deep", runner]["verdict"]["passed"]
        assert "plan_lock" in rows["handoff", runner]["verdict"]["passed"]
