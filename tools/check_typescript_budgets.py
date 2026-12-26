"""Qualify the TypeScript worker's resource limits on this machine.

Checkout only. ``--full`` qualifies the pinned toolchain, isolated and under a
bounded CPU load. ``--smoke`` runs the same code on small inputs and never
qualifies anything. Exit 0 means every observation was complete and correct,
1 means an invariant failed and 2 means nothing could be measured.
The bounded JSON summary holds counts and digests, never case values.
"""

from __future__ import annotations

import argparse
import ctypes
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import hashlib
from importlib import metadata
import itertools
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

import yaml

from maid_runner.core import (
    typescript_evidence,
    typescript_freshness,
    typescript_generation,
    typescript_program,
    typescript_transition_evidence,
    typescript_worker,
)
from maid_runner.core.manifest import load_manifest
from maid_runner.core.typescript_contract import (
    prepare_typescript_contract,
    prepare_typescript_transition,
)
from tools.semantic_parity import typescript_parity_project

_ROOT = Path(__file__).resolve().parents[1]
_WORKER = typescript_worker._WORKER
_PINNED = {
    "python": r"3\.12\.\d+",
    "node": r"v26\.\d+\.\d+",
    "typescript": r"5\.9\.3",
    "vitest": r"4\.1\.7",
    "hypothesis": r"6\.177\.1",
}
_MIB = 1024 * 1024
_DEADLINE = 30.0
_COLLECTION = 30.0
_DIAGNOSTICS = 65536
# Exit codes reported by the production command supervisor.
_TIMED_OUT = -1
_OUTPUT_LIMITED = -3
_INTERVAL = 0.01
# Longest time a worker may run after the reading reported as its peak.
_TAIL = 0.25
_TOP = 2**53 - 1
_MANIFEST = "manifests/math.manifest.yaml"
_SOURCE = "src/math.ts"
_FAULTY = "a !== 42 ? Math.max(a, b) : 0"
_REPAIRED = "Math.max(a, b)"


class _Invalid(Exception):
    """A violated invariant. The message is a fixed, value-free reason."""


class _Interrupted(BaseException):
    """Not an Exception, so production handlers cannot absorb the request."""


class _Unavailable(Exception):
    pass


def _require(condition, reason):
    if not condition:
        raise _Invalid(reason)


def _sha(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _digest(value):
    return _sha(json.dumps(value, separators=(",", ":")).encode())


# --- process observation ---------------------------------------------------


def _descendants(exempt=(), root=None):
    """Follow parent IDs, since some kernels omit the per-task children files.

    Process names are arbitrary bytes, so nothing here decodes them.
    """
    children = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                stat = Path(f"/proc/{entry}/stat").read_bytes()
            except OSError:
                continue
            parent = int(stat[stat.rindex(b")") + 1 :].split()[1])
            children.setdefault(parent, []).append(int(entry))
    found, pending = [], [root or os.getpid()]
    while pending:
        direct = [p for p in children.get(pending.pop(), ()) if p not in exempt]
        found.extend(direct)
        pending.extend(direct)
    return found


@contextmanager
def _adopting_orphans():
    """Become a subreaper, so a leaked process stays inside the observed tree."""
    libc = ctypes.CDLL(None, use_errno=True)
    before = ctypes.c_int()
    if libc.prctl(37, ctypes.byref(before), 0, 0, 0) or libc.prctl(36, 1, 0, 0, 0):
        raise _Unavailable("orphans-cannot-be-adopted")
    try:
        yield
    finally:
        libc.prctl(36, before.value, 0, 0, 0)


@contextmanager
def _interruptible():
    """Turn a termination request into a reported failure with normal cleanup."""

    def stop(*_):
        for number in before:
            signal.signal(number, signal.SIG_IGN)
        raise _Interrupted

    before = {}
    if threading.current_thread() is threading.main_thread():
        for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            before[number] = signal.signal(number, stop)
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def _status(pid):
    fields = {}
    for line in Path(f"/proc/{pid}/status").read_bytes().splitlines():
        if line.startswith((b"VmHWM:", b"VmRSS:")):
            key, size, _ = line.split()
            fields[key[:-1].decode()] = int(size) * 1024
    return fields


class _Sampler:
    """Poll memory without touching the supervised processes.

    The worker figure is the kernel's own high-water mark for one process.
    The tree figure adds simultaneous RSS of this process and its descendants,
    so shared pages count more than once.
    """

    def __init__(self, exempt=(), launches=()):
        self.exempt = exempt
        self.launches = launches
        self.workers = {}
        self.alive = {}
        self.tail = 0.0
        self.tree = self.samples = self.threads = 0
        self.gap = 0.0
        self.error = False
        self.last = time.monotonic()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        self._thread.join()
        self._retire(set())
        self.gap = max(self.gap, time.monotonic() - self.last)

    def _run(self):
        self.last = time.monotonic()
        try:
            while not self._stop.is_set():
                self._sample()
                now = time.monotonic()
                self.gap = max(self.gap, now - self.last)
                self.last = now
                self._stop.wait(_INTERVAL)
        except Exception:  # Peaks from a stopped sampler are not maxima.
            self.error = True

    def verify(self):
        _require(not self.error and self.samples > 1, "sampler-stopped")
        _require(self.workers and self.tail <= _TAIL, "unobserved-worker")

    def _retire(self, seen):
        """Bound how long each finished worker ran after its last reading.

        This thread can notice the end late, while the main thread is busy. A
        worker belongs to a launch that was running at its last reading, and it
        had ended when that launch returned. Without such a launch, or while
        one has not returned, the moment of noticing is the bound.
        """
        now = time.monotonic()
        for pid in set(self.alive) - seen:
            read = self.alive.pop(pid)
            ends = [
                now if row["ended"] is None else row["ended"]
                for row in self.launches
                if row["worker"]
                and row["started"] <= read
                and (row["ended"] is None or row["ended"] >= read)
            ]
            self.tail = max(self.tail, max(ends, default=now) - read)

    def _sample(self):
        total = 0
        seen = set()
        for pid in (os.getpid(), *_descendants(self.exempt)):
            try:
                read = time.monotonic()
                fields = _status(pid)
                total += fields.get("VmRSS", 0)
                command = Path(f"/proc/{pid}/cmdline").read_bytes()
                if (
                    command.split(b"\0")[1:2] != [b"--experimental-vm-modules"]
                    or Path(os.readlink(f"/proc/{pid}/exe")).name != "node"
                ):
                    continue
                peak = fields.get("VmHWM", 0)
                if not peak:
                    continue  # Exiting: its memory is already gone.
                self.workers[pid] = max(peak, self.workers.get(pid, 0))
                self.alive[pid] = read
                seen.add(pid)
                names = [
                    (task / "comm").read_bytes().strip()
                    for task in Path(f"/proc/{pid}/task").iterdir()
                ]
                # Named apart from V8 and libuv support threads. This is not an
                # atomic snapshot: a finishing thread and its replacement can
                # both be counted, so batch-structure enforces the real limit.
                self.threads = max(self.threads, names.count(b"WorkerThread"))
            except OSError:
                continue
        self._retire(seen)
        self.tree = max(self.tree, total)
        self.samples += 1

    def summary(self):
        return {
            "worker_peak_rss_bytes": max(self.workers.values(), default=0),
            "worker_peak_source": "last sampled VmHWM of each worker",
            "worker_unobserved_tail_seconds": round(self.tail, 3),
            "worker_processes": len(self.workers),
            "tree_peak_rss_bytes": self.tree,
            "tree_scope": "probe and descendants without load, shared pages counted repeatedly",
            "sampled_case_threads": self.threads,
            "samples": self.samples,
            "interval_seconds": _INTERVAL,
            "longest_gap_seconds": round(self.gap, 3),
        }


@contextmanager
def _patched(*changes):
    saved = [(module, name, getattr(module, name)) for module, name, _ in changes]
    try:
        for module, name, value in changes:
            setattr(module, name, value)
        yield
    finally:
        for module, name, value in saved:
            setattr(module, name, value)


@contextmanager
def _launches():
    """Record sizes at the supervisor boundary and delegate every launch as is."""
    rows = []
    launch = typescript_program._launch
    execute = typescript_program._run_test_command

    def finish(*args, **kwargs):
        result = execute(*args, **kwargs)
        rows[-1].update(exit=result.exit_code, ended=time.monotonic())
        return result

    def observe(root, command, deadline, limit):
        worker = "--experimental-vm-modules" in command
        row = {"worker": worker, "limit": limit, "ok": False, "exit": None}
        row.update(started=time.monotonic(), ended=None)
        rows.append(row)
        if worker:
            request, response = command[4:6]
            row["request"] = request.stat().st_size
            with request.open("rb") as stream:
                version = re.match(rb'\{"version":(\d+),', stream.read(32))
            row["protocol"] = int(version[1]) if version else None
        try:
            launch(root, command, deadline, limit)
            row["ok"] = True
        finally:
            if worker:
                row["response"] = (
                    response.stat().st_size if response.is_file() else None
                )

    with _patched(
        (typescript_program, "_launch", observe),
        (typescript_worker, "_launch", observe),
        (typescript_program, "_run_test_command", finish),
    ):
        yield rows


def _cpus():
    """Count usable CPUs. A container quota can be lower than the affinity."""
    count = len(os.sched_getaffinity(0))
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        return max(1, min(count, int(quota) // int(period)))
    except (OSError, ValueError):
        return count


@contextmanager
def _load(enabled):
    """One spinning process per available CPU, each with its own hard stop."""
    if not enabled:
        yield ()
        return
    code = "import time\ne=time.monotonic()+240\nwhile time.monotonic()<e: pass"
    workers = []
    try:
        for _ in range(_cpus()):
            workers.append(subprocess.Popen([sys.executable, "-I", "-c", code]))
        yield tuple(workers)
    finally:
        for worker in workers:
            worker.kill()
        for worker in workers:
            worker.wait()


# --- disposable projects ---------------------------------------------------


def _write(root, files, packages=("typescript",)):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    ignore = shutil.ignore_patterns(".vite*", ".cache")
    for name in packages or ("",):
        shutil.copytree(
            _ROOT / "node_modules" / name,
            root / "node_modules" / name,
            symlinks=True,
            ignore=ignore,
        )


class _Project:
    def __init__(self, root, manifest, path, *, transition=False):
        self.root, self.path, self.transition = root, path, transition
        [spec] = load_manifest(root / manifest).files_create
        prepare = (
            prepare_typescript_transition if transition else prepare_typescript_contract
        )
        self.plan = prepare(path, spec.artifacts[0])
        self.original = (root / path).read_text()

    def source(self, body):
        _require(self.original.count(_FAULTY) == 1, "unexpected-fixture")
        (self.root / self.path).write_text(self.original.replace(_FAULTY, body))

    def check(self, timeout=_DEADLINE):
        run = (
            typescript_transition_evidence.run_typescript_transition_check
            if self.transition
            else typescript_evidence.run_typescript_check
        )
        return run(self.root, self.path, self.plan, timeout, _DIAGNOSTICS)

    def cases(self):
        names = ["a", "b"]
        contract = self.plan.artifact.contract
        if self.transition:
            bounds = [(f.minimum, f.maximum) for f in contract.state.fields]
        else:
            domains = {d.parameter: d for d in contract.domains}
            bounds = [(domains[n].minimum, domains[n].maximum) for n in names]
        return tuple(itertools.product(*(range(lo, hi + 1) for lo, hi in bounds)))


def _maximum(root, small):
    files = typescript_parity_project("maximum")
    if small:
        plan = yaml.safe_load(files[_MANIFEST])
        [artifact] = plan["files"]["create"][0]["artifacts"]
        artifact["contract"]["domains"]["a"] = {"min": 40, "max": 43}
        files[_MANIFEST] = yaml.safe_dump(plan, sort_keys=False)
    _write(root, files)
    return _Project(root, _MANIFEST, _SOURCE)


def _wide(root, small):
    """Sixteen fields make each response row large enough to need several batches."""
    path, name = "src/bank.ts", "manifests/bank.manifest.yaml"
    fixed = 14 if small else 16
    fields = [
        dict(name=f"f{i}", type="number", min=_TOP - (i < fixed), max=_TOP)
        for i in range(16)
    ]
    artifact = dict(
        kind="function",
        name="withdraw",
        args=[dict(name="account", type="Account")],
        returns="boolean",
        contract=dict(
            mode="transition",
            state=dict(parameter="account", shape="object", fields=fields),
            domains={},
            ensures=[dict(id="ok", expression="result")],
            preserves=[dict(id=f"p{i}", path=f"account.f{i}") for i in range(16)],
        ),
    )
    plan = dict(
        schema="2",
        goal="Preserve a wide record",
        type="feature",
        files=dict(
            create=[dict(path=path, artifacts=[artifact])], read=["tests/bank.test.ts"]
        ),
        validate=["npx vitest run tests/bank.test.ts"],
    )
    files = typescript_parity_project("withdrawal")
    members = "; ".join(f"f{i}: number" for i in range(16))
    files[path] = (
        f"type Account = {{ {members} }};\n"
        "export function withdraw(account: Account): boolean { return true; }\n"
    )
    files[name] = yaml.safe_dump(plan, sort_keys=False)
    _write(root, files)
    return _Project(root, name, path, transition=True)


_NATIVE = """
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
const [file, name, input, output, layout] = process.argv.slice(2);
const target = (await import(pathToFileURL(file)))[name];
const fields = JSON.parse(layout);
const clean = v => typeof v === 'boolean' || (Number.isSafeInteger(v) && !Object.is(v, -0)) ? v : null;
const results = JSON.parse(fs.readFileSync(input)).map(args => {
  if (!fields.length) return clean(target(...args));
  const record = Object.fromEntries(fields.map((key, i) => [key, args[i]]));
  const value = clean(target(record, ...args.slice(fields.length)));
  return [fields.map(key => clean(record[key])), value];
});
fs.writeFileSync(output, JSON.stringify(results));
"""


def _native(project, cases):
    """Build with the project's ordinary compiler and run outside MAID's worker."""
    node = shutil.which("node")
    contract = project.plan.artifact.contract
    fields = [f.name for f in contract.state.fields] if project.transition else []
    with tempfile.TemporaryDirectory(prefix="native-") as tmp:
        folder = Path(tmp)
        tsc = project.root / "node_modules/typescript/bin/tsc"
        (folder / "package.json").write_text('{"type":"module"}')
        (folder / "run.mjs").write_text(_NATIVE)
        (folder / "cases").write_text(json.dumps(cases))
        emitted = folder / "out" / Path(project.path).with_suffix(".js").name
        for command in (
            [node, tsc, "--project", "tsconfig.json", "--outDir", folder / "out"],
            [
                node,
                folder / "run.mjs",
                emitted,
                project.plan.artifact.name,
                folder / "cases",
                folder / "results",
                json.dumps(fields),
            ],
        ):
            subprocess.run(
                command,
                cwd=project.root,
                env=dict(os.environ, NODE_DISABLE_COMPILE_CACHE="1"),
                check=True,
                capture_output=True,
                timeout=60,
            )
        return json.loads((folder / "results").read_text()), _sha(emitted.read_bytes())


# --- trials ----------------------------------------------------------------


@contextmanager
def _capture():
    """Keep the ordered cases and results that production itself exchanged."""
    seen = []
    scalar = typescript_evidence.run_typescript_cases
    mutable = typescript_transition_evidence._transition_cases

    def cases(root, program, rows, *args):
        results = scalar(root, program, rows, *args)
        seen.append((rows, list(results)))
        return results

    def transitions(root, program, plan, rows, *args):
        results = mutable(root, program, plan, rows, *args)
        seen.append(
            (rows, [[list(final), value, error] for value, final, error in results])
        )
        return results

    with _patched(
        (typescript_evidence, "run_typescript_cases", cases),
        (typescript_transition_evidence, "_transition_cases", transitions),
    ):
        yield seen


def _residue(ctx, exempt=()):
    """Count what outlived a finished stage, then stop and reap it.

    Orphans have been adopted by this process. One that already exited is only
    reaped, since nothing of it is still running.
    """
    survivors = 0
    exempt = ctx.foreign.union(exempt)
    while pids := _descendants(exempt):
        for pid in pids:
            try:
                stat = Path(f"/proc/{pid}/stat").read_bytes()
                if stat[stat.rindex(b")") + 1 :].split()[0] not in (b"Z", b"X"):
                    survivors += 1
                    os.kill(pid, signal.SIGKILL)
            except (OSError, ValueError):
                pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass  # Adopted, and seen again, once its parent is gone.
    ctx.survivors += survivors
    return {
        "surviving_descendants": survivors,
        "leftover_files": len(list(ctx.scratch.iterdir())),
    }


def _clean(row):
    _require(row["surviving_descendants"] == 0, "surviving-descendants")
    _require(row["leftover_files"] == 0, "leftover-files")


def _verdict(evidence):
    return {
        "status": evidence.status,
        "eligible": evidence.eligible,
        "checked": evidence.checked,
        "passed": evidence.passed,
        "violating": evidence.violating,
    }


def _trial(ctx, name, project, expected, condition, load=()):
    exempt = {p.pid for p in load}
    with (
        _launches() as launches,
        _capture() as seen,
        _Sampler(exempt, launches) as sampler,
    ):
        start = time.monotonic()
        evidence = project.check()
        elapsed = time.monotonic() - start
    workers = [r for r in launches if r["worker"]]
    row = {
        "name": name,
        "condition": condition,
        **_verdict(evidence),
        "rules": {p.property_id: p.violations for p in evidence.properties},
        "elapsed_seconds": round(elapsed, 3),
        "deadline_seconds": _DEADLINE,
        "worker_launches": len(workers),
        "compiler_launches": len(launches) - len(workers),
        "protocols": sorted({r["protocol"] for r in workers}),
        "backend": evidence.backend_version,
        "execution_digest": evidence.execution_digest,
        "max_request_bytes": max((r["request"] for r in workers), default=0),
        "max_response_bytes": max((r["response"] or 0 for r in workers), default=0),
        "memory": sampler.summary(),
        **_residue(ctx, exempt),
    }
    ctx.report["trials"].append(row)
    limits = ctx.report["limits"]
    _require(all(p.poll() is None for p in load), "load-ended-early")
    _clean(row)
    _require(evidence.complete and elapsed < _DEADLINE, "incomplete-trial")
    sampler.verify()
    cases = project.cases()
    _require(
        len(cases) == row["eligible"] == row["checked"] == expected["cases"]
        and row["passed"] + row["violating"] == expected["cases"],
        "wrong-case-count",
    )
    _require(
        {k: v for k, v in row["rules"].items() if v} == expected["rules"]
        and row["violating"] == expected["violating"]
        and row["status"] == ("failed" if expected["violating"] else "satisfied"),
        "wrong-verdict",
    )
    _require(len(seen) == 1 and seen[0][0] == cases, "wrong-case-order")
    results = seen[0][1]
    if project.transition:
        _require(all(r[2] is None for r in results), "wrong-observation")
        results = [r[:2] for r in results]
    native, emitted = _native(project, cases)
    row["cases_digest"] = _digest(cases)
    row["results_digest"] = _digest(results)
    row["native_results_digest"] = _digest(native)
    row["emit_matches_native"] = emitted == evidence.emit_digest
    _require(results == native, "native-results-differ")
    _require(row["emit_matches_native"], "native-emit-differs")
    memory = row["memory"]
    _require(row["compiler_launches"] == 2, "wrong-compiler-launches")
    _require(
        memory["worker_processes"] == len(workers) >= 1 + project.transition,
        "unobserved-worker",
    )
    _require(
        0 < memory["worker_peak_rss_bytes"] < limits["worker_rss_bytes"],
        "worker-memory",
    )
    _require(
        row["max_request_bytes"] <= limits["request_bytes"]
        and row["max_response_bytes"] <= limits["response_bytes"]
        and all(r["limit"] == limits["diagnostic_bytes"] for r in launches),
        "protocol-limit",
    )


# --- disposable workers ----------------------------------------------------

_RSS = "check(process.memoryUsage.rss() < RSS_LIMIT);"
_RSS_LIMIT = "const RSS_LIMIT = 1536 * 1024 * 1024;"
_REQUEST = "check(fs.statSync(input).size <= 40 * 1024 * 1024);"
_ANSWER = "check(Buffer.byteLength(response) <= 4 * 1024 * 1024);"
_WRITE = 'fs.writeFileSync(output,response,{flag:"wx",mode:0o600});'
_FRAME = "const response = JSON.stringify("
_FIRST = "const first = state ? packet.first : 0;"
_EXIT = (
    'worker.once("exit", code => code === 0 && reply ? resolve(reply) : '
    "reject(new Error()));"
)
# Planted processes end by themselves, even if the probe is killed outright.
_EXPIRY = 45000
_HANG = f"await new Promise(() => setTimeout(() => process.exit(9), {_EXPIRY}));"
_SPAWN = f"""
  const child = require("node:child_process").spawn(process.execPath,
    ["-e", "process.on('SIGTERM',()=>{{}});setTimeout(()=>process.exit(),{_EXPIRY})"],
    {{detached:true, stdio:"ignore"}});
  if (Number.isInteger(child.pid) && fs.existsSync("/proc/" + child.pid)) note("pid");
"""
_FLOOD = """
  function flood(fd, left, noted) {
    while (left > 0) {
      try {
        const sent = fs.writeSync(fd, "x".repeat(left));
        left -= sent;
        if (!noted) note("sent " + sent);
      } catch (error) {
        if (error.code !== "EAGAIN") throw error;
      }
    }
  }
"""


def _worker_copy(folder, *faults):
    """Trace a private copy of the shipped worker, then plant the given faults.

    Every edit must match exactly once, so a changed worker stops the probe
    instead of silently disarming a control.
    """
    path, trace = folder / "worker.cjs", folder / "trace"
    folder.mkdir()
    trace.touch()
    text = _WORKER.read_text()
    guard = (
        "if (!(process.memoryUsage.rss() < RSS_LIMIT)) { note('rss'); check(false); }"
    )
    edits = [
        (
            "const HEAP_MB = 224;",
            "const HEAP_MB = 224;\nfunction note(line) { fs.appendFileSync("
            f"{json.dumps(str(trace))}, line + '\\n'); }}",
        ),
        (_RSS, guard),
        (
            _REQUEST,
            "try { " + _REQUEST + " } catch (e) { note('request'); throw e; } "
            "note('request-ok');",
        ),
        (_ANSWER, "try { " + _ANSWER + " } catch (e) { note('response'); throw e; }"),
        (
            "const worker = new Worker(__filename, {",
            "note('start ' + data.rows.length);\n    "
            "const worker = new Worker(__filename, {",
        ),
        (_EXIT, _EXIT.replace("code =>", "code => note('end') ||", 1)),
        (
            "const values = [];",
            "const values = []; note('heap ' + resourceLimits.maxOldGenerationSizeMb);",
        ),
        *faults,
    ]
    for old, new in edits:
        _require(text.count(old) == 1, "unexpected-worker-source")
        text = text.replace(old, new)
    path.write_text(text)
    return path, trace


@contextmanager
def _using(path):
    modules = (
        typescript_worker,
        typescript_evidence,
        typescript_freshness,
        typescript_generation,
        typescript_transition_evidence,
    )
    with _patched(*((module, "_WORKER", path) for module in modules)):
        yield


class _Controls:
    def __init__(self, ctx, project, folder):
        self.ctx, self.project, self.folder = ctx, project, folder
        self.count = 0
        self.baseline = _DEADLINE

    def run(self, *faults, timeout=_DEADLINE, project=None):
        self.count += 1
        worker, trace = _worker_copy(self.folder / str(self.count), *faults)
        with _using(worker), _launches() as launches:
            start = time.monotonic()
            evidence = (project or self.project).check(timeout)
            elapsed = time.monotonic() - start
        lines = [line.split() for line in trace.read_text().splitlines()]
        row = {
            **_verdict(evidence),
            "elapsed_seconds": round(elapsed, 3),
            "deadline_seconds": timeout,
            **_residue(self.ctx),
        }
        return row, lines, launches

    def add(self, name, row):
        row = {"name": name, **row}
        self.ctx.report["controls"].append(row)
        _clean(row)
        return row

    def withheld(self, row):
        _require(
            row["status"] == "inconclusive"
            and row["checked"] == row["passed"] == row["violating"] == 0,
            "partial-results-published",
        )

    def passed(self, row):
        _require(
            row["status"] == "satisfied"
            and row["checked"] == row["passed"] == len(self.project.cases()),
            "control-incomplete",
        )

    def memory_guard(self):
        """The same instrumented worker must pass at the real limit first."""
        normal, before, _ = self.run()
        row, after, stopped = self.run((_RSS_LIMIT, "const RSS_LIMIT = 1;"))
        tripped = ["rss"] in after and stopped[-1]["exit"] == 1
        row = self.add(
            "memory-guard",
            {
                **row,
                "limit_bytes": 1,
                "observed": "rss-guard" if tripped else None,
                "production_guard_trips": before.count(["rss"]),
                "paired_checked": normal["checked"],
            },
        )
        self.withheld(row)
        _require(tripped, "guard-not-observed")
        _clean(normal)
        self.passed(normal)
        _require(row["production_guard_trips"] == 0, "production-guard-tripped")
        self.baseline = normal["elapsed_seconds"]

    def batch_structure(self, project):
        row, lines, _ = self.run(project=project)
        active = peak = 0
        for kind, *_ in lines:
            active += {"start": 1, "end": -1}.get(kind, 0)
            peak = max(peak, active)
        sizes = Counter(v[1] for v in lines if v[0] == "start")
        row = self.add(
            "batch-structure",
            {
                **row,
                "batch_sizes": dict(sizes),
                "peak_case_workers": peak,
                "old_heap_mib": sorted({int(v[1]) for v in lines if v[0] == "heap"}),
            },
        )
        limits = self.ctx.report["limits"]
        total = len(project.cases())
        _require(row["status"] == "satisfied" and row["checked"] == total, "incomplete")
        _require(
            active == 0
            and sum(int(k) * v for k, v in sizes.items()) == total
            and max(map(int, sizes)) <= limits["cases_per_batch"],
            "batch-size",
        )
        _require(1 <= peak <= limits["case_workers"], "case-workers")
        _require(row["old_heap_mib"] == [limits["old_heap_mib"]], "heap-limit")

    def case_isolation(self):
        """Stateful trusted source sent to the shipped worker, across recycling."""
        source = (
            "let n=0;export function run(a){n++;globalThis.n=(globalThis.n||0)+1;"
            "Object.prototype.m=(Object.prototype.m||0)+1;"
            "return a+n+globalThis.n+({}).m;}"
        )
        total = 1025
        header = dict(
            version=1, nonce="0" * 32, digest="sha256:" + "0" * 64, count=total
        )
        packet = dict(
            **header,
            rows=[[i, [["i", str(i)]]] for i in range(total)],
            source=source,
            emit=_sha(source.encode()),
            name="run",
            params=["number"],
            result="number",
        )
        folder = self.folder / "isolation"
        folder.mkdir()
        request, response = folder / "request", folder / "response"
        request.write_bytes(typescript_worker._bytes(packet))
        self.launch(_WORKER, request, response)
        results = typescript_worker._read_results(response, header, "number")
        row = self.add(
            "case-isolation",
            {
                "checked": len(results),
                "contaminated": sum(v != i + 3 for i, v in enumerate(results)),
                **_residue(self.ctx),
            },
        )
        _require(row["checked"] == total and not row["contaminated"], "shared-state")

    def launch(self, worker, request, response):
        typescript_worker._launch(
            self.project.root,
            (
                typescript_program._node(),
                "--experimental-vm-modules",
                "--no-warnings",
                worker,
                request,
                response,
            ),
            time.monotonic() + _DEADLINE,
            _DIAGNOSTICS,
        )

    def deadline(self):
        timeout = round(min(_DEADLINE, max(3.0, 3 * self.baseline)), 3)
        batch = "rows:rows.slice(start,start+BATCH)});"
        # The first batch completes. The others never start their cases.
        row, lines, launches = self.run(
            ("let next=0;", _SPAWN + "let next=0;"),
            ("next+=BATCH;", f"next+=BATCH; if (start > 0) {{ {_HANG} }}"),
            (batch, batch + " note('progress');"),
            timeout=timeout,
        )
        done = lines.count(["progress"])
        total = -(-len(self.project.cases()) // 64)
        expired = (
            1 <= done < total
            and launches[-1]["exit"] == _TIMED_OUT
            and row["elapsed_seconds"] >= timeout
        )
        row = self.add(
            "deadline-expiry",
            {
                **row,
                "completed_batches": done,
                "total_batches": total,
                "observed": "deadline" if expired else None,
                "spawned_descendants": sum(v[0] == "pid" for v in lines),
            },
        )
        self.withheld(row)
        _require(expired and row["spawned_descendants"] == 1, "deadline-not-observed")

    def transition_deadline(self, project, elapsed):
        """The first process batch completes. The second never answers."""
        timeout = round(min(_DEADLINE, 1.5 * elapsed), 3)
        row, lines, launches = self.run(
            (_FIRST, _FIRST + "\n  if (first > 0) { note('progress');" + _HANG + "}"),
            timeout=timeout,
            project=project,
        )
        done = sum(r["worker"] and r["ok"] for r in launches)
        expired = (
            ["progress"] in lines
            and launches[-1]["exit"] == _TIMED_OUT
            and row["elapsed_seconds"] >= timeout
        )
        row = self.add(
            "transition-deadline",
            {
                **row,
                "completed_batches": done,
                "observed": "deadline" if expired else None,
            },
        )
        self.withheld(row)
        _require(expired and done >= 1, "deadline-not-observed")

    def fault(self, name, fault, code, spawned=0):
        """Only the planted fault may explain why a complete response is refused."""
        row, lines, launches = self.run(fault)
        last = launches[-1]
        delivered = bool(last["worker"] and last["exit"] == code and last["response"])
        row = self.add(
            name,
            {
                **row,
                "observed": name if [name] in lines else None,
                "delivered": delivered,
                "spawned_descendants": sum(v[0] == "pid" for v in lines),
            },
        )
        self.withheld(row)
        _require(
            row["observed"] and delivered and row["spawned_descendants"] == spawned,
            "fault-not-seen",
        )

    def broken_frames(self):
        order = f"note('frame-order');replies[0].reverse();{_FRAME}"
        self.fault("frame-order", (_FRAME, order), 0)
        nonce = f"note('frame-nonce');{_FRAME}{{version,nonce:'0'.repeat(32),"
        self.fault("frame-nonce", (_FRAME + "{version,nonce,", nonce), 0)

    def failed_exit(self):
        """A complete response file does not excuse a failed process."""
        planted = _WRITE + _SPAWN + "note('failed-exit'); process.exit(3);"
        self.fault("failed-exit", (_WRITE, planted), 3, spawned=1)

    def diagnostics(self):
        for name, extra in (("diagnostic-limit", 0), ("diagnostic-overflow", 1)):
            half = _DIAGNOSTICS // 2
            # The byte that crosses the limit may be the worker's last act, so
            # it is noted first and confirmed by the supervisor's exit code.
            last = "note('sent 1'); flood(2, 1, true);" if extra else ""
            row, lines, launches = self.run(
                (_WRITE, f"{_WRITE}\n{_FLOOD}flood(1,{half});flood(2,{half});{last}")
            )
            sent = sum(int(v[1]) for v in lines if v[0] == "sent")
            limited = launches[-1]["exit"] == _OUTPUT_LIMITED
            row = self.add(
                name,
                {
                    **row,
                    "emitted_bytes": sent,
                    "observed": "output-limit" if limited else None,
                },
            )
            _require(
                sent == _DIAGNOSTICS + extra and limited == bool(extra),
                "limit-not-observed",
            )
            if extra:
                self.withheld(row)
            else:
                self.passed(row)

    def request_overflow(self, program):
        limit = self.ctx.report["limits"]["request_bytes"]
        worker, trace = _worker_copy(self.folder / "request-overflow")
        request, response = (worker.with_name(n) for n in ("request", "response"))
        seen = []
        for size in (limit, limit + 1):
            request.touch()
            os.truncate(request, size)
            trace.write_text("")
            with _launches() as launches:
                try:
                    self.launch(worker, request, response)
                    raise _Invalid("invalid-request-accepted")
                except OSError:
                    # A worker that never ran writes no note at all.
                    seen.append((trace.read_text().split(), launches[-1]["exit"]))
            _require(not response.exists(), "partial-results-published")
        # The sender refuses it as well, before any process starts.
        try:
            typescript_worker._request(
                replace(program, emitted_js=b"x" * limit), self.project.cases()[:1]
            )
            refused = False
        except ValueError as error:
            refused = str(error) == "Oversize request"
        exact = seen == [(["request-ok"], 1), (["request"], 1)] and refused
        self.add(
            "request-overflow",
            {
                "sent_bytes": request.stat().st_size,
                "observed": "oversize-request" if exact else None,
                "checked": 0,
                **_residue(self.ctx),
            },
        )
        _require(exact, "limit-not-observed")

    def response_overflow(self, program):
        limit = self.ctx.report["limits"]["response_bytes"]
        big = _WRITE.replace("response,", f"' '.repeat({limit + 1}),")
        worker, _ = _worker_copy(self.folder / "response-overflow", (_WRITE, big))
        checked, observed = 0, None
        with _using(worker), _launches() as launches:
            try:
                checked = len(
                    typescript_worker.run_typescript_cases(
                        self.project.root,
                        program,
                        self.project.cases(),
                        _DEADLINE,
                        _DIAGNOSTICS,
                    )
                )
            except ValueError as error:
                if str(error) == "Oversize response":
                    observed = "oversize-response"
        # The shipped worker refuses to write such a response in the first place.
        padded = f"{_FRAME}{{pad:' '.repeat({limit}),"
        withheld, lines, stopped = self.run((_FRAME + "{", padded))
        refused = ["response"] in lines and stopped[-1]["exit"] == 1
        # Counting stops the survivors, so carry over what that run counted.
        # It also covers the direct call above.
        last = _residue(self.ctx)
        last["surviving_descendants"] += withheld["surviving_descendants"]
        row = self.add(
            "response-overflow",
            {
                "refused_by_worker": refused,
                "sent_bytes": launches[-1]["response"],
                "observed": observed,
                "checked": checked,
                **last,
            },
        )
        _require(
            observed and refused and not checked and row["sent_bytes"] == limit + 1,
            "limit-not-observed",
        )
        self.withheld(withheld)
        _require(stopped[-1]["response"] is None, "partial-results-published")


# --- public command runs ---------------------------------------------------

# Time the private stages inside the ordinary command. Nothing is replaced.
_DRIVER = """
import json, sys, time
timing, *args = sys.argv[1:]
from maid_runner.core import counterexamples, typescript_generation
from maid_runner.cli.commands._main import main
data = {}
def timed(module, name):
    call = getattr(module, name)
    def run(*args):
        start = time.monotonic()
        try:
            return call(*args)
        finally:
            data[name] = [time.monotonic() - start, args[-2], args[-1]]
    setattr(module, name, run)
timed(counterexamples, 'collect_counterexamples')
timed(typescript_generation, 'run_typescript_generated_check')
try:
    code = main(args)
except SystemExit as stop:
    code = stop.code
with open(timing, 'w') as stream:
    json.dump(data, stream)
sys.exit(code)
"""


def _maid(root, timing, *args):
    start = time.monotonic()
    process = subprocess.Popen(
        [sys.executable, "-c", _DRIVER, str(timing), *args],
        cwd=root,
        env=dict(
            os.environ,
            npm_config_offline="true",
            # npm would otherwise leave its own cache among MAID's temporaries.
            NODE_DISABLE_COMPILE_CACHE="1",
            TMPDIR=tempfile.gettempdir(),
        ),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        output, _ = process.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        # Stopping only the command would leave its supervisors running.
        for pid in (*_descendants(root=process.pid), process.pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.communicate()
        raise _Invalid("command-timeout") from None
    return process.returncode, output, time.monotonic() - start


def _locked(root, scenario, body, *, approved=True):
    """Lock against a deliberately wrong build so the red evidence is genuine."""
    files = typescript_parity_project(scenario)
    approved_text = files[_MANIFEST]
    if not approved:
        plan = yaml.safe_load(approved_text)
        [artifact] = plan["files"]["create"][0]["artifacts"]
        del artifact["contract"]["counterexample_inputs"]
        files[_MANIFEST] = yaml.safe_dump(plan, sort_keys=False)
    _write(root, files, ())
    source = root / _SOURCE
    original = source.read_text()
    _require(original.count(_FAULTY) == 1, "unexpected-fixture")
    source.write_text(original.replace(_FAULTY, "-1"))
    code, _, _ = _maid(root, root.with_suffix(".time"), "plan", "lock", _MANIFEST)
    _require(code == 0, "plan-lock-failed")
    lock = json.loads((root / ".maid/plan-locks/math.lock.json").read_text())
    source.write_text(original.replace(_FAULTY, body))
    if not approved:
        (root / _MANIFEST).write_text(approved_text)
    return lock["red_evidence"]["red"] is True


def _generated(root, approved):
    """Return a value-free row. Private packets stay beside the project."""
    red = _locked(root, "generated", _FAULTY, approved=approved)
    packet, timing = root.with_suffix(".packet"), root.with_suffix(".time")
    gates = ("--require-plan-lock", "--require-red-evidence") if approved else ()
    code, printed, seconds = _maid(
        root,
        timing,
        "verify",
        "--no-changed-scope",
        *gates,
        "--packet",
        str(packet),
        "--json",
    )
    _require(code == 1, "unexpected-exit")
    [check] = json.loads(printed)["semantic_checks"]
    evidence = check["evidence"]
    _require(evidence["status"] == "failed", "wrong-verdict")
    records = json.loads(packet.read_text()).get("counterexamples", {})
    witnesses = {
        (r["role"], r["property_id"]): r["witness"]
        for r in records.get("records", [])
        if r["witness"] is not None
    }
    stages = json.loads(timing.read_text())

    def matches(role, b):
        return witnesses.get((role, "lower-a")) == {
            "inputs": [["i", "42"], ["i", str(b)]],
            "actual": ["i", "0"],
            "reason": "violation",
        }

    collection, budget, private = stages["collect_counterexamples"]
    generation, limit, output = stages["run_typescript_generated_check"]
    _require(private == output, "production-limits-changed")
    return {
        "attempts": evidence["attempts"],
        "shrink_probes": evidence["shrink_attempts"],
        "generator": evidence["backend_version"],
        "red_locked": red,
        "original_matches": matches("original", -100),
        "minimized_matches": matches("minimized", -5),
        "diagnostic_bytes": output,
        "generation_seconds": round(generation, 3),
        "generation_budget_seconds": limit,
        "collection_seconds": round(collection, 3),
        "collection_budget_seconds": budget,
        "cli_seconds": round(seconds, 3),
    }, len(witnesses)


def _generation(ctx, folder, condition, load=()):
    roots = [folder / f"{condition}-{k}" for k in ("approved", "unapproved")]
    # Only the smoke run overlaps the two, because it makes no timing claim.
    with ThreadPoolExecutor(1 if ctx.full else 2) as pool:
        jobs = [
            pool.submit(_generated, root, approved)
            for root, approved in zip(roots, (True, False), strict=True)
        ]
        try:
            (row, _), (other, withheld) = (job.result() for job in jobs)
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    row = {
        "condition": condition,
        **row,
        "unapproved_witnesses": withheld,
        **_residue(ctx, {p.pid for p in load}),
    }
    ctx.report["generation"].append(row)
    _require(all(p.poll() is None for p in load), "load-ended-early")
    _clean(row)
    _require(row["red_locked"] and other["red_locked"], "missing-red-evidence")
    _require(row["diagnostic_bytes"] == _DIAGNOSTICS, "production-limits-changed")
    _require(row["attempts"] == 1, "wrong-attempts")
    _require(row["original_matches"], "missing-original")
    _require(row["minimized_matches"], "missing-reduction")
    _require(row["shrink_probes"] == 2, "wrong-probe-count")
    _require(withheld == 0, "unapproved-disclosure")
    _require(
        row["generation_budget_seconds"] == _DEADLINE
        and row["generation_seconds"] < _DEADLINE
        and row["collection_budget_seconds"] == _COLLECTION
        and row["collection_seconds"] < _COLLECTION,
        "budget-exceeded",
    )


def _deep(ctx, folder):
    root = folder / "deep"
    red = _locked(root, "maximum", _REPAIRED)
    with _Sampler() as sampler:
        code, output, seconds = _maid(
            root,
            root.with_suffix(".time"),
            "verify",
            "--profile",
            "deep",
            "--no-changed-scope",
            "--json",
        )
    report = json.loads(output)
    [check] = report["semantic_checks"]
    evidence = check["evidence"]
    row = {
        "exit": code,
        "red_locked": red,
        "cli_seconds": round(seconds, 3),
        **{
            k: evidence[k]
            for k in ("status", "eligible", "checked", "passed", "violating")
        },
        "passed_stages": report["passed_stages"],
        "memory": sampler.summary(),
        **_residue(ctx),
    }
    ctx.report["deep"] = row
    sampler.verify()
    _clean(row)
    _require(
        code == 0
        and red
        and row["status"] == "satisfied"
        and row["checked"] == row["passed"] == 65536
        and {"artifact_coverage", "knockout", "tests"} <= set(row["passed_stages"]),
        "wrong-verdict",
    )
    peak = row["memory"]["worker_peak_rss_bytes"]
    _require(
        0 < peak < ctx.report["limits"]["worker_rss_bytes"],
        "worker-memory",
    )


# --- entry point -----------------------------------------------------------


def _production():
    """Identify every shipped source the measured commands can execute."""
    files = sorted((_ROOT / "maid_runner").rglob("*"))
    return _digest(
        [
            [path.relative_to(_ROOT).as_posix(), _sha(path.read_bytes())]
            for path in files
            if path.suffix in {".py", ".cjs", ".json"}
        ]
    )


def _shipped_limits():
    """Read the limits from the shipped sources. Drift must stop the probe."""
    text = _WORKER.read_text()
    for line in (
        _RSS_LIMIT,
        _REQUEST,
        "const BATCH = 64;",
        "const HEAP_MB = 224;",
        "Math.min(8,",
        _ANSWER,
    ):
        _require(text.count(line) == 1, "production-limits-changed")
    _require(
        (typescript_worker._REQUEST, typescript_worker._RESPONSE)
        == (40 * _MIB, 4 * _MIB),
        "production-limits-changed",
    )
    return {
        "target_deadline_seconds": _DEADLINE,
        "collection_seconds": _COLLECTION,
        "worker_rss_bytes": 1536 * _MIB,
        "old_heap_mib": 224,
        "case_workers": 8,
        "cases_per_batch": 64,
        "request_bytes": 40 * _MIB,
        "response_bytes": 4 * _MIB,
        "diagnostic_bytes": _DIAGNOSTICS,
    }


def _package(name):
    try:
        path = _ROOT / "node_modules" / name / "package.json"
        return str(json.loads(path.read_text())["version"])
    except (OSError, ValueError, KeyError):
        return None


def _environment():
    node = shutil.which("node")
    version = None
    if node:
        try:
            version = subprocess.run(
                [node, "--version"], capture_output=True, text=True, timeout=10
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        generator = metadata.version("hypothesis")
    except metadata.PackageNotFoundError:
        generator = None
    data = {
        "system": platform.system(),
        "machine": platform.machine(),
        "kernel": platform.release(),
        "python": platform.python_version(),
        "node": version,
        "typescript": _package("typescript"),
        "vitest": _package("vitest"),
        "hypothesis": generator,
    }
    if data["system"] == "Linux":
        data["available_cpus"] = _cpus()
        data["load_average"] = [round(v, 2) for v in os.getloadavg()]
        memory = dict(
            line.split(":", 1)
            for line in Path("/proc/meminfo").read_text().splitlines()
        )
        for key in ("MemTotal", "MemAvailable"):
            data[key] = int(memory[key].split()[0]) * 1024
    return data


def _prerequisites(environment, full):
    if (
        environment["system"] != "Linux"
        or not typescript_program._descendant_ownership_supported()
        or any(not environment[k] for k in _PINNED)
    ):
        raise _Unavailable("missing-prerequisite")
    if full and (
        platform.python_implementation() != "CPython"
        or any(not re.fullmatch(p, environment[k]) for k, p in _PINNED.items())
    ):
        raise _Unavailable("unsupported-toolchain")
    try:
        typescript_program._node()
    except (RuntimeError, OSError):
        raise _Unavailable("unsupported-node-environment") from None


class _Context:
    def __init__(self, full, report, scratch):
        self.full, self.report, self.scratch = full, report, scratch
        # Processes the caller already owned are neither counted nor stopped.
        self.foreign = frozenset(_descendants())
        self.survivors = 0

    @contextmanager
    def stage(self, name, measured=True):
        try:
            yield
        except _Invalid as error:
            reason = str(error)
        except _Interrupted:
            reason = "terminated"
        except Exception as error:  # Never report an unfinished stage as passed.
            reason = "error:" + type(error).__name__
        else:
            if measured:
                self.report["completed"].append(name)
            return
        self.report["failures"].append({"stage": name, "reason": reason})
        raise _Invalid(reason)


def _measure(ctx, base):
    small = not ctx.full
    with ctx.stage("setup", measured=False):
        maximum = _maximum(base / "maximum", small)
        wide = _wide(base / "wide", small)
        controlled = _maximum(base / "control", True) if ctx.full else maximum
    rules = {"lower-a": 256, "lower-b": 255, "member": 255}
    most, widest = (1024, 16384) if small else (65536, 65536)
    trials = (
        (
            "maximum-faulty",
            maximum,
            _FAULTY,
            {"cases": most, "rules": rules, "violating": 256},
        ),
        (
            "maximum-repaired",
            maximum,
            _REPAIRED,
            {"cases": most, "rules": {}, "violating": 0},
        ),
        ("transition-wide", wide, None, {"cases": widest, "rules": {}, "violating": 0}),
    )
    for condition in ("isolated", "loaded") if ctx.full else ("isolated",):
        with _load(condition == "loaded") as load:
            if load:
                ctx.report["load"] = {
                    "method": "one Python busy loop per available CPU",
                    "processes": len(load),
                }
            for name, project, body, expected in trials:
                with ctx.stage(f"{name}:{condition}"):
                    if body:
                        project.source(body)
                    _trial(ctx, name, project, expected, condition, load)
            with ctx.stage(f"generation:{condition}"):
                _generation(ctx, base, condition, load)

    with ctx.stage("controls-setup", measured=False):
        controlled.source(_REPAIRED)
        controls = _Controls(ctx, controlled, base / "workers")
        controls.folder.mkdir()
    with ctx.stage("memory-guard"):
        controls.memory_guard()
    with ctx.stage("batch-structure"):
        controls.batch_structure(maximum)
    with ctx.stage("case-isolation"):
        controls.case_isolation()
    with ctx.stage("deadline-expiry"):
        controls.deadline()
    if ctx.full:
        with ctx.stage("transition-deadline"):
            [elapsed] = [
                t["elapsed_seconds"]
                for t in ctx.report["trials"]
                if (t["name"], t["condition"]) == ("transition-wide", "isolated")
            ]
            controls.transition_deadline(wide, elapsed)
    with ctx.stage("broken-frames"):
        controls.broken_frames()
    with ctx.stage("failed-exit"):
        controls.failed_exit()
    with ctx.stage("diagnostics"):
        controls.diagnostics()
    with ctx.stage("protocol-limits"):
        program = typescript_program.resolve_typescript_program(
            controlled.root,
            controlled.path,
            controlled.plan,
            _DEADLINE,
            _DIAGNOSTICS,
        )
        controls.request_overflow(program)
        controls.response_overflow(program)
    if ctx.full:
        with ctx.stage("deep"):
            _deep(ctx, base)


def _expected(full):
    """List every stage a run must complete, apart from its closing check."""
    measured = ("maximum-faulty", "maximum-repaired", "transition-wide", "generation")
    return [
        *(
            f"{name}:{condition}"
            for condition in (("isolated", "loaded") if full else ("isolated",))
            for name in measured
        ),
        *("memory-guard", "batch-structure", "case-isolation", "deadline-expiry"),
        *(("transition-deadline",) if full else ()),
        *("broken-frames", "failed-exit", "diagnostics", "protocol-limits"),
        *(("deep",) if full else ()),
    ]


def _qualify(full, report):
    report["environment"] = _environment()
    _prerequisites(report["environment"], full)
    report["production_worker"] = _sha(_WORKER.read_bytes())
    report["production_sources"] = shipped = _production()
    saved = tempfile.tempdir
    try:
        with (
            _adopting_orphans(),
            tempfile.TemporaryDirectory(prefix="maid-budgets-") as tmp,
        ):
            # Every production temporary lands in one folder that must drain.
            base, scratch = Path(tmp).resolve() / "work", Path(tmp).resolve() / "tmp"
            base.mkdir()
            scratch.mkdir()
            tempfile.tempdir = str(scratch)
            ctx = _Context(full, report, scratch)
            try:
                with ctx.stage("shipped-limits", measured=False):
                    report["limits"] = _shipped_limits()
                _measure(ctx, base)
                _require(report["completed"] == _expected(full), "missing-stage")
                with ctx.stage("production-unchanged"):
                    _require(shipped == _production(), "production-changed")
                # No count may be lost between the stages.
                _residue(ctx)
                _require(ctx.survivors == 0, "surviving-descendants")
            finally:
                # A stage that stopped early may still own running processes.
                _residue(ctx)
    finally:
        tempfile.tempdir = saved


def _run(mode, report):
    full = mode == "full"
    try:
        with _interruptible():
            _qualify(full, report)
    except (_Invalid, _Interrupted) as error:
        report["status"] = "failed"
        if not report["failures"]:
            reason = str(error) or "terminated"
            report["failures"].append({"stage": "run", "reason": reason})
        return 1
    except Exception as error:
        # Nothing was measured unless a stage had started.
        started = bool(report["limits"])
        reason = (
            str(error)
            if isinstance(error, _Unavailable)
            else "error:" + type(error).__name__
        )
        report["status"] = "failed" if started else "unavailable"
        report["failures"].append({"stage": "startup", "reason": reason})
        return 1 if started else 2
    report.update(status="passed", qualified=full)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--smoke", action="store_true", help="small, never qualifies")
    group.add_argument("--full", action="store_true", help="qualify this machine")
    report: dict[str, Any] = {
        "mode": None,
        "status": "invalid",
        "qualified": False,
        "completed": [],
        "failures": [],
        "environment": {},
        "limits": {},
        "trials": [],
        "generation": [],
        "controls": [],
    }
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        if not stop.code:
            raise
        code = 2
    else:
        report["mode"] = "full" if args.full else "smoke"
        code = _run(report["mode"], report)
    print(json.dumps(report, indent=1))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
