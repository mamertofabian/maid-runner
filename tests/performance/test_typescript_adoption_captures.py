"""Check calibration records, and break real runs in every way that matters."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

import pytest

from tests.performance.test_typescript_verification_adoption import (
    CHECK,
    GUIDE,
    ROOT,
    RUNNERS,
    _by,
    _contract,
    _faulty,
    _invalid,
    _launched,
    _live,
    _main,
    _native,
    _rewrite,
    _shim,
    _smoke,
    _tracer,
)

_GAPS = {
    # A capture that is only written again stays valid.
    "unchanged": None,
    "lost-end": "incomplete-capture",
    "lost-line": "incomplete-capture",
    "lost-exchange": "incomplete-capture",
    "open-launch": "incomplete-capture",
    "lost-case": "incomplete-capture",
    "swapped-cases": "incomplete-capture",
    "skipped-id": "incomplete-capture",
    "other-reply": "incomplete-capture",
    "invalid-value": "incomplete-capture",
    "lost-reduction": "incomplete-capture",
    "changed-judgement": "mismatched-totals",
    "changed-result": "native-mismatch",
    "changed-probe": "native-mismatch",
    "crashed-run": "native-failed",
    "other-draw": "mismatched-cases",
}


@pytest.mark.parametrize(
    "faults",
    [
        (),
        ("unchanged", "lost-end"),
        ("lost-line", "lost-exchange"),
        ("open-launch", "lost-case"),
        ("swapped-cases", "skipped-id"),
        ("other-reply", "changed-judgement"),
        ("changed-result", "crashed-run"),
        ("changed-probe", "invalid-value"),
        ("lost-reduction",),
        ("unchanged", "other-draw"),
    ],
    ids=lambda faults: "+".join(faults) or "none",
)
def test_calibration_preserves_submitted_and_judged_prefixes_and_rejects_gaps(
    tmp_path, monkeypatch, faults
):
    _live()
    if faults:
        _native(tmp_path / "bin", **dict(zip(RUNNERS, faults)))
        code, report, _ = _faulty(monkeypatch, tmp_path / "bin", "interior")
        assert _invalid(code, report)
        assert report["failures"] == [
            f"interior:{runner}:{_GAPS[fault]}"
            for runner, fault in zip(RUNNERS, faults)
            if _GAPS[fault]
        ]
        return
    code, report, _ = _smoke("interior")
    assert code == 0, report["failures"]
    # A calibration control has no timing, so there is nothing to compare.
    assert report["comparisons"] == [] and report["rows"] == []
    calibrations, native = _by(report["calibrations"]), _by(report["native"])
    assert set(calibrations) == {("interior", runner) for runner in RUNNERS}
    for runner in RUNNERS:
        entry = calibrations["interior", runner]
        assert entry["phases"] == {
            "draws": {
                "batches": 2,
                "drawn": 26,
                "filtered": 6,
                "submitted": 20,
                "judged": 8,
            },
            "reduction": {"batches": 8, "submitted": 8, "logical": 25},
            "reproduction": {"batches": 2, "submitted": 2},
        }
        assert entry["exit"] == 1
        # What MAID published covers only the judged prefix.
        assert entry["public"] == {
            "attempts": 11,
            "rejected": 3,
            "eligible": 8,
            "distinct": 8,
        }
        assert native["interior", runner]["compared"] == 30
        assert native["interior", runner]["mismatches"] == 0
    old, new = (calibrations["interior", runner] for runner in RUNNERS)
    assert old["order"] == new["order"] and old["observations"] == new["observations"]


@pytest.mark.parametrize(
    "fault", ["wrong-counts", "wrong-verdict", "native-build", "cut-trace", "launch"]
)
def test_incomplete_or_non_equivalent_runs_block_publication_of_comparisons(
    tmp_path, monkeypatch, fault
):
    _live()
    folder, workload = tmp_path / "bin", "withdrawal"
    bank = "manifests/bank.manifest.yaml"
    if fault in ("wrong-counts", "wrong-verdict"):

        def change(files):
            if fault == "wrong-counts":
                # Fails with the same exit and rules, over fewer candidates.
                _contract(
                    files, lambda c: c["domains"]["amount"].update(max=3), manifest=bank
                )
            else:
                source = files["src/bank.ts"]
                files["src/bank.ts"] = source.replace("owner = 0", "owner = 7")
                assert files["src/bank.ts"] != source

        with monkeypatch.context() as patch:
            _rewrite(patch, change)
            code, report, _ = _smoke(workload)
        expected = {f"{workload}:{runner}:unexpected-outcome" for runner in RUNNERS}
        assert expected <= set(report["failures"])
        verdict = _by(report["rows"])[workload, "candidate"]["verdict"]
        assert (verdict["candidates"], verdict["violating"]) == (
            (32, 6) if fault == "wrong-counts" else (40, 3)
        )
    elif fault == "native-build":
        # MAID removes PYTHONPATH for its own build, so that one stays intact.
        # The baseline's build emits another program that gives equal answers.
        _shim(
            folder,
            "node",
            'case "$PYTHONPATH:$*" in\n'
            "*/candidate:*/tsc\\ *--outDir*) exit 2;;\n"
            '*/baseline:*/tsc\\ *--outDir*) "$REAL" "$@" || exit 1\n'
            'for DIR in "$@"; do :; done; echo "// other" >> "$DIR/bank.js"; exit 0;;\n'
            'esac\nexec "$REAL" "$@"',
        )
        code, report, _ = _faulty(monkeypatch, folder, workload)
        assert report["failures"] == [
            f"{workload}:baseline:native-mismatch",
            f"{workload}:candidate:native-failed",
        ]
        assert _by(report["native"])[workload, "baseline"]["mismatches"] == 0
    else:
        worker = (
            *("node", "--experimental-vm-modules", "--no-warnings"),
            *("/scratch/ts_semantic_worker.cjs", "/scratch/a", "/scratch/b"),
        )
        if fault == "cut-trace":
            _tracer(folder, runner="baseline", edit='sed -i "\\$d" "$OUT"')
            reason = "incomplete-trace"
        else:
            _tracer(folder, worker, runner="baseline")
            reason = "unexpected-launches"
        code, report, _ = _faulty(monkeypatch, folder, workload)
        assert report["failures"] == [f"{workload}:baseline:{reason}"]
        rows = _by(report["rows"])
        assert _launched(rows[workload, "candidate"]) == CHECK
        if fault == "launch":
            assert _launched(rows[workload, "baseline"]) == {**CHECK, "worker": 2}
    assert _invalid(code, report)
    # The failed measurement stays in view next to its reason.
    assert set(_by(report["rows"])) == {(workload, runner) for runner in RUNNERS}
    for row in report["rows"]:
        assert row["series"]["cold"]["count"] == 1


def test_operator_commands_and_python_suite_stay_usable(tmp_path):
    from tools.typescript_adoption import typescript_baselines

    guide = GUIDE.read_text()
    full = [
        f"uv run python -m tools.measure_semantic_adoption --suite {suite} --repeat 3"
        for suite in ("python", "typescript")
    ]
    small = (
        "uv run python -m tools.measure_semantic_adoption --suite typescript "
        "--smoke --only validate"
    )
    for command in (*full, small, "npm ci --prefix tests/fixtures/sveltekit-pricing"):
        assert re.search(rf"^{re.escape(command)}$", guide, re.M), command
    # The guide names the revision that each workload is compared with.
    for workload, revision in typescript_baselines().items():
        assert re.search(
            rf"^\|.*`{workload}`.*\| `{revision[:8]}` \|", guide, re.M
        ), workload

    for argv in (
        ["--suite", "typescript", "--repeat", "2"],
        ["--suite", "typescript", "--repeat", "3", "--only", "graph"],
        ["--suite", "typescript", "--smoke", "--only", "unknown"],
        # Each suite accepts only its own names.
        ["--suite", "python", "--smoke", "--only", "graph"],
    ):
        code, report, _ = _main(*argv)
        assert (code, report["status"], report["failures"], report["rows"]) == (
            2,
            "unavailable",
            ["invalid-invocation"],
            [],
        ), argv
    _live()

    scratch = tmp_path / "scratch"
    scratch.mkdir()

    def documented(command):
        words = command.split()
        assert words[:3] == ["uv", "run", "python"]
        done = subprocess.run(
            [sys.executable, *words[3:]],
            cwd=ROOT,
            env={**os.environ, "TMPDIR": str(scratch)},
            capture_output=True,
            text=True,
        )
        # Nothing stays behind, whatever the outcome was.
        assert list(scratch.iterdir()) == []
        return done.returncode, json.loads(done.stdout)

    code, report = documented(small)
    assert code == 0, report["failures"]
    assert (report["suite"], report["qualified"]) == ("typescript", False)
    rows = _by(report["rows"])
    for runner in RUNNERS:
        row = rows["validate", runner]
        assert row["verdict"] == {"passed": 1, "failed": 0}
        # Structural validation needs neither Node nor a compiler.
        launches = row["trace"]["cold"]["launches"]
        assert set(launches.values()) == {0}
    code, report = documented(small.replace("typescript", "python"))
    assert code == 0, report["failures"]
    for row in report["rows"]:
        trace = row["trace"]["cold"]
        assert "launches" not in trace and trace["node_attempts"] == 0
    assert not {"native", "calibrations", "excluded", "controls"} & set(report)
