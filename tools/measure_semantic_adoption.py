"""Compare the current runner with the ones before each semantic change.

Checkout only. ``--suite python --repeat 3`` measures eight Python workloads
under the current runner and the one before the semantic backend split.
``--suite typescript`` compares each TypeScript workload with the first release
that supported it. ``--smoke`` runs the same code on small inputs and never
qualifies as a measurement. Exit 0 means every comparison was
complete and correct, 1 means one failed and 2 means nothing could be measured.
The bounded JSON summary holds counts and digests, never raw output.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
import hashlib
from importlib import metadata
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Any, NamedTuple

import yaml

from maid_runner.core.chain import ManifestChain
from tools import semantic_parity
from tools.check_typescript_budgets import _descendants, _Interrupted, _interruptible

_ROOT = Path(__file__).resolve().parents[1]
_BASELINE = "b5b309a9c65b33eaa6bd07ca453f1fa1a07731fc"
_RUNNERS = ("baseline", "candidate")
_STATES = ("cold", "warm")
_MANIFEST = "manifests/math.manifest.yaml"
_HEADER = "def maximum(a: int, b: int) -> int:\n    return "
_TIMEOUT = 300
_TRACE_LIMIT = 512 * 1024 * 1024
_FLAGS = ("--no-changed-scope",)
_COMMANDS = {
    "validate": ("validate", "--json"),
    "assess": ("assess", "--since", "HEAD"),
    "handoff": ("verify", "--profile", "handoff", *_FLAGS),
    "deep": ("verify", "--profile", "deep", *_FLAGS),
    "maximum": ("verify", *_FLAGS, "--json"),
    "generated": ("verify", *_FLAGS, "--json"),
    "withdrawal": ("verify", *_FLAGS, "--json"),
    "replay": ("replay", "<counterexample>", "--json"),
}
_SMOKE = ("validate", "assess", "maximum", "generated", "withdrawal", "replay")
_LOCKED = ("handoff", "deep", "replay")
_COMPLETE = {"skipped": 0, "blocking": 0, "checked": 65536, "violating": 0}
_STAGES = ["schema", "behavioral", "implementation"]
_EXPECTED: dict[str, tuple[int, dict[str, Any]]] = {
    "validate": (0, {"passed": 1, "failed": 0}),
    "assess": (0, {"changed_paths": 0, "profile": "handoff"}),
    "handoff": (
        0,
        {
            "passed": [*_STAGES, "coherence", "file_tracking", "plan_lock", "tests"],
            **_COMPLETE,
        },
    ),
    "deep": (
        0,
        {
            "passed": [
                *_STAGES,
                "artifact_coverage",
                "knockout",
                "coherence",
                "file_tracking",
                "tests",
            ],
            **_COMPLETE,
        },
    ),
    "maximum": (
        1,
        {
            "status": "failed",
            "candidates": 65536,
            "eligible": 65536,
            "checked": 65536,
            "violating": 256,
        },
    ),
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
    "replay": (
        0,
        {
            "property_id": "lower-a",
            "inputs": [42, 0],
            "actual": 42,
            "status": "satisfied",
        },
    ),
}
# Extra work since the baseline that has a known cause. These are provisional
# limits, not targets. Anything above them, or any other increase, fails.
_CEILINGS = {
    "assess": {"full_scans": 1, "process_starts": 19},
    "handoff": {"full_scans": 4},
}
_REASONS = {
    ("assess", "full_scans"): "impact tracing rereads the inventory to detect drift",
    ("assess", "process_starts"): "Git state is resolved and checked by separate calls",
    ("handoff", "full_scans"): "fallback owners and their digest are bound to one tree",
}
_EXCESS = {
    "full_scans": "repeated-inventory",
    "contract_snapshots": "repeated-snapshot",
    "process_starts": "extra-processes",
}
# The console script's equivalent. Its own folder, not the project, comes first
# on the import path.
_LAUNCHER = """import sys
from maid_runner.cli.commands._main import main
sys.exit(main())
"""
# A small parent measures one child. Linux carries the parent's peak across
# exec, so starting the runner from this large process would set a false floor.
_METER = """import json, os, sys, time
out = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
start = time.perf_counter()
pid = os.posix_spawn(sys.argv[2], sys.argv[2:], os.environ,
    file_actions=[(os.POSIX_SPAWN_DUP2, out, 1)])
_, status, usage = os.wait4(pid, 0)
seconds = time.perf_counter() - start
print(json.dumps([os.waitstatus_to_exitcode(status), seconds, usage.ru_maxrss]))
"""
_TOOLS = ("git", "sh", "cp", "env", "uname")


class _Invalid(Exception):
    """A measurement that must not be summarized as success."""


class _Unavailable(Exception):
    """Nothing can be measured here."""


def _require(condition, reason):
    if not condition:
        raise _Invalid(reason)


def _files(root, *skip):
    """Relative path and content digest of each regular file below a folder."""
    found = {}
    for parent, folders, names in os.walk(root):
        folders[:] = [name for name in folders if name not in skip]
        for name in names:
            path = Path(parent, name)
            if path.is_file() and not path.is_symlink():
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                found[path.relative_to(root).as_posix()] = digest
    return found


def _identity(files):
    return hashlib.sha256(json.dumps(sorted(files.items())).encode()).hexdigest()


def _write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _git(*args, cwd=_ROOT, env=None):
    executable = shutil.which("git")
    if not executable:
        raise _Unavailable("missing-git")
    # A partial clone must not download the missing baseline.
    chosen = {**(os.environ if env is None else env), "GIT_NO_LAZY_FETCH": "1"}
    done = subprocess.run(
        [executable, *args], cwd=cwd, env=chosen, capture_output=True, timeout=_TIMEOUT
    )
    if done.returncode:
        raise _Invalid("git-failed")
    return done.stdout


def _machine_filters(home, cwd):
    """Whether system settings, such as those of Git LFS, define a content filter.

    MAID Runner drops all GIT_ variables and has an empty home folder here, so it
    sees these settings and no personal ones.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["HOME"] = str(home)
    pattern = r"^filter\..*\.(clean|process)$"
    found = subprocess.run(
        [
            "git",
            "config",
            "--system",
            "--includes",
            "--name-only",
            "--get-regexp",
            pattern,
        ],
        cwd=cwd,
        env=env,
        capture_output=True,
        timeout=_TIMEOUT,
    )
    return found.returncode == 0


# --- prerequisites and runner snapshots ------------------------------------


def _version(name):
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _prerequisites(scratch, revisions):
    if platform.system() != "Linux":
        raise _Unavailable("unsupported-host")
    if not shutil.which("git"):
        raise _Unavailable("missing-git")
    strace = shutil.which("strace")
    if not strace:
        raise _Unavailable("missing-strace")
    if not _version("hypothesis"):
        raise _Unavailable("missing-hypothesis")
    try:
        done = subprocess.run(
            [
                strace,
                "-f",
                "-o",
                str(scratch / "probe"),
                sys.executable,
                "-I",
                "-c",
                "",
            ],
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        raise _Unavailable("blocked-strace") from None
    if done.returncode:
        raise _Unavailable("blocked-strace")
    for revision in revisions:
        try:
            name = revision + "^{commit}"
            found = _git("rev-parse", "--verify", "--end-of-options", name)
        except _Invalid:
            raise _Unavailable("missing-baseline") from None
        if found.decode().strip() != revision:
            raise _Unavailable("missing-baseline")


def _load():
    return [round(value, 2) for value in os.getloadavg()]


def _environment():
    cpus = getattr(os, "sched_getaffinity", lambda _: range(os.cpu_count() or 1))(0)
    memory = Path("/proc/meminfo").read_text().split("MemTotal:")[1].split()[0]
    return {
        "system": platform.system(),
        "kernel": platform.release(),
        "machine": platform.machine(),
        "cpus": len(cpus),
        "memory_kib": int(memory),
        "load_average": _load(),
        "python": platform.python_version(),
        "hypothesis": _version("hypothesis"),
        "pytest": _version("pytest"),
        "git": _git("--version").decode().strip(),
    }


def _export(revision, target):
    """Unpack a commit and compare every file with the blobs of its Git tree."""
    archive = _git("archive", "--format=tar", revision)
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        bundle.extractall(target, filter="data")
    expected = {}
    for entry in _git("ls-tree", "-r", "-z", revision).decode().split("\0"):
        if entry:
            facts, name = entry.split("\t", 1)
            mode, kind, blob = facts.split()
            if kind == "blob" and mode != "120000":
                expected[name] = blob
    actual = {}
    for name in _files(target):
        content = (target / name).read_bytes()
        actual[name] = hashlib.sha1(
            b"blob %d\0" % len(content) + content, usedforsecurity=False
        ).hexdigest()
    return actual == expected


def _checkout_files(*paths):
    names = _git(
        "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *paths
    )
    return sorted(
        {n for n in names.decode().split("\0") if n and (_ROOT / n).is_file()}
    )


def _copy_checkout(target, *paths):
    for name in _checkout_files(*paths):
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_ROOT / name, target / name, follow_symlinks=False)


class _Context:
    tools: tuple[str, ...] = _TOOLS
    node = False
    trace_flags: tuple[str, ...] = ("-e", "signal=none")

    def __init__(self, scratch, report, repeat, full):
        self.scratch, self.report = scratch, report
        self.repeat, self.full = repeat, full
        # Every run of every runner uses these same paths, one after another.
        self.stage = scratch / "stage"
        self.project = self.stage / "project"
        self.snapshots = {name: scratch / "runners" / name for name in _RUNNERS}
        self.content: dict[str, str] = {}
        self.launcher = scratch / "launcher" / "maid.py"
        _write(scratch, {"launcher/maid.py": _LAUNCHER, "meter.py": _METER})
        tools = scratch / "tools"
        tools.mkdir()
        for name in self.tools:
            found = shutil.which(name, path=os.defpath + ":/usr/bin:/bin")
            if name in ("git", "node", "npx"):
                found = shutil.which(name)
            if found:
                (tools / name).symlink_to(found)
        self.path = f"{Path(sys.executable).parent}{os.pathsep}{tools}"
        if not self.node and shutil.which("node", path=self.path):
            raise _Unavailable("node-on-path")

    @property
    def machine_filters(self) -> bool:
        # Each workload recreates the project. Git resolves includeIf against
        # that repository, so ask at trace analysis time, outside the trace.
        cwd = self.project if self.project.is_dir() else self.scratch
        return _machine_filters(self.stage / "home", cwd)

    def env(self, runner):
        return {
            "PATH": self.path,
            "PYTHONPATH": str(self.snapshots[runner]),
            "HOME": str(self.stage / "home"),
            "TMPDIR": str(self.stage / "tmp"),
            "LANG": "C.UTF-8",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            # A repository around the scratch folder must not adopt a project.
            "GIT_CEILING_DIRECTORIES": str(self.stage),
        }

    def launches(self, calls, parents):
        """Further counts that only some suites need."""
        return {}

    def fail(self, workload, runner, reason):
        failure = f"{workload}:{runner}:{reason}"
        if failure not in self.report["failures"]:
            self.report["failures"].append(failure)


def _export_runner(ctx, revision, folder):
    """Unpack one verified revision and keep its package as a runner."""
    exported = ctx.scratch / "trees" / revision
    exported.mkdir(parents=True)
    if not _export(revision, exported):
        ctx.fail("setup", "baseline", "wrong-runner")
        raise _Invalid("setup")
    shutil.copytree(exported / "maid_runner", folder / "maid_runner")
    return exported


def _compiled(folders):
    def one(folder):
        subprocess.run(
            [sys.executable, "-I", "-m", "compileall", "-q", str(folder)],
            check=True,
            capture_output=True,
            timeout=_TIMEOUT,
        )

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(one, folders))


def _prepare_runners(ctx):
    exported = _export_runner(ctx, _BASELINE, ctx.snapshots["baseline"])
    _copy_checkout(ctx.snapshots["candidate"], "maid_runner")
    _compiled(ctx.snapshots.values())
    for runner, folder in ctx.snapshots.items():
        ctx.content[runner] = _identity(_files(folder, "__pycache__"))
    ctx.report["runners"] = {
        "baseline": {"revision": _BASELINE, "content": ctx.content["baseline"]},
        "candidate": _candidate(ctx.content["candidate"]),
    }
    return exported


def _candidate(content):
    changes = _git("status", "--porcelain", "--", "maid_runner")
    return {
        "revision": _git("rev-parse", "HEAD").decode().strip(),
        "content": content,
        "uncommitted": bool(changes.strip()),
    }


# --- input projects --------------------------------------------------------


def _fresh_stage(ctx):
    shutil.rmtree(ctx.stage, ignore_errors=True)
    for name in ("home", "tmp"):
        (ctx.stage / name).mkdir(parents=True)


def _cli(ctx, runner, *args):
    """An untimed preparation step in the prepared stage."""
    command = [sys.executable, str(ctx.launcher), *args]
    return _contained(command, ctx.project, ctx.env(runner))[0]


def _corpus(ctx, exported):
    """A clean Git project that carries a maid_runner package of its own."""
    folder = ctx.scratch / "corpus"
    if ctx.full:
        shutil.copytree(exported, folder, symlinks=True)
    else:
        files = {"maid_runner/__init__.py": "raise SystemExit(97)\n"}
        source = semantic_parity.python_parity_project("maximum")
        for stem in ("one", "two", "three", "retired"):
            text = source[_MANIFEST].replace("calc.py", f"{stem}.py")
            plan = yaml.safe_load(text)
            if stem == "three":
                plan["supersedes"] = ["retired"]
            files[f"manifests/{stem}.manifest.yaml"] = yaml.safe_dump(
                plan, sort_keys=False
            )
            files[f"{stem}.py"] = source["calc.py"]
            files[f"test_{stem}.py"] = source["test_calc.py"].replace("calc", stem)
        _write(folder, files)
    _commit(ctx, folder)
    return folder


def _commit(ctx, folder):
    env = ctx.env("candidate")
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "benchmark"
        env[f"GIT_{role}_EMAIL"] = "benchmark@localhost"
        env[f"GIT_{role}_DATE"] = "2026-01-01T00:00:00Z"
    # Git rereads files that look as new as its index.
    for name in _files(folder):
        os.utime(folder / name, (1_700_000_000, 1_700_000_000))
    _git("init", "-q", cwd=folder, env=env)
    _git("add", "-A", "-f", cwd=folder, env=env)
    _git("commit", "-q", "-m", "corpus", cwd=folder, env=env)


class _Workload:
    """One prepared project per runner, with identical inputs."""

    def __init__(self, ctx, name, corpus):
        self.ctx, self.name = ctx, name
        self.expected = _EXPECTED["assess" if name == "current-tree" else name]
        self.ceilings = _CEILINGS.get(name, {})
        self.reasons = {
            count: reason for (work, count), reason in _REASONS.items() if work == name
        }
        self.templates: dict[str, Path] = {}
        self.args: dict[str, tuple[str, ...]] = {}
        self.known: dict[str, dict[str, Any]] = {}
        self.decoy = False
        if name in ("assess", "current-tree"):
            self.templates = dict.fromkeys(_RUNNERS, corpus)
            self.args = dict.fromkeys(_RUNNERS, _COMMANDS["assess"])
            self.known = {runner: {} for runner in _RUNNERS}
            self.decoy = (corpus / "maid_runner/__init__.py").is_file()
        else:
            scenario = name if name in ("generated", "withdrawal") else "maximum"
            files = semantic_parity.python_parity_project(scenario)
            for runner in _RUNNERS:
                self._prepare(runner, files)
        self.project = {
            runner: _identity(_files(folder, ".git", ".maid"))
            for runner, folder in self.templates.items()
        }
        _require(len(set(self.project.values())) == 1, "project-mismatch")
        template = self.templates["baseline"]
        chain = ManifestChain(template / "manifests", template)
        self.active = sorted(
            Path(m.source_path).resolve().relative_to(template.resolve()).as_posix()
            for m in chain.active_manifests()
        )

    def _prepare(self, runner, files):
        ctx = self.ctx
        _fresh_stage(ctx)
        _write(ctx.project, files)
        command, known = _COMMANDS[self.name], {}
        if self.name in _LOCKED:
            source = ctx.project / "calc.py"
            faulty = source.read_text()
            source.write_text(_HEADER + "-1\n")
            _require(
                _cli(ctx, runner, "plan", "lock", _MANIFEST) == 0,
                "lock-failed",
            )
            lock = json.loads(
                (ctx.project / ".maid/plan-locks/math.lock.json").read_text()
            )
            _require(lock["red_evidence"]["red"] is True, "lock-not-red")
            if self.name == "replay":
                source.write_text(faulty)
                known = self._packet(runner)
                command = tuple(
                    known["id"] if part == "<counterexample>" else part
                    for part in command
                )
            source.write_text(_HEADER + "max(a, b)\n")
        # Keep the approved inputs. Drop every cache the preparation left.
        keep = {*files, ".maid/plan-locks/math.lock.json"}
        if self.name == "replay":
            keep.add(".maid/last-failure-packet.json")
        template = ctx.scratch / "templates" / f"{self.name}-{runner}"
        for name in keep:
            if (ctx.project / name).is_file():
                (template / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ctx.project / name, template / name)
        self.templates[runner] = template
        self.args[runner], self.known[runner] = command, known

    def _packet(self, runner):
        ctx = self.ctx
        flags = ("--require-plan-lock", "--require-red-evidence", "--packet", "--json")
        code = _cli(ctx, runner, "verify", *_FLAGS, *flags)
        _require(code == 1, "packet-missing")
        path = ctx.project / ".maid/last-failure-packet.json"
        records = json.loads(path.read_text())["counterexamples"]["records"]
        chosen = [
            record
            for record in records
            if record["property_id"] == "lower-a" and record["role"] == "original"
        ]
        _require(len(chosen) == 1, "packet-ambiguous")
        return {
            "id": chosen[0]["counterexample_id"],
            "property_id": "lower-a",
            "inputs": chosen[0]["witness"]["inputs"],
        }

    def recreate(self, runner):
        """Start again from the approved inputs without caches or bytecode."""
        ctx = self.ctx
        _fresh_stage(ctx)
        shutil.copytree(self.templates[runner], ctx.project, symlinks=True)
        if (ctx.project / ".git").is_dir():
            _git(
                "update-index",
                "-q",
                "--refresh",
                cwd=ctx.project,
                env=ctx.env(runner),
            )
        self.original = self._listing()

    def _listing(self):
        found = set()
        for parent, folders, names in os.walk(self.ctx.stage):
            if ".git" in folders:
                folders.remove(".git")
            found.update(os.path.join(parent, name) for name in names)
        return found

    def verdict(self, runner, text):
        return _verdict(self, runner, text)

    def command(self, runner):
        parts = ("maid", *self.args[runner])
        return " ".join(
            "<counterexample>" if re.match(r"ce\d+-", p) else p for p in parts
        )

    def leftovers(self):
        return len(self._listing() - self.original)


# --- one run ---------------------------------------------------------------


def _contained(command, cwd, env):
    """Run to completion. An early stop ends every process it started."""
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        out, _ = process.communicate(timeout=_TIMEOUT)
    except BaseException as stop:
        # Supervisors open sessions of their own, and a killed tracer lets go
        # of its processes, so list them all before ending any.
        for pid in (*_descendants(root=process.pid), process.pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.communicate()
        if isinstance(stop, subprocess.TimeoutExpired):
            raise _Invalid("timed-out") from None
        raise
    return process.returncode, out


def _timed(ctx, workload, runner):
    output = ctx.scratch / "output"
    command = [
        sys.executable,
        "-I",
        "-S",
        str(ctx.scratch / "meter.py"),
        str(output),
        sys.executable,
        str(ctx.launcher),
        *workload.args[runner],
    ]
    code, out = _contained(command, ctx.project, ctx.env(runner))
    _require(code == 0, "meter-failed")
    status, seconds, peak = json.loads(out)
    verdict = workload.verdict(runner, output.read_text(errors="replace"))
    return status, verdict, seconds, peak


def _verdict(workload, runner, text):
    """Reduce raw output to the facts that both runners must agree on."""
    name = workload.name
    try:
        if name == "validate":
            data = json.loads(text)
            return {key: data[key] for key in ("passed", "failed")}
        if name in ("assess", "current-tree"):
            changed = re.search(r"^  - (\d+) changed path", text, re.M)
            profile = re.search(r"^Recommended verify profile: (\w+)$", text, re.M)
            return {"changed_paths": int(changed[1]), "profile": profile[1]}
        if name in ("handoff", "deep"):
            result = re.search(r"^VERIFY: PASS \((\d+) blocking,", text, re.M)
            skipped = re.search(r"(\d+) skipped\)$", text, re.M)
            stages = re.search(r"^PASSED \(\d+\): (.*)$", text, re.M)
            checks = re.findall(
                r"^complete .* checked=(\d+) .* violating=(\d+)", text, re.M
            )
            (checked, violating) = checks[0]
            return {
                "passed": stages[1].split(", "),
                "skipped": int(skipped[1]),
                "blocking": int(result[1]),
                "checked": int(checked),
                "violating": int(violating),
            }
        data = json.loads(text)
        if name == "replay":
            known = workload.known[runner]
            _require(data["counterexample_id"] == known["id"], "wrong-packet")
            return {
                "property_id": data["property_id"],
                "inputs": known["inputs"],
                "actual": data["actual"],
                "status": data["status"],
            }
        (check,) = data["semantic_checks"]
        evidence = check["evidence"]
        rules = hashlib.sha256(json.dumps(check["obligation_ids"]).encode())
        verdict = {
            "method": check["method"],
            "status": evidence["status"],
            "contract": evidence["contract_digest"],
            "obligations": rules.hexdigest(),
        }
        if name == "generated":
            verdict.update({k: evidence[k] for k in ("attempts", "distinct")})
            first = evidence["properties"][0]
            verdict["property_id"] = first["property_id"]
            for role in ("original", "minimized"):
                verdict[role] = (first[role] or {}).get("inputs")
        else:
            for key in ("candidates", "eligible", "checked", "violating"):
                verdict[key] = evidence[key]
        return verdict
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return {"status": "unreadable"}


# --- tracing ---------------------------------------------------------------

_CALLS = (
    "?open,openat,?openat2,execve,?execveat,clone,?clone3,?fork,?vfork,"
    "?access,faccessat,?faccessat2,?stat,?lstat,?newfstatat,?statx"
)
_LINE = re.compile(r"(\d+) +(.*)")
_FILTER_LOOKUP = re.compile(
    r'execve\(.*, \["git", (?:"--[^"]+", |"-c", "[^"]+", )*'
    r'"check-attr", "-z", "--stdin", "filter"\]'
)
# strace pads the result of an interrupted call with spaces.
_OPENED = re.compile(r"(?:open|openat|openat2)\((.*)\) += \d+<(.*?)>(?:\(deleted\))?$")
_STARTED = re.compile(r'execve(?:at)?\((?:[^"]*, )?"((?:[^"\\]|\\.)*)", \["?([^",\]]*)')
_LOOKED = re.compile(
    r'(?:access|faccessat2?|l?stat|newfstatat|statx)\((?:[^"]*, )?"((?:[^"\\]|\\.)*)"'
)
_CHILD = re.compile(r"(?:clone|clone3|fork|vfork)\(.*\) += (\d+)$")
_RESUMED = re.compile(r"<\.\.\. (\w+) resumed>(.*)")
_BYTECODE = re.compile(r"(.*)/maid_runner/(?:.*/)?__pycache__/[^/]+\.pyc[^/]*$")
_PYTHON = re.compile(r"python[\d.]*$")
_NODE = re.compile(r"(?:node|nodejs|bun|deno)$")


def _records(lines):
    """Join interrupted calls. Reject a record that stops before its processes."""
    pending: dict[str, str] = {}
    live: set[str] = set()
    ended: dict[str, str] = {}
    calls = []
    first = None
    for line in lines:
        match = _LINE.fullmatch(line.rstrip("\n"))
        _require(match, "incomplete-trace")
        pid, text = match[1], match[2]
        first = first or pid
        if text.startswith("+++ "):
            live.discard(pid)
            pending.pop(pid, None)
            ended[pid] = text
            continue
        live.add(pid)
        if text.endswith("<unfinished ...>"):
            pending[pid] = text[: -len("<unfinished ...>")].rstrip()
            continue
        resumed = _RESUMED.match(text)
        if resumed:
            _require(pid in pending, "incomplete-trace")
            text = pending.pop(pid) + resumed[2]
        calls.append((pid, text))
    _require(first is not None and first in ended, "incomplete-trace")
    _require(not live and not pending, "incomplete-trace")
    return calls, re.match(r"\+\+\+ exited with (\d+) \+\+\+", ended[first])


def _count(ctx, workload, runner, lines, status):
    calls, ending = _records(lines)
    _require(ending and int(ending[1]) == status, "incomplete-trace")
    parents = {}
    for pid, text in calls:
        child = _CHILD.match(text)
        if child:
            parents[child[1]] = pid
    programs: dict[str, str] = {}

    def program(pid):
        seen = set()
        while pid not in programs and pid in parents and pid not in seen:
            seen.add(pid)
            pid = parents[pid]
        return programs.get(pid, "")

    starts, nodes, attempts, opens = 0, 0, 0, 0
    # MAID asks once whether a file uses a filter that the machine defines.
    excused = ctx.machine_filters
    scans: Counter[str] = Counter()
    copies: dict[str, Counter[str]] = defaultdict(Counter)
    ours, elsewhere = set(), 0
    project, temporary = f"{ctx.project}/", f"{ctx.stage}/tmp/"
    for pid, text in calls:
        started = _STARTED.match(text)
        if started:
            name = os.path.basename(started[1])
            target = os.path.basename(os.path.realpath(started[1]))
            names = (name, target, os.path.basename(started[2]))
            node = any(_NODE.match(item) for item in names)
            # Node is off PATH, so a launch would fail here but not elsewhere.
            attempts += node
            if text.endswith(" = 0"):
                if excused and _FILTER_LOOKUP.match(text):
                    excused = False
                else:
                    starts += 1
                nodes += node
                programs[pid] = name
            continue
        looked = _LOOKED.match(text)
        if looked:
            # Callers look for Node on PATH first and give up without a launch.
            attempts += bool(_NODE.match(os.path.basename(looked[1])))
            continue
        opened = _OPENED.match(text)
        if not opened:
            continue
        flags, path = opened[1], opened[2]
        bytecode = _BYTECODE.match(path)
        if bytecode:
            if bytecode[1] == str(ctx.snapshots[runner]):
                ours.add(pid)
            else:
                elsewhere += 1
            continue
        # Git rereads recent files on its own schedule, so count Python only.
        if not _PYTHON.match(program(pid)):
            continue
        if path.endswith(".manifest.yaml") and "O_RDONLY" in flags:
            if path.startswith(project):
                opens += 1
                scans[path[len(project) :]] += 1
            elif path.startswith(temporary):
                opens += 1
                where, _, name = path.rpartition("/manifests/")
                copies[where][f"manifests/{name}"] += 1

    def complete(counter):
        return min((counter[name] for name in workload.active), default=0)

    return {
        "process_starts": starts,
        "node_starts": nodes,
        "node_attempts": attempts,
        "manifest_opens": opens,
        "full_scans": complete(scans),
        "contract_snapshots": sum(map(complete, copies.values())),
        **ctx.launches(calls, parents),
    }, {
        "content": ctx.content[runner] if ours else None,
        "elsewhere": elsewhere,
        "processes": len(ours),
    }


def _traced(ctx, workload, runner):
    strace = shutil.which("strace")
    _require(strace, "missing-strace")
    record, output = ctx.scratch / "trace", ctx.scratch / "output"
    record.unlink(missing_ok=True)
    command = [
        strace,
        *("-f", "-y", "-q", "-e", f"trace={_CALLS}"),
        *ctx.trace_flags,
        *("-o", str(record), sys.executable, str(ctx.launcher)),
        *workload.args[runner],
    ]
    status, out = _contained(command, ctx.project, ctx.env(runner))
    output.write_bytes(out)
    verdict = workload.verdict(runner, out.decode(errors="replace"))
    _require(record.is_file(), "incomplete-trace")
    _require(record.stat().st_size <= _TRACE_LIMIT, "incomplete-trace")
    with record.open(encoding="utf-8", errors="surrogateescape") as lines:
        counts, loaded = _count(ctx, workload, runner, lines, status)
    return status, verdict, counts, loaded


# --- comparison ------------------------------------------------------------


def _summary(samples):
    result: dict[str, Any] = {"count": len(samples), "samples": samples}
    for unit in ("seconds", "peak_rss_kib"):
        values = [sample[unit] for sample in samples]
        if values:
            result[unit] = {
                "median": statistics.median(values),
                "min": min(values),
                "max": max(values),
            }
    return result


def _check(ctx, workload, runner, status, verdict, reason="unexpected-outcome"):
    code, facts = workload.expected
    if status != code or any(verdict.get(k) != v for k, v in facts.items()):
        ctx.fail(workload.name, runner, reason)
        return False
    return True


def _trials(ctx, workload, runners, count):
    """Pair each cold run with an immediate warm one and alternate the runners."""
    samples = {runner: {state: [] for state in _STATES} for runner in runners}
    outcomes = {}
    for trial in range(count):
        for runner in runners if trial % 2 == 0 else tuple(reversed(runners)):
            workload.recreate(runner)
            for state in _STATES:
                before = workload.leftovers()
                try:
                    status, verdict, seconds, peak = _timed(ctx, workload, runner)
                except _Invalid as stop:
                    # Keep what was measured so far next to the failure.
                    ctx.fail(workload.name, runner, str(stop))
                    return samples, outcomes
                samples[runner][state].append(
                    {
                        "trial": trial + 1,
                        "command": workload.command(runner),
                        "exit": status,
                        "leftovers": before,
                        "seconds": round(seconds, 4),
                        "peak_rss_kib": peak,
                    }
                )
                _check(ctx, workload, runner, status, verdict)
                if outcomes.setdefault(runner, (status, verdict)) != (status, verdict):
                    ctx.fail(workload.name, runner, "unstable-outcome")
    return samples, outcomes


def _measure(ctx, workload, runners, count):
    """Time every trial first, then count work in separate traced runs."""
    samples, outcomes = _trials(ctx, workload, runners, count)
    series = {
        runner: {state: _summary(samples[runner][state]) for state in _STATES}
        for runner in runners
    }
    repeated = None
    if runners == _RUNNERS and not _failed(ctx, workload) and _slower(series):
        again, _ = _trials(ctx, workload, runners, count)
        repeated = {
            runner: {state: _summary(again[runner][state]) for state in _STATES}
            for runner in runners
        }
    rows = {}
    for runner in runners:
        status, verdict = outcomes.get(runner, (None, {}))
        row: dict[str, Any] = {
            "workload": workload.name,
            "runner": runner,
            "command": workload.command(runner),
            "project": workload.project[runner],
            "manifests": len(workload.active),
            "decoy": workload.decoy,
            "exit": status,
            "verdict": verdict,
            "series": series[runner],
            "trace": {},
        }
        rows[runner] = row
        ctx.report["rows"].append(row)
        if status is None:
            continue
        workload.recreate(runner)
        for state in _STATES if ctx.full else _STATES[:1]:
            try:
                code, seen, counts, loaded = _traced(ctx, workload, runner)
            except _Invalid as stop:
                ctx.fail(workload.name, runner, str(stop))
                break
            row["trace"][state] = counts
            if state == "cold":
                row["loaded_processes"] = loaded.pop("processes")
                row["loaded"] = loaded
            if loaded["elsewhere"] or loaded["content"] != ctx.content[runner]:
                ctx.fail(workload.name, runner, "wrong-runner")
            if counts["node_attempts"] and not ctx.node:
                started = "started" if counts["node_starts"] else "attempted"
                ctx.fail(workload.name, runner, f"node-{started}")
            _check(ctx, workload, runner, code, seen)
            if seen != verdict:
                ctx.fail(workload.name, runner, "unstable-outcome")
        folder = ctx.snapshots[runner]
        if _identity(_files(folder, "__pycache__")) != ctx.content[runner]:
            ctx.fail(workload.name, runner, "runner-changed")
    return rows, repeated


def _failed(ctx, workload):
    prefix = f"{workload.name}:"
    return any(failure.startswith(prefix) for failure in ctx.report["failures"])


def _increases(ctx, workload, rows):
    found = []
    ceilings = workload.ceilings
    for state in rows["candidate"]["trace"]:
        old = rows["baseline"]["trace"].get(state)
        if old is None:
            continue
        new = rows["candidate"]["trace"][state]
        for count, reason in _EXCESS.items():
            added = new[count] - old[count]
            if added > ceilings.get(count, 0):
                ctx.fail(workload.name, "candidate", reason)
            elif added > 0:
                found.append(
                    {
                        "count": count,
                        "state": state,
                        "added": added,
                        "ceiling": ceilings[count],
                        "reason": workload.reasons[count],
                    }
                )
    return found


def _slower(series):
    """States in which the candidate's median is clearly above the baseline's."""
    return [
        state
        for state in _STATES
        if (new := series["candidate"][state]["seconds"]["median"])
        > (old := series["baseline"][state]["seconds"]["median"]) * 1.1
        and new - old > 0.1
    ]


def _compare(ctx, workload, rows, repeated):
    name = workload.name
    increases = _increases(ctx, workload, rows)
    if rows["baseline"]["verdict"] != rows["candidate"]["verdict"]:
        ctx.fail(name, "candidate", "mismatched-verdict")
    if _failed(ctx, workload):
        return
    series = {runner: rows[runner]["series"] for runner in _RUNNERS}
    comparison: dict[str, Any] = {
        "workload": name,
        "change": {
            state: {
                "seconds": round(
                    series["candidate"][state]["seconds"]["median"]
                    - series["baseline"][state]["seconds"]["median"],
                    4,
                ),
                "peak_rss_kib": series["candidate"][state]["peak_rss_kib"]["median"]
                - series["baseline"][state]["peak_rss_kib"]["median"],
            }
            for state in _STATES
        },
        "increases": increases,
    }
    if repeated:
        comparison["repeated"] = repeated
        comparison["slower_again"] = _slower(repeated)
        ctx.report["findings"].extend(
            f"{name}:{state}:slower" for state in _slower(series)
        )
    ctx.report["comparisons"].append(comparison)


def _python_suite(ctx, names):
    exported = _prepare_runners(ctx)
    corpus = _corpus(ctx, exported) if "assess" in names else None
    for name in names:
        print(f"measuring {name}", file=sys.stderr, flush=True)
        try:
            workload = _Workload(ctx, name, corpus)
        except _Invalid as stop:
            ctx.fail(name, "setup", str(stop))
            continue
        try:
            _compare(ctx, workload, *_measure(ctx, workload, _RUNNERS, ctx.repeat))
        except _Invalid as stop:
            ctx.fail(name, "run", str(stop))
    if ctx.full:
        # Shows how the inventory grew. It has no counterpart to compare with.
        tree = ctx.scratch / "current-tree"
        _copy_checkout(tree)
        _commit(ctx, tree)
        workload = _Workload(ctx, "current-tree", tree)
        rows, _ = _measure(ctx, workload, ("candidate",), ctx.repeat)
        ctx.report["rows"].remove(rows["candidate"])
        ctx.report["current_tree"] = rows["candidate"]


class _Suite(NamedTuple):
    names: tuple[str, ...]
    small: tuple[str, ...]
    compared: tuple[str, ...]
    context: Callable[..., _Context]
    revisions: Callable[[Sequence[str]], Sequence[str]]
    measure: Callable[[Any, Sequence[str]], None]


def _suites():
    # Imported late, because that module builds on this one.
    from tools.typescript_adoption import _SUITE

    names = tuple(_COMMANDS)
    python = _Suite(
        names, _SMOKE, names, _Context, lambda _: (_BASELINE,), _python_suite
    )
    return {"python": python, "typescript": _SUITE}


def _run(args, report):
    report["mode"] = "smoke" if args.smoke else "full"
    repeat = args.repeat or (1 if args.smoke else 3)
    suite = _suites()[args.suite]
    if args.only:
        names = tuple(dict.fromkeys(args.only))
    else:
        names = suite.small if args.smoke else suite.names
    report["repeat"] = repeat
    scratch = Path(os.path.realpath(tempfile.mkdtemp(prefix="maid-adoption-")))
    try:
        _prerequisites(scratch, suite.revisions(names))
        started = time.perf_counter()
        ctx = suite.context(scratch, report, repeat, not args.smoke)
        try:
            report["environment"] = _environment()
            suite.measure(ctx, names)
        except _Unavailable:
            raise
        except _Invalid as stop:
            if not report["failures"]:
                ctx.fail("suite", "run", str(stop))
        except Exception as error:
            # Its message may hold private paths, so report only the kind.
            ctx.fail("suite", "run", type(error).__name__)
        report["environment"]["load_average_after"] = _load()
        report["elapsed_seconds"] = round(time.perf_counter() - started, 1)
    except _Unavailable as stop:
        report.update(status="unavailable", failures=[str(stop)])
        return 2
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    excluded = {entry["workload"] for entry in report.get("excluded", ())}
    due = [n for n in names if n in suite.compared and n not in excluded]
    if report["failures"] or [c["workload"] for c in report["comparisons"]] != due:
        return 1
    report["status"] = "valid"
    report["qualified"] = not args.smoke
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("python", "typescript"), required=True)
    parser.add_argument("--repeat", type=int, help="paired cold and warm trials")
    parser.add_argument("--smoke", action="store_true", help="small, never qualifies")
    parser.add_argument("--only", action="append", help="smoke runs only")
    report: dict[str, Any] = {
        "suite": None,
        "mode": None,
        "status": "invalid",
        "qualified": False,
        "repeat": None,
        "failures": [],
        "findings": [],
        "environment": {},
        "runners": {},
        "ceilings": _CEILINGS,
        "comparisons": [],
        "rows": [],
    }
    try:
        args = parser.parse_args(argv)
        if args.repeat is not None and args.repeat < (1 if args.smoke else 3):
            parser.error("a full run needs at least three trials")
        if args.only and not args.smoke:
            parser.error("--only selects workloads for smoke runs")
        if not set(args.only or ()) <= set(_suites()[args.suite].names):
            parser.error("--only accepts the names of the chosen suite")
    except SystemExit as stop:
        if not stop.code:
            raise
        report.update(status="unavailable", failures=["invalid-invocation"])
        code = 2
    else:
        report["suite"] = args.suite
        try:
            with _interruptible():
                code = _run(args, report)
        except _Interrupted:
            report["failures"].append("suite:run:interrupted")
            report.update(status="invalid", qualified=False)
            code = 1
    print(json.dumps(report, indent=1))
    return code


if __name__ == "__main__":
    # Use the importable module, so that both suites share one set of classes.
    from tools.measure_semantic_adoption import main as run

    raise SystemExit(run())
