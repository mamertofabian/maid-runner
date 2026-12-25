"""Run the adoption benchmark through its entry point and break it from outside.

Faults come from substituted executables on PATH or from changed input projects,
so each control exercises the same code that produces a real measurement.
"""

from __future__ import annotations

import contextlib
from functools import lru_cache
import importlib.util
import io
import json
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
BASELINE = "b5b309a9c65b33eaa6bd07ca453f1fa1a07731fc"
SMALL = ("validate", "assess", "maximum", "generated", "withdrawal", "replay")

# Each body runs after the real strace and edits only its finished output file.
_TRACE_FAULTS = {
    "cut-short": 'sed -i "$(($(wc -l < "$OUT") / 2)),\\$d" "$OUT"',
    "lost-exit": 'sed -i "\\$d" "$OUT"',
    "node-start": 'sed -i \'2i 1 execve("/opt/tools/node", ["node"], 0x0) = 0\\n'
    '1 +++ exited with 0 +++\' "$OUT"',
    "empty": ': > "$OUT"',
}


def _main(*argv):
    from tools.measure_semantic_adoption import main

    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = main(list(argv))
    text = out.getvalue()
    return code, json.loads(text), text


def _smoke(*only, repeat=1):
    chosen = [part for name in only for part in ("--only", name)]
    return _main("--suite", "python", "--smoke", "--repeat", str(repeat), *chosen)


def _live():
    known = subprocess.run(
        ["git", "cat-file", "-e", BASELINE + "^{commit}"], cwd=ROOT, capture_output=True
    )
    if (
        not sys.platform.startswith("linux")
        or not shutil.which("strace")
        or known.returncode
        or importlib.util.find_spec("hypothesis") is None
    ):
        pytest.skip("live runs need Linux, strace, Hypothesis and the baseline commit")


@lru_cache(maxsize=1)
def _complete():
    """One real smoke run over every small workload, shared by the read-only tests."""
    return _smoke()


def _rows(report):
    return {(row["workload"], row["runner"]): row for row in report["rows"]}


def _shim(folder, name, body):
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(f'#!/bin/sh\nREAL="{shutil.which(name)}"\n{body}\n')
    path.chmod(0o755)


def _on_path(patch, folder):
    import os

    patch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


def _rewrite(patch, change):
    """Hand the benchmark a changed project in place of the approved one."""
    from tools import semantic_parity

    original = semantic_parity.python_parity_project

    def changed(scenario):
        files = original(scenario)
        change(files)
        return files

    patch.setattr(semantic_parity, "python_parity_project", changed)


def test_python_smoke_checks_real_outcomes_without_node(tmp_path):
    _live()
    code, report, text = _complete()
    assert code == 0, report["failures"]
    assert (report["mode"], report["status"]) == ("smoke", "valid")
    # A smoke run is never presented as a measurement.
    assert report["qualified"] is False
    rows = _rows(report)
    assert set(rows) == {(w, r) for w in SMALL for r in ("baseline", "candidate")}
    for runner in ("baseline", "candidate"):
        expected = {
            "validate": (0, {"passed": 1, "failed": 0}),
            "maximum": (1, {"status": "failed", "checked": 65536, "violating": 256}),
            "generated": (
                1,
                {
                    "status": "failed",
                    "attempts": 1,
                    "distinct": 1,
                    "original": [42, -100],
                    "minimized": [42, -5],
                },
            ),
            "withdrawal": (
                0,
                {
                    "status": "satisfied",
                    "candidates": 40,
                    "eligible": 12,
                    "checked": 12,
                    "violating": 0,
                },
            ),
            "replay": (0, {"property_id": "lower-a", "inputs": [42, 0], "actual": 42}),
        }
        for workload, (status, verdict) in expected.items():
            row = rows[workload, runner]
            assert row["exit"] == status
            assert verdict.items() <= row["verdict"].items(), (workload, runner)
        assert rows["assess", runner]["exit"] == 0
        assert rows["assess", runner]["verdict"]["changed_paths"] == 0
        for workload in SMALL:
            trace = rows[workload, runner]["trace"]["cold"]
            assert trace["node_starts"] == 0 and trace["process_starts"] >= 1
    # No private locations and no raw output in the summary.
    assert len(text) < 60_000
    private = {str(ROOT), str(Path.home()), tempfile.gettempdir()} - {"/"}
    assert not [place for place in private if place in text]


def test_matched_runs_disambiguate_runner_identity_and_project_corpus(tmp_path):
    _live()
    code, report, _ = _complete()
    assert code == 0, report["failures"]
    runners = report["runners"]
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()
    assert runners["baseline"]["revision"] == BASELINE
    assert runners["candidate"]["revision"] == head
    changes = subprocess.run(
        ["git", "status", "--porcelain", "--", "maid_runner"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout
    assert runners["candidate"]["uncommitted"] is bool(changes)
    assert runners["baseline"]["content"] != runners["candidate"]["content"]
    rows = _rows(report)
    for workload in SMALL:
        old, new = rows[workload, "baseline"], rows[workload, "candidate"]
        # Same project and same arguments. Only the runner differs.
        assert old["project"] == new["project"] and old["command"] == new["command"]
        assert old["verdict"] == new["verdict"]
        for row in (old, new):
            assert row["loaded"] == {
                "content": runners[row["runner"]]["content"],
                "elsewhere": 0,
            }
            assert row["loaded_processes"] >= 1
    # The assessed corpus carries its own maid_runner package.
    assert rows["assess", "candidate"]["decoy"] is True


def test_cold_warm_pairs_use_identical_commands_and_distinct_cache_states(tmp_path):
    _live()
    code, report, _ = _complete()
    assert code == 0, report["failures"]
    for row in report["rows"]:
        cold, warm = row["series"]["cold"], row["series"]["warm"]
        assert cold["samples"] and len(cold["samples"]) == len(warm["samples"])
        for before, after in zip(cold["samples"], warm["samples"]):
            assert before["trial"] == after["trial"]
            assert before["command"] == after["command"]
            assert before["exit"] == after["exit"] == row["exit"]
            # A cold run starts without any files left by an earlier one.
            assert before["leftovers"] == 0
        if row["workload"] in ("maximum", "generated", "withdrawal"):
            assert all(sample["leftovers"] > 0 for sample in warm["samples"])


def test_traced_counts_distinguish_file_opens_from_full_inventory_scans(
    tmp_path, monkeypatch
):
    _live()
    code, report, _ = _complete()
    assert code == 0, report["failures"]
    rows = _rows(report)
    for runner in ("baseline", "candidate"):
        trace = rows["assess", runner]["trace"]["cold"]
        # Three active manifests. Other files in the folder are opened too, so
        # a total divided by the file count would not be a number of scans.
        assert rows["assess", runner]["manifests"] == 3
        assert trace["manifest_opens"] >= 3 * trace["full_scans"] > 0
        # Both sides of an unchanged comparison share one parsed snapshot.
        assert trace["contract_snapshots"] == 1
        # Validation reads its only manifest once.
        single = rows["validate", runner]["trace"]["cold"]
        assert (single["manifest_opens"], single["full_scans"]) == (1, 1)
        assert single["contract_snapshots"] == 0
    # Extra work since the old runner stays visible, explained and capped.
    assert report["ceilings"] == {
        "assess": {"full_scans": 1, "process_starts": 19},
        "handoff": {"full_scans": 4},
    }
    _check_increases(report, SMALL)
    code, report, _ = _smoke("handoff", "deep")
    assert code == 0, report["failures"]
    _check_increases(report, ("handoff", "deep"))
    # No stage of either profile may be skipped.
    common = {"schema", "behavioral", "implementation", "tests"}
    stages = {
        "handoff": common | {"plan_lock"},
        "deep": common | {"artifact_coverage", "knockout"},
    }
    for (workload, _), row in _rows(report).items():
        assert row["exit"] == 0 and row["verdict"]["skipped"] == 0
        assert stages[workload] <= set(row["verdict"]["passed"])

    # Opening one manifest often is not a scan.
    code, report, _ = _tampered_trace(monkeypatch, tmp_path, _reopened(0), "candidate")
    assert code == 0, report["failures"]
    repeated = _rows(report)["assess", "candidate"]["trace"]["cold"]
    normal = rows["assess", "candidate"]["trace"]["cold"]
    assert repeated["manifest_opens"] > normal["manifest_opens"]
    assert repeated["full_scans"] == normal["full_scans"]
    # Opening every manifest again is one, in the project and in the snapshot.
    code, report, _ = _tampered_trace(monkeypatch, tmp_path, _reopened(1), "candidate")
    assert code == 1
    for reason in ("repeated-inventory", "repeated-snapshot"):
        assert f"assess:candidate:{reason}" in report["failures"]
    # One start above the ceiling fails, as does one without any ceiling.
    start = (
        'sed -i \'2i 1 execve("/usr/bin/git", ["git"], 0x0) = 0\\n'
        '1 +++ exited with 0 +++\' "$OUT"'
    )
    added = [
        rows["assess", runner]["trace"]["cold"]["process_starts"]
        for runner in ("baseline", "candidate")
    ]
    spare = 19 - (added[1] - added[0])
    for workload in ("assess", "validate"):
        fault = "; ".join([start] * (spare + 1 if workload == "assess" else 1))
        code, report, _ = _tampered_trace(
            monkeypatch, tmp_path, fault, "candidate", workload
        )
        assert code == 1
        assert report["failures"] == [f"{workload}:candidate:extra-processes"]


def _check_increases(report, workloads):
    """Every raw increase is listed exactly, and nothing else is."""
    rows = _rows(report)
    compared = {c["workload"]: c for c in report["comparisons"]}
    assert set(compared) == set(workloads)
    for workload in workloads:
        old = rows[workload, "baseline"]["trace"]["cold"]
        new = rows[workload, "candidate"]["trace"]["cold"]
        listed = {i["count"]: i for i in compared[workload]["increases"]}
        assert {name: i["added"] for name, i in listed.items()} == {
            name: new[name] - old[name]
            for name in ("full_scans", "process_starts", "contract_snapshots")
            if new[name] > old[name]
        }
        for item in listed.values():
            assert item["reason"]
            assert item["added"] <= report["ceilings"][workload][item["count"]]


def _reopened(every):
    """Record four opens in place of one, for every manifest or for one name."""
    program = r"""
/manifest[.]yaml/ && /O_RDONLY/ {
  if (!name) {
    match($0, /[^\/"]*manifest[.]yaml/)
    name = substr($0, RSTART, RLENGTH)
  }
  print
  if (every || index($0, "/" name)) { print; print; print }
  next
}
{ print }
"""
    return (
        f'awk -v every={every} \'{program}\' "$OUT" > "$OUT.new"; '
        'mv "$OUT.new" "$OUT"'
    )


def _tracer(folder, *, before="", after="", runner="baseline"):
    """Wrap strace and keep its status. Only the chosen runner is affected."""
    chosen = f'case "$PYTHONPATH" in */{runner})'
    _shim(
        folder,
        "strace",
        'case "$1" in -V|--version) exec "$REAL" "$@";; esac\n'
        'PREV=; OUT=; for arg in "$@"; do [ "$PREV" = "-o" ] && OUT="$arg"; '
        'PREV="$arg"; done\n[ -n "$OUT" ] || exit 99\n'
        f'{chosen} CHOSEN=1; {before or ":"};; *) CHOSEN=;; esac\n'
        '"$REAL" "$@"; STATUS=$?\n'
        # The benchmark's private PATH has no text tools.
        "PATH=/usr/bin:/bin\n"
        f'if [ -n "$CHOSEN" ]; then {after or ":"}; fi\nexit $STATUS',
    )


def _tampered_trace(monkeypatch, tmp_path, fault, runner="baseline", workload=None):
    _tracer(tmp_path / "bin", after=fault, runner=runner)
    with monkeypatch.context() as patch:
        _on_path(patch, tmp_path / "bin")
        return _smoke(workload or ("validate" if runner == "baseline" else "assess"))


# Node is off PATH. A caller either tries anyway or looks first and gives up.
_NODE_FAULTS = {
    "node-exec": "try:\n    subprocess.run(['node', '-v'])\nexcept OSError:\n    pass\n",
    "node-lookup": "assert shutil.which('node') is None\n",
}


@pytest.mark.parametrize(
    "fault",
    [*_TRACE_FAULTS, *_NODE_FAULTS, "wrong-verdict", "blocked-run", "wrong-counts"],
)
def test_failed_or_missing_measurements_cannot_be_summarized_as_success(
    tmp_path, monkeypatch, fault
):
    _live()
    if fault in _TRACE_FAULTS:
        code, report, _ = _tampered_trace(monkeypatch, tmp_path, _TRACE_FAULTS[fault])
        reason = "node-started" if fault == "node-start" else "incomplete-trace"
        # The other runner stays valid, so the failure names its own source.
        assert any(f"baseline:{reason}" in item for item in report["failures"])
        assert not any(":candidate:" in item for item in report["failures"])
    else:

        def change(files):
            source = files["calc.py"]
            manifest = "manifests/math.manifest.yaml"
            if fault in _NODE_FAULTS:
                files["test_calc.py"] += (
                    "\nimport shutil, subprocess\n" + _NODE_FAULTS[fault]
                )
            elif fault == "wrong-verdict":
                files["calc.py"] = source.replace("-= amount", "-= amount - 1")
            elif fault == "blocked-run":
                files["calc.py"] = "raise RuntimeError('stopped')\n" + source
            else:
                # Still satisfied with exit 0, but only 32 candidates.
                plan = yaml.safe_load(files[manifest])
                contract = plan["files"]["create"][0]["artifacts"][0]["contract"]
                contract["domains"]["amount"]["max"] = 3
                files[manifest] = yaml.safe_dump(plan, sort_keys=False)

        with monkeypatch.context() as patch:
            _rewrite(patch, change)
            code, report, _ = _smoke("withdrawal")
        if fault in _NODE_FAULTS:
            # Everything else about these runs is correct.
            assert report["failures"] == [
                "withdrawal:baseline:node-attempted",
                "withdrawal:candidate:node-attempted",
            ]
        else:
            assert "withdrawal:baseline:unexpected-outcome" in report["failures"]
            assert "withdrawal:candidate:unexpected-outcome" in report["failures"]
        if fault == "wrong-counts":
            row = _rows(report)["withdrawal", "candidate"]
            assert (row["exit"], row["verdict"]["candidates"]) == (0, 32)
    assert code == 1
    assert report["status"] == "invalid" and report["qualified"] is False
    # A workload that failed has no comparison to quote.
    assert report["comparisons"] == []


def test_wrong_runner_and_missing_history_are_explicit(tmp_path, monkeypatch):
    # Without the baseline object nothing is measured and nothing is fetched.
    calls = tmp_path / "calls"
    _shim(
        tmp_path / "absent",
        "git",
        f'printf "%s\\n" "$*" >> "{calls}"\n'
        f'case "$*" in *{BASELINE[:8]}*) exit 128;; esac\nexec "$REAL" "$@"',
    )
    with monkeypatch.context() as patch:
        _on_path(patch, tmp_path / "absent")
        code, report, _ = _smoke("validate")
    assert (code, report["status"], report["rows"]) == (2, "unavailable", [])
    if (
        sys.platform.startswith("linux")
        and shutil.which("strace")
        and importlib.util.find_spec("hypothesis")
    ):
        assert report["failures"] == ["missing-baseline"]
    assert not calls.exists() or "fetch" not in calls.read_text()

    for argv in (
        ["--suite", "python", "--repeat", "2"],
        ["--suite", "python", "--repeat", "3", "--only", "validate"],
        ["--suite", "unknown", "--smoke"],
        ["--suite", "python", "--smoke", "--only", "unknown"],
        [],
    ):
        code, report, _ = _main(*argv)
        assert (code, report["status"], report["rows"]) == (2, "unavailable", [])

    _live()
    with monkeypatch.context() as patch:
        folder = tmp_path / "empty"
        folder.mkdir()
        patch.setenv("PATH", str(folder))
        code, report, _ = _smoke("validate")
    assert (code, report["status"]) == (2, "unavailable")
    (folder / "git").symlink_to(shutil.which("git"))
    with monkeypatch.context() as patch:
        patch.setenv("PATH", str(folder))
        code, report, _ = _smoke("validate")
    assert (code, report["failures"]) == (2, ["missing-strace"])

    # An export of the current tree under the baseline's name must not pass.
    _shim(
        tmp_path / "swapped",
        "git",
        f'case "$*" in *archive*) exec "$REAL" -C "{ROOT}" archive --format=tar HEAD;; '
        'esac\nexec "$REAL" "$@"',
    )
    with monkeypatch.context() as patch:
        _on_path(patch, tmp_path / "swapped")
        code, report, _ = _smoke("validate")
    assert code == 1 and report["status"] == "invalid"
    assert any("wrong-runner" in reason for reason in report["failures"])
    assert report["comparisons"] == []

    # The export is sound here, but the traced process imports the other copy.
    _tracer(
        tmp_path / "redirected",
        before='PYTHONPATH="${PYTHONPATH%/baseline}/candidate"; export PYTHONPATH',
    )
    with monkeypatch.context() as patch:
        _on_path(patch, tmp_path / "redirected")
        code, report, _ = _smoke("validate")
    assert code == 1 and report["comparisons"] == []
    assert report["failures"] == ["validate:baseline:wrong-runner"]
    assert _rows(report)["validate", "baseline"]["loaded"]["elsewhere"] > 0

    # Importing the package that belongs to the assessed corpus is caught too.
    _tracer(
        tmp_path / "corpus",
        before='PYTHONPATH="$PWD"; export PYTHONPATH',
        runner="candidate",
    )
    with monkeypatch.context() as patch:
        _on_path(patch, tmp_path / "corpus")
        code, report, _ = _smoke("assess")
    assert code == 1 and report["comparisons"] == []
    assert "assess:candidate:wrong-runner" in report["failures"]
    assert _rows(report)["assess", "candidate"]["loaded"]["elsewhere"] > 0


def test_slower_series_are_repeated_and_reported(tmp_path, monkeypatch):
    _live()

    def slow_candidate(files):
        files["test_calc.py"] += (
            "\nimport os, time\n"
            "if os.environ.get('PYTHONPATH', '').endswith('/candidate'):\n"
            "    time.sleep(2)\n"
        )

    with monkeypatch.context() as patch:
        _rewrite(patch, slow_candidate)
        code, report, _ = _smoke("withdrawal")
    # Slower is a finding to investigate, not an invalid measurement.
    assert code == 0, report["failures"]
    assert set(report["findings"]) == {
        "withdrawal:cold:slower",
        "withdrawal:warm:slower",
    }
    (comparison,) = report["comparisons"]
    rows = _rows(report)
    for runner in ("baseline", "candidate"):
        for state in ("cold", "warm"):
            # The first samples stay where they were.
            assert rows["withdrawal", runner]["series"][state]["count"] == 1
            assert comparison["repeated"][runner][state]["count"] >= 1
    for state in ("cold", "warm"):
        assert (
            comparison["repeated"]["candidate"][state]["seconds"]["min"]
            > comparison["repeated"]["baseline"][state]["seconds"]["max"] + 0.5
        )


def test_timing_summary_preserves_spread_units_and_sample_counts(tmp_path, monkeypatch):
    _live()
    marker, log = tmp_path / "slept", tmp_path / "log"

    def slow_once(files):
        files["test_calc.py"] += (
            "\nimport os, pathlib, time\n"
            # Other new files would count as a change of the project itself.
            "seen = pathlib.Path(__file__).parent / '__pycache__/seen'\n"
            "seen.parent.mkdir(exist_ok=True)\n"
            f"with open({str(log)!r}, 'a') as out:\n"
            "    name = os.path.basename(os.environ.get('PYTHONPATH', ''))\n"
            "    out.write(f'{name} {seen.exists()}\\n')\n"
            "seen.touch()\n"
            "try:\n"
            f"    os.close(os.open({str(marker)!r}, os.O_CREAT | os.O_EXCL))\n"
            "    held = b'x' * (400 << 20)\n"
            "    time.sleep(2)\n"
            "except FileExistsError:\n"
            "    pass\n"
        )

    with monkeypatch.context() as patch:
        _rewrite(patch, slow_once)
        code, report, _ = _smoke("withdrawal", repeat=3)
    assert code == 0, report["failures"]
    assert marker.exists()
    # The project itself saw a new copy, then the same one, three times over.
    visits = [line.split() for line in log.read_text().splitlines()]
    for runner in ("baseline", "candidate"):
        states = [state for name, state in visits if name == runner]
        assert states[:6] == ["False", "True"] * 3
    slowest, heaviest = 0.0, 0
    for row in report["rows"]:
        for state in ("cold", "warm"):
            series = row["series"][state]
            seconds = [s["seconds"] for s in series["samples"]]
            memory = [s["peak_rss_kib"] for s in series["samples"]]
            assert series["count"] == len(seconds) == 3
            for unit, values in (("seconds", seconds), ("peak_rss_kib", memory)):
                assert series[unit] == {
                    "median": pytest.approx(statistics.median(values)),
                    "min": min(values),
                    "max": max(values),
                }
            assert all(0.05 < value < 60 for value in seconds)
            # A Python process needs megabytes, so these are not bytes or pages.
            assert all(10_000 < value < 2_000_000 for value in memory)
            slowest = max(slowest, max(seconds) - min(seconds))
            # The large trial must not raise the readings that follow it.
            heavy = [value for value in memory if value > 400_000]
            assert all(value < 200_000 for value in memory if value not in heavy)
            heaviest += len(heavy)
    # The one slow trial stays in the series instead of being dropped.
    assert slowest > 1.5
    assert heaviest == 1

    # A slow tracer delays only the traced runs.
    _tracer(tmp_path / "bin", before="/bin/sleep 3", runner="candidate")
    with monkeypatch.context() as patch:
        _on_path(patch, tmp_path / "bin")
        code, report, _ = _smoke("validate")
    assert code == 0, report["failures"]
    for row in report["rows"]:
        for state in ("cold", "warm"):
            assert row["series"][state]["seconds"]["max"] < 2.5
