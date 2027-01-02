"""Compare TypeScript runners through the benchmark's entry point and break it.

Every fault comes from outside: a substituted executable on PATH or a changed
input project. The code that produces a real measurement is never patched.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / "tests/fixtures/sveltekit-pricing/node_modules/@sveltejs/kit"
GUIDE = ROOT / "docs/semantic-verification.md"
MATH = "manifests/math.manifest.yaml"
RUNNERS = ("baseline", "candidate")
FIRST = "5ed31b25628d46c7c1a8ee33b5a7d1e9a52b00a3"
SAMPLED = "2c19ee76064c492fb8c6de999b40fe70683a3953"
MUTATING = "88e1e58858c73ee2c17e90c027ac317e0c342009"
GRAPH = "1b9b29d48a71aa51c985786eb706cc95e2f5b5df"
APPLICATION = "97a4dfe924409b78698f1036226471d7f6b7e99f"
BASELINES = {
    **dict.fromkeys(("validate", "assess", "handoff", "deep", "maximum"), FIRST),
    **dict.fromkeys(("generated", "replay"), SAMPLED),
    **dict.fromkeys(("withdrawal", "transition"), MUTATING),
    **dict.fromkeys(("graph", "consumers"), GRAPH),
    "kit": APPLICATION,
}
SIX = [f"manifests/{name}.manifest.yaml" for name in "abcdep"]
SEVEN = [*SIX, "manifests/u.manifest.yaml"]
CHECK = {"worker": 1, "compiler": 2, "graph": 0}


def _main(*argv):
    from tools.measure_semantic_adoption import main

    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = main(list(argv))
    text = out.getvalue()
    return code, json.loads(text), text


def _smoke(*only, repeat=1):
    chosen = [part for name in only for part in ("--only", name)]
    return _main("--suite", "typescript", "--smoke", "--repeat", str(repeat), *chosen)


def _live(kit=False):
    known = [
        subprocess.run(
            ["git", "cat-file", "-e", revision + "^{commit}"],
            cwd=ROOT,
            capture_output=True,
        ).returncode
        for revision in set(BASELINES.values())
    ]
    if (
        not sys.platform.startswith("linux")
        or not all(map(shutil.which, ("strace", "node", "npx")))
        or not (ROOT / "node_modules/.bin/vitest").exists()
        or importlib.util.find_spec("hypothesis") is None
        or any(known)
        or (kit and not KIT.is_dir())
    ):
        pytest.skip("live runs need Linux, strace, Node, both package trees and Git")


def _by(entries):
    return {(entry["workload"], entry["runner"]): entry for entry in entries}


def _shim(folder, name, body):
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(f'#!/bin/sh\nREAL="{shutil.which(name)}"\n{body}\n')
    path.chmod(0o755)


def _on_path(patch, folder):
    patch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


def _faulty(monkeypatch, folder, *only):
    with monkeypatch.context() as patch:
        _on_path(patch, folder)
        return _smoke(*only)


def _native(folder, **faults):
    """Act just before the native run, for the runners that are named."""
    folder.mkdir()
    # The benchmark's private PATH has no text tools, so use absolute names.
    changes = folder / "changes.py"
    changes.write_text(_CHANGES)
    cases = "\n".join(
        f'*/{runner}) "{sys.executable}" -I "{changes}" {fault} "$2" "$4" || exit 9;;'
        for runner, fault in faults.items()
    )
    _shim(
        folder,
        "node",
        f'case "$1" in */native.mjs) case "$PYTHONPATH" in\n{cases}\nesac;; esac\n'
        'exec "$REAL" "$@"',
    )


# Arguments: the fault, the emitted module and the capture file. Every change
# keeps the line numbers and totals right, unless those are what it breaks.
_CHANGES = r"""
import json, sys
fault, module, capture = sys.argv[1:]
if fault in ("same-value", "same-state"):
    text = open(module).read()
    old, new = {
        "same-value": ("Math.max(a, b)", "Math.min(a, b)"),
        "same-state": ("account.owner = 0", "account.owner = 1"),
    }[fault]
    assert text.count(old) == 1
    open(module, "w").write(text.replace(old, new))
    raise SystemExit
rows = [json.loads(line) for line in open(capture)]
found = [r for r in rows if r["kind"] == "exchange"]
if fault in ("changed-total", "crashed-run"):
    pass
elif fault == "reordered-domain":
    (only,) = found
    assert only["phase"] == "exhaustive" and only["count"] == 12
    for side in ("request", "response"):
        a, b = only[side][3], only[side][4]
        a[1], b[1] = b[1], a[1]
else:
    small, big = [r for r in found if r["phase"] == "draws"]
    probes = [r for r in found if r["phase"] == "reduction"]
    assert (small["count"], big["count"], len(probes)) == (1, 19, 8)
if fault == "lost-end":
    rows.pop()
elif fault in ("lost-line", "lost-exchange"):
    rows.remove(probes[3])
elif fault == "open-launch":
    rows.remove([r for r in rows if r["kind"] == "landed"][1])
elif fault == "lost-case":
    # Consistent within the record, so only the drawn cases disagree.
    big["request"].pop(), big["response"].pop()
    big["count"] -= 1
elif fault == "swapped-cases":
    for side in ("request", "response"):
        a, b = big[side][0], big[side][1]
        a[1], b[1] = b[1], a[1]
elif fault == "skipped-id":
    big["request"][-1][0] += 1
    big["response"][-1][0] += 1
elif fault == "other-reply":
    big["nonces"][1] = small["nonces"][1]
elif fault == "changed-result":
    # A case after the failure. It is submitted, but never judged.
    assert big["response"][-1][1] != ["i", "7"]
    big["response"][-1][1] = ["i", "7"]
elif fault == "changed-probe":
    # Reduction results are published nowhere, but they ran in Node too.
    assert probes[0]["response"][0][1] != ["i", "7"]
    probes[0]["response"][0][1] = ["i", "7"]
elif fault == "invalid-value":
    # The format has this value for results that are no safe integer.
    big["response"][0][1] = ["invalid"]
elif fault == "lost-reduction":
    # Consistent within the record, but the evidence reports reduction steps.
    rows = [r for r in rows if r["phase"] != "reduction"]
    for kind in ("launch", "landed", "exchange"):
        rows[-1]["totals"][kind] = sum(r["kind"] == kind for r in rows)
elif fault == "other-draw":
    # Another valid case that nothing published depends on. The record, its
    # results and the report all agree. Only the other runner ran a different one.
    case = big["request"][-1][1]
    a, b = (int(text) for _, text in case)
    group = [r for r in rows if r["kind"] == "drawn"][-1]["rows"]
    assert group.count([a, b]) == 1 and a != 42
    other = -21 if b == -20 else -20
    group[group.index([a, b])] = [a, other]
    case[1] = ["i", str(other)]
elif fault == "crashed-run":
    raise SystemExit("ends the native step")
elif fault == "changed-total":
    # One more case of the whole domain breaks a rule than MAID reported.
    (only,) = found
    assert only["phase"] == "exhaustive" and only["count"] == 1024
    assert (only["request"][0][1][0], only["response"][0][1]) == (["i", "40"],) * 2
    only["response"][0][1] = ["i", "39"]
elif fault == "changed-judgement":
    # The failing case now looks correct, so the public failure has no source.
    assert big["request"][6][1][0] == ["i", "42"]
    big["response"][6][1] = ["i", "42"]
else:
    assert fault in ("unchanged", "reordered-domain")
if fault != "lost-line":
    for n, row in enumerate(rows):
        row["n"] = n
# Leave only the numbers, or only the pairing of launches, to notice the gap.
if fault == "lost-line":
    rows[-1]["totals"]["exchange"] -= 1
elif fault == "open-launch":
    rows[-1]["totals"]["landed"] -= 1
with open(capture, "w") as out:
    for row in rows:
        out.write(json.dumps(row) + "\n")
"""


def _tracer(folder, *started, runner="candidate", edit=""):
    """Add records of process starts to the finished trace of one runner."""
    folder.mkdir()
    lines = folder / "lines"
    with lines.open("w") as out:
        # Low process IDs belong to the system, so these cannot collide.
        for number, words in enumerate(started, 1):
            quoted = ", ".join(json.dumps(word) for word in words)
            out.write(f'{number} execve("/opt/{words[0]}", [{quoted}], 0x0) = 0\n')
            out.write(f"{number} +++ exited with 0 +++\n")
    _shim(
        folder,
        "strace",
        'case "$1" in -V|--version) exec "$REAL" "$@";; esac\n'
        'PREV=; OUT=; for arg in "$@"; do [ "$PREV" = "-o" ] && OUT="$arg"; '
        'PREV="$arg"; done\n"$REAL" "$@"; STATUS=$?\n'
        f'case "$PYTHONPATH" in */{runner}) PATH=/usr/bin:/bin\n'
        f'{{ head -n 1 "$OUT"; cat "{lines}"; tail -n +2 "$OUT"; }} > "$OUT.new"\n'
        f'mv "$OUT.new" "$OUT"; {edit or ":"};; esac\nexit $STATUS',
    )


def _rewrite(patch, change):
    """Hand the benchmark a changed project in place of the approved one."""
    from tools import semantic_parity

    original = semantic_parity.typescript_parity_project

    def changed(scenario):
        files = original(scenario)
        change(files)
        return files

    patch.setattr(semantic_parity, "typescript_parity_project", changed)


def _contract(files, change, manifest=MATH):
    plan = yaml.safe_load(files[manifest])
    change(plan["files"]["create"][0]["artifacts"][0]["contract"])
    files[manifest] = yaml.safe_dump(plan, sort_keys=False)


def _launched(row):
    launches = row["trace"]["cold"]["launches"]
    return {kind: launches[kind] for kind in ("worker", "compiler", "graph")}


def _invalid(code, report):
    return (code, report["status"], report["qualified"], report["comparisons"]) == (
        1,
        "invalid",
        False,
        [],
    )


def test_typescript_smoke_runs_a_real_native_and_supervised_comparison(tmp_path):
    _live()
    code, report, text = _smoke("maximum", repeat=2)
    assert code == 0, report["failures"]
    assert (report["suite"], report["mode"]) == ("typescript", "smoke")
    assert (report["status"], report["qualified"]) == ("valid", False)
    rows, native = _by(report["rows"]), _by(report["native"])
    calibrations = _by(report["calibrations"])
    assert set(rows) == set(native) == {("maximum", runner) for runner in RUNNERS}
    for runner in RUNNERS:
        row = rows["maximum", runner]
        assert row["exit"] == 1
        # One property fails for all 256 values of b, the others for 255.
        assert {
            "population": "exhaustive",
            "status": "failed",
            "candidates": 1024,
            "eligible": 1024,
            "excluded": 0,
            "checked": 1024,
            "violating": 256,
            "rules": {"lower-a": 256, "lower-b": 255, "member": 255},
        }.items() <= row["verdict"].items()
        assert _launched(row) == CHECK
        for state in ("cold", "warm"):
            series = row["series"][state]
            assert series["count"] == len(series["samples"]) == 2
            for unit in ("seconds", "peak_rss_kib"):
                values = [sample[unit] for sample in series["samples"]]
                assert series[unit] == {
                    "median": pytest.approx(statistics.median(values)),
                    "min": min(values),
                    "max": max(values),
                }
        assert all(s["leftovers"] == 0 for s in row["series"]["cold"]["samples"])
        assert all(s["leftovers"] > 0 for s in row["series"]["warm"]["samples"])
        plain = native["maximum", runner]
        assert (plain["compared"], plain["mismatches"]) == (1024, 0)
        # Building is a cost of its own, not part of running the cases.
        for step in ("build_seconds", "execute_seconds"):
            assert len(plain[step]["samples"]) == 2
            assert all(0.001 < value < 60 for value in plain[step]["samples"])
        # Both sides ran the program that the evidence names.
        assert plain["module"] == calibrations["maximum", runner]["module"]
        assert re.fullmatch(r"[0-9a-f]{64}", plain["module"])
        assert calibrations["maximum", runner]["phases"] == {
            "exhaustive": {"batches": 1, "submitted": 1024, "judged": 1024}
        }
    assert rows["maximum", "baseline"]["verdict"] == (
        rows["maximum", "candidate"]["verdict"]
    )
    (comparison,) = report["comparisons"]
    assert set(comparison["change"]) == {"cold", "warm"}
    assert "native" not in json.dumps(comparison)
    environment = report["environment"]
    assert environment["machine"] == platform.machine()
    assert environment["typescript"] == "5.9.3" and environment["vitest"] == "4.1.7"
    assert re.fullmatch(r"v\d+\.\d+\.\d+", environment["node"])
    # No private locations, no raw cases and no program text in the summary.
    assert len(text) < 60_000
    private = {str(ROOT), str(Path.home()), tempfile.gettempdir()} - {"/"}
    assert not [place for place in private if place in text]
    assert "Math.max" not in text and '"request"' not in text


def test_generation_and_replay_never_count_as_exhaustive_trials(tmp_path):
    _live()
    # Without a selection, a smoke run takes this small set.
    code, report, _ = _smoke()
    assert code == 0, report["failures"]
    small = ["maximum", "generated", "replay", "withdrawal", "transition"]
    assert [c["workload"] for c in report["comparisons"]] == small
    rows, calibrations = _by(report["rows"]), _by(report["calibrations"])
    native = _by(report["native"])
    for runner in RUNNERS:
        sampled = rows["generated", runner]["verdict"]
        assert {
            "population": "sampled",
            "status": "failed",
            "attempts": 1,
            "rejected": 0,
            "eligible": 1,
            "distinct": 1,
            "failed": ["lower-a", "member"],
        }.items() <= sampled.items()
        replayed = rows["replay", runner]["verdict"]
        assert replayed == {
            "population": "selected",
            "property_id": "lower-a",
            "inputs": [42, -100],
            "actual": 42,
            "status": "satisfied",
        }
        moved = rows["transition", runner]["verdict"]
        assert moved == {
            "population": "selected",
            "property_id": "owner-fixed",
            "initial": [1, 7],
            "arguments": [1],
            "final": [0, 7],
            "result": True,
            "status": "satisfied",
        }
        for verdict in (sampled, replayed, moved):
            assert not {"candidates", "checked", "violating"} & set(verdict)
        for workload, phase in (
            ("generated", "draws"),
            ("replay", "replay"),
            ("transition", "replay"),
        ):
            phases = calibrations[workload, runner]["phases"]
            assert set(phases) == {phase}
            assert (phases[phase]["submitted"], phases[phase]["judged"]) == (1, 1)
            assert native[workload, runner]["compared"] == 1
            assert _launched(rows[workload, runner]) == CHECK


def test_an_exhaustive_check_cannot_stand_in_for_a_sampled_one(monkeypatch):
    _live()

    # The same small domain without sampling is a different check.
    def exhaustive(files):
        if MATH in files:
            _contract(
                files, lambda c: (c.pop("strategy", None), c.pop("generation", None))
            )

    with monkeypatch.context() as patch:
        _rewrite(patch, exhaustive)
        code, report, _ = _smoke("generated")
    assert _invalid(code, report)
    for runner in RUNNERS:
        assert f"generated:{runner}:unexpected-outcome" in report["failures"]


def test_normal_and_mutating_targets_compare_native_post_state_and_results(
    tmp_path, monkeypatch
):
    _live()
    code, report, _ = _smoke("withdrawal")
    assert code == 0, report["failures"]
    rows, calibrations = _by(report["rows"]), _by(report["calibrations"])
    native = _by(report["native"])
    for runner in RUNNERS:
        row = rows["withdrawal", runner]
        assert row["exit"] == 1 and _launched(row) == CHECK
        assert {
            "population": "exhaustive",
            "status": "failed",
            "candidates": 40,
            "eligible": 12,
            "excluded": 28,
            "checked": 12,
            "violating": 6,
            "rules": {
                "accepted": 0,
                "debit": 0,
                "owner-fixed": 6,
                "return-shape": 0,
                "state-shape": 0,
            },
        }.items() <= row["verdict"].items()
        assert calibrations["withdrawal", runner]["phases"] == {
            "exhaustive": {"batches": 1, "submitted": 12, "judged": 12}
        }
        assert native["withdrawal", runner]["compared"] == 12
        # Equal programs, not just equal answers.
        program = native["withdrawal", runner]["module"]
        assert program == calibrations["withdrawal", runner]["module"]
    # The candidate's return value and every verdict stay the same. Only a field
    # differs. The baseline's complete capture has two cases in the wrong order.
    _native(tmp_path / "state", baseline="reordered-domain", candidate="same-state")
    code, report, _ = _faulty(monkeypatch, tmp_path / "state", "withdrawal")
    assert _invalid(code, report)
    assert report["failures"] == [
        "withdrawal:baseline:incomplete-capture",
        "withdrawal:candidate:native-mismatch",
    ]
    assert _by(report["native"])["withdrawal", "candidate"]["mismatches"] == 6
    # A normal function has nothing but its result.
    _native(tmp_path / "value", baseline="same-value", candidate="changed-total")
    code, report, _ = _faulty(monkeypatch, tmp_path / "value", "maximum")
    assert _invalid(code, report)
    # The capture is judged before the native results, which also disagree here.
    assert report["failures"] == [
        "maximum:baseline:native-mismatch",
        "maximum:candidate:mismatched-totals",
    ]
    # Four values of a, 256 of b. Rows where a is 42 or both are equal agree.
    assert _by(report["native"])["maximum", "baseline"]["mismatches"] == 3 * 255


def test_mixed_and_kit_controls_preserve_expected_owner_and_fallback_boundaries(
    tmp_path,
):
    _live(kit=True)
    code, report, _ = _smoke("kit", "mixed", "boundary", "freshness")
    assert code == 0, report["failures"]
    owners = [f"manifests/{name}.manifest.yaml" for name in ("consumer", "provider")]
    rows = _by(report["rows"])
    assert set(rows) == {("kit", runner) for runner in RUNNERS}
    for runner in RUNNERS:
        row = rows["kit", runner]
        assert row["exit"] == 0
        # An application graph is incomplete, so both owners are selected.
        assert row["verdict"]["owners"] == owners
        assert row["verdict"]["full_scope"] is True
        assert row["verdict"]["widened"] == ["incomplete-dependency-graph"]
        assert "tests" in row["verdict"]["passed"]
        # The build inside the declared test is not a compiler launch of MAID.
        assert _launched(row) == {"worker": 0, "compiler": 0, "graph": 0}
        assert row["trace"]["cold"]["launches"]["test"] >= 4
    assert [c["workload"] for c in report["comparisons"]] == ["kit"]
    controls = {control["name"]: control for control in report["controls"]}
    assert set(controls) == {"mixed", "boundary", "freshness"}
    mixed = controls["mixed"]
    assert mixed["selection"] == {
        "owners": [MATH, "manifests/z.manifest.yaml"],
        "full_scope": True,
        "widened": ["incomplete-dependency-graph"],
        "manifests": 2,
    }
    assert mixed["graph_launches"] == 0
    assert mixed["checks"] == {
        MATH: {"status": "failed", "checked": 6, "violating": 3},
        "manifests/z.manifest.yaml": {
            "status": "satisfied",
            "checked": 6,
            "violating": 0,
        },
    }
    # A complete property of the leaf says nothing about its consumer.
    assert controls["boundary"] == {
        "name": "boundary",
        "same_source": True,
        "standalone": {
            "exit": 0,
            "status": "satisfied",
            "checked": 302,
            "violating": 0,
        },
        "consumer": {
            "exit": 1,
            "owners": owners,
            "full_scope": True,
            "failed": ["requirements", "tests"],
        },
    }
    steps = controls["freshness"]["steps"]
    assert [(s["change"], s["exit"], s["status"], s["execution"]) for s in steps] == [
        ("none", 0, "satisfied", "same"),
        ("source", 1, "failed", "changed"),
        ("restored", 0, "satisfied", "same"),
        ("options", 0, "satisfied", "changed"),
        ("restored", 0, "satisfied", "same"),
        ("compiler", 0, "satisfied", "changed"),
        ("restored", 0, "satisfied", "same"),
    ]
    assert controls["freshness"]["workers"] == [1] * len(steps)
