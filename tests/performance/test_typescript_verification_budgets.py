"""Drive the resource probe through its entry point and break its inputs from outside.

The negative runs replace only the ``node`` executable found on PATH. Each must
invalidate the probe for the stage it damages, even though earlier stages pass.
"""

from __future__ import annotations

import contextlib
from functools import lru_cache
import hashlib
import importlib.util
import io
import itertools
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / "maid_runner/core/ts_semantic_worker.cjs"
MIB = 1024 * 1024

# Shell bodies placed before delegation to the real executable. $PACKAGED is the
# worker shipped with MAID. Any other worker is a disposable control.
_BREAK = {
    "wrong-count": ('case "$*" in *"$PACKAGED"*) exec "$NODE" "$PEER" "$@";; esac'),
    "missing-row": ('case "$*" in *"$PACKAGED"*) exec "$NODE" "$PEER" "$@";; esac'),
    "failed-reduction": (
        'case "$*" in *ts_semantic_worker.cjs*" reduce") exit 1;; esac'
    ),
    # The control never starts, so an unrelated failure withholds its results.
    "control-never-runs": (
        'case "$*" in *"$PACKAGED"*) ;; *--experimental-vm-modules*) exit 1;; esac'
    ),
    # Only the lowered-limit control hangs. Its deadline withholds the results
    # although the memory guard was never reached.
    "control-hangs": (
        'case "$*" in *--experimental-vm-modules*) '
        'grep -qs "RSS_LIMIT = 1;" "$3" && exec sleep 60;; esac'
    ),
    # The totals stay plausible. Only the native comparison can object.
    "same-totals": 'case "$*" in *"$PACKAGED"*) exec "$NODE" "$PEER" "$@";; esac',
    "late-timeout": 'case "$*" in *"$PACKAGED"*) exec "$NODE" "$PEER" "$@";; esac',
    # The request at the exact limit is never read.
    "limit-never-tried": ('[ "$(stat -c%s "$4" 2>/dev/null)" = 41943040 ] && exit 1'),
    # The earlier trials are sound, so only a later result is wrong.
    "late-wrong-result": (
        'case "$*" in *"$PACKAGED"*) exec "$NODE" "$PEER" "$@";; esac'
    ),
    # Starting the control's own child fails, so its cleanup proves nothing.
    "child-never-starts": (
        'if grep -qs "note(\'failed-exit\')" "$3"; then '
        'sed -i \'s#spawn(process.execPath#spawn("/missing"#\' "$3"; fi'
    ),
    # The control notes its fault, but the damaged frame never arrives.
    "frame-never-sent": (
        'case "$*" in *"$PACKAGED"*) ;; *--experimental-vm-modules*) '
        'if grep -q "note(\'frame-order\')" "$3"; then '
        '"$NODE" "$@"; rm -f "$5"; exit 1; fi;; esac'
    ),
    "wrong-version": 'if [ "$1" = "--version" ]; then echo v24.0.0; exit 0; fi',
}
_TAMPER = {
    "wrong-count": "p.rows[0][1]=['i','9999'];",
    "missing-row": "p.rows.pop();",
    "same-totals": "if(p.count===1024 && p.rows[517][1][1]==='0') p.rows[517][1][1]='1';",
    "late-timeout": "if(p.version===2) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0);",
    "late-wrong-result": "if(p.version===2) {p.rows[0][1][1]=['b',false];"
    "fs.appendFileSync(ALTERED,'x');}",
}


# Keep a process whose kernel name is not valid UTF-8 alive beside the probe.
_ODD_PARENT = (
    "import ctypes,subprocess,sys;"
    "ctypes.CDLL(None).prctl(15,b'\\xff) \\xfe',0,0,0);"
    "sys.exit(subprocess.call(sys.argv[1:]))"
)
_BROKEN_SUPERVISOR = (
    "import sys;from maid_runner.core import _test_command_execution as execution;"
    "execution._COMMAND_SUPERVISOR_SOURCE=sys.argv[1];"
    "from tools.check_typescript_budgets import main;sys.exit(main(['--smoke']))"
)


def _main(*argv):
    from tools.check_typescript_budgets import main

    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = main(list(argv))
    return code, json.loads(out.getvalue())


def _live():
    if (
        not sys.platform.startswith("linux")
        or not shutil.which("node")
        or not (ROOT / "node_modules/vitest").is_dir()
        or importlib.util.find_spec("hypothesis") is None
    ):
        pytest.skip("live budgets need Linux, Node, Vitest and Hypothesis")


def _probe(change, mode="--smoke"):
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ)
        altered = Path(tmp, "altered")
        if change:
            node, peer = shutil.which("node"), Path(tmp, "peer.cjs")
            peer.write_text(
                """const fs=require('node:fs'),{spawnSync}=require('node:child_process');
const args=process.argv.slice(2),run=spawnSync(process.execPath,args,{stdio:'inherit'});
if(run.status) process.exit(run.status);
const p=JSON.parse(fs.readFileSync(args.at(-1)));"""
                + f"const ALTERED={json.dumps(str(altered))};"
                + _TAMPER.get(change, "")
                + "fs.writeFileSync(args.at(-1),JSON.stringify(p));"
            )
            exe = Path(tmp, "node")
            exe.write_text(
                f"#!/bin/sh\nNODE='{node}'\nPEER='{peer}'\nPACKAGED='{WORKER}'\n"
                + _BREAK[change]
                + '\nexec "$NODE" "$@"\n'
            )
            exe.chmod(0o755)
            env["PATH"] = tmp + os.pathsep + env["PATH"]
        run = subprocess.run(
            [sys.executable, "-c", _ODD_PARENT, sys.executable]
            + ["-m", "tools.check_typescript_budgets", mode],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )
        changes = altered.stat().st_size if altered.exists() else 0
    assert run.stdout, run.stderr[-1500:]
    return run.returncode, json.loads(run.stdout), run.stdout + run.stderr, changes


@lru_cache(maxsize=1)
def _runs():
    jobs = {None: "--smoke", **dict.fromkeys(_BREAK, "--smoke")}
    jobs["wrong-version"] = "--full"
    # One at a time. Under artifact coverage all pytest workers share two child
    # process permits, and the neighbouring suites wait for them on a deadline.
    return {k: _probe(k, mode) for k, mode in jobs.items()}


def _smoke():
    from tools.check_typescript_budgets import main

    assert callable(main)
    _live()
    code, report, *_ = _runs()[None]
    assert code == 0 and report["status"] == "passed", report["failures"]
    return report


def _broken(change, stage, reason):
    from tools.check_typescript_budgets import main

    assert callable(main)
    _live()
    code, report, *_ = _runs()[change]
    assert code == 1 and report["status"] == "failed"
    assert report["qualified"] is False
    assert report["failures"] == [{"stage": stage, "reason": reason}]
    assert stage not in report["completed"]
    return report


def _named(rows):
    result = {row["name"]: row for row in rows}
    assert len(result) == len(rows)
    return result


def _sha(value):
    return (
        "sha256:"
        + hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()
    )


@contextlib.contextmanager
def _starved_from(first, folder):
    """Give the monitor one reading of each worker, starting with the given one.

    A worker then runs on for one second, so that the reading is always older
    than the limit of 0.25 seconds when the worker ends.
    """
    from tools import check_typescript_budgets as probe

    _live()
    linger, exe = folder / "linger.cjs", folder / "node"
    linger.write_text(
        "if (require('node:worker_threads').isMainThread) process.on('exit', () =>"
        " Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 1000));"
    )
    exe.write_text(
        f"#!/bin/sh\nNODE='{shutil.which('node')}'\n"
        'if [ "$1" = --experimental-vm-modules ]; then shift; '
        f'exec "$NODE" --experimental-vm-modules --require \'{linger}\' "$@"; fi\n'
        'exec "$NODE" "$@"\n'
    )
    exe.chmod(0o755)
    real, workers = os.readlink, []

    def readlink(path, *args, **kwargs):
        target = real(path, *args, **kwargs)
        if str(path).startswith("/proc/") and target.endswith("/node"):
            process = Path(path).parent
            if process not in workers:
                workers.append(process)
            limit = time.monotonic() + 40
            while len(workers) >= first and process.exists():
                assert time.monotonic() < limit
                time.sleep(0.01)
        return target

    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
        mp.setattr(probe.os, "readlink", readlink)
        yield workers


def test_smoke_mode_is_explicit_and_cannot_claim_full_qualification(tmp_path):
    for argv in ((), ("--smoke", "--full"), ("--other",)):
        code, report = _main(*argv)
        assert code == 2 and report["status"] == "invalid"
        assert report["qualified"] is False
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", str(tmp_path))
        for mode in ("--smoke", "--full"):
            code, report = _main(mode)
            assert code == 2 and report["status"] == "unavailable"
            assert report["qualified"] is False and not report["trials"]

    # A failure before the first measurement is still a reported failure.
    _live()
    with pytest.MonkeyPatch.context() as mp:

        def full_disk(*args, **kwargs):
            raise OSError("no space")

        mp.setattr(shutil, "copytree", full_disk)
        code, report = _main("--smoke")
        assert code == 1 and report["status"] == "failed"
        assert [f["stage"] for f in report["failures"]] == ["setup"]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(tempfile, "mkdtemp", full_disk)
        code, report = _main("--smoke")
        assert code == 2 and report["status"] == "unavailable"
        assert report["failures"] and not report["trials"]

    report = _smoke()
    assert report["mode"] == "smoke" and report["qualified"] is False
    assert {t["condition"] for t in report["trials"]} == {"isolated"}
    text = _runs()[None][2]
    assert len(text.encode()) < 65536

    # The full run names its toolchain and refuses to measure any other.
    code, report, *_ = _runs()["wrong-version"]
    assert code == 2 and report["mode"] == "full"
    assert report["status"] == "unavailable" and report["qualified"] is False
    assert not report["trials"] and not report["completed"]


def test_probe_observes_real_supervised_cases_and_independent_results(tmp_path):
    report = _smoke()
    trials = _named(report["trials"])
    assert set(trials) == {"maximum-faulty", "maximum-repaired", "transition-wide"}
    cases = [[a, b] for a in range(40, 44) for b in range(256)]
    for name, results in (
        ("maximum-faulty", [0 if a == 42 else max(a, b) for a, b in cases]),
        ("maximum-repaired", [max(a, b) for a, b in cases]),
    ):
        row = trials[name]
        bad = [
            (y < a, y < b, y not in (a, b))
            for (a, b), y in zip(cases, results, strict=True)
        ]
        counts = [sum(col) for col in zip(*bad, strict=True)]
        assert (row["eligible"], row["checked"]) == (1024, 1024)
        assert row["violating"] == sum(any(r) for r in bad)
        assert row["passed"] == 1024 - row["violating"]
        assert row["rules"] == dict(zip(("lower-a", "lower-b", "member"), counts))
        assert row["cases_digest"] == _sha(cases)
        assert row["results_digest"] == _sha(results)
        assert row["native_results_digest"] == row["results_digest"]
        # One pass through the compiler bridge and one native tsc to compare with.
        assert row["worker_launches"] == 1 and row["compiler_launches"] == 2
        assert row["protocols"] == [1] and row["backend"] == "typescript-v1"
    assert trials["maximum-faulty"]["violating"] == 256
    assert (
        trials["maximum-faulty"]["execution_digest"]
        != trials["maximum-repaired"]["execution_digest"]
    )

    wide = trials["transition-wide"]
    top = 2**53 - 1
    product = itertools.product(*([[top - 1, top]] * 14), [top], [top])
    assert wide["cases_digest"] == _sha([list(c) for c in product])
    assert wide["checked"] == wide["passed"] == 2**14 and wide["violating"] == 0
    assert wide["native_results_digest"] == wide["results_digest"]
    assert wide["worker_launches"] >= 2 and wide["protocols"] == [2]
    for row in trials.values():
        assert row["elapsed_seconds"] > 0 and row["deadline_seconds"] == 30
        assert row["emit_matches_native"] is True

    controls = _named(report["controls"])
    fresh = controls["case-isolation"]
    # Sixteen full batches of 64 and one more case need another fresh worker.
    assert fresh["checked"] == 1025 and fresh["contaminated"] == 0
    batches = controls["batch-structure"]
    assert batches["batch_sizes"] == {"64": 16}
    assert report["limits"]["cases_per_batch"] == 64
    assert 1 <= batches["peak_case_workers"] <= report["limits"]["case_workers"] == 8
    assert batches["old_heap_mib"] == [report["limits"]["old_heap_mib"]] == [224]


def test_wrong_counts_and_incomplete_trials_never_pass(tmp_path):
    for change, reason in (
        ("wrong-count", "wrong-verdict"),
        ("missing-row", "incomplete-trial"),
    ):
        report = _broken(change, "maximum-faulty:isolated", reason)
        assert not report["completed"]
        [row] = report["trials"]
        if change == "missing-row":
            assert row["checked"] == 0 and row["status"] == "inconclusive"
        else:
            assert row["checked"] == 1024 and row["violating"] == 257

    report = _broken("same-totals", "maximum-faulty:isolated", "native-results-differ")
    assert report["trials"][0]["violating"] == 256

    for change, reason in (
        ("late-wrong-result", "wrong-verdict"),
        ("late-timeout", "incomplete-trial"),
    ):
        report = _broken(change, "transition-wide:isolated", reason)
        assert report["completed"] == [
            "maximum-faulty:isolated",
            "maximum-repaired:isolated",
        ]
        last = report["trials"][-1]
        # The tamper itself counts the results it altered.
        altered = _runs()[change][3]
        assert last["violating"] == altered and last["surviving_descendants"] == 0
        if change == "late-wrong-result":
            assert altered > 0 and last["checked"] == 2**14
        else:
            assert altered == 0 and last["checked"] == 0


def test_seeded_shrink_requires_approved_packet_collection_and_both_roles(tmp_path):
    [row] = _smoke()["generation"]
    assert row["attempts"] == 1 and row["shrink_probes"] == 2
    # uv.lock resolves an older Hypothesis for Python 3.10.
    generator = "6.177.1" if sys.version_info >= (3, 11) else "6.168.5"
    assert row["generator"] == generator and row["red_locked"] is True
    assert row["original_matches"] is True and row["minimized_matches"] is True
    assert row["unapproved_witnesses"] == 0
    # The probe compares these with the budgets. Here they only have to exist.
    assert row["collection_seconds"] > 0 and row["collection_budget_seconds"] == 30
    assert row["generation_seconds"] > 0 and row["generation_budget_seconds"] == 30
    assert row["diagnostic_bytes"] == 65536
    # Kernel names may contain any digits, so look only at measured content.
    text = json.dumps({**_runs()[None][1], "environment": None})
    for private in (
        "-100",
        "42, -5",
        '"42"',
        '"-5"',
        '"inputs"',
        '"actual"',
        '"witness"',
    ):
        assert private not in text

    # The original property still blocks verification without a reduction.
    report = _broken("failed-reduction", "generation:isolated", "missing-reduction")
    assert "maximum-faulty:isolated" in report["completed"]
    [row] = report["generation"]
    assert row["original_matches"] is True and row["minimized_matches"] is False


def test_worker_and_process_tree_memory_are_distinct_observations(tmp_path):
    report = _smoke()
    assert report["limits"]["worker_rss_bytes"] == 1536 * MIB
    for row in report["trials"]:
        memory = row["memory"]
        assert 0 < memory["worker_peak_rss_bytes"] < 1536 * MIB
        assert memory["tree_peak_rss_bytes"] > 0
        assert memory["worker_peak_rss_bytes"] != memory["tree_peak_rss_bytes"]
        assert memory["samples"] > 1 and memory["interval_seconds"] > 0
        assert memory["worker_unobserved_tail_seconds"] >= 0
        assert memory["worker_processes"] == row["worker_launches"]

    # A high-water mark read long before the worker ended is not its maximum.
    with _starved_from(1, tmp_path) as workers:
        code, starving = _main("--smoke")
    assert len(workers) == 1 and code == 1
    assert starving["failures"] == [
        {"stage": "maximum-faulty:isolated", "reason": "unobserved-worker"}
    ]

    guard = _named(report["controls"])["memory-guard"]
    assert guard["observed"] == "rss-guard" and guard["limit_bytes"] == 1
    assert guard["checked"] == 0 and guard["status"] == "inconclusive"
    # The same control completes every case at the production limit.
    assert guard["production_guard_trips"] == 0 and guard["paired_checked"] == 1024

    # No results came back here either, but the guard was never exercised.
    report = _broken("control-never-runs", "memory-guard", "guard-not-observed")
    assert "maximum-repaired:isolated" in report["completed"]
    guard = _named(report["controls"])["memory-guard"]
    assert guard["checked"] == 0 and guard["observed"] is None
    assert guard["paired_checked"] == 0
    # A timeout of the lowered-limit control alone is no better.
    report = _broken("control-hangs", "memory-guard", "guard-not-observed")
    guard = _named(report["controls"])["memory-guard"]
    assert guard["checked"] == 0 and guard["observed"] is None
    assert guard["paired_checked"] == 1024


def test_a_late_monitor_does_not_lengthen_the_unseen_time(monkeypatch):
    """On a busy machine the monitor can notice much later that a worker ended."""
    from tools import check_typescript_budgets as probe

    _live()
    late, notice = [], probe._Sampler._retire

    def delayed(self, seen):
        if not late and set(self.alive) - set(seen):
            late.append(True)
            time.sleep(1)
        notice(self, seen)

    monkeypatch.setattr(probe._Sampler, "_retire", delayed)
    code, report = _main("--smoke")

    assert late and (code, report["failures"]) == (0, [])
    memory = report["trials"][0]["memory"]
    assert memory["worker_processes"] == 1
    assert 0 <= memory["worker_unobserved_tail_seconds"] <= 0.25


def test_the_unseen_time_of_every_worker_counts(tmp_path):
    from tools import check_typescript_budgets as probe

    # Two trials with one worker each come first. The next one needs several.
    with _starved_from(4, tmp_path) as workers:
        code, report = _main("--smoke")
    assert len(workers) >= 4 and code == 1
    assert report["failures"] == [
        {"stage": "transition-wide:isolated", "reason": "unobserved-worker"}
    ]

    # The deep run starts its workers elsewhere, so only the notice is known.
    sampler = probe._Sampler()
    sampler.alive = {1: time.monotonic() - 1}
    sampler._retire(set())
    assert sampler.tail >= 1

    def unseen(*launches):
        """Notice now that a worker ended whose last reading is a second old."""
        now = time.monotonic()
        rows = [
            {
                "worker": worker,
                "started": now + started,
                "ended": None if ended is None else now + ended,
            }
            for worker, started, ended in launches
        ]
        sampler = probe._Sampler(launches=rows)
        sampler.alive = {1: now - 1}
        sampler._retire(set())
        return sampler.tail

    own = (True, -2, -0.8)
    # Neither a compiler nor a later worker lengthens the time.
    others = (False, -2, -0.1), (True, -0.7, -0.1), (True, -0.7, None)
    assert unseen(own, *others) == pytest.approx(0.2, abs=0.01)
    # Of launches that overlapped at the reading, the last one to return counts.
    assert unseen(own, (True, -2, -0.4)) == pytest.approx(0.6, abs=0.01)
    # An unfinished launch and one that returned before the reading prove nothing.
    assert unseen(own, (True, -2, None)) >= 1
    assert unseen((True, -4, -3)) >= 1

    for tail, accepted in ((0.25, True), (0.26, False)):
        sampler = probe._Sampler()
        sampler.samples, sampler.workers, sampler.tail = 2, {1: MIB}, tail
        with contextlib.nullcontext() if accepted else pytest.raises(probe._Invalid):
            sampler.verify()


def test_diagnostic_limits_do_not_replace_protocol_limits(tmp_path):
    report = _smoke()
    limits = report["limits"]
    assert limits["request_bytes"] == 40 * MIB
    assert limits["response_bytes"] == 4 * MIB
    assert limits["diagnostic_bytes"] == 65536
    trials = _named(report["trials"])
    assert (
        limits["diagnostic_bytes"]
        < trials["transition-wide"]["max_response_bytes"]
        <= limits["response_bytes"]
    )
    for row in trials.values():
        assert 0 < row["max_request_bytes"] <= limits["request_bytes"]
    controls = _named(report["controls"])
    allowed, flooded = (controls["diagnostic-" + k] for k in ("limit", "overflow"))
    assert allowed["emitted_bytes"] == 65536 and allowed["checked"] == 1024
    assert flooded["emitted_bytes"] == 65537 and flooded["checked"] == 0
    for kind in ("request", "response"):
        row = controls[kind + "-overflow"]
        assert row["sent_bytes"] == limits[kind + "_bytes"] + 1
        assert row["observed"] == f"oversize-{kind}" and row["checked"] == 0
    broken = _broken("limit-never-tried", "protocol-limits", "limit-not-observed")
    assert _named(broken["controls"])["request-overflow"]["observed"] is None


def _check_escaped_orphan(folder, worker, stage, survivors):
    """Give each matching worker a child and break the cleanup that would stop it."""
    from maid_runner.core import _test_command_execution as execution

    folder.mkdir()
    source = execution._COMMAND_SUPERVISOR_SOURCE
    exe, pids = folder / "node", folder / "pids"
    broken = source.replace(
        "def cleanup():\n",
        f"def cleanup():\n    if os.path.exists({str(pids)!r}): return\n",
    )
    assert broken != source
    exe.write_text(
        f'#!/bin/sh\ncase "$*" in *--experimental-vm-modules*) '
        f"if grep -q '{worker}' \"$3\"; then "
        f"sleep 60 >/dev/null 2>&1 & echo $! >> '{pids}'; fi;; esac\n"
        f"exec '{shutil.which('node')}' \"$@\"\n"
    )
    exe.chmod(0o755)
    run = subprocess.run(
        [sys.executable, "-c", _BROKEN_SUPERVISOR, broken],
        cwd=ROOT,
        env=dict(os.environ, PATH=str(folder) + os.pathsep + os.environ["PATH"]),
        capture_output=True,
        text=True,
        timeout=240,
    )
    report = json.loads(run.stdout)
    assert run.returncode == 1
    assert report["failures"] == [{"stage": stage, "reason": "surviving-descendants"}]
    last = (report["controls"] or report["trials"])[-1]
    started = pids.read_text().split()
    assert last["surviving_descendants"] == len(started) == survivors
    assert not any(Path("/proc", pid).exists() for pid in started)


def _check_interruption(folder, number):
    """Stop a run while a control hangs. It must say so and leave nothing."""
    folder.mkdir()
    process = subprocess.Popen(
        [sys.executable, "-m", "tools.check_typescript_budgets", "--smoke"],
        cwd=ROOT,
        env=dict(os.environ, TMPDIR=str(folder)),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 120
        while not any(
            "progress" in trace.read_text()
            for trace in folder.glob("*/work/workers/*/trace")
        ):
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        process.send_signal(number)
        output, _ = process.communicate(timeout=30)
    finally:
        process.kill()
        process.wait()
    report = json.loads(output)
    assert process.returncode == 1 and report["status"] == "failed"
    assert report["qualified"] is False
    assert report["failures"] == [{"stage": "deadline-expiry", "reason": "terminated"}]
    assert not list(folder.iterdir())
    for entry in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            assert os.fsencode(folder) not in entry.read_bytes()
        except OSError:
            pass


def test_failures_leave_no_descendants_or_reusable_partial_output(tmp_path):
    before = hashlib.sha256(WORKER.read_bytes()).hexdigest()
    report = _smoke()
    _check_escaped_orphan(tmp_path / "leak", "", "maximum-faulty:isolated", 1)
    # This control starts two workers. Neither one's child may go unreported.
    oversize = r"repeat(419430[45])"
    _check_escaped_orphan(tmp_path / "late-leak", oversize, "protocol-limits", 2)
    for number in (signal.SIGTERM, signal.SIGHUP):
        _check_interruption(tmp_path / number.name, number)
    broken = _named(
        _broken("child-never-starts", "failed-exit", "fault-not-seen")["controls"]
    )
    assert broken["failed-exit"]["spawned_descendants"] == 0
    [generated] = report["generation"]
    assert generated["surviving_descendants"] == generated["leftover_files"] == 0
    controls = _named(report["controls"])
    deadline = controls["deadline-expiry"]
    assert (deadline["completed_batches"], deadline["total_batches"]) == (1, 16)
    assert deadline["observed"] == "deadline"
    for name in ("deadline-expiry", "failed-exit", "frame-order", "frame-nonce"):
        row = controls[name]
        assert row["observed"] and row["checked"] == row["passed"] == 0
        assert row["status"] == "inconclusive"
    for name in ("deadline-expiry", "failed-exit"):
        assert controls[name]["spawned_descendants"] == 1
    for name in ("frame-order", "frame-nonce"):
        assert controls[name]["delivered"] is True
    broken = _named(
        _broken("frame-never-sent", "broken-frames", "fault-not-seen")["controls"]
    )
    assert broken["frame-order"]["delivered"] is False
    assert broken["frame-order"]["checked"] == 0
    for row in (*report["trials"], *report["controls"]):
        assert row["surviving_descendants"] == 0 and row["leftover_files"] == 0
    assert report["production_worker"] == "sha256:" + before
    assert before == hashlib.sha256(WORKER.read_bytes()).hexdigest()
